//! Plays the recorded pipes of a sampled organ. Everything here runs in the sound callback, so it takes no memory and no locks.
//! The page prepares each recording (tuning, loop, release); see makeSampleSound in MIDI_Organ_Studio_v052.html.

use crate::pipes::{self, Pipes};
use crate::tones::{Room, Table, Tone, ToneMix, Tones};
use std::sync::atomic::{AtomicU32, Ordering::Relaxed};
use std::sync::Arc;

pub const DIVISIONS: usize = 8;
pub const BLOCK: usize = 64;
const VOICES: usize = 8192;

/// 16-bit frames scaled to their own peak: first the pipe up to the end of its loop, then its recorded release.
pub struct Sound {
    pub data: Vec<i16>,
    pub channels: usize,
    pub body: usize,
    pub turn: Option<usize>,
    pub grid: usize,
    pub steps: Vec<i32>,
    pub scale: f32,
}

impl Sound {
    fn frames(&self) -> usize {
        self.data.len() / self.channels
    }

    /// The data comes from outside, and the player relies on these limits.
    pub fn valid(&self) -> bool {
        (1..=2).contains(&self.channels)
            && self.body > 0
            && self.body <= self.frames()
            && self.turn.is_none_or(|t| t < self.body)
            && self.grid > 0
            && self.steps.iter().all(|s| *s >= 0)
            && self.scale.is_finite()
    }
}

#[derive(Clone, Copy)]
pub struct Division {
    pub gain: f32,
    pub depth: f32,
    pub hz: f32,
}

#[derive(Clone, Copy)]
pub struct Mix {
    pub volume: f32,
    pub trim: f32,
    pub low_db: f32,
    pub high_db: f32,
    pub divisions: [Division; DIVISIONS],
}

impl Default for Mix {
    fn default() -> Self {
        let d = Division { gain: 1., depth: 0., hz: 5.5 };
        Mix { volume: 1., trim: 1., low_db: 0., high_db: 0., divisions: [d; DIVISIONS] }
    }
}

pub enum Command {
    Start { id: u64, sound: Arc<Sound>, out: usize, level: f32 },
    Stop(u64),
    Level { id: u64, level: f32 },
    Silence,
    Mix(Mix),
    Tone(Tone),
    ToneOff { id: u64, hard: bool },
    ToneMix(ToneMix),
    /// A voice of an Aeolus organ.
    Pipe(Box<pipes::Voice>),
    PipeOff(u64),
    PipesOff,
    Tremulant { division: usize, depth: f32, hz: f32 },
    Echo(Box<Room>),
    /// Forget how far the level was lowered for full chords.
    Room,
}

/// What the player has finished with. It goes back, so that its memory is not freed in the sound callback.
#[allow(dead_code)]
pub enum Done {
    Sound(Arc<Sound>),
    Table(Arc<Table>),
    Pipe(Box<pipes::Voice>),
    Echo(Box<Room>),
}

/// What the page shows.
#[derive(Default)]
pub struct Meter {
    peak: AtomicU32,
    room: AtomicU32,
    pub voices: AtomicU32,
}

impl Meter {
    pub fn take_peak(&self) -> f32 {
        f32::from_bits(self.peak.swap(0, Relaxed))
    }
    pub fn room_db(&self) -> f32 {
        f32::from_bits(self.room.load(Relaxed))
    }
}

struct Voice {
    id: u64,
    held: bool,
    sound: Arc<Sound>,
    out: usize,
    pos: usize,
    end: usize,
    turn: Option<usize>,
    gain: f32,
    goal: f32,
    step: f32,
    left: usize,
    last: bool,
}

impl Voice {
    fn fade(&mut self, goal: f32, frames: f32, last: bool) {
        self.left = (frames as usize).max(1);
        self.goal = goal;
        self.step = (goal - self.gain) / self.left as f32;
        self.last = last;
    }

