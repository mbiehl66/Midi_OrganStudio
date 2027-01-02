//! The connection between the page and this program: three WebSockets on this computer only.
//! "play" brings notes and settings, "bulk" brings recordings, "events" tells the page what happens here.

use crate::audio::Audio;
use crate::midi::Midi;
use crate::pipes::{Plan, Rank, Voice, Wave};
use crate::player::{Command, Division, Mix, Sound, DIVISIONS};
use crate::tones::{self, Room, Table, Tone, ToneMix};
use serde_json::{json, Value};
use std::hash::{DefaultHasher, Hash, Hasher};
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::atomic::Ordering::Relaxed;
use std::sync::{mpsc, Arc, Mutex};
use std::time::{Duration, Instant};
use tungstenite::protocol::WebSocketConfig;
use tungstenite::{Message, WebSocket};

/// The pages that listen for events.
#[derive(Default)]
pub struct Listeners(Mutex<Vec<mpsc::Sender<String>>>);

impl Listeners {
    pub fn emit(&self, v: Value) {
        let text = v.to_string();
        self.0.lock().unwrap().retain(|l| l.send(text.clone()).is_ok());
    }
}

pub struct Bridge {
    pub audio: Arc<Audio>,
    pub midi: Arc<Midi>,
    pub listeners: Arc<Listeners>,
    pub token: String,
}

