# Monkey 🐒

**A Claude-Desktop-style desktop coding agent — the [Sentdex/minion](https://github.com/Sentdex/minion) rewrite in Rust, with a tkinter GUI.**

Monkey reads, writes, edits, lists and runs — with an approval gate, MCP support,
provider attach UI, and a local knowledge-graph auto-memory. The heavy lifting
(streaming model calls, tools, sessions, MCP, memory) lives in a single Rust
engine binary; the GUI is pure Python/tkinter and drives it over line-delimited
JSON on stdio — exactly like minion's original terminal protocol, so the mental
model carries over.

![icon](assets/minion_icon_64.png)

## Why this architecture

- **Rust engine** (`minion-rs/`) — one binary, no Python deps for the core:
  streaming SSE (OpenAI + Anthropic wire formats), native tool-calling with a
  `[minion_tool_call]{...}[/minion_tool_call]` text-tag fallback for models
  without it, sessions on disk, MCP (stdio + HTTP), knowledge-graph memory.
- **tkinter GUI** (`gui/minion_gui.py`) — Claude Desktop's look: dark palette,
  rounded chat bubbles/pills (canvas-drawn), slim arrow-less scrollbars,
  streaming shimmer, collapsible tool rows, approval modal, settings notebook.
  Pure stdlib tkinter — no pip installs to run it.

## Run it

```
run_minion.bat
```

Builds the engine if missing (`cargo build --release --offline || cargo build --release`)
and launches the GUI with `pythonw`. Requirements: Rust toolchain, Python 3.8+
with tkinter.

## Providers (Anthropic + OpenAI, any endpoint)

⚙ Settings → **Providers**. Each provider: name, kind (`anthropic` | `openai`),
base URL, API key, model. Stored in `~/.minion/providers.json`
(`{"active": "...", "providers": [...]}`, keys redacted in every protocol echo —
the GUI never displays a saved key; typing over the `••••` placeholder replaces it).

Env bootstrap also works, like original minion:

| var | meaning |
|---|---|
| `MINION_BASE_URL` / `MINION_API_KEY` / `MINION_MODEL` | default "local" provider |
| `MINION_HOME` | relocate `~/.minion` (used by the test-suite) |
| `MINION_CWD` | GUI → engine working directory hand-off |
| `MINION_ENGINE` | full command prefix replacing the engine binary (e.g. a container — see Docker) |
| `MINION_GUI_DEMO` / `MINION_GUI_YOLO` | testing hooks: auto-send a first message / launch engine with `--yolo` |

Model pick is **lazy**: the engine resolves the active provider's model at
startup (`GET /v1/models` first entry), skipping obvious non-chat ids
(tts/embed/rerank/whisper/ocr/...), so llama-swap-style mixed rosters work.

## MCP

⚙ Settings → **MCP servers**. `~/.minion/mcp.json`:

```json
{"servers": [{"name": "test", "kind": "stdio",
              "command": "python", "args": ["tests/mock_mcp.py"],
              "enabled": true},
             {"name": "remote", "kind": "http", "url": "http://host/mcp"}]}
```

Tools are namespaced `mcp__<server>__<tool>` and require approval unless
`--yolo`. The GUI connects in the background at startup; ⚙ shows live status.

## Memory (knowledge graph, automatic)

After each turn the engine quietly asks the model to extract facts and files
them into `~/.minion/memory/graph.json` (nodes + typed edges, 1-hop search,
token-overlap scoring). Relevant memory is injected as a system message on the
next turn. ⚙ → **Memory** lists/browses; disable any time.

## The six tools

`read_file` · `write_file` · `edit_file` · `list_dir` · `run_bash` · `final_answer`
— plus any attached MCP tools. Every call is risk-classified (LOW/MEDIUM/HIGH
heuristics on path/command) and gated by the approval modal unless `--yolo`.

## LEGION — Universal AI Collective 🐒🐒🐒

**Many minds. One collective. Made by monkeys.**
*The collective is greater than one.*

LEGION is the layer that removes the artificial divisions between AI systems:
any AI (a Monkey instance, a Claude-based agent, a Qwen service, big-llm's
lanes…) can join as an independently identifiable, addressable member.
Monkey is the agent implementation; a Monkey is an individual member; an army
of Monkeys is LEGION.

```
cd legion && cargo build --release --offline
set LEGION_TOKEN=choose-a-token
target\release\legion-core.exe --port 8601 --data legion-node
# Control Centre: http://127.0.0.1:8601/  (paste the token in Settings)
```

Phase 1 (frozen in `legion/ARCHITECTURE.md`): identity + harnesses + presence
(authenticated heartbeats, administrative states), capability discovery, the
universal message envelope with **default-deny** permissions, task delegation,
the Collective Knowledge Fabric (provenance mandatory, conflicting claims
preserved — never silently merged), environments (data model; Alpine/OCI in
Phase 3), audit, SSE live feed, Control Centre GUI (graphite + emerald).

The build is now **complete through Phase 6** (production hardening shipped in
Phase 7 minus owner-gated federation). Proven by eight green batteries:

```
gate1_identity     17/17  identity · discovery · default-deny → grant · revocation · fabric
gate2_nats          8/8  bus egress/ingress · no-bus + unreachable-bus degradation
gate3_assimilate    7/7  an external brain answers as a member, model untouched
phase3_environments 7/7  Alpine envs on ssh-docker · cross-env isolation · in-env mail loop
monkey_member_loop  5/5  Monkey GUI auto-assimilates; mail-in daemon answers via its own brain
collab_wave        11/11  resident worker beacon · resource caps · snapshot/terminate/restore
gate5_collab       17/17  delegation → fabric provenance → human approval oversight
gate6_knowledge   10/10  knowledge ACLs: private stays private
```

Credentials are hashed at rest (stdlib SHA-256 + per-node salt, transparently
migrated on load) and returned exactly once. Deploy kit in `legion/deploy/`:
`run-legion.bat`, `build-windows-zip.ps1` (→ `dist/legion-windows.zip`),
hardened `legion-core.service`, multi-stage `Dockerfile`; backups via
`legion/scripts/backup_legion.ps1`.

**Gate 1 PASSED** — `python legion/tests/gate1_identity.py` proves: two
independent harnesses assimilate two members, members find each other by
capability, messaging is denied by default and delivered after an explicit
grant, revoked credentials cannot reconnect, and the fabric keeps provenance
through challenge→supersede.

Turn any Monkey instance into a member with the assimilation connector:

```
python legion/monkey_member.py register --name Monkey-002 --harness-cred <cred> ^
    --capabilities rust,coding --home C:\monkey-homes\monkey-002
python legion/monkey_member.py daemon --home C:\monkey-homes\monkey-002
```

Or let the GUI assimilate itself: run Monkey with `MINION_LEGION_URL` set and
it registers, heartbeats, and auto-answers collective mail through its own
active provider (the loop closes on both ends of the chat window).

Roadmap status: Phases 1–6 done (all gates green). Open: session→fabric
ingestion (6.3), SQLite behind the Store (blocked on crates.io), federation
(owner-gated), pi/VPS legs of the live-fire rehearsal. Details in
`legion/ROADMAP.md`.

## Docker (headless engine, Alpine)

The GUI is a front-end; the **engine** is the agent — and it speaks
line-delimited JSON on stdio, so it runs headless in a container unchanged
(`run_bash` is `sh -c` on Unix, `cmd /C` on Windows; deps are pure Rust, so the
build is a static musl binary).

```
docker build -t monkey .

# one-shot ask from your project directory:
docker run --rm -i -v "%CD%:/work" -v monkey_data:/data monkey --cwd /work < prompt.jsonl

# host GUI driving the containerized engine:
set MINION_ENGINE=docker run --rm -i -v C:\path\to\project:/work -v monkey_data:/data monkey
python gui\minion_gui.py
```

State (sessions, memory graph, `providers.json`) lives under `/data`
(`MINION_HOME`) — mount a volume there to persist it. Endpoint notes:

- Remote endpoints just work (e.g. llama-swap on your LAN: `http://192.168.0.33:8180/v1`).
- Loopback-only endpoints on the host (like big-llm, which binds 127.0.0.1)
  are **not** reachable from the container — run Monkey natively for those, or
  make the endpoint listen beyond loopback.

### Watching the GUI in the container

tkinter needs an X display; the GUI image runs a virtual one and streams it
to your browser (Xvfb + x11vnc + noVNC — the engine spawns inside the same
container, so chat is fully self-contained):

```
docker build -f Dockerfile.gui -t monkey-gui .
docker run --rm -p 6080:6080 -v monkey_data:/data -v C:\your\project:/work monkey-gui
# open http://localhost:6080/vnc.html  → the Monkey window, live
```

Two alternatives: pass through a real X server (run VcXsrv on Windows, then
`-e DISPLAY=host.docker.internal:0`) — lighter, but needs the X server
installed and access control disabled; or just run the GUI natively on the
host and only containerize the engine (`MINION_ENGINE` above) — the intended
setup on a desktop. The browser route shines on a headless Linux server.

## Deviations from minion.py (honest list)

- `run_bash` is **synchronous** (original spawned with live output); `cmd /C`
  on Windows, `sh -c` on Unix, 180s timeout.
- Risk classification is a heuristic, not the original's exact rules.
- No auto-generated session descriptions, no recovery sampler.
- GUI is tkinter (original was terminal-only) — the "Claude Desktop" look.
- MCP + memory + multi-provider are additions.

## Tests

```
python tests/run_tests.py          # offline, mock Anthropic + mock MCP (8 checks)
python tests/run_tests.py --live   # real endpoint
python tests/ask_bigllm.py         # one-shot engine ask against big-llm
```

The offline suite spawns `tests/mock_anthropic.py` (scripted SSE Messages API)
and `tests/mock_mcp.py` (JSON-RPC echo) and drives the engine end-to-end:
tool-call fallback → MCP routing → approval → result → final answer → memory
extraction. Status at time of writing: **8/8 green**.

## Notes

- The name: the icon is a monkey in a top hat; the app is Monkey. Internal
  paths keep `minion` (`~/.minion`, `minion-rs`) for continuity with the
  original project.
- Live-fire proven: big-llm wire (`gpt` lane answered "pong" through the
  engine); llama-swap key-locked during development (operator credentials —
  by design, never reconstructed).