    /// Adds the voice to a block. False when it has ended.
    fn mix(&mut self, to: &mut [[f32; 2]]) -> bool {
        let mut i = 0;
        while i < to.len() {
            let mut m = (to.len() - i).min(self.end - self.pos);
            if self.left > 0 {
                m = m.min(self.left);
            }
            let step = if self.left > 0 { self.step } else { 0. };
            let (out, n, mut g) = (&mut to[i..i + m], self.sound.channels, self.gain);
            let from = &self.sound.data[self.pos * n..(self.pos + m) * n];
            if n == 2 {
                for (o, x) in out.iter_mut().zip(from.chunks_exact(2)) {
                    g += step;
                    o[0] += x[0] as f32 * g;
                    o[1] += x[1] as f32 * g;
                }
            } else {
                for (o, x) in out.iter_mut().zip(from) {
                    g += step;
                    let y = *x as f32 * g;
                    o[0] += y;
                    o[1] += y;
                }
            }
            if self.left > 0 {
                self.gain = g;
                self.left -= m;
                if self.left == 0 {
                    self.gain = self.goal;
                    if self.last {
                        return false;
                    }
                }
            }
            i += m;
            self.pos += m;
            if self.pos >= self.end {
                match self.turn {
                    Some(t) => self.pos = t,
                    None => return false,
                }
            }
        }
        true
    }
}

/// A shelf filter with the formulas of the Web Audio API.
#[derive(Default)]
pub struct Shelf {
    pub db: f32,
    c: [f64; 5],
    z: [[f64; 2]; 2],
}

impl Shelf {
    pub fn set(&mut self, high: bool, hz: f64, db: f32, rate: f32) {
        self.db = db;
        let w = 2. * std::f64::consts::PI * hz / rate as f64;
        let (a, cos, sign) = (10f64.powf(db as f64 / 40.), w.cos(), if high { -1. } else { 1. });
        let s = 2. * a.sqrt() * w.sin() * 0.5f64.sqrt();
        let (p, m) = (a + 1., a - 1.);
        let a0 = p + sign * m * cos + s;
        self.c = [
            a * (p - sign * m * cos + s) / a0,
            sign * 2. * a * (m - sign * p * cos) / a0,
            a * (p - sign * m * cos - s) / a0,
            -sign * 2. * (m + sign * p * cos) / a0,
            (p + sign * m * cos - s) / a0,
        ];
    }

    pub fn run(&mut self, block: &mut [[f32; 2]]) {
        let [b0, b1, b2, a1, a2] = self.c;
        for (ch, z) in self.z.iter_mut().enumerate() {
            for frame in block.iter_mut() {
                let x = frame[ch] as f64;
                let y = b0 * x + z[0];
                z[0] = b1 * x - a1 * y + z[1];
                z[1] = b2 * x - a2 * y;
                frame[ch] = y as f32;
            }
            // Very small numbers are slow to calculate with.
            for v in z.iter_mut() {
                if v.abs() < 1e-18 {
                    *v = 0.;
                }
            }
        }
    }
}

pub struct Player {
    rate: f32,
    commands: rtrb::Consumer<Command>,
    done: rtrb::Producer<Done>,
    tones: Tones,
    pipes: Pipes,
    voices: Vec<Voice>,
    mix: Mix,
    now: Mix,
    phase: [f32; DIVISIONS],
    low: Shelf,
    high: Shelf,
    room_db: f32,
    room: f32,
    meter: Arc<Meter>,
    block: [[f32; 2]; BLOCK],
}

impl Player {
    pub fn new(rate: f32, commands: rtrb::Consumer<Command>, done: rtrb::Producer<Done>, meter: Arc<Meter>) -> Self {
        let (mut low, mut high) = (Shelf::default(), Shelf::default());
        low.set(false, 250., 0., rate);
        high.set(true, 2200., 0., rate);
        Player {
            rate, commands, done, meter, low, high,
            tones: Tones::new(rate),
            pipes: Pipes::new(rate),
            voices: Vec::with_capacity(VOICES),
            mix: Mix::default(),
            now: Mix::default(),
            phase: [0.; DIVISIONS],
            room_db: 0.,
            room: 1.,
            block: [[0.; 2]; BLOCK],
        }
    }

