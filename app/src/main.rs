//! MIDI Organ Studio as an application. The page is the same as in a browser. This program shows it in its own window, connects it
//! to the MIDI devices, and plays the sampled organs.

mod audio;
mod bridge;
mod midi;
mod pipes;
mod player;
mod tones;
#[cfg(target_os = "macos")]
mod window;

use bridge::{Bridge, Listeners};
use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::Arc;

/// The page keeps its settings by address, so the port stays the same.
const PAGE_PORT: &str = "8770";

/// The folder with launch.py: inside the application, or the repository while developing.
fn studio() -> Option<PathBuf> {
    let exe = std::env::current_exe().ok()?;
    let inside = exe.parent()?.parent()?.join("Resources/studio");
    let here = PathBuf::from(env!("CARGO_MANIFEST_DIR")).parent()?.to_path_buf();
    [inside, here].into_iter().find(|p| p.join("launch.py").is_file())
}

fn python() -> PathBuf {
    // An application does not get the search path of the Terminal.
    let known = ["/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/Library/Frameworks/Python.framework/Versions/Current/bin/python3", "/usr/bin/python3"];
    known.iter().map(PathBuf::from).find(|p| p.is_file()).unwrap_or("python3".into())
}

/// Starts the part that serves the page, the downloads and the FLAC converter. It ends when this program does.
fn serve(port: &str) -> Result<(Child, String), String> {
    let folder = studio().ok_or("The files of the app are missing.")?;
    let mut child = Command::new(python())
        .arg("-u")
        .arg(folder.join("launch.py"))
        .args(["--no-browser", "--until-closed", "--port", port])
        .current_dir(&folder)
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .map_err(|e| format!("Python 3 could not be started: {e}"))?;
    let mut lines = BufReader::new(child.stdout.take().unwrap()).lines();
    while let Some(Ok(line)) = lines.next() {
        if let Some(url) = line.strip_prefix("MIDI Organ Studio: ") {
            let url = url.trim().to_string();
            std::thread::spawn(move || lines.for_each(drop));
            return Ok((child, url));
        }
    }
    let _ = child.wait();
    Err("The app could not start its page. It needs Python 3.".into())
}

fn main() {
    let option = |name: &str| std::env::args().any(|a| a == name);
    // On a Mac, news about MIDI devices goes to the thread that used MIDI first, and only the main thread listens.
    let _first = midir::MidiInput::new("MIDI Organ Studio");
    let listeners = Arc::new(Listeners::default());
    let heard = listeners.clone();
    let midi = midi::Midi::start(Arc::new(move |v| heard.emit(v)), option("--test-loop"));
    let audio = audio::Audio::start();
    let (token, rate) = (bridge::token(), audio.rate);
    let port = Arc::new(Bridge { audio, midi, listeners, token: token.clone() }).listen().expect("no connection on this computer");
    let script = include_str!("native.js").replace("__PORT__", &port.to_string()).replace("__TOKEN__", &token).replace("__RATE__", &rate.to_string());
    // A test can add a script of its own to the page.
    let test = std::env::args().skip_while(|a| a != "--script").nth(1).and_then(|f| std::fs::read_to_string(f).ok()).unwrap_or_default();
    let script = script + &test;
    let page = serve(PAGE_PORT).or_else(|_| serve("0"));
    #[cfg(target_os = "macos")]
    window::show(page, script);
    #[cfg(not(target_os = "macos"))]
    match page {
        // There is no window here yet. Tests load the page in a browser, with the script.
        Ok((mut child, url)) => {
            println!("{}", serde_json::json!({"url": url, "script": script}));
            let _open = child.stdin.take(); // Waiting would close it, and with that end the server.
            let _ = child.wait();
        }
        Err(e) => eprintln!("{e}"),
    }
}
