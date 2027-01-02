//! Plays the calculated pipes of an Aeolus organ, as AeImport.processor in MIDI_Organ_Studio_v052.html does in a browser. The page
//! calculates each voice once and sends it ahead of time. A note is then a short message.

use crate::player::BLOCK;
use std::f32::consts::{PI, TAU};
use std::sync::Arc;

pub const DIVISIONS: usize = 16;
const VOICES: usize = 4096;
/// The pipe reaches one ear up to this many frames later than the other.
const LAG: usize = 256;
/// Levels move in a straight line over this many frames.
const STRETCH: usize = 32;
const AIR: usize = 1 << 16;

/// A wave table, with its first point again at the end.
pub struct Wave(Vec<f32>);

impl Wave {
    pub fn new(mut points: Vec<f32>) -> Option<Wave> {
        if !points.len().is_power_of_two() || !(2..=1 << 16).contains(&points.len()) {
            return None;
        }
        points.push(points[0]);
        Some(Wave(points))
    }
}

/// One pipe. The times are in seconds.
pub struct Rank {
    pub freq: f32,
    pub lead: f32,
    pub attack: f32,
    pub glide: f32,
    pub glide_time: f32,
    pub release: f32,
    pub drift: f32,
    pub chiff: f32,
    pub airy: f32,
    pub gust: f32,
    pub left: f32,
    pub right: f32,
    pub lag: f32,
    pub wave: Wave,
    pub base: Vec<f32>,
    pub wander: Vec<Wave>,
    pub layers: Vec<(Vec<f32>, Wave)>,
}

impl Rank {
    /// The data comes from outside, and the player relies on these limits.
    pub fn valid(&self) -> bool {
        let size = self.wave.0.len();
        let all = [self.freq, self.lead, self.attack, self.glide, self.glide_time, self.release, self.drift, self.chiff, self.airy, self.gust, self.left, self.right, self.lag];
        all.iter().all(|x| x.is_finite())
            && (5. ..20000.).contains(&self.freq)
            && [self.attack, self.glide_time, self.release, self.gust].iter().all(|x| *x > 0.)
            && (0. ..1.).contains(&self.lead)
            && self.wander.iter().chain(self.layers.iter().map(|l| &l.1)).all(|w| w.0.len() == size)
            && self.wander.len() <= 2
            && [&self.base].into_iter().chain(self.layers.iter().map(|l| &l.0)).all(|c| c.len() == self.base.len() && c.len() >= 2)
    }
}

pub type Plan = Vec<Rank>;

#[derive(Clone, Copy, Default)]
struct Sway {
    now: f32,
    to: f32,
    left: f32,
}

/// The state of one sounding pipe.
struct Pipe {
    rank: usize,
    phase: f32,
    /// In frames since it began to speak. The air comes before the tone.
    age: f32,
    left: f32,
    dull: f32,
    held: f32,
    drift: f32,
    sway: [Sway; 2],
    /// The air noise resonates in the pipe.
    noise: Vec<f32>,
    noisy: bool,
    at: usize,
    back: f32,
    air: usize,
    soft: f32,
    low: f32,
    burst: f32,
    band: f32,
    hiss: f32,
    rising: bool,
}

pub struct Voice {
    pub id: u64,
    pub division: usize,
    pub level: f32,
    off: bool,
    plan: Arc<Plan>,
    pipes: Vec<Pipe>,
}

/// Small, quick random numbers.
struct Random(u32);

impl Random {
    fn next(&mut self) -> f32 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 17;
        self.0 ^= self.0 << 5;
        (self.0 >> 8) as f32 / (1 << 24) as f32
    }
}

fn damping(period: f32) -> f32 {
    1. - (-8. * PI / period).exp()
}

impl Voice {
    /// Made outside the sound thread, because it takes memory.
    pub fn new(id: u64, division: usize, level: f32, plan: Arc<Plan>, rate: f32) -> Box<Voice> {
        let mut random = Random((id as u32).wrapping_mul(2654435761) | 1);
        random.next();
        let pipes = plan.iter().enumerate().map(|(rank, p)| {
            let period = rate / p.freq;
            let damping = damping(period);
            let noisy = p.chiff > 1e-5;
            Pipe {
                rank, phase: random.next().min(0.9999), age: -(p.lead * rate).round(), left: 1., dull: 1., held: 0., drift: 0., sway: Default::default(),
                noise: vec![0.; if noisy { period.ceil() as usize + 3 } else { 0 }], noisy, at: 0, back: (period - (1. - damping) / damping).max(1.),
                air: (random.next() * AIR as f32) as usize % AIR, soft: 0., low: 0., burst: 0., band: 0., hiss: 0., rising: true,
            }
        }).collect();
        Box::new(Voice { id, division: division.min(DIVISIONS - 1), level, off: false, plan, pipes })
    }
}

