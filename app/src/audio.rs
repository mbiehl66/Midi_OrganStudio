//! The sound output. One thread calculates the sound a little ahead, and the device takes it from there, so that a moment of much
//! work is not heard. Another keeps a stream open on the default device, and opens it again when the device changes.

use crate::pipes::Plan;
use crate::player::{Command, Done, Meter, Player, Sound, BLOCK};
use crate::tones::Table;
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::{BufferSize, ErrorKind, StreamConfig};
use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering::Relaxed};
use std::sync::{mpsc, Arc, Mutex};
use std::time::{Duration, Instant};

/// How many frames are calculated ahead. A key is heard that much later, so the program goes no further than this by itself.
const BUFFERS: [u32; 3] = [256, 512, 1024];
/// The load from which pipes are left out.
const CROWDED: f32 = 0.85;

/// Decides when the buffer is too short: after two dropouts within a minute. Those of the first seconds do not count.
struct Watch {
    opened: Instant,
    seen: u32,
    times: Vec<Instant>,
}

impl Watch {
    fn too_short(&mut self, dropouts: u32, busy: bool, now: Instant) -> bool {
        let new = dropouts.saturating_sub(self.seen).min(2); // The page sets the counter back for each organ.
        self.seen = dropouts;
        if !busy && now.duration_since(self.opened) > Duration::from_secs(3) {
            self.times.extend((0..new).map(|_| now));
        }
        self.times.retain(|t| now.duration_since(*t) < Duration::from_secs(60));
        self.times.len() > 1
    }
}


/// The side that gives the player its commands, and frees what it has finished with.
pub struct Engine {
    commands: rtrb::Producer<Command>,
    garbage: rtrb::Consumer<Done>,
    pub sounds: HashMap<String, Arc<Sound>>,
    pub tables: HashMap<u64, Arc<Table>>,
    pub plans: HashMap<u64, Arc<Plan>>,
}

impl Engine {
    /// The commands arrive together, so that all pipes of a chord start at the same moment.
    pub fn send(&mut self, list: Vec<Command>) {
        while self.garbage.pop().is_ok() {}
        for _ in 0..200 {
            if self.commands.slots() >= list.len() {
                if let Ok(chunk) = self.commands.write_chunk_uninit(list.len()) {
                    chunk.fill_from_iter(list);
                }
                return;
            }
            std::thread::sleep(Duration::from_millis(1)); // No device is playing.
        }
    }
}

#[derive(Default)]
pub struct Info {
    pub device: String,
    pub error: String,
    pub device_rate: u32,
}

pub struct Audio {
    pub rate: u32,
    pub engine: Mutex<Engine>,
    pub meter: Arc<Meter>,
    pub info: Mutex<Info>,
    pub dropouts: AtomicU32,
    /// Frames in one buffer, as the device asks for them.
    pub buffer: AtomicU32,
    /// The part of the time that the calculation needs, in thousandths: the most in a tenth of a second.
    pub load: AtomicU32,
    ready: Mutex<rtrb::Consumer<[f32; 2]>>,
    /// Something sounds, so that a gap would be heard.
    sounding: AtomicBool,
    worker: std::thread::Thread,
    /// The buffer asked for, in frames.
    pub asked: AtomicU32,
    /// When the last recording arrived. Loading keeps the computer busy, so its dropouts do not count.
    pub loaded: Mutex<Option<Instant>>,
    reopen: mpsc::Sender<()>,
}

