//! Plays the Eminent voices from their waveform tables, as dcsProcessor in MIDI_Organ_Studio_v052.html does in a browser, and adds
//! their cabinet and room. This too runs in the sound callback.

use crate::player::{Shelf, BLOCK};
use rustfft::{num_complex::Complex32, Fft, FftPlanner};
use std::sync::Arc;

pub const DIVISIONS: usize = 3; // Swell, Great, Pedal
const PEDAL: usize = 2;
const VOICES: usize = 2048;
const POINTS: usize = 2048;
const PART: usize = 512;
/// The levels of a voice move in a straight line over this many frames.
const STRETCH: usize = 16;

/// One period of Sound A (the pipe) and Sound B (its attack), side by side, with the first point again at the end.
pub struct Table {
    points: Vec<[f32; 2]>,
    bits: u32,
}

impl Table {
    pub fn new(a: &[f32], b: &[f32]) -> Option<Table> {
        let fine = (2..=1 << 20).contains(&a.len()) && a.len().is_power_of_two() && a.len() == b.len();
        fine.then(|| Table { points: a.iter().zip(b).chain([(&a[0], &b[0])]).map(|(a, b)| [*a, *b]).collect(), bits: a.len().trailing_zeros() })
    }
}

pub struct Tone {
    pub id: u64,
    pub out: usize,
    pub table: Arc<Table>,
    pub freq: f64,
    pub attack: f32,
    pub chiff: f32,
    pub release: f32,
    pub left: f32,
    pub right: f32,
    pub blevel: f32,
    pub shape: usize,
}

impl Tone {
    pub fn valid(&self) -> bool {
        let time = |v: f32| v.is_finite() && v > 0.;
        self.freq > 0. && self.freq < 20000. && time(self.attack) && time(self.chiff) && time(self.release)
            && [self.left, self.right, self.blevel].iter().all(|v| v.is_finite()) && self.out < DIVISIONS
    }
}

pub fn shape(name: &str) -> usize {
    ["speech10", "smooth"].iter().position(|s| *s == name).unwrap_or(2)
}

#[derive(Clone, Copy, Default)]
pub struct ToneMix {
    pub gain: [f32; DIVISIONS],
    pub depth: [f32; DIVISIONS],
    pub hz: f32,
    pub volume: f32,
    pub pedal_low_db: f32,
    /// The filter of the cabinet: two factors for the input and one for the output.
    pub cabinet: [f32; 3],
    pub room: f32,
}

struct Voice {
    tone: Tone,
    /// The place in the period. One period is the whole range of the number, so that it starts again by itself.
    pos: u32,
    step: u32,
    age: f32,
    /// Seconds since key-off, and the levels of both sounds at that moment.
    off: Option<(f32, f32, f32)>,
    decay: f32,
    /// What is left of the sound after one stretch.
    decay_step: f32,
}

struct Curves {
    rise: Vec<f32>,
    transient: Vec<f32>,
}

impl Curves {
    fn new(shape: usize) -> Self {
        let smooth = |x: f64| {
            let x = x.clamp(0., 1.);
            x * x * (3. - 2. * x)
        };
        let point = |i: usize| (i as f64 / POINTS as f64).min(1.);
        let rise = |x: f64| match shape {
            0 => (1. - (1. + 4. * x) * (-4. * x).exp()) / (1. - 5. * (-4f64).exp()),
            1 => smooth(x),
            _ => x,
        };
        let transient = |x: f64| match shape {
            0 => x / 0.18 * (1. - x / 0.18).exp() * (1. - smooth((x - 0.6) / 0.4)),
            1 if x <= 0.18 => smooth(x / 0.18),
            1 => 1. - smooth((x - 0.18) / 0.82),
            _ if x <= 0.15 => x / 0.15,
            _ => (1. - x) / 0.85,
        };
        Curves { rise: (0..POINTS + 2).map(|i| rise(point(i)) as f32).collect(), transient: (0..POINTS + 2).map(|i| transient(point(i)) as f32).collect() }
    }
}