#[derive(Clone, Copy, Default)]
struct Tremulant {
    goal: f32,
    hz: f32,
    depth: f32,
    phase: f32,
}

pub struct Pipes {
    rate: f32,
    voices: Vec<Box<Voice>>,
    tremulants: [Tremulant; DIVISIONS],
    /// The sound of each division, with what reaches one ear later than this block.
    ahead: Box<[[[f32; BLOCK + LAG]; 2]; DIVISIONS]>,
    /// Blocks until a division is silent.
    busy: [usize; DIVISIONS],
    air: Vec<f32>,
    random: Random,
}

impl Pipes {
    pub fn new(rate: f32) -> Self {
        let mut random = Random(0x2545f491);
        let air = (0..AIR).map(|_| random.next() * 2. - 1.).collect();
        Pipes { rate, voices: Vec::with_capacity(VOICES), tremulants: Default::default(), ahead: Box::new([[[0.; BLOCK + LAG]; 2]; DIVISIONS]), busy: [0; DIVISIONS], air, random }
    }

    pub fn len(&self) -> usize {
        self.voices.iter().map(|v| v.pipes.len()).sum()
    }

    /// Gives the voice back when there are too many.
    pub fn start(&mut self, voice: Box<Voice>) -> Option<Box<Voice>> {
        if self.voices.len() >= VOICES {
            return Some(voice);
        }
        self.voices.push(voice);
        None
    }

    pub fn stop(&mut self, id: u64) {
        if let Some(v) = self.voices.iter_mut().find(|v| v.id == id) {
            v.off = true;
        }
    }

    pub fn silence(&mut self) {
        for v in &mut self.voices {
            v.off = true;
        }
    }

    pub fn tremulant(&mut self, division: usize, depth: f32, hz: f32) {
        if let Some(t) = self.tremulants.get_mut(division) {
            (t.goal, t.hz) = (depth, hz);
        }
    }

    /// Adds all pipes to a block. Voices that have ended go to `done`.
    pub fn render(&mut self, block: &mut [[f32; 2]; BLOCK], mut done: impl FnMut(Box<Voice>)) {
        let mut k = 0;
        while k < self.voices.len() {
            let v = &mut *self.voices[k];
            let into = &mut self.ahead[v.division];
            self.busy[v.division] = 2 + LAG / BLOCK;
            let mut sounding = false;
            for pipe in &mut v.pipes {
                let p = &v.plan[pipe.rank];
                if pipe.left > 0.02 {
                    pipe.render(p, v.off, v.level, self.rate, &self.air, &mut self.random, into);
                    sounding |= pipe.left > 0.02;
                }
            }
            if sounding {
                k += 1;
            } else {
                done(self.voices.swap_remove(k));
            }
        }
        // A division with its tremulant on swings in level. The swing grows and fades within a few tenths of a second.
        let ease = 1. - (-(BLOCK as f32) / (0.15 * self.rate)).exp();
        for ((ahead, t), busy) in self.ahead.iter_mut().zip(&mut self.tremulants).zip(&mut self.busy) {
            let level = |t: &Tremulant| 1. + t.depth * (TAU * t.phase).sin();
            let before = level(t);
            t.depth += ease * (t.goal - t.depth);
            t.phase = (t.phase + t.hz * BLOCK as f32 / self.rate).fract();
            if *busy == 0 {
                continue;
            }
            *busy -= 1;
            let (mut g, step) = (before, (level(t) - before) / BLOCK as f32);
            for (i, o) in block.iter_mut().enumerate() {
                o[0] += ahead[0][i] * g;
                o[1] += ahead[1][i] * g;
                g += step;
            }
            for side in ahead {
                side.copy_within(BLOCK.., 0);
                side[LAG..].fill(0.);
            }
        }
    }
}

/// The point of a curve at `x`, counted in its points.
fn value(c: &[f32], x: f32) -> f32 {
    let k = x as usize;
    match c.get(k + 1) {
        Some(next) => c[k] + (x - k as f32) * (next - c[k]),
        None => c[c.len() - 1],
    }
}