impl Audio {
    pub fn start() -> Arc<Audio> {
        let rate = cpal::default_host().default_output_device().and_then(|d| d.default_output_config().ok()).map_or(48000, |c| c.sample_rate());
        let rate = if (32000..=96000).contains(&rate) { rate } else { 48000 };
        let (commands, receive) = rtrb::RingBuffer::new(32768);
        let (done, garbage) = rtrb::RingBuffer::new(32768);
        let meter = Arc::new(Meter::default());
        let (reopen, wait) = mpsc::channel();
        let (ahead, ready) = rtrb::RingBuffer::new(16384);
        let player = Player::new(rate as f32, receive, done, meter.clone());
        let (give, take) = mpsc::channel::<Arc<Audio>>();
        let worker = std::thread::spawn(move || {
            if let Ok(audio) = take.recv() {
                audio.work(player, ahead);
            }
        });
        let audio = Arc::new(Audio {
            rate,
            engine: Mutex::new(Engine { commands, garbage, sounds: HashMap::new(), tables: HashMap::new(), plans: HashMap::new() }),
            ready: Mutex::new(ready),
            sounding: AtomicBool::new(false),
            worker: worker.thread().clone(),
            meter,
            info: Mutex::default(),
            dropouts: AtomicU32::new(0),
            buffer: AtomicU32::new(0),
            load: AtomicU32::new(0),
            asked: AtomicU32::new(BUFFERS[0]),
            loaded: Mutex::new(None),
            reopen,
        });
        let _ = give.send(audio.clone());
        let run = audio.clone();
        let (mut watch, mut frames) = (Watch { opened: Instant::now(), seen: 0, times: vec![] }, 0);
        std::thread::spawn(move || loop {
            let stream = run.open();
            if run.asked.load(Relaxed) != frames {
                frames = run.asked.load(Relaxed);
                watch = Watch { opened: Instant::now(), seen: run.dropouts.load(Relaxed), times: vec![] };
            }
            let failed = stream.as_ref().err().map(|e| e.to_string());
            run.info.lock().unwrap().error = failed.clone().unwrap_or_default();
            if failed.is_some() {
                let _ = wait.recv_timeout(Duration::from_secs(2));
            } else {
                while wait.recv_timeout(Duration::from_millis(500)) == Err(mpsc::RecvTimeoutError::Timeout) {
                    let busy = run.loaded.lock().unwrap().is_some_and(|t| t.elapsed() < Duration::from_secs(2));
                    if watch.too_short(run.dropouts.load(Relaxed), busy, Instant::now()) {
                        let now = run.asked.load(Relaxed);
                        if let Some(next) = BUFFERS.iter().find(|b| **b > now) {
                            run.asked.store(*next, Relaxed);
                            break;
                        }
                    }
                }
            }
            drop(stream);
            if run.asked.load(Relaxed) == frames {
                std::thread::sleep(Duration::from_millis(100)); // The device had a problem. Give it a moment.
            }
            while wait.try_recv().is_ok() {}
        });
        audio
    }

    pub fn set_buffer(&self, frames: u32) {
        let frames = *BUFFERS.iter().find(|b| **b >= frames).unwrap_or(&BUFFERS[2]);
        if self.asked.swap(frames, Relaxed) != frames {
            let _ = self.reopen.send(());
        }
    }

    /// Keeps the sound calculated ahead, by as much as was asked for.
    fn work(&self, mut player: Player, mut ahead: rtrb::Producer<[f32; 2]>) {
        urgent(self.rate);
        let size = ahead.buffer().capacity();
        let (mut spent, mut made) = (Duration::ZERO, 0);
        loop {
            // At least as much as the device takes at a time.
            let goal = self.asked.load(Relaxed).max(self.buffer.load(Relaxed) + BLOCK as u32) as usize;
            if size - ahead.slots() >= goal.min(size - BLOCK) {
                std::thread::park_timeout(Duration::from_millis(20));
                continue;
            }
            let began = Instant::now();
            let block = player.block();
            if let Ok(chunk) = ahead.write_chunk_uninit(BLOCK) {
                chunk.fill_from_iter(block.iter().copied());
            }
            self.sounding.store(player.sounding(), Relaxed);
            spent += began.elapsed();
            made += BLOCK;
            if made >= self.rate as usize / 10 {
                let share = spent.as_secs_f32() * self.rate as f32 / made as f32;
                self.load.fetch_max((share * 1000.) as u32, Relaxed);
                // When there is more to play than the computer can manage, the echoes of released pipes end sooner.
                if share > CROWDED {
                    player.thin_out();
                }
                (spent, made) = (Duration::ZERO, 0);
            }
        }
    }

    /// How much the device takes at a time. Taking the sound is little work, so this can be short.
    fn piece(&self) -> u32 {
        (self.asked.load(Relaxed) / 2).clamp(if cfg!(target_os = "macos") { 128 } else { 256 }, 512)
    }

