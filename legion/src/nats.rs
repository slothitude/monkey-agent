//! nats.rs — minimal NATS core-protocol client over std TCP. No external crates.
//!
//! Wire shape proven against nats-server v2.10.7 (ROADMAP 2.3): INFO →
//! CONNECT{auth_token}+PING → PONG; SUB/PUB → MSG. One supervisor thread
//! reconnects with backoff and re-subscribes. Reader thread parses MSG frames
//! and forwards (subject, payload) on an mpsc channel; server PINGs get PONGs.
//!
//! Phase-2 trust model: the bus is token-gated at connect time. Envelopes
//! arriving on the bus are ingested if `from` names a known member and are
//! tagged metadata.via="bus" — end-to-end signatures come with the SDK phase.

use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpStream;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::sync::{Arc, Mutex};
use std::time::Duration;

pub struct Bus {
    pub url: String,
    hostport: String,
    token: String,
    pub connected: Arc<AtomicBool>,
    gen: Arc<AtomicU64>,
    writer: Arc<Mutex<Option<TcpStream>>>,
    /// (sid, subject) — sids are UNIQUE per connection: nats-server keys
    /// client subscriptions by sid, and a repeated sid silently REPLACES the
    /// previous subscription. Reused sids = one live subject. (Found the hard
    /// way via /subsz on the monitor.)
    subs: Mutex<Vec<(u64, String)>>,
    sid: AtomicU64,
    tx: Sender<(String, String)>,
}

pub fn parse_url(url: &str) -> Option<(String, String)> {
    let rest = url
        .strip_prefix("nats://")
        .or_else(|| url.strip_prefix("tls://")) // tls not supported: refuse silently
        .unwrap_or(url);
    let mut it = rest.splitn(2, '/');
    let hostport = it.next()?.to_string();
    if hostport.contains(':') || !hostport.is_empty() {
        Some((hostport, url.to_string()))
    } else {
        None
    }
}

impl Bus {
    pub fn new(url: &str, token: &str) -> (Arc<Bus>, Receiver<(String, String)>) {
        let (tx, rx) = channel();
        let hostport = parse_url(url)
            .map(|(hp, _)| hp)
            .unwrap_or_else(|| "127.0.0.1:4222".into());
        let bus = Arc::new(Bus {
            url: url.to_string(),
            hostport,
            token: token.to_string(),
            connected: Arc::new(AtomicBool::new(false)),
            gen: Arc::new(AtomicU64::new(0)),
            writer: Arc::new(Mutex::new(None)),
            subs: Mutex::new(Vec::new()),
            sid: AtomicU64::new(0),
            tx,
        });
        (bus, rx)
    }

    /// Supervisor loop: reconnect with 5 s cadence, re-subscribe on success.
    pub fn connect_loop(self: &Arc<Bus>) {
        let bus = Arc::clone(self);
        std::thread::spawn(move || loop {
            if !bus.connected.load(Ordering::SeqCst) {
                if let Err(e) = bus.try_connect() {
                    eprintln!("[bus] {}/{} down: {}", bus.url, bus.hostport, e);
                }
            }
            std::thread::sleep(Duration::from_secs(5));
        });
    }

    fn try_connect(&self) -> std::io::Result<()> {
        let stream = TcpStream::connect(&self.hostport)?;
        stream.set_read_timeout(Some(Duration::from_secs(120)))?;
        stream.set_write_timeout(Some(Duration::from_secs(10)))?;
        let writer = stream.try_clone()?;
        let mut r = BufReader::new(stream);

        let mut info = String::new();
        r.read_line(&mut info)?;
        if !info.starts_with("INFO") {
            return Err(std::io::Error::new(std::io::ErrorKind::InvalidData, "no INFO greeting"));
        }
        let conn = format!(
            "{{\"verbose\":false,\"pedantic\":false,\"tls_required\":false,\"auth_token\":\"{}\",\"name\":\"legion-core\",\"lang\":\"rust\",\"version\":\"0.1.0\",\"protocol\":1}}",
            self.token
        );
        {
            let mut w = writer.try_clone()?;
            w.write_all(format!("CONNECT {conn}\r\nPING\r\n").as_bytes())?;
            w.flush()?;
            let mut ack = String::new();
            r.read_line(&mut ack)?;
            if !ack.starts_with("PONG") {
                return Err(std::io::Error::new(
                    std::io::ErrorKind::InvalidData,
                    format!("handshake rejected: {ack}"),
                ));
            }
        }
        let my_gen = self.gen.fetch_add(1, Ordering::SeqCst) + 1;
        {
            let subs = self.subs.lock().unwrap();
            for (sid, s) in subs.iter() {
                let mut w = writer.try_clone()?;
                w.write_all(format!("SUB {s} {sid}\r\n").as_bytes())?;
                w.flush()?;
            }
        }
        *self.writer.lock().unwrap() = Some(writer);
        self.connected.store(true, Ordering::SeqCst);
        eprintln!("[bus] connected {}", self.url);

        // reader thread — only the connection it owns may clear the flag
        let connected = Arc::clone(&self.connected);
        let gen = Arc::clone(&self.gen);
        let tx = self.tx.clone();
        let pong_writer = Arc::clone(&self.writer);
        std::thread::spawn(move || {
            reader_loop(r, connected, gen, my_gen, tx, pong_writer);
        });
        Ok(())
    }