/// Adds a wave table, with a level that moves from `g` by `d` in each frame.
#[inline]
fn add(wave: &Wave, mut g: f32, d: f32, to: &mut [f32], at: &[(u32, f32)]) {
    let w = &wave.0[..];
    for (y, (k, part)) in to.iter_mut().zip(at) {
        let a = w[*k as usize];
        *y += g * (a + part * (w[*k as usize + 1] - a));
        g += d;
    }
}

impl Pipe {
    #[allow(clippy::too_many_arguments)]
    fn render(&mut self, p: &Rank, off: bool, level: f32, rate: f32, air: &[f32], random: &mut Random, out: &mut [[f32; BLOCK + LAG]; 2]) {
        let mut y = [0f32; BLOCK];
        let (size, last) = ((p.wave.0.len() - 1) as f32, (p.base.len() - 1) as f32);
        let time = BLOCK as f32 / rate / 0.00145;
        self.drift += p.drift * (p.drift * 2.5e-5 * (random.next() - 0.5) * time.sqrt() - 5e-4 * time * self.drift);
        let (frames, glide, span) = (p.attack * rate, p.glide_time * rate, STRETCH as f32);
        for y in y.chunks_exact_mut(STRETCH) {
            if self.age + span > 0. {
                let cents = if p.glide != 0. && self.age < 8. * glide { p.glide * (-self.age.max(0.) / glide).exp() } else { 0. };
                let step = p.freq / rate * (1. + self.drift) * if cents != 0. { (cents / 1200.).exp2() } else { 1. } * size;
                let mut phase = self.phase * size;
                let mut at = [(0u32, 0f32); STRETCH];
                for a in &mut at {
                    let k = phase as u32;
                    *a = (k, phase - k as f32);
                    phase += step;
                    if phase >= size {
                        phase -= size;
                    }
                }
                self.phase = phase / size;
                // The level now, and its change in each frame.
                let (mut gain, mut slope) = (1., 0.);
                if self.age < frames {
                    let (now, next) = (self.age.max(0.) / frames * last, ((self.age + span).max(0.) / frames * last).min(last));
                    gain = value(&p.base, now);
                    slope = (value(&p.base, next) - gain) / span;
                    for (curve, wave) in &p.layers {
                        let g = value(curve, now);
                        let d = (value(curve, next) - g) / span;
                        if g.abs() + d.abs() * span >= 5e-4 {
                            add(wave, g, d, y, &at);
                        }
                    }
                }
                for (m, wave) in self.sway.iter_mut().zip(&p.wander) {
                    if m.left <= 0. {
                        m.left = (0.04 + 0.08 * random.next()) * rate;
                        m.to = 3. * (random.next() - 0.5);
                    }
                    let goal = m.now + (m.to - m.now) * (span / (0.05 * rate)).min(1.);
                    let g = m.now * gain;
                    add(wave, g, (goal * (gain + slope * span) - g) / span, y, &at);
                    m.now = goal;
                    m.left -= span;
                }
                add(&p.wave, gain, slope, y, &at);
            }
            self.age += span;
        }
        if self.noisy {
            self.blow(p, rate, air, &mut y);
        }
        // After key-off the tone dies away in a few hundredths of a second, the overtones first. Then it is silent.
        if off {
            let (fade, dim) = (0.1f32.powf(1. / (p.release * rate)), (12. * p.freq / rate).min(1.).powf(1. / (p.release * rate)));
            for y in &mut y {
                self.dull *= dim;
                self.held += self.dull * (*y - self.held);
                *y = self.held * (self.left - 0.02).max(0.) / 0.98;
                self.left *= fade;
            }
        } else {
            self.held = y[BLOCK - 1];
        }
        let lag = (p.lag * rate).round().clamp(1. - LAG as f32, LAG as f32 - 1.) as i32;
        for (out, gain, late) in out.iter_mut().zip([p.left, p.right]).zip([-lag, lag]).map(|((o, g), l)| (o, g * level, l.max(0) as usize)) {
            for (o, y) in out[late..late + BLOCK].iter_mut().zip(&y) {
                *o += gain * y;
            }
        }
    }