fn lookup(curve: &[f32], x: f32) -> f32 {
    let u = x.clamp(0., 1.) * POINTS as f32;
    let k = u as usize;
    curve[k] + (curve[k + 1] - curve[k]) * (u - k as f32)
}

pub struct Tones {
    rate: f32,
    voices: Vec<Voice>,
    curves: [Curves; 3],
    pub mix: ToneMix,
    now: ToneMix,
    phase: f32,
    pedal: Shelf,
    cabinet: [[f32; 2]; 2],
    room: Option<Box<Room>>,
}

impl Tones {
    pub fn new(rate: f32) -> Self {
        let mut pedal = Shelf::default();
        pedal.set(false, 65., 0., rate);
        let mix = ToneMix { gain: [1.; DIVISIONS], hz: 5.5, cabinet: [1., 0., 0.], ..ToneMix::default() };
        Tones { rate, voices: Vec::with_capacity(VOICES), curves: [0, 1, 2].map(Curves::new), mix, now: mix, phase: 0., pedal, cabinet: [[0.; 2]; 2], room: None }
    }

    pub fn len(&self) -> usize {
        self.voices.len()
    }

    /// Gives the table back when there are too many voices.
    pub fn start(&mut self, tone: Tone) -> Option<Arc<Table>> {
        if self.voices.len() >= VOICES {
            return Some(tone.table);
        }
        let step = (tone.freq / self.rate as f64 * 2f64.powi(32)) as u32;
        self.voices.push(Voice { pos: 0, step, age: 0., off: None, decay: 1., decay_step: fall(tone.release, self.rate), tone });
        None
    }

    pub fn stop(&mut self, id: u64, hard: bool) {
        for v in self.voices.iter_mut().filter(|v| v.tone.id == id) {
            Self::end(v, &self.curves, self.rate, hard);
        }
    }

    pub fn silence(&mut self) {
        for v in &mut self.voices {
            Self::end(v, &self.curves, self.rate, true);
        }
    }

    fn end(v: &mut Voice, curves: &[Curves; 3], rate: f32, hard: bool) {
        if hard {
            v.tone.release = 0.005;
            v.decay_step = fall(v.tone.release, rate);
        }
        if v.off.is_none() {
            let (c, t) = (&curves[v.tone.shape], &v.tone);
            let a = if v.age >= t.attack { 1. } else { lookup(&c.rise, v.age / t.attack) };
            let b = if v.age >= t.chiff { 0. } else { lookup(&c.transient, v.age / t.chiff) };
            v.off = Some((0., a, b));
        }
    }

    pub fn set_room(&mut self, room: Box<Room>) -> Option<Box<Room>> {
        self.room.replace(room)
    }