    /// The next frames of the organ.
    pub fn block(&mut self) -> &[[f32; 2]; BLOCK] {
        self.render();
        &self.block
    }

    pub fn sounding(&self) -> bool {
        self.voices.len() + self.tones.len() + self.pipes.len() > 0
    }

    /// Ends the recorded releases that have sounded for a while. They are soft by then.
    pub fn thin_out(&mut self) {
        let (long, fade) = ((0.4 * self.rate) as usize, 0.05 * self.rate);
        for v in self.voices.iter_mut().filter(|v| !v.held && !v.last && v.turn.is_none() && v.pos > v.sound.body + long) {
            v.fade(0., fade, true);
        }
    }

    fn start(&mut self, voice: Voice) {
        if self.voices.len() < VOICES {
            self.voices.push(voice);
        } else {
            let _ = self.done.push(Done::Sound(voice.sound));
        }
    }

    fn release(&mut self, id: u64) {
        let Some(k) = self.voices.iter().position(|v| v.held && v.id == id) else { return };
        let rate = self.rate;
        let v = &mut self.voices[k];
        v.held = false;
        let (level, size, at) = (if v.left > 0 { v.goal } else { v.gain }, v.sound.frames(), v.pos);
        if size == v.sound.body {
            v.fade(0., 0.1 * rate, true);
            return;
        }
        // The recorded release starts in step with the sounding wave, so that the crossfade does not cancel it.
        let s = &v.sound;
        let k = (at / s.grid).min(s.steps.len().saturating_sub(1));
        let from = s.body + s.steps.get(k).map_or(0, |step| *step as usize + at - k * s.grid);
        let (sound, out) = (s.clone(), v.out);
        v.fade(0., 0.05 * rate, true);
        if from >= size {
            let _ = self.done.push(Done::Sound(sound));
            return;
        }
        let mut tail = Voice { id, held: false, sound, out, pos: from, end: size, turn: None, gain: 0., goal: 0., step: 0., left: 0, last: false };
        tail.fade(level, 0.05 * rate, false);
        self.start(tail);
    }

    fn receive(&mut self) {
        while let Ok(command) = self.commands.pop() {
            match command {
                Command::Start { id, sound, out, level } => {
                    self.release(id);
                    let (end, turn, gain) = (sound.body, sound.turn, level * sound.scale);
                    self.start(Voice { id, held: true, sound, out: out.min(DIVISIONS - 1), pos: 0, end, turn, gain, goal: 0., step: 0., left: 0, last: false });
                }
                Command::Stop(id) => self.release(id),
                Command::Level { id, level } => {
                    let frames = 0.02 * self.rate;
                    if let Some(v) = self.voices.iter_mut().find(|v| v.held && v.id == id) {
                        let goal = level * v.sound.scale;
                        v.fade(goal, frames, false);
                    }
                }
                Command::Tone(tone) => {
                    if let Some(table) = self.tones.start(tone) {
                        let _ = self.done.push(Done::Table(table));
                    }
                }
                Command::ToneOff { id, hard } => self.tones.stop(id, hard),
                Command::ToneMix(mix) => self.tones.mix = mix,
                Command::Pipe(voice) => {
                    if let Some(voice) = self.pipes.start(voice) {
                        let _ = self.done.push(Done::Pipe(voice));
                    }
                }
                Command::PipeOff(id) => self.pipes.stop(id),
                Command::PipesOff => self.pipes.silence(),
                Command::Tremulant { division, depth, hz } => self.pipes.tremulant(division, depth, hz),
                Command::Echo(room) => {
                    if let Some(old) = self.tones.set_room(room) {
                        let _ = self.done.push(Done::Echo(old));
                    }
                }
                Command::Silence => {
                    self.tones.silence();
                    self.pipes.silence();
                    for v in &mut self.voices {
                        v.held = false;
                        v.fade(0., 0.005 * self.rate, true);
                    }
                }
                Command::Mix(mix) => self.mix = mix,
                Command::Room => self.room_db = 0.,
            }
        }
    }