    fn blow(&mut self, p: &Rank, rate: f32, air: &[f32], y: &mut [f32; BLOCK]) {
        let damping = damping(rate / p.freq);
        let low_pass = |hz: f32| 1. - (-TAU * hz / rate).exp();
        let (cut, mute) = (low_pass(p.freq.max(200.)), 1. - (-TAU * (p.airy / rate).min(0.3)).exp());
        let (rise, sink) = (1. - (-1. / (0.002 * rate)).exp(), (-1. / (p.gust * rate)).exp());
        let length = self.noise.len();
        let mut get = self.at as f32 - self.back;
        if get < 0. {
            get += length as f32;
        }
        let (mut whole, rest) = (get as usize % length, get.fract());
        for y in y {
            let u = self.noise[whole];
            whole += 1;
            if whole == length {
                whole = 0;
            }
            self.soft += damping * (u + rest * (self.noise[whole] - u) - self.soft);
            let a = 0.5 * self.soft + air[self.air];
            self.air = (self.air + 1) % AIR;
            self.noise[self.at] = a;
            self.at += 1;
            if self.at == length {
                self.at = 0;
            }
            self.low += cut * (a - self.low);
            if self.rising {
                self.burst += rise * (1.05 - self.burst);
                self.rising = self.burst < 1.;
            } else {
                self.burst *= sink;
            }
            self.band += mute * (a - self.low - self.band);
            self.hiss += mute * (self.band - self.hiss);
            *y += p.chiff * self.burst * self.hiss;
        }
        self.noisy = self.rising || self.burst >= 0.04;
    }
}

#[cfg(test)]
pub mod tests {
    use super::*;
    const RATE: f32 = 48000.;

    pub fn plan(freq: f32, chiff: f32) -> Arc<Plan> {
        let wave = |h: f32| Wave::new((0..1024).map(|i| (i as f32 / 1024. * h * TAU).sin()).collect()).unwrap();
        let curve = |f: fn(f32) -> f32| (0..129).map(|i| f(i as f32 / 128.)).collect::<Vec<f32>>();
        let rank = Rank {
            freq, lead: 0., attack: 0.1, glide: 10., glide_time: 0.02, release: 0.04, drift: 0., chiff, airy: 2000., gust: 0.03, left: 0.8, right: 0.6, lag: 0.0005,
            wave: wave(1.), base: curve(|x| (x * 1.2).min(1.)), wander: vec![], layers: vec![(curve(|x| x * (1. - x)), wave(2.))],
        };
        assert!(rank.valid());
        Arc::new(vec![rank])
    }

    fn run(p: &mut Pipes, frames: usize) -> Vec<[f32; 2]> {
        let mut out = vec![];
        while out.len() < frames {
            let mut block = [[0.; 2]; BLOCK];
            p.render(&mut block, drop);
            out.extend(block);
        }
        out
    }

    #[test]
    fn a_pipe_speaks_holds_and_ends() {
        let mut p = Pipes::new(RATE);
        assert!(p.start(Voice::new(1, 2, 0.5, plan(200., 0.), RATE)).is_none());
        let on = run(&mut p, 24000);
        let peak = |x: &[[f32; 2]], c: usize| x.iter().fold(0f32, |a, v| a.max(v[c].abs()));
        assert!((peak(&on[12000..], 0) - 0.4).abs() < 0.002 && (peak(&on[12000..], 1) - 0.3).abs() < 0.002);
        // The right side has the same sound 24 frames later.
        assert!(on[12000..23000].iter().zip(&on[12024..]).all(|(l, r)| (l[0] * 0.75 - r[1]).abs() < 1e-3));
        p.stop(1);
        let off = run(&mut p, 9600);
        assert!(on.iter().chain(&off).zip(on.iter().chain(&off).skip(1)).all(|(a, b)| (a[0] - b[0]).abs() < 0.02));
        assert_eq!((p.len(), peak(&off[9000..], 0), peak(&off[9000..], 1)), (0, 0., 0.));
    }

    #[test]
    fn the_air_comes_first_and_the_tremulant_swings() {
        let mut p = Pipes::new(RATE);
        p.start(Voice::new(1, 0, 0.5, plan(200., 0.5), RATE));
        let air = run(&mut p, 24000);
        assert!(air.iter().all(|v| v[0].is_finite() && v[0].abs() < 2.) && !p.voices[0].pipes[0].noisy);
        p.tremulant(0, 0.2, 5.);
        run(&mut p, 96000);
        let swing: Vec<f32> = run(&mut p, 19200).chunks(480).map(|c| c.iter().fold(0f32, |a, v| a.max(v[0].abs())) / 0.4).collect();
        let (min, max) = swing.iter().fold((9f32, 0f32), |(a, b), x| (a.min(*x), b.max(*x)));
        assert!((min - 0.8).abs() < 0.03 && (max - 1.2).abs() < 0.03, "{min} {max}");
    }
}