    /// Adds the voices to a block, and `more`, which has no division of its own. Tables that are no longer used go to `done`.
    pub fn render(&mut self, more: &[[f32; 2]; BLOCK], block: &mut [[f32; 2]; BLOCK], mut done: impl FnMut(Arc<Table>)) {
        let mut buses = [[[0f32; 2]; BLOCK]; DIVISIONS];
        let mut k = 0;
        while k < self.voices.len() {
            let v = &mut self.voices[k];
            let bus = &mut buses[v.tone.out];
            if voice(v, &self.curves, self.rate, bus) {
                k += 1;
            } else {
                done(self.voices.swap_remove(k).tone.table);
            }
        }
        let toward = |seconds: f32| 1. - (-(BLOCK as f32) / (seconds * self.rate)).exp();
        let quick = toward(0.02);
        let (now, goal) = (&mut self.now, &self.mix);
        let mut sum = [[0f32; 2]; BLOCK];
        let swing = |phase: f32| (phase * std::f32::consts::TAU).sin();
        let (volume, before) = (now.volume, swing(self.phase));
        now.hz += (goal.hz - now.hz) * quick;
        now.volume += (goal.volume - now.volume) * quick;
        self.phase = (self.phase + now.hz * BLOCK as f32 / self.rate).fract();
        let after = swing(self.phase);
        if (self.pedal.db - goal.pedal_low_db).abs() > 1e-3 {
            let db = self.pedal.db + (goal.pedal_low_db - self.pedal.db) * quick;
            self.pedal.set(false, 65., if (db - goal.pedal_low_db).abs() < 0.01 { goal.pedal_low_db } else { db }, self.rate);
        }
        self.pedal.run(&mut buses[PEDAL]);
        for d in 0..DIVISIONS {
            let first = now.gain[d] * (1. + now.depth[d] * before) * volume;
            now.gain[d] += (goal.gain[d] - now.gain[d]) * quick;
            now.depth[d] += (goal.depth[d] - now.depth[d]) * quick;
            let step = (now.gain[d] * (1. + now.depth[d] * after) * now.volume - first) / BLOCK as f32;
            let mut g = first;
            for (o, x) in sum.iter_mut().zip(&buses[d]) {
                g += step;
                o[0] += x[0] * g;
                o[1] += x[1] * g;
            }
        }
        let (mut g, step) = (volume, (now.volume - volume) / BLOCK as f32);
        for (o, x) in sum.iter_mut().zip(more) {
            g += step;
            o[0] += x[0] * g;
            o[1] += x[1] * g;
        }
        let [f0, f1, b1] = goal.cabinet;
        for (ch, [x1, y1]) in self.cabinet.iter_mut().enumerate() {
            for frame in sum.iter_mut() {
                let x = frame[ch];
                let y = f0 * x + f1 * *x1 - b1 * *y1;
                (*x1, *y1) = (x, if y.abs() < 1e-15 { 0. } else { y });
                frame[ch] = y;
            }
        }
        let wet = now.room;
        now.room += (goal.room - now.room) * quick;
        for (o, x) in block.iter_mut().zip(&sum) {
            o[0] += x[0];
            o[1] += x[1];
        }
        if let Some(room) = &mut self.room {
            if wet > 1e-5 || goal.room > 0. {
                room.run(&sum, block, wet);
            }
        }
    }
}

fn fall(release: f32, rate: f32) -> f32 {
    (-3. * STRETCH as f32 / (release * rate)).exp()
}

/// Adds one voice to a block. False when it has ended.
fn voice(v: &mut Voice, curves: &[Curves; 3], rate: f32, to: &mut [[f32; 2]; BLOCK]) -> bool {
    let (t, c) = (&v.tone, &curves[v.tone.shape]);
    let floor = (-3f32).exp();
    let (points, shift) = (&t.table.points[..], 32 - t.table.bits);
    let (part, span) = (1. / (1u64 << shift) as f32, STRETCH as f32 / rate);
    let rise = |age: f32| if age >= t.attack { 1. } else { lookup(&c.rise, age / t.attack) };
    let transient = |age: f32| if age >= t.chiff { 0. } else { t.blevel * lookup(&c.transient, age / t.chiff) };
    let (mut pos, step) = (v.pos, v.step);
    let mut wave = || {
        let (k, w) = ((pos >> shift) as usize, (pos & ((1 << shift) - 1)) as f32 * part);
        pos = pos.wrapping_add(step);
        let ([a, b], [a2, b2]) = (points[k], points[k + 1]);
        [a + (a2 - a) * w, b + (b2 - b) * w]
    };
    let mut sound = [0f32; BLOCK];
    let mut going = true;
    for s in sound.chunks_exact_mut(STRETCH) {
        // The levels of both sounds now and at the end of the stretch.
        let (ga, gb, ga2, gb2);
        if let Some((age, la, lb)) = &mut v.off {
            let level = |decay: f32| (decay - floor).max(0.) / (1. - floor);
            let (now, next) = (level(v.decay), level(v.decay * v.decay_step));
            (ga, gb, ga2, gb2) = (*la * now, *lb * t.blevel * now, *la * next, *lb * t.blevel * next);
            v.decay *= v.decay_step;
            *age += span;
            going = *age < t.release;
        } else {
            (ga, gb, ga2, gb2) = (rise(v.age), transient(v.age), rise(v.age + span), transient(v.age + span));
            v.age += span;
        }
        if gb == 0. && gb2 == 0. && ga == ga2 {
            for s in s {
                *s = wave()[0] * ga;
            }
        } else {
            let (da, db, mut ga, mut gb) = ((ga2 - ga) / STRETCH as f32, (gb2 - gb) / STRETCH as f32, ga, gb);
            for s in s {
                let [a, b] = wave();
                *s = a * ga + b * gb;
                ga += da;
                gb += db;
            }
        }
        if !going {
            break;
        }
    }
    v.pos = pos;
    for (o, s) in to.iter_mut().zip(&sound) {
        o[0] += s * t.left;
        o[1] += s * t.right;
    }
    going
}