pub fn token() -> String {
    let mut bytes = [0u8; 24];
    getrandom::fill(&mut bytes).expect("no random numbers");
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

impl Bridge {
    /// Answers the page from now on. Returns the port.
    pub fn listen(self: Arc<Self>) -> std::io::Result<u16> {
        let server = TcpListener::bind(("127.0.0.1", 0))?;
        let port = server.local_addr()?.port();
        std::thread::spawn(move || {
            for stream in server.incoming().flatten() {
                let me = self.clone();
                std::thread::spawn(move || me.answer(stream));
            }
        });
        Ok(port)
    }

    fn answer(&self, stream: TcpStream) -> Option<()> {
        stream.set_nodelay(true).ok()?;
        // Look at the request line first. Only the page knows the token.
        stream.set_read_timeout(Some(Duration::from_secs(5))).ok()?;
        let mut head = [0u8; 2048];
        let (mut n, until) = (0, Instant::now() + Duration::from_secs(5));
        while !head[..n].contains(&b'\n') {
            let m = stream.peek(&mut head).ok()?;
            if m == 0 || m == head.len() && !head.contains(&b'\n') || Instant::now() > until {
                return None;
            }
            if m == n {
                std::thread::sleep(Duration::from_millis(1));
            }
            n = m;
        }
        let line = String::from_utf8_lossy(&head[..n]).lines().next()?.to_string();
        let path = line.split(' ').nth(1)?.to_string();
        let (what, rest) = path.trim_start_matches('/').split_once('/')?;
        let (key, text) = rest.split_once('?').unwrap_or((rest, ""));
        if key != self.token {
            return None;
        }
        if what == "ask" {
            return self.ask(stream, text);
        }
        let config = WebSocketConfig::default().max_message_size(Some(2 << 30)).max_frame_size(Some(2 << 30));
        let socket = tungstenite::accept_with_config(stream, Some(config)).ok()?;
        socket.get_ref().set_read_timeout(None).ok()?;
        match what {
            "play" => self.play(socket),
            "bulk" => self.bulk(socket),
            "events" => self.events(socket),
            _ => None,
        }
    }

    /// A question of the page (confirm and alert), which a window of this program does not show by itself.
    fn ask(&self, mut stream: TcpStream, text: &str) -> Option<()> {
        let mut request = [0u8; 16384];
        let _ = stream.read(&mut request);
        let (kind, text) = text.split_once('=')?;
        let yes = dialog(&decode(text), kind == "confirm");
        let body = if yes { "yes" } else { "no" };
        write!(stream, "HTTP/1.1 200 OK\r\nAccess-Control-Allow-Origin: *\r\nContent-Type: text/plain\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len()).ok()
    }

    fn play(&self, mut socket: WebSocket<TcpStream>) -> Option<()> {
        loop {
            match socket.read() {
                Ok(Message::Text(text)) => {
                    if let Ok(m) = serde_json::from_str::<Value>(&text) {
                        self.receive(&m);
                    }
                }
                Ok(Message::Binary(bytes)) => {
                    self.numbers(&bytes);
                }
                Ok(_) => {}
                Err(_) => {
                    // The page was closed or loaded again.
                    self.audio.engine.lock().unwrap().send(vec![Command::Silence]);
                    return None;
                }
            }
        }
    }

    /// The waveforms of a voice or the echo of the room: a JSON text and two lists of numbers, of the same length.
    fn numbers(&self, b: &[u8]) -> Option<()> {
        let (head, rest) = split(b)?;
        let all: Vec<f32> = rest.chunks_exact(4).map(|c| f32::from_le_bytes([c[0], c[1], c[2], c[3]])).collect();
        if !all.iter().all(|x| x.is_finite()) {
            return None;
        }
        if head["type"] == "plan" {
            let plan = read_plan(&head, &all)?;
            self.audio.engine.lock().unwrap().plans.insert(head["key"].as_u64()?, Arc::new(plan));
            return None;
        }
        let (a, b) = all.split_at(all.len() / 2);
        if head["type"] == "echo" {
            let room = Room::new(a, b, self.audio.rate as f32)?;
            self.audio.engine.lock().unwrap().send(vec![Command::Echo(room)]);
        } else {
            let table = Table::new(a, b)?;
            self.audio.engine.lock().unwrap().tables.insert(head["table"].as_u64()?, Arc::new(table));
        }
        None
    }

    fn receive(&self, m: &Value) -> Option<()> {
        let list = |key: &str| m[key].as_array().cloned().unwrap_or_default();
        let number = |v: &Value, or: f64| v.as_f64().unwrap_or(or) as f32;
        let commands = match m["type"].as_str()? {
            "midi" => {
                let data: Vec<u8> = list("data").iter().filter_map(|v| v.as_u64()).map(|v| v as u8).collect();
                self.midi.send(m["port"].as_str()?, &data);
                return None;
            }
            "log" => {
                eprintln!("{}", m["text"].as_str()?);
                return None;
            }
            "buffer" => {
                self.audio.set_buffer(m["frames"].as_u64()?.min(8192) as u32);
                return None;
            }
            "opened" => {
                self.audio.dropouts.store(0, Relaxed);
                vec![Command::Room]
            }
            "play" => {
                let mut all: Vec<Command> = list("off").iter().map(|id| Command::Stop(hash(id))).collect();
                let engine = self.audio.engine.lock().unwrap();
                all.extend(list("on").iter().filter_map(|n| {
                    let sound = engine.sounds.get(n["key"].as_str()?)?.clone();
                    Some(Command::Start { id: hash(&n["id"]), sound, out: n["out"].as_u64()? as usize, level: number(&n["level"], 0.) })
                }));
                all
            }
            "level" => list("levels").iter().map(|n| Command::Level { id: hash(&n["id"]), level: number(&n["level"], 0.) }).collect(),
            "tone" => {
                let table = self.audio.engine.lock().unwrap().tables.get(&m["table"].as_u64()?)?.clone();
                let tone = Tone {
                    id: m["id"].as_u64()?, out: m["out"].as_u64()? as usize, table, freq: m["freq"].as_f64()?,
                    attack: number(&m["attack"], 0.03), chiff: number(&m["chiff"], 0.03), release: number(&m["release"], 0.01),
                    left: number(&m["left"], 1.) * number(&m["level"], 0.), right: number(&m["right"], 1.) * number(&m["level"], 0.),
                    blevel: number(&m["blevel"], 0.), shape: tones::shape(m["shape"].as_str().unwrap_or("")),
                };
                if !tone.valid() {
                    return None;
                }
                vec![Command::Tone(tone)]
            }
            "toneOff" => vec![Command::ToneOff { id: m["id"].as_u64()?, hard: m["hard"] == true }],
            "forgetTable" => {
                self.audio.engine.lock().unwrap().tables.remove(&m["table"].as_u64()?);
                return None;
            }
            "pipes" => {
                let engine = self.audio.engine.lock().unwrap();
                list("notes").iter().filter_map(|n| {
                    let plan = engine.plans.get(&n["key"].as_u64()?)?.clone();
                    Some(Command::Pipe(Voice::new(n["id"].as_u64()?, n["division"].as_u64()? as usize, number(&n["level"], 0.), plan, self.audio.rate as f32)))
                }).collect()
            }
            "pipesOff" => list("ids").iter().filter_map(|id| id.as_u64()).map(Command::PipeOff).collect(),
            "pipesSilence" => vec![Command::PipesOff],
            "tremulant" => vec![Command::Tremulant { division: m["division"].as_u64()? as usize, depth: number(&m["depth"], 0.).clamp(0., 1.), hz: number(&m["hz"], 5.5).clamp(0.1, 20.) }],
            "forgetPlans" => {
                let mut engine = self.audio.engine.lock().unwrap();
                let gone = match m["key"].as_u64() {
                    Some(key) => engine.plans.remove(&key).into_iter().collect(),
                    None => std::mem::take(&mut engine.plans).into_values().collect::<Vec<_>>(),
                };
                drop(engine);
                drop(gone);
                return None;
            }
            "silence" => vec![Command::Silence],
            "room" => vec![Command::Room],
            "mix" => {
                let mut mix = Mix {
                    volume: number(&m["volume"], 1.).clamp(0., 16.),
                    trim: number(&m["trim"], 1.).clamp(0., 16.),
                    low_db: number(&m["low"], 0.).clamp(-24., 24.),
                    high_db: number(&m["high"], 0.).clamp(-24., 24.),
                    ..Mix::default()
                };
                for (d, v) in mix.divisions.iter_mut().zip(list("divisions")).take(DIVISIONS) {
                    *d = Division { gain: number(&v["gain"], 1.).clamp(0., 16.), depth: number(&v["depth"], 0.).clamp(0., 1.), hz: number(&v["hz"], 5.5).clamp(0.1, 20.) };
                }
                let t = &m["tones"];
                let three = |key: &str, max: f32| std::array::from_fn(|i| number(&t[key][i], 0.).clamp(0., max));
                let tones = ToneMix {
                    gain: three("gain", 64.),
                    depth: three("depth", 1.),
                    hz: number(&t["hz"], 5.5).clamp(0.1, 20.),
                    volume: number(&t["volume"], 0.).clamp(0., 64.),
                    pedal_low_db: number(&t["low"], 0.).clamp(-24., 24.),
                    cabinet: std::array::from_fn(|i| number(&t["cabinet"][i], if i == 0 { 1. } else { 0. }).clamp(-1., 1.)),
                    room: number(&t["room"], 0.).clamp(0., 1.),
                };
                vec![Command::Mix(mix), Command::ToneMix(tones)]
            }
            _ => return None,
        };
        self.audio.engine.lock().unwrap().send(commands);
        None
    }

    fn bulk(&self, mut socket: WebSocket<TcpStream>) -> Option<()> {
        loop {
            match socket.read().ok()? {
                Message::Binary(bytes) => {
                    *self.audio.loaded.lock().unwrap() = Some(Instant::now());
                    let fine = read_sound(&bytes).map(|(key, sound)| self.audio.engine.lock().unwrap().sounds.insert(key, Arc::new(sound))).is_some();
                    socket.send(Message::text(if fine { "ok" } else { "failed" })).ok()?;
                }
                Message::Text(text) => {
                    let m: Value = serde_json::from_str(&text).ok()?;
                    let mut gone = vec![]; // Freed after the lock, because that can take a while.
                    let mut engine = self.audio.engine.lock().unwrap();
                    match m["type"].as_str() {
                        Some("forget") => gone.extend(m["keys"].as_array()?.iter().filter_map(|k| engine.sounds.remove(k.as_str()?))),
                        Some("clear") => {
                            engine.send(vec![Command::Silence]);
                            gone.extend(engine.sounds.drain().map(|(_, s)| s));
                        }
                        _ => {}
                    }
                    drop(engine);
                }
                _ => {}
            }
        }
    }

    fn events(&self, mut socket: WebSocket<TcpStream>) -> Option<()> {
        let (send, receive) = mpsc::channel();
        send.send(self.midi.list().to_string()).ok()?;
        self.listeners.0.lock().unwrap().push(send);
        let mut next = Instant::now();
        loop {
            let now = Instant::now();
            if now >= next {
                next = now + Duration::from_millis(50);
                socket.send(Message::text(self.status().to_string())).ok()?;
            }
            match receive.recv_timeout(next.saturating_duration_since(Instant::now())) {
                Ok(text) => socket.send(Message::text(text)).ok()?,
                Err(mpsc::RecvTimeoutError::Timeout) => {}
                Err(_) => return None,
            }
        }
    }

    fn status(&self) -> Value {
        let (a, info) = (&self.audio, self.audio.info.lock().unwrap());
        // From a key to the loudspeaker: what is calculated ahead, and what the device has taken.
        let buffer = (a.asked.load(Relaxed) + a.buffer.load(Relaxed)) as f64 / a.rate as f64;
        json!({"type": "status", "peak": a.meter.take_peak(), "room": a.meter.room_db(), "voices": a.meter.voices.load(Relaxed),
            "dropouts": a.dropouts.load(Relaxed), "load": a.load.swap(0, Relaxed) as f64 / 1000., "buffer": buffer, "asked": a.asked.load(Relaxed), "device": info.device, "error": info.error})
    }
}

fn hash(v: &Value) -> u64 {
    let mut h = DefaultHasher::new();
    match v.as_str() {
        Some(s) => s.hash(&mut h),
        None => v.to_string().hash(&mut h),
    }
    h.finish()
}

fn split(b: &[u8]) -> Option<(Value, &[u8])> {
    let n = u32::from_le_bytes(b.get(..4)?.try_into().ok()?) as usize;
    let head = serde_json::from_slice(b.get(4..4usize.checked_add(n)?)?).ok()?;
    Some((head, b.get(4 + n..)?))
}

/// The pipes of one key of an Aeolus stop. The head tells the length of each list of numbers.
fn read_plan(head: &Value, mut all: &[f32]) -> Option<Plan> {
    let mut list = |size: &Value| {
        let (part, rest) = all.split_at_checked(size.as_u64()? as usize)?;
        all = rest;
        Some(part.to_vec())
    };
    let plan: Plan = head["ranks"].as_array()?.iter().map(|r| {
        let n = |key: &str| r[key].as_f64().map(|v| v as f32);
        let (wave, base) = (Wave::new(list(&r["wave"])?)?, list(&r["base"])?);
        let wander = r["wander"].as_array()?.iter().map(|w| Wave::new(list(w)?)).collect::<Option<_>>()?;
        let layers = r["layers"].as_array()?.iter().map(|l| Some((list(&l["curve"])?, Wave::new(list(&l["wave"])?)?))).collect::<Option<_>>()?;
        let rank = Rank {
            freq: n("freq")?, lead: n("lead")?, attack: n("attack")?, glide: n("glide")?, glide_time: n("glideTime")?, release: n("release")?, drift: n("drift")?, chiff: n("chiff")?,
            airy: n("airy")?, gust: n("gust")?, left: n("left")?, right: n("right")?, lag: n("lag")?, wave, base, wander, layers,
        };
        rank.valid().then_some(rank)
    }).collect::<Option<_>>()?;
    Some(plan)
}

/// A recording: the length of a JSON text, the text, and then its numbers, all aligned to four bytes.
fn read_sound(b: &[u8]) -> Option<(String, Sound)> {
    let (head, rest) = split(b)?;
    let cut = head["steps"].as_u64()?.checked_mul(4)? as usize;
    let (steps, data) = (rest.get(..cut)?, rest.get(cut..)?);
    let size = |key: &str| head[key].as_u64().map(|v| v as usize);
    let sound = Sound {
        data: data.chunks_exact(2).map(|c| i16::from_le_bytes([c[0], c[1]])).collect(),
        channels: size("channels")?,
        body: size("body")?,
        turn: size("loop"), // -1 is none
        grid: size("grid")?,
        steps: steps.chunks_exact(4).map(|c| i32::from_le_bytes([c[0], c[1], c[2], c[3]])).collect(),
        scale: head["scale"].as_f64()? as f32,
    };
    sound.valid().then_some((head["key"].as_str()?.to_string(), sound))
}

fn decode(s: &str) -> String {
    let (b, mut out, mut i) = (s.as_bytes(), vec![], 0);
    while i < b.len() {
        let hex = (b[i] == b'%').then(|| s.get(i + 1..i + 3).and_then(|h| u8::from_str_radix(h, 16).ok())).flatten();
        out.push(hex.unwrap_or(b[i]));
        i += if hex.is_some() { 3 } else { 1 };
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn dialog(text: &str, choice: bool) -> bool {
    #[cfg(target_os = "macos")]
    {
        let buttons = if choice { "{\"Cancel\", \"OK\"}" } else { "{\"OK\"}" };
        let show = format!("display dialog (item 1 of argv) with title \"MIDI Organ Studio\" buttons {buttons} default button \"OK\"");
        let run = std::process::Command::new("/usr/bin/osascript").args(["-e", "on run argv", "-e", &show, "-e", "end run", "--", text]).output();
        return run.is_ok_and(|o| o.status.success()); // Cancel is an error there.
    }
    #[cfg(not(target_os = "macos"))]
    {
        println!("{}: {text}", if choice { "Question, answered with yes" } else { "Message" });
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_recordings_and_refuses_broken_ones() {
        let make = |body: u64, turn: i64| {
            let mut head = json!({"key": "a|b", "channels": 2, "body": body, "loop": turn, "grid": 1024, "scale": 0.5, "steps": 1}).to_string();
            while head.len() % 4 > 0 {
                head.push(' ');
            }
            let mut b = (head.len() as u32).to_le_bytes().to_vec();
            b.extend(head.bytes());
            b.extend(7i32.to_le_bytes());
            b.extend([1i16, 2, 3, -4].iter().flat_map(|x| x.to_le_bytes()));
            b
        };
        let (key, s) = read_sound(&make(2, 1)).unwrap();
        assert_eq!((key.as_str(), s.data.as_slice(), s.turn, s.steps.as_slice()), ("a|b", &[1, 2, 3, -4][..], Some(1), &[7][..]));
        assert_eq!(read_sound(&make(2, -1)).unwrap().1.turn, None);
        assert!(read_sound(&make(3, 1)).is_none() && read_sound(&make(2, 2)).is_none() && read_sound(&make(2, 1)[..40]).is_none() && read_sound(&[]).is_none());
        assert_eq!(decode("a%20%C3%A9%3F%"), "a é?%");
    }
}