    fn render(&mut self) {
        self.receive();
        let mut buses = [[[0f32; 2]; BLOCK]; DIVISIONS];
        let mut used = [false; DIVISIONS];
        let mut k = 0;
        while k < self.voices.len() {
            let v = &mut self.voices[k];
            used[v.out] = true;
            if v.mix(&mut buses[v.out]) {
                k += 1;
            } else {
                let _ = self.done.push(Done::Sound(self.voices.swap_remove(k).sound));
            }
        }
        // Settings glide to their new value.
        let toward = |seconds: f32| 1. - (-(BLOCK as f32) / (seconds * self.rate)).exp();
        let (quick, slow) = (toward(0.02), toward(0.15));
        let block = &mut self.block;
        *block = [[0.; 2]; BLOCK];
        for d in 0..DIVISIONS {
            let (now, goal) = (&mut self.now.divisions[d], self.mix.divisions[d]);
            let level = |n: &Division, phase: f32| n.gain * (1. + n.depth * (phase * std::f32::consts::TAU).sin());
            let before = level(now, self.phase[d]);
            now.gain += (goal.gain - now.gain) * quick;
            now.depth += (goal.depth - now.depth) * slow;
            now.hz += (goal.hz - now.hz) * quick;
            self.phase[d] = (self.phase[d] + now.hz * BLOCK as f32 / self.rate).fract();
            if !used[d] {
                continue;
            }
            let step = (level(now, self.phase[d]) - before) / BLOCK as f32;
            let mut g = before;
            for (o, x) in block.iter_mut().zip(&buses[d]) {
                g += step;
                o[0] += x[0] * g;
                o[1] += x[1] * g;
            }
        }
        for (shelf, goal, high, hz) in [(&mut self.low, self.mix.low_db, false, 250.), (&mut self.high, self.mix.high_db, true, 2200.)] {
            if (shelf.db - goal).abs() > 1e-3 {
                let db = shelf.db + (goal - shelf.db) * quick;
                shelf.set(high, hz, if (db - goal).abs() < 0.01 { goal } else { db }, self.rate);
            }
            shelf.run(block);
        }
        let before = self.now.volume * self.now.trim;
        self.now.volume += (self.mix.volume - self.now.volume) * quick;
        self.now.trim += (self.mix.trim - self.now.trim) * quick;
        let step = (self.now.volume * self.now.trim - before) / BLOCK as f32;
        let mut g = before;
        for o in block.iter_mut() {
            g += step;
            for x in o {
                *x *= g;
            }
        }
        let done = &mut self.done;
        // The Aeolus voices go through the same volume, cabinet and room as the Eminent voices.
        let mut pipes = [[0.; 2]; BLOCK];
        self.pipes.render(&mut pipes, |voice| {
            let _ = done.push(Done::Pipe(voice));
        });
        self.tones.render(&pipes, block, |table| {
            let _ = done.push(Done::Table(table));
        });
        let peak = block.iter().flatten().fold(0f32, |a, x| a.max(x.abs()));
        // Room for the loudest chord so far. The level goes down once and stays, until the volume is changed.
        let need = (20. * peak.max(1e-6).log10() + 4.).min(40.);
        if need > self.room_db + 0.1 {
            self.room_db = need;
        }
        let before = self.room;
        let goal = 10f32.powf(-self.room_db / 20.);
        self.room += (goal - self.room) * toward(if goal < self.room { 0.004 } else { 0.05 });
        let step = (self.room - before) / BLOCK as f32;
        let mut g = before;
        for o in block.iter_mut() {
            g += step;
            for x in o {
                *x = (*x * g).clamp(-0.98, 0.98);
            }
        }
        if peak > f32::from_bits(self.meter.peak.load(Relaxed)) {
            self.meter.peak.store(peak.to_bits(), Relaxed);
        }
        self.meter.room.store(self.room_db.to_bits(), Relaxed);
        self.meter.voices.store((self.voices.len() + self.tones.len() + self.pipes.len()) as u32, Relaxed);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const RATE: f32 = 48000.;

    fn setup() -> (rtrb::Producer<Command>, rtrb::Consumer<Done>, Player) {
        let (commands, receive) = rtrb::RingBuffer::new(1024);
        let (done, garbage) = rtrb::RingBuffer::new(1024);
        (commands, garbage, Player::new(RATE, receive, done, Arc::default()))
    }

    /// A sine of 100 Hz whose last part repeats, and a release that fades out from the same wave.
    fn pipe(release: bool) -> Arc<Sound> {
        let wave = |i: usize| (i as f32 * std::f32::consts::TAU * 100. / RATE).sin();
        let body = 48000;
        let mut data: Vec<i16> = (0..body).map(|i| (wave(i) * 32767.) as i16).collect();
        let mut steps = vec![];
        if release {
            data.extend((0..body).map(|i| (wave(i) * (-(i as f32) / 9600.).exp() * 32767.) as i16));
            steps = (0..body).step_by(1024).map(|p| (p % 480) as i32).collect();
        }
        Arc::new(Sound { data, channels: 1, body, turn: Some(24000), grid: 1024, steps, scale: 1. / 32767. })
    }

    fn run(p: &mut Player, frames: usize) -> Vec<f32> {
        assert_eq!(frames % BLOCK, 0);
        (0..frames / BLOCK).flat_map(|_| p.block().map(|f| f[0])).collect()
    }

    fn rms(x: &[f32]) -> f32 {
        (x.iter().map(|v| v * v).sum::<f32>() / x.len() as f32).sqrt()
    }

    #[test]
    fn holds_over_the_loop_and_releases_without_a_dip() {
        let (mut to, mut garbage, mut p) = setup();
        assert!(to.push(Command::Start { id: 1, sound: pipe(true), out: 0, level: 0.25 }).is_ok());
        let held = run(&mut p, 64 * 2000);
        for part in held.chunks(960).skip(1) {
            if part.len() == 960 {
                assert!((rms(part) - 0.25 * 0.5f32.sqrt()).abs() < 0.002);
            }
        }
        assert!(held.windows(2).all(|w| (w[1] - w[0]).abs() < 0.0045), "a jump in the held note");
        assert!(to.push(Command::Stop(1)).is_ok());
        let after = run(&mut p, 48000);
        assert!(after.windows(2).all(|w| (w[1] - w[0]).abs() < 0.0045), "a jump in the release");
        for (i, part) in after.chunks(480).take(40).enumerate() {
            let want = 0.25 * 0.5f32.sqrt() * (-(i as f32 * 480. + 240.) / 9600.).exp();
            assert!(rms(part) > want * 0.85, "the release dips");
        }
        assert!(rms(&after[47000..]) < 0.002);
        run(&mut p, 9600);
        assert!(p.voices.is_empty());
        assert_eq!(std::iter::from_fn(|| garbage.pop().ok()).count(), 2);
    }

    #[test]
    fn a_pipe_without_a_release_fades_and_silence_stops_everything() {
        let (mut to, _g, mut p) = setup();
        let sound = pipe(false);
        for id in 0..3 {
            assert!(to.push(Command::Start { id, sound: sound.clone(), out: 1, level: 0.1 }).is_ok());
        }
        run(&mut p, 6400);
        assert!(to.push(Command::Stop(0)).is_ok());
        run(&mut p, 4864);
        assert_eq!(p.voices.len(), 2);
        assert!(to.push(Command::Silence).is_ok());
        run(&mut p, 320);
        assert!(p.voices.is_empty());
        assert_eq!(run(&mut p, 64), vec![0.; 64]);
    }

    #[test]
    fn a_full_chord_lowers_the_level_once() {
        let (mut to, _g, mut p) = setup();
        let sound = pipe(false);
        for id in 0..8 {
            assert!(to.push(Command::Start { id, sound: sound.clone(), out: 0, level: 0.5 }).is_ok());
        }
        run(&mut p, 9600);
        let loud = run(&mut p, 9600).iter().fold(0f32, |a, x| a.max(x.abs()));
        assert!((20. * loud.log10() + 4.).abs() < 0.2, "{loud}");
        for id in 1..8 {
            assert!(to.push(Command::Stop(id)).is_ok());
        }
        run(&mut p, 48000);
        let one = run(&mut p, 9600).iter().fold(0f32, |a, x| a.max(x.abs()));
        assert!((one - loud / 8.).abs() < 0.002);
        assert!(to.push(Command::Room).is_ok());
        run(&mut p, 48000);
        assert!((run(&mut p, 4800).iter().fold(0f32, |a, x| a.max(x.abs())) - 0.5).abs() < 0.01);
    }

    #[test]
    fn tone_and_tremulant() {
        let (mut to, _g, mut p) = setup();
        assert!(to.push(Command::Start { id: 1, sound: pipe(false), out: 2, level: 0.1 }).is_ok());
        let mut mix = Mix { low_db: 6., ..Mix::default() };
        assert!(to.push(Command::Mix(mix)).is_ok());
        run(&mut p, 48000);
        let up = 20. * (rms(&run(&mut p, 4800)) / 0.0707).log10();
        assert!(up > 4.5 && up < 6.1, "{up}");
        mix.low_db = 0.;
        mix.divisions[2] = Division { gain: 1., depth: 0.2, hz: 5. };
        assert!(to.push(Command::Mix(mix)).is_ok());
        run(&mut p, 96000);
        let levels: Vec<f32> = run(&mut p, 9600).chunks(480).map(|c| rms(c) / 0.0707).collect();
        let (min, max) = levels.iter().fold((9f32, 0f32), |(a, b), x| (a.min(*x), b.max(*x)));
        assert!((min - 0.8).abs() < 0.02 && (max - 1.2).abs() < 0.02, "{min} {max}");
    }

    /// Prints the part of real time that one processor needs for many pipes. Run with: cargo test --release load -- --ignored --nocapture
    #[test]
    #[ignore]
    fn load() {
        use crate::tones::{shape, Table, Tone};
        let wave = |k: f32| (0..8192).map(|i| (i as f32 / 8192. * k * std::f32::consts::TAU).sin()).collect::<Vec<f32>>();
        for count in [0, 250, 500, 1000, 2000] {
            for kind in ["recordings", "fades", "tones", "attacks", "pipes"] {
                let (commands, receive) = rtrb::RingBuffer::new(32768);
                let (done, _garbage) = rtrb::RingBuffer::new(32768);
                let (mut to, mut p) = (commands, Player::new(RATE, receive, done, Arc::default()));
                for id in 0..count as u64 {
                    let _ = if kind == "recordings" || kind == "fades" {
                        // A recording of its own for each pipe, as in an organ.
                        let sound = Arc::new(Sound { data: vec![id as i16; 2 * 96000], channels: 2, body: 96000, turn: Some(10), grid: 1024, steps: vec![], scale: 1e-6 });
                        to.push(Command::Start { id, sound, out: id as usize % 3, level: 0.1 })
                    } else if kind == "pipes" {
                        to.push(Command::Pipe(pipes::Voice::new(id, id as usize % 3, 1e-4, pipes::tests::plan(200. + id as f32, 0.1), RATE)))
                    } else {
                        let table = Arc::new(Table::new(&wave(1.), &wave(3.)).unwrap());
                        let long = if kind == "attacks" { 1e3 } else { 1e-3 };
                        to.push(Command::Tone(Tone { id, out: id as usize % 3, table, freq: 200. + id as f64, attack: long, chiff: long, release: 0.05, left: 1e-4, right: 1e-4, blevel: 0.4, shape: shape("speech10") }))
                    };
                }
                run(&mut p, 4800);
                if kind == "fades" {
                    for id in 0..count as u64 {
                        let _ = to.push(Command::Level { id, level: 0.2 });
                    }
                }
                let began = std::time::Instant::now();
                let n = if kind == "fades" { 896 } else { 24000 };
                run(&mut p, n);
                print!("{kind} {count}: {:.1} %   ", began.elapsed().as_secs_f32() * RATE / n as f32 * 100.);
            }
            println!();
        }
    }
}