/// The added room: a convolution with its echo, in parts of 512 frames.
pub struct Room {
    forward: Arc<dyn Fft<f32>>,
    back: Arc<dyn Fft<f32>>,
    /// The spectrum of each part of the echo, by channel.
    echo: [Vec<[Complex32; PART + 1]>; 2],
    past: [Vec<[Complex32; PART + 1]>; 2],
    at: usize,
    input: [[f32; 2 * PART]; 2],
    output: [[f32; PART]; 2],
    fill: usize,
    work: Vec<Complex32>,
    scratch: Vec<Complex32>,
}

impl Room {
    /// The echo starts with silence. Its first 512 frames are left out, because the calculation takes that long.
    pub fn new(left: &[f32], right: &[f32], rate: f32) -> Option<Box<Room>> {
        if left.len() != right.len() || left.len() <= PART || left.len() > 1 << 20 {
            return None;
        }
        // The same loudness as the ConvolverNode of a browser.
        let power = (left.iter().chain(right).map(|x| (x * x) as f64).sum::<f64>() / (2 * left.len()) as f64).sqrt().max(0.000125);
        let scale = (0.00125 / power) as f32 * 44100. / rate / (2 * PART) as f32;
        let mut plan = FftPlanner::new();
        let (forward, back) = (plan.plan_fft_forward(2 * PART), plan.plan_fft_inverse(2 * PART));
        let size = forward.get_inplace_scratch_len().max(back.get_inplace_scratch_len());
        let (mut work, mut scratch) = (vec![Complex32::default(); 2 * PART], vec![Complex32::default(); size]);
        let echo = [left, right].map(|d| {
            d[PART..].chunks(PART).map(|part| {
                work.fill(Complex32::default());
                for (w, x) in work.iter_mut().zip(part) {
                    w.re = x * scale;
                }
                forward.process_with_scratch(&mut work, &mut scratch);
                std::array::from_fn(|i| work[i])
            }).collect::<Vec<[Complex32; PART + 1]>>()
        });
        let past = [0, 1].map(|c: usize| vec![[Complex32::default(); PART + 1]; echo[c].len()]);
        Some(Box::new(Room { forward, back, echo, past, at: 0, input: [[0.; 2 * PART]; 2], output: [[0.; PART]; 2], fill: 0, work, scratch }))
    }

    fn run(&mut self, from: &[[f32; 2]; BLOCK], to: &mut [[f32; 2]; BLOCK], wet: f32) {
        for (i, (x, o)) in from.iter().zip(to.iter_mut()).enumerate() {
            for c in 0..2 {
                self.input[c][PART + self.fill + i] = x[c];
                o[c] += self.output[c][self.fill + i] * wet;
            }
        }
        self.fill += BLOCK;
        if self.fill == PART {
            self.fill = 0;
            self.turn();
        }
    }

