//! Windows resource embedding without external crates: drive the Windows
//! SDK's rc.exe directly and hand the compiled .res to the linker.
//! (This is exactly what the `winres`/`winresource` crate does internally —
//! we skip the crates.io fetch.) Non-Windows targets: no-op, Docker stays green.

use std::path::PathBuf;
use std::process::Command;

fn find_rc_exe() -> Option<PathBuf> {
    if let Ok(p) = std::env::var("RC_EXE") {
        if PathBuf::from(&p).exists() {
            return Some(PathBuf::from(p));
        }
    }
    // newest Windows Kits 10 bin dir with x64\rc.exe
    let kits = PathBuf::from(r"C:\Program Files (x86)\Windows Kits\10\bin");
    let mut versions: Vec<PathBuf> = std::fs::read_dir(&kits).ok()?
        .filter_map(|e| e.ok().map(|e| e.path()))
        .filter(|p| p.join("x64").join("rc.exe").exists())
        .collect();
    versions.sort();
    versions.pop().map(|v| v.join("x64").join("rc.exe"))
}

fn main() {
    let target = std::env::var("TARGET").unwrap_or_default();
    if !target.contains("windows") {
        return; // Linux/Alpine builds carry no resource section
    }
    println!("cargo:rerun-if-changed=assets/app.rc");
    println!("cargo:rerun-if-changed=assets/app.ico");

    let Some(rc) = find_rc_exe() else {
        println!("cargo:warning=rc.exe not found — building without embedded icon (set RC_EXE)");
        return;
    };
    let manifest = PathBuf::from(std::env::var("CARGO_MANIFEST_DIR").unwrap());
    let rc_file = manifest.join("assets").join("app.rc");
    let out = PathBuf::from(std::env::var("OUT_DIR").unwrap());
    let res = out.join("legion.res");

    let status = Command::new(&rc)
        .args(["/nologo", &format!("/fo{}", res.display()), &rc_file.display().to_string()])
        .status();
    match status {
        Ok(s) if s.success() => {
            println!("cargo:rustc-link-arg-bins={}", res.display());
        }
        Ok(s) => println!("cargo:warning=rc.exe exited {} — building without embedded icon", s),
        Err(e) => println!("cargo:warning=rc.exe launch failed ({e}) — building without embedded icon"),
    }
}