    pub fn subscribe(&self, subject: &str) {
        let sid = self.sid.fetch_add(1, Ordering::SeqCst) + 1;
        {
            let mut subs = self.subs.lock().unwrap();
            if !subs.iter().any(|(_, s)| s == subject) {
                subs.push((sid, subject.to_string()));
            }
        }
        if self.connected.load(Ordering::SeqCst) {
            let mut g = self.writer.lock().unwrap();
            if let Some(w) = g.as_mut() {
                let res = w
                    .write_all(format!("SUB {subject} {sid}\r\n").as_bytes())
                    .and_then(|_| w.flush());
                eprintln!("[bus] SUB {subject} sid={sid} -> {:?}", res.is_ok());
            }
        } else {
            eprintln!("[bus] SUB {subject} sid={sid} deferred (not connected)");
        }
    }

    /// Fire-and-forget publish. Returns false when the bus is down (caller
    /// decides whether that matters — mailspool stays authoritative).
    pub fn publish(&self, subject: &str, payload: &str) -> bool {
        if !self.connected.load(Ordering::SeqCst) {
            return false;
        }
        let mut g = self.writer.lock().unwrap();
        if let Some(w) = g.as_mut() {
            let frame = format!("PUB {subject} {}\r\n{payload}\r\n", payload.len());
            match w.write_all(frame.as_bytes()).and_then(|_| w.flush()) {
                Ok(_) => true,
                Err(_) => {
                    self.connected.store(false, Ordering::SeqCst);
                    *g = None;
                    false
                }
            }
        } else {
            false
        }
    }
}

fn reader_loop(
    mut r: BufReader<TcpStream>,
    connected: Arc<AtomicBool>,
    gen: Arc<AtomicU64>,
    my_gen: u64,
    tx: Sender<(String, String)>,
    pong_writer: Arc<Mutex<Option<TcpStream>>>,
) {
    loop {
        let mut line = String::new();
        match r.read_line(&mut line) {
            Ok(0) => break, // connection closed
            Ok(_) => {}
            Err(_) => {
                // read timeout — server keepalive window is 2 min; stay in loop
                continue;
            }
        }
        let line = line.trim_end();
        if line.starts_with("PING") {
            let mut g = pong_writer.lock().unwrap();
            if let Some(w) = g.as_mut() {
                let _ = w.write_all(b"PONG\r\n");
                let _ = w.flush();
            }
            continue;
        }
        if line.starts_with("MSG ") {
            let parts: Vec<&str> = line.split_whitespace().collect();
            // MSG <subject> <sid> [reply-to] <nbytes>
            let n: usize = match parts.last().and_then(|p| p.parse().ok()) {
                Some(n) => n,
                None => continue,
            };
            let subject = parts.get(1).unwrap_or(&"").to_string();
            let mut payload = vec![0u8; n];
            if r.read_exact(&mut payload).is_err() {
                break;
            }
            let mut crlf = [0u8; 2];
            let _ = r.read_exact(&mut crlf); // trailing CRLF
            eprintln!("[bus] MSG on {subject} ({} bytes)", payload.len());
            if tx.send((subject, String::from_utf8_lossy(&payload).into_owned())).is_err() {
                break; // app is gone
            }
            continue;
        }
        // INFO updates / -ERR lines: ignore (auth errors surface at handshake)
    }
    if gen.load(Ordering::SeqCst) == my_gen {
        connected.store(false, Ordering::SeqCst);
    }
}