    fn turn(&mut self) {
        let parts = self.echo[0].len();
        self.at = (self.at + parts - 1) % parts;
        for c in 0..2 {
            for (w, x) in self.work.iter_mut().zip(&self.input[c]) {
                *w = Complex32::new(*x, 0.);
            }
            self.input[c].copy_within(PART.., 0);
            self.forward.process_with_scratch(&mut self.work, &mut self.scratch);
            self.past[c][self.at].copy_from_slice(&self.work[..PART + 1]);
            let mut sum = [Complex32::default(); PART + 1];
            for (i, echo) in self.echo[c].iter().enumerate() {
                let past = &self.past[c][(self.at + i) % parts];
                for ((s, e), p) in sum.iter_mut().zip(echo).zip(past) {
                    s.re += e.re * p.re - e.im * p.im;
                    s.im += e.re * p.im + e.im * p.re;
                }
            }
            self.work[..PART + 1].copy_from_slice(&sum);
            for i in 1..PART {
                self.work[2 * PART - i] = sum[i].conj();
            }
            self.back.process_with_scratch(&mut self.work, &mut self.scratch);
            for (o, w) in self.output[c].iter_mut().zip(&self.work[PART..]) {
                *o = if w.re.abs() < 1e-15 { 0. } else { w.re };
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    const RATE: f32 = 48000.;

    fn tone(id: u64) -> Tone {
        let wave = |h: f32| (0..4096).map(|i| (i as f32 / 4096. * h * std::f32::consts::TAU).sin()).collect::<Vec<f32>>();
        Tone { id, out: 1, table: Arc::new(Table::new(&wave(1.), &wave(3.)).unwrap()), freq: 200., attack: 0.03, chiff: 0.05, release: 0.05, left: 0.1, right: 0.05, blevel: 0.4, shape: 0 }
    }

    fn run(t: &mut Tones, frames: usize) -> Vec<[f32; 2]> {
        let mut out = vec![];
        while out.len() < frames {
            let mut block = [[0.; 2]; BLOCK];
            t.render(&[[0.; 2]; BLOCK], &mut block, |_| {});
            out.extend(block);
        }
        out
    }

    fn peak(x: &[[f32; 2]], c: usize) -> f32 {
        x.iter().fold(0., |a, v| a.max(v[c].abs()))
    }

    #[test]
    fn speaks_holds_and_stops_without_jumps() {
        let mut t = Tones::new(RATE);
        t.mix.volume = 1.;
        run(&mut t, 48000);
        assert!(t.start(tone(1)).is_none());
        let on = run(&mut t, 9600);
        assert!((peak(&on[4800..], 0) - 0.1).abs() < 1e-3 && (peak(&on[4800..], 1) - 0.05).abs() < 1e-3);
        t.stop(1, false);
        let off = run(&mut t, 4800);
        for part in [&on[..], &off[..]] {
            assert!(part.windows(2).all(|w| (w[1][0] - w[0][0]).abs() < 0.008));
        }
        assert_eq!(t.len(), 0);
        t.start(tone(2));
        run(&mut t, 4800);
        t.stop(2, true);
        run(&mut t, 320);
        assert_eq!(t.len(), 0);
    }

    #[test]
    fn the_room_answers_as_a_direct_convolution_does() {
        let mut echo = vec![0f32; 3000];
        for (i, x) in [(1104, 0.3), (1500, -0.2), (2999, 0.1)] {
            echo[i] = x;
        }
        let power = (0.14f64 / 3000.).sqrt();
        let scale = (0.00125 / power) as f32 * 44100. / RATE;
        let mut room = Room::new(&echo, &echo, RATE).unwrap();
        let mut out = vec![];
        for k in 0..80 {
            let (mut from, mut to) = ([[0.; 2]; BLOCK], [[0.; 2]; BLOCK]);
            if k == 3 {
                from[5] = [1., 0.5];
            }
            room.run(&from, &mut to, 1.);
            out.extend(to);
        }
        for (i, v) in out.iter().enumerate() {
            let want = i.checked_sub(3 * BLOCK + 5).and_then(|d| echo.get(d)).unwrap_or(&0.) * scale;
            assert!((v[0] - want).abs() < 1e-5 && (v[1] - want / 2.).abs() < 1e-5, "{i} {v:?} {want}");
        }
    }
}
