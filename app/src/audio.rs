//! The sound output. One thread keeps a stream open on the default device, and opens it again when the device changes.

use crate::player::{Command, Done, Meter, Player, Sound};
use crate::tones::Table;
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::{BufferSize, ErrorKind, StreamConfig};
use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering::Relaxed};
use std::sync::{mpsc, Arc, Mutex};
use std::time::{Duration, Instant};

const SHORT: u32 = 256;
const LONG: u32 = 1024;

/// The side that gives the player its commands, and frees what it has finished with.
pub struct Engine {
    commands: rtrb::Producer<Command>,
    garbage: rtrb::Consumer<Done>,
    pub sounds: HashMap<String, Arc<Sound>>,
    pub tables: HashMap<u64, Arc<Table>>,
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
    /// The largest part of a buffer's time that was needed to calculate it, in thousandths.
    pub load: AtomicU32,
    player: Mutex<Player>,
    long: AtomicBool,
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
        let audio = Arc::new(Audio {
            rate,
            engine: Mutex::new(Engine { commands, garbage, sounds: HashMap::new(), tables: HashMap::new() }),
            player: Mutex::new(Player::new(rate as f32, receive, done, meter.clone())),
            meter,
            info: Mutex::default(),
            dropouts: AtomicU32::new(0),
            buffer: AtomicU32::new(0),
            load: AtomicU32::new(0),
            long: AtomicBool::new(false),
            reopen,
        });
        let run = audio.clone();
        std::thread::spawn(move || loop {
            let stream = run.open();
            let failed = stream.as_ref().err().map(|e| e.to_string());
            run.info.lock().unwrap().error = failed.clone().unwrap_or_default();
            if failed.is_some() {
                let _ = wait.recv_timeout(Duration::from_secs(2));
            } else {
                let _ = wait.recv();
            }
            drop(stream);
            while wait.try_recv().is_ok() {}
        });
        audio
    }

    pub fn set_long(&self, long: bool) {
        if self.long.swap(long, Relaxed) != long {
            let _ = self.reopen.send(());
        }
    }

    fn open(self: &Arc<Self>) -> Result<cpal::Stream, cpal::Error> {
        let device = cpal::default_host().default_output_device().ok_or(ErrorKind::DeviceNotAvailable)?;
        let default = device.default_output_config()?;
        let (channels, rate) = (default.channels(), default.sample_rate());
        let frames = if self.long.load(Relaxed) { LONG } else { SHORT };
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
                    let began = Instant::now();
                    let n = channels as usize;
                    let Ok(mut player) = me.player.try_lock() else { return out.fill(0.) };
                    for frame in out.chunks_exact_mut(n) {
                        let [l, r] = if step == 1. {
                            player.next()
                        } else {
                            // The device runs at another rate than the recordings were prepared for.
                            at += step;
                            while at >= 1. {
                                at -= 1.;
                                past = [past[1], past[2], past[3], player.next()];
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
                    let frames = (out.len() / n).max(1);
                    me.buffer.store(frames as u32, Relaxed);
                    let share = began.elapsed().as_secs_f32() * rate as f32 / frames as f32;
                    me.load.fetch_max((share * 1000.) as u32, Relaxed);
                },
                move |e| match e.kind() {
                    ErrorKind::Xrun => {
                        errors.dropouts.fetch_add(1, Relaxed);
                    }
                    ErrorKind::RealtimeDenied => {}
                    _ => {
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

/// A smooth curve through four frames, at a point between the middle two.
fn between(p: &[[f32; 2]; 4], x: f32) -> [f32; 2] {
    std::array::from_fn(|c| {
        let [a, b, d, e] = [p[0][c], p[1][c], p[2][c], p[3][c]];
        let (c1, c2, c3) = (0.5 * (d - a), a - 2.5 * b + 2. * d - 0.5 * e, 0.5 * (e - a) + 1.5 * (b - d));
        ((c3 * x + c2) * x + c1) * x + b
    })
}