    fn open(self: &Arc<Self>) -> Result<cpal::Stream, cpal::Error> {
        let device = cpal::default_host().default_output_device().ok_or(ErrorKind::DeviceNotAvailable)?;
        let default = device.default_output_config()?;
        let (channels, rate) = (default.channels(), default.sample_rate());
        let frames = self.piece();
        {
            let mut info = self.info.lock().unwrap();
            info.device = device.description().map(|d| d.name().to_string()).unwrap_or_default();
            info.device_rate = rate;
        }
        let build = |size| {
            let me = self.clone();
            let errors = self.clone();
            let (step, mut at, mut past) = (self.rate as f64 / rate as f64, 0f64, [[0f32; 2]; 4]);
            device.build_output_stream::<f32, _, _>(
                StreamConfig { channels, sample_rate: rate, buffer_size: size },
                move |out: &mut [f32], _| {
                    let n = channels as usize;
                    let Ok(mut ready) = me.ready.try_lock() else { return out.fill(0.) };
                    let mut missing = false;
                    let mut next = || {
                        ready.pop().unwrap_or_else(|_| {
                            missing = true;
                            [0.; 2]
                        })
                    };
                    for frame in out.chunks_exact_mut(n) {
                        let [l, r] = if step == 1. {
                            next()
                        } else {
                            // The device runs at another rate than the recordings were prepared for.
                            at += step;
                            while at >= 1. {
                                at -= 1.;
                                past = [past[1], past[2], past[3], next()];
                            }
                            between(&past, at as f32)
                        };
                        if n == 1 {
                            frame[0] = (l + r) / 2.;
                        } else {
                            frame.fill(0.);
                            frame[0] = l;
                            frame[1] = r;
                        }
                    }
                    if missing && me.sounding.load(Relaxed) {
                        me.dropouts.fetch_add(1, Relaxed);
                    }
                    me.buffer.store(((out.len() / n) as f64 * step).ceil() as u32, Relaxed);
                    me.worker.unpark();
                },
                move |e| match e.kind() {
                    ErrorKind::Xrun => {
                        errors.dropouts.fetch_add(1, Relaxed);
                    }
                    ErrorKind::RealtimeDenied => {}
                    _ => {
                        eprintln!("Sound output: {e}");
                        let _ = errors.reopen.send(());
                    }
                },
                None,
            )
        };
        let stream = build(BufferSize::Fixed(frames)).or_else(|_| build(BufferSize::Default))?;
        stream.play()?;
        Ok(stream)
    }
}

/// The sound comes before everything else that the computer does.
#[cfg(target_os = "macos")]
#[allow(deprecated)] // The clock, which the library would leave to another one.
fn urgent(rate: u32) {
    // In the units of the clock of the Mac: a piece of work about every 128 frames, which may take most of that time.
    unsafe {
        let mut base = libc::mach_timebase_info { numer: 0, denom: 0 };
        libc::mach_timebase_info(&mut base);
        let period = 128e9 / rate as f64 * base.denom as f64 / base.numer.max(1) as f64;
        let mut policy = libc::thread_time_constraint_policy { period: period as u32, computation: (period * 0.75) as u32, constraint: (period * 0.95) as u32, preemptible: 1 };
        let count = (size_of_val(&policy) / size_of::<libc::integer_t>()) as libc::mach_msg_type_number_t;
        let result = libc::thread_policy_set(libc::pthread_mach_thread_np(libc::pthread_self()), libc::THREAD_TIME_CONSTRAINT_POLICY as libc::thread_policy_flavor_t, (&raw mut policy).cast(), count);
        if result != 0 {
            eprintln!("The sound runs without priority ({result}).");
        }
    }
}
#[cfg(not(target_os = "macos"))]
fn urgent(_rate: u32) {}

/// A smooth curve through four frames, at a point between the middle two.
fn between(p: &[[f32; 2]; 4], x: f32) -> [f32; 2] {
    std::array::from_fn(|c| {
        let [a, b, d, e] = [p[0][c], p[1][c], p[2][c], p[3][c]];
        let (c1, c2, c3) = (0.5 * (d - a), a - 2.5 * b + 2. * d - 0.5 * e, 0.5 * (e - a) + 1.5 * (b - d));
        ((c3 * x + c2) * x + c1) * x + b
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_longer_buffer_after_two_dropouts_in_a_minute() {
        let start = Instant::now();
        let at = |s: u64| start + Duration::from_secs(s);
        let mut w = Watch { opened: start, seen: 0, times: vec![] };
        assert!(!w.too_short(5, false, at(1))); // At the start
        assert!(!w.too_short(9, true, at(10))); // While loading
        assert!(!w.too_short(10, false, at(20)));
        assert!(!w.too_short(0, false, at(30))); // Another organ was opened.
        assert!(!w.too_short(1, false, at(90)));
        assert!(w.too_short(2, false, at(100)));
    }
}
