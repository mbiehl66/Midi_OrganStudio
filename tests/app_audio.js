// Checks on the audio code inside the application HTML. Run through test_app_audio.py or: node tests/app_audio.js
'use strict';
const assert = require('assert'), fs = require('fs'), path = require('path'), vm = require('vm');
const html = fs.readFileSync(path.join(__dirname, '..', 'MIDI_Organ_Studio_v052.html'), 'utf8');
const between = (from, to) => {
  const i = html.indexOf(from), j = html.indexOf(to, i);
  assert(i >= 0 && j > i, 'Missing ' + from);
  return html.slice(i, j);
};

for (const m of html.matchAll(/<script>([\s\S]*?)<\/script>/g)) new vm.Script(m[1]);

// FFT waveform tables equal the direct sum of their harmonics.
const RATE = 48000;
const tables = new Function('ctx', between('function seeded(', '\nfunction impulse(')
  + between('const DCS_TABLE_SIZE', 'function initDcsTables(')
  + ';return {seeded,makeDcsTables};')({sampleRate: RATE});
const partials = scale => [1, 2, 3, 5, 8, 50, 62].map((h, i) => ({h, k: h === 62 ? 160 : h, amp: scale / (i + 1)}));
const A = partials(1), B = partials(.4).slice(2), f = 100;
const random = tables.seeded(42), phase = Array.from({length: 63}, () => random() * 2 * Math.PI);
tables.makeDcsTables(A, B, f, 42).forEach((table, which) => {
  for (let i = 0; i < 4096; i += 37) {
    const direct = [A, B][which].filter(x => x.k * f < RATE * .45)
      .reduce((s, x) => s + x.amp * Math.sin(2 * Math.PI * x.k * i / 4096 + phase[x.h]), 0);
    assert(Math.abs(table[i] - direct) < 1e-6, `table ${which} differs at ${i}`);
  }
});

// The table player reaches full level, releases without a jump and then drops the voice.
let Processor;
new Function('AudioWorkletProcessor', 'registerProcessor', 'sampleRate',
  '(' + between('function dcsProcessor()', 'const DCS_PROCESSOR_SOURCE') + ')();')(
  class { constructor() { this.port = {}; } }, (name, c) => { Processor = c; }, RATE);
for (const shape of ['speech10', 'smooth', 'linear']) for (const held of [2, 100]) {
  const p = new Processor(), send = data => p.port.onmessage({data});
  const block = () => { const l = new Float32Array(128), r = new Float32Array(128); p.process([], [[l, r]]); return l; };
  send({type: 'table', table: 1, a: new Float32Array(4096).fill(1), b: new Float32Array(4096)});
  send({type: 'on', id: 1, table: 1, freq: 440, attack: .02, chiff: .02, release: .05, level: 1, blevel: 0, shape});
  send({type: 'forget', table: 1});
  let last = 0;
  for (let i = 0; i < held; i++) last = block()[127];
  if (held === 100) assert.strictEqual(last, 1);
  send({type: 'off', id: 1});
  for (let i = 0; i < 25; i++) for (const x of block()) {
    assert(Math.abs(x - last) < .01, `${shape} release jumps from ${last} to ${x}`);
    last = x;
  }
  assert.strictEqual(last, 0);
  assert.strictEqual(p.voices.size, 0);
}

// The MIDI sniffer names messages correctly.
const describe = new Function('names', between('function describeMidi(', '// Worked out once') + 'return describeMidi;')(
  ['C', 'C♯', 'D', 'D♯', 'E', 'F', 'F♯', 'G', 'G♯', 'A', 'A♯', 'B']);
for (const [bytes, type, channel, text] of [
  [[0x91, 60, 64], 'note', 2, 'C4 on · velocity 64'],
  [[0x91, 60, 0], 'note', 2, 'C4 off'],
  [[0x83, 36, 64], 'note', 4, 'C2 off'],
  [[0xb0, 7, 100], 'control', 1, 'Controller 7 (Volume) = 100'],
  [[0xb4, 7, 64], 'control', 5, 'Controller 7 = 64'], // On the stop channel it is a switch, not a volume.
  [[0xe0, 0, 64], 'other', 1, 'Pitch bend 0'],
  [[0xf0, 1, 2, 0xf7], 'sysex', 0, 'SysEx · 4 bytes'],
  [[0xfe], 'clock', 0, 'Active sensing'],
]) assert.deepStrictEqual(describe(bytes), {type, channel, text});

// Switches in a recording are paired, and a saved recording reads back.
const [findSwitches, readRecording] = new Function(between('const hexBytes=', 'const sniffChannels')
  + between('const isSwitchMessage=', '// Gives a stop') + between('function readRecording(', 'let sniffUnsaved')
  + 'return [findSwitches, readRecording];')();
const heard = (...list) => list.map(bytes => ({direction: 'in', bytes}));
assert.deepStrictEqual(findSwitches([...heard([0xb4, 51, 0], [0xb4, 51, 64], [0x91, 60, 9], [0x91, 60, 0], // A stop and a key.
  [0x95, 5, 127], [0x85, 5, 0], [0xb0, 20, 1], [0xb0, 20, 2], [0xb0, 20, 3], [0xc4, 7]), {direction: 'out', bytes: [0xb4, 9, 64]}]),
  {pairs: [{on: [0xb4, 51, 64], off: [0xb4, 51, 0]}, {on: [0x95, 5, 127], off: [0x85, 5, 0]}], rest: 4});
const recording = events => JSON.stringify({format: 'Eminent MIDI capture v1', events});
assert.deepStrictEqual(readRecording(recording([{time: 't', elapsed_ms: 5, port: 'p', hex: 'x', bytes: [180, 5, 64]}])),
  [{time: 't', elapsed_ms: 5, direction: 'in', port: 'p', hex: 'B4 05 40', bytes: [180, 5, 64]}]);
for (const bad of ['x', '{}', 'null', recording([{bytes: [1, 2]}]), recording([null]), recording([{bytes: [180, '<b>', 1]}])])
  assert.throws(() => readRecording(bad), /recording/);

// Recordings: what is written as a MIDI file is read back, with its stops, and quantization moves the keys only.
{
  const {MidiTake, parseSMF} = new Function(between('const MidiTake=', 'let txLines=') + 'return {MidiTake,parseSMF};')();
  const note = (ch, n, start, end) => ({ch, n, v: 64, start, end}), stop = (t, ...stops) => ({t, organ: 'x', keys: stops, stops});
  // 120 beats a minute: a beat is 500 ms and a sixteenth 125 ms.
  const take = (notes, stops = [stop(-Infinity, 51)], rest = {}) => MidiTake.finish({name: 'Übung', click: true, bpm: 120, beats: 4, unit: 4, length: 3000, names: {1: 'Swell', 2: 'Great', 4: 'Pedal'}, switches: [50, 51, 59], notes, stops, controls: [], ...rest});
  const read = t => parseSMF(MidiTake.write(t).buffer);
  const played = take([note(2, 60, 20, 540), note(2, 62, 530, 1010), note(4, 36, -40, 1000), note(3, 64, 1480, 1560)], [stop(-900, 50), stop(-200, 51), stop(1470, 51, 59)]);
  const file = read(played), at = f => f.events.map(e => [Math.round(e.ms), e.stops ? 'stops ' + e.stops.stops : e.key.split(':')[1] + ':' + e.n + (e.on ? ' on' : ' off')]);
  assert.deepStrictEqual(at(file).filter(x => !/off/.test(x[1])), [[0, 'stops 51'], [0, '4:36 on'], [20, '2:60 on'], [530, '2:62 on'], [1470, 'stops 51,59'], [1480, '3:64 on']]);
  assert.deepStrictEqual(file.events.filter(e => e.stops).map(e => e.stops.organ), ['x', 'x']);
  assert(file.stops && file.names.join() === 'Übung,Great,Channel 3,Pedal' && !file.tracks.some(k => k.endsWith(':5')));
  assert.deepStrictEqual(Object.values(MidiTake.keyboards(file)), [2, 3, 4]);
  // Any other program finds the stops as switch messages: the whole state first, then the changes.
  const hex = Buffer.from(MidiTake.write(played)).toString('hex');
  assert(hex.includes('b4320000b4334000b43b00') && hex.split('b43b40').length === 2);

  const q = MidiTake.quantize(played, .25), of = n => q.notes.find(x => x.n === n);
  assert.deepStrictEqual(q.notes.map(n => n.start), [0, 0, 500, 1500]);
  const about = (a, b) => Math.abs(a - b) < 15;
  assert(about(of(60).end, 510) && about(of(62).end, 1000) && about(of(64).end, 1580), 'Legato keeps its overlap, other notes their length');
  const moved = take([note(2, 60, 0, 400), note(2, 62, 520, 900)], [stop(-1, 51), stop(510, 59)]);
  const change = q.stops[1].t, early = MidiTake.quantize(moved, .25).stops[1].t;
  assert(early <= 500 && early > 400 && change <= 1500 && change > 1400, 'A stop change stays ahead of the key that follows it');
  assert.strictEqual(played.notes[1].start, 20, 'The recording itself stays as played');
  assert.deepStrictEqual(MidiTake.quantize(played, .25, true).notes.map(n => n.end), [1000, 500, 1000, 1625]);
  // Triplets, and a key struck twice within one step of the grid.
  assert.deepStrictEqual(MidiTake.quantize(take([note(2, 60, 0, 90), note(2, 62, 180, 300), note(2, 64, 320, 400)]), 1 / 3).notes.map(n => Math.round(n.start)), [0, 167, 333]);
  const twice = MidiTake.quantize(take([note(2, 60, 480, 500), note(2, 60, 515, 600), note(2, 60, 980, 1200)]), .5).notes;
  assert.deepStrictEqual(twice.map(n => n.start), [500, 1000]);
  assert(twice[0].end <= 1000 && twice[0].end > 500);
  // Without a metronome the tempo comes from the playing: uneven keys, and a tempo that wanders by 5 percent and slows down at the end.
  {
    let seed = 5;
    const random = () => (seed = seed * 16807 % 2147483647) / 2147483647 - .5;
    const perform = (rhythm, bpm, unit = 4, beats = 4) => {
      const notes = [], when = b => { let t = 0; for (let i = 0; i < Math.round(b * 24); i++) t += 2500 / bpm * (1 + .05 * Math.sin(i / 100) + (i > 28 * 24 ? .15 : 0)); return t; };
      let b = 0;
      for (let i = 0; b < 32 - 1e-6; i++) { const d = rhythm[i % rhythm.length]; notes.push({...note(2, 60 + i % 7, when(b) + random() * 40, when(b + d) - 15), beat: b}); b += d; }
      for (b = 0; b < 32; b += 2) notes.push({...note(4, 36 + b % 5, when(b) + random() * 40, when(b + 2) - 30), beat: b});
      return take(notes, undefined, {click: false, bpm: 80, unit, beats, length: when(32)});
    };
    for (const [rhythm, bpm] of [[[1, 1, 1, 1, 2, 2], 92], [[.5, .5, 1, .25, .25, .5, 1], 84], [[1 / 3, 1 / 3, 1 / 3, 1, .5, .5], 76], [[.75, .25, 1, 1], 100]]) {
      const played = perform(rhythm, bpm), even = MidiTake.quantize(played, MidiTake.AUTO), beat = 60000 / even.bpm, start = even.notes[0];
      assert(Math.abs(even.found.bpm / bpm - 1) < .06, `Found ${even.found.bpm} instead of ${bpm}`);
      const wrong = even.notes.filter(n => Math.abs((n.start - start.start) / beat - (n.beat - start.beat)) > .01).length;
      assert.strictEqual(wrong, 0, `${wrong} keys on a wrong beat at ${bpm}`);
      assert(even.found.low < even.found.bpm && even.found.high >= even.found.bpm);
      // With the tempo changes kept, the file lasts as long as the playing did. The bars are the same.
      const kept = MidiTake.quantize(played, MidiTake.AUTO, false, {rubato: true});
      assert.deepStrictEqual(kept.notes.map(n => n.start), even.notes.map(n => n.start));
      const last = Math.max(...read(kept).events.filter(e => e.on).map(e => e.ms));
      assert(Math.abs(last - Math.max(...played.notes.map(n => n.start))) < 60);
      // A corrected tempo is followed.
      assert(Math.abs(MidiTake.quantize(played, MidiTake.AUTO, false, {hint: bpm * 2}).found.bpm / bpm - 2) < .15);
    }
    // A fast metronome stays the measure, however few keys there are.
    assert.deepStrictEqual(MidiTake.quantize(take([note(2, 60, 52, 290), note(2, 64, 291, 541), note(4, 40, 541, 742), note(2, 67, 1530, 1730)], undefined, {bpm: 240}), .5).notes.map(n => n.start), [0, 250, 500, 1500]);
    // In 6/8 a beat is three eighths, and the tempo counts eighths.
    const gigue = MidiTake.quantize(perform([2 / 3, 1 / 3, 1 / 3, 1 / 3, 1 / 3, 1], 60, 8, 6), MidiTake.AUTO);
    assert(Math.abs(gigue.found.bpm / 180 - 1) < .06, `Found ${gigue.found.bpm} eighths`);
    // A trill keeps all its keys.
    const trill = take([0, 60, 125, 190, 250, 500, 1000, 1500, 2000, 2500].map((t, i) => note(2, 60 + i % 2, t, t + 55)));
    assert.strictEqual(MidiTake.quantize(trill, MidiTake.AUTO).notes.length, 10);
  }
  // A pickup played during the count-in gets a bar of its own. In 6/8 the tempo counts eighths.
  assert.deepStrictEqual(take([note(2, 60, -500, 0), note(2, 62, 0, 400)]).notes.map(n => n.start), [1500, 2000]);
  assert.deepStrictEqual(at(read(take([note(2, 60, 1000, 1500)], [stop(-1, 51)], {beats: 6, unit: 8}))).map(x => x[0]), [0, 1000, 1500]);

  // The fourth track is the pedal if nothing else is.
  const keyboards = (tracks, names = [], stops = false) => Object.values(MidiTake.keyboards({tracks, names, stops}));
  assert.deepStrictEqual(keyboards(['1:1', '2:2', '3:3']), [1, 2, 4]);
  assert.deepStrictEqual(keyboards(['0:1', '1:1', '2:1', '3:1']), [1, 1, 1, 4]);
  assert.deepStrictEqual(keyboards(['0:1', '0:2', '0:4']), [1, 2, 4]);
  assert.deepStrictEqual(keyboards(['1:1', '2:2', '3:3', '4:4']), [1, 2, 0, 4]);
  assert.deepStrictEqual(keyboards(['1:1', '2:3'], ['', 'Man.', 'Pedaal']), [1, 4]);
}

// WavPack samples unpack to the exact WAV file they were made from, including its loop markers.
const {createHash} = require('crypto');
const [unpack, loopInfo] = new Function(between('function wavPackToWav', '// Unpack and prepare recordings') +
  between('function goLoopInfo', '// Crossfade loop') + 'return [wavPackToWav, goLoopInfo];')();
for (const {name, sha256, loop, wavpack} of require('./wavpack_samples.json')) {
  const raw = new Uint8Array(Buffer.from(wavpack, 'base64')), wav = unpack(raw.slice().buffer);
  assert.strictEqual(createHash('sha256').update(Buffer.from(wav)).digest('hex'), sha256, name);
  assert.deepStrictEqual(loopInfo(wav), {start: loop[0] / 44100, end: loop[1] / 44100}, name);
  raw[raw.length >> 1] ^= 4;
  assert.throws(() => unpack(raw.buffer), /WavPack/, name + ' with a damaged byte');
}

// Automatic stop assignment by name, pitch and division.
const {pairStops, voicesFor, chooseFiles, channels, level, place, voiceName} = new Function(between('const OrganStops=', '\n})();') + '\n})();return OrganStops;')();
const tablets = [[1, 4, 'Subbass 16′'], [2, 2, 'Diapason 8′'], [3, 2, 'Octave 4′'], [4, 2, 'Trumpet 8′'],
  [5, 1, 'Nazard 2⅔′'], [6, 1, 'Gedackt 8′'], [7, 4, 'Gedackt 8′']].map(([cc, ch, name]) => ({cc, ch, name}));
const pick = names => {
  const files = names.map(path => ({path, name: path.split('/').pop()}));
  return (collection = '', least = .42) => chooseFiles(tablets, files, collection, least).map(m => m.pick?.f.path ?? null);
};
const choose = pick(['A/Subbas16P.erm', 'A/Prestant8.erm', 'A/Octaaf4.erm', 'A/Trompet8.erm', 'A/Nasard2 2#3.erm',
  'A/Gedekt8.erm', 'A/Gedekt8P.erm', 'B/Montre8.erm', 'B/Trompette8.erm']);
assert.deepStrictEqual(choose(), ['A/Subbas16P.erm', 'A/Prestant8.erm', 'A/Octaaf4.erm', 'A/Trompet8.erm',
  'A/Nasard2 2#3.erm', 'A/Gedekt8.erm', 'A/Gedekt8P.erm']);
const preferred = choose('B');
assert.strictEqual(preferred[1], 'B/Montre8.erm');
assert.strictEqual(preferred[3], 'B/Trompette8.erm');
assert.strictEqual(preferred[2], 'A/Octaaf4.erm');
assert.deepStrictEqual(pick(['X/Carillon.erm'])(), tablets.map(() => null));

const organ = [{name: "Principal 8'", ch: 2}, {name: "Octava 4'", ch: 2}, {name: "Trommeten 8'", ch: 2},
  {name: "Principal 8'", ch: 1}, {name: "Under Bass 16'", ch: 4}];
const pairs = pairStops(organ, tablets);
assert.deepStrictEqual([0, 1, 2, 4].map(i => pairs.get(i)?.cc), [2, 3, 4, 1]);
assert.notStrictEqual(pairs.get(3)?.cc, 2, 'A stop must stay in its own division');
assert.strictEqual(new Set([...pairs.values()].map(t => t.cc)).size, pairs.size);

// Every physical stop gets a voice: divided stops stay whole, other divisions lend theirs at the same pitch only.
const lent = voicesFor(tablets, [{name: 'PRINCIPAL 8 fot Bass', ch: 2}, {name: 'PRINCIPAL 8 fot Diskant', ch: 2}, {name: 'GEDACKT 8 fot', ch: 2}, {name: "Subbas 16'", ch: 4}]);
assert.deepStrictEqual([1, 2, 6, 7].map(cc => lent.get(cc)?.items), [[3], [0, 1], [2], [2]]);
assert(!lent.has(3) && !lent.has(4) && !lent.has(5));

assert.deepStrictEqual(channels(['Pedal', 'Hauptwerk', 'Schwellwerk']), [4, 2, 1]);
assert.deepStrictEqual(channels(['Pedal', 'Huvudverk', 'Svällverk']), [4, 2, 1]);
assert.deepStrictEqual(channels(['Manual III', 'Manual II', 'Manual I', 'Pedal']), [1, 3, 2, 4]);

// The manuals from top to bottom: Swell, Great, Choir, and then the pedal.
const consoleOrder = names => channels(names).map((ch, i) => [ch, names[i]]).sort((a, b) => level(...a) - level(...b) || a[0] - b[0]).map(x => x[1]);
assert.deepStrictEqual(consoleOrder(['Pedal', 'Choir', 'Great', 'Swell', 'Solo']), ['Solo', 'Swell', 'Great', 'Choir', 'Pedal']);
assert.deepStrictEqual(consoleOrder(['Pedal', 'Great', 'Choir']), ['Great', 'Choir', 'Pedal']);
assert.deepStrictEqual(consoleOrder(['Great', 'Swell', 'Pedal']), ['Swell', 'Great', 'Pedal']);

// Stops of a division: by size, then flute, principal, string and mutation. Mixtures follow, and reeds come last.
const bySize = names => names.map(n => [n, place(n)]).sort(([, a], [, b]) => a[0] - b[0] || b[1] - a[1] || a[2] - b[2]).map(x => x[0]);
assert.deepStrictEqual(bySize(['Mixture IV', 'Trumpet 8′', 'Fagotto 16′', 'Octave 2′', 'Gamba 8′', 'Octave 4′', 'Nazard 2⅔′', 'Principal 8′', 'Cornet V', 'Flute 4′', 'Rohrflute 8′', 'Bourdon 16′']),
  ['Bourdon 16′', 'Rohrflute 8′', 'Principal 8′', 'Gamba 8′', 'Flute 4′', 'Octave 4′', 'Nazard 2⅔′', 'Octave 2′', 'Mixture IV', 'Cornet V', 'Fagotto 16′', 'Trumpet 8′']);
assert.deepStrictEqual(bySize(['Oktava', 'Scharf 3 chor', 'Salicional', 'Subbas', 'Gedackt']), ['Subbas', 'Gedackt', 'Salicional', 'Oktava', 'Scharf 3 chor']);

for (const [file, name] of [['A/Prestant8.erm', 'Prestant 8′'], ['A/Subbas16P.erm', 'Subbas 16′'], ['Fagott16PED.erm', 'Fagott 16′'],
  ['Nasard2 2#3.erm', 'Nasard 2⅔′'], ['MixtuurIV.erm', 'Mixtuur IV'], ['VoixCeleste8.erm', 'Voix Celeste 8′'],
  ['Gedackt8-2.erm', 'Gedackt 8′ (2)'], ['HW-GrosseQuinte6.erm', 'Grosse Quinte 6′'], ['Larigot1 1)3-4.erm', 'Larigot 1⅓′ (4)'],
  ['Terz1 3-5-40.erm', 'Terz 1⅗′ (40)'], ['Bombarde16Ped2.erm', 'Bombarde 16′']]) assert.strictEqual(voiceName(file), name);

// A marked sample loop keeps its phase: the held tone stays as steady as the recording.
const smoothSource = between('function goSmoothLoop', '/* WavPack (lossless)'), smooth = new Function(smoothSource + 'return goSmoothLoop;')();
{
  const rate = 48000, f = 261.3, periods = 200, start = 24000, end = start + Math.round(periods * rate / f);
  const wave = Float32Array.from({length: end + 4800}, (_, i) => Math.sin(2 * Math.PI * f * i / rate));
  const samples = wave.slice(), buffer = {sampleRate: rate, length: samples.length, numberOfChannels: 1, getChannelData: () => samples};
  const smoothed = smooth(buffer, {start: start / rate, end: end / rate});
  const from = Math.round(smoothed.loop.start * rate), to = Math.round(smoothed.loop.end * rate);
  assert(samples.slice(from, to).every((v, i) => Math.abs(v - Math.sin(2 * Math.PI * f * (from + i) / rate)) < .05), 'The loop shifts the wave');
  assert(Math.abs(samples[to - 1] - samples[from]) < .05, 'The loop jumps');
}

// The sample player: a retuned pipe has its pitch and stays steady over its loop, and its recorded release follows without a dip.
{
  const rate = 48000, f = 220, cents = 20, wave = i => .5 * Math.sin(2 * Math.PI * f * i / rate), start = 24000, end = start + Math.round(100 * rate / f);
  const mark = end + 3000, left = Float32Array.from({length: mark + 160000}, (_, i) => wave(i) * (i < mark ? 1 : Math.exp(-(i - mark) / 20000)));
  const make = new Function(smoothSource + between('function makeSampleSound(', 'let goEngine=null') + 'return makeSampleSound;')();
  const input = {channels: [left, left.map(x => x / 2)], rate, loop: {start: start / rate, end: end / rate}, mark: mark / rate, tail: null, cents, smooth: true, hz: f};
  let Player;
  new Function('AudioWorkletProcessor', 'registerProcessor', 'sampleRate', '(' + between('function sampleOrganProcessor()', '// Turn a decoded recording') + ')();')(
    class { constructor() { this.port = {}; } }, (name, c) => { Player = c; }, rate);
  const run = (sound, hold, after) => {
    const p = new Player(), send = data => p.port.onmessage({data}), out = [[], []];
    const play = blocks => { for (let b = 0; b < blocks; b++) {
      const o = Array.from({length: 2}, () => [new Float32Array(128), new Float32Array(128)]);
      p.process([], o); o[1].forEach((x, c) => out[c].push(...x)); assert(o[0][0].every(x => !x), 'Sound on the wrong division');
    } };
    send({type: 'sound', key: 'k', sound});
    send({type: 'play', on: [{id: 1, key: 'k', out: 1, level: 1}, {id: 2, key: 'missing', out: 1, level: 1}], off: []});
    play(hold); send({type: 'play', on: [], off: [1]}); play(after);
    return {out, p};
  };
  const level = (x, from) => Math.sqrt(x.slice(from, from + 1745).reduce((s, v) => s + v * v, 0) / 1745); // Eight periods
  const sound = make(input), hold = 801, {out, p} = run(sound, hold, 1400), key = hold * 128;
  for (let i = 500; i < key - 1745; i += 1745) assert(Math.abs(level(out[0], i) / (.5 / Math.SQRT2) - 1) < .02, 'The held tone is not steady at ' + i);
  let turns = 0; for (let i = 1; i < 48000; i++) if (out[0][i - 1] < 0 && out[0][i] >= 0) turns++;
  assert(Math.abs(turns - f * 2 ** (cents / 1200)) <= 1, 'Wrong pitch: ' + turns);
  assert(Math.abs(level(out[1], 9600) * 2 / level(out[0], 9600) - 1) < .01, 'The sides are mixed up');
  for (let i = 1; i < out[0].length; i++) assert(Math.abs(out[0][i] - out[0][i - 1]) < .02, 'A jump at ' + (i - key) + ' after key-off');
  assert(Math.abs(level(out[0], key + 300) / (.5 / Math.SQRT2) - 1) < .08, 'The sound dips as the release takes over');
  assert(level(out[0], key + 24000) > .05, 'The recorded release is missing');
  assert.strictEqual(p.voices.length, 0); assert.strictEqual(p.keys.size, 0);
  // Without a recorded release the pipe fades in a tenth of a second.
  const short = run(make({...input, mark: null, channels: [left]}), 100, 60).out[0];
  assert(level(short, 12800 + 1000) > .1); assert(short.slice(12800 + 4900).every(x => !x));
}

// A full chord lowers the level of a sampled organ once, and it stays there. Dropouts are counted with and without the browser's help.
{
  const room = {value: 1, setTargetAtTime(v) { this.value = v; }}, context = {currentTime: 0, state: 'running'};
  const level = new Function('goRoom', 'goCtx', 'performance', between('let goRoomDb=0;', '// GO harmonic numbers')
    + ';return {goMakeRoom,goResetRoom,soundWatch};')({gain: room}, context, {now: () => 0});
  level.goMakeRoom(.1); assert.strictEqual(room.value, 1);
  level.goMakeRoom(1.2); const low = room.value;
  assert(1.2 * low < 10 ** (-2 / 20), 'the full chord still reaches the limiter');
  level.goMakeRoom(.1); assert.strictEqual(room.value, low);
  level.goResetRoom(); assert.strictEqual(room.value, 1);
  let now = 0, watch = level.soundWatch(context);
  const run = (seconds, lost) => { for (let i = 0; i < seconds * 20; i++) { now += 50; context.currentTime += .05; if (i === 10) now += lost; watch.look(now); } };
  run(10, 0); assert.strictEqual(watch.count, 0);
  run(10, 40); assert.strictEqual(watch.count, 1); assert(!watch.often(now), 'one dropout is not often');
  run(10, 15); assert.strictEqual(watch.count, 2); assert(watch.often(now));
  run(70, 0); assert(!watch.often(now), 'old dropouts still count');
  context.playbackStats = {underrunEvents: 5}; watch = level.soundWatch(context); watch.look(now); assert.strictEqual(watch.count, 0);
  context.playbackStats = {underrunEvents: 7}; watch.look(now); assert.strictEqual(watch.count, 2); assert(!watch.often(now), 'the start counts');
}

// Stop pictures load from files of the browser and from files of the launcher, and a broken one does not stop the organ.
{
  const images = new Function('goFiles', 'goImageURLs', 'goEpoch', 'console', between('const goImage=', 'const goHeld=') + 'return [goLoadImages,goImage];');
  const served = {arrayBuffer: async () => new ArrayBuffer(4)}, broken = {arrayBuffer: async () => { throw Error('gone'); }};
  const [load, image] = images(new Map([['a', new Blob(['x'])], ['b', served], ['c', broken]]), new Map(), 1, {warn() {}});
  load({stops: [{imageOff: 'a', imageOn: 'b'}, {imageOff: 'c', imageOn: null}], couplers: [{imageOff: 'missing'}]}).then(() => {
    assert(image('a') && image('b'));
    assert.strictEqual(image('c'), null); assert.strictEqual(image('missing'), null); assert.strictEqual(image(null), null);
  });
}

// Aeolus ranks keep the levels of their pipe models, and ranks far above the keyboard are played.
{
  const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]), context = {};
  context.globalThis = context;
  vm.createContext(context);
  for (const name of ['root.PipeLab=api', 'root.AeImport=api']) {
    const code = scripts.find(s => s.includes(name)), at = code.indexOf(name), open = code.lastIndexOf('(function(root){', at), close = code.indexOf('})(typeof globalThis', at);
    vm.runInContext(code.slice(open, close) + '})(globalThis);', context);
  }
  const curve = v => ({values: Array(11).fill(v)}), pipe = (volume, fn, levels) => ({fn, fd: 1, n_vol: curve(volume), h_lev: levels.map(curve)});
  const rms = t => Math.sqrt(t.reduce((s, x) => s + x * x, 0) / t.length);
  const plan = context.AeImport.voice([pipe(-20, 1, [0, -6]), pipe(-30, 16, [0])], 48, 48000, {variation: 0});
  assert.strictEqual(plan.ranks.length, 2);
  assert(Math.abs(plan.ranks[1].freq / plan.ranks[0].freq - 16) < 1e-6);
  assert(Math.abs(rms(plan.ranks[0].wave) - .1 * Math.sqrt((1 + 10 ** -.6) / 2)) < 1e-3);
  assert(Math.abs(rms(plan.ranks[1].wave) - 10 ** -1.5 / Math.SQRT2) < 1e-3);
  const bright = context.AeImport.voice([pipe(-20, 1, [0, -6])], 48, 48000, {brightness: 6, variation: 0});
  assert(Math.abs(rms(bright.ranks[0].wave) - rms(plan.ranks[0].wave)) < 1e-3, 'Brightness must not change the loudness');

  // Tones rise quickly, then settle; overtones lead the fundamental and shoot over, as in recorded pipes.
  const slow = {...pipe(-20, 1, [0, -12]), n_ran: curve(.5), h_ran: [curve(3), curve(3)], n_ins: curve(2), n_dct: curve(.04)};
  const [rank] = context.AeImport.voice([slow], 60, RATE, {variation: 0, onset: 4, kind: 'principal'}).ranks;
  const part = (table, h) => table.reduce((s, v, i) => s + v * Math.sin(2 * Math.PI * h * i / table.length), 0) * 2 / table.length;
  const gain = (h, i) => (rank.base[i] * part(rank.wave, h) + rank.layers.reduce((s, l) => s + l.curve[i] * part(l.wave, h), 0)) / part(rank.wave, h);
  const last = rank.base.length - 1, reach = (h, level) => rank.base.findIndex((v, i) => gain(h, i) >= level) / last * rank.attack * 1000;
  assert(Math.abs(reach(1, .5) - 70) < 10 && reach(1, .9) > 2 * reach(1, .5), 'A tone must rise quickly and then settle');
  assert(reach(2, .5) < 45 && Math.max(...rank.base.map((v, i) => gain(2, i))) > 1.1, 'Overtones must lead');
  assert(Math.abs(gain(1, 0)) < 1e-4 && Math.abs(gain(2, 0)) < 1e-4, 'A note must start gently');
  // Unless slowed down, every pipe speaks promptly; only the largest need a wave or two to get going.
  const half = (n, kind) => { const [q] = context.AeImport.voice([slow], n, RATE, {variation: 0, kind}).ranks; return q.base.findIndex(v => v >= .5) / (q.base.length - 1) * q.attack * 1000; };
  for (const kind of ['principal', 'flute', 'string', 'reed']) assert(half(60, kind) < 21 && half(84, kind) < 14 && half(36, kind) < 30, kind + ' speaks too slowly');
  assert(Math.abs(gain(1, last) - 1) < 1e-4 && Math.abs(gain(2, last) - 1) < 1e-4);

  // A dull principal gets the overtones of a recorded pipe. A reed moves towards the
  // recorded maximum between 250 and 1000 Hz: less fundamental, more above it, and not louder.
  const overtone = (kind, h) => { const w = context.AeImport.voice([slow], 48, RATE, {variation: 0, kind}).ranks[0].wave; return 20 * Math.log10(Math.abs(part(w, h) / part(w, 1)) + 1e-9); };
  assert(overtone('principal', 8) > -36 && overtone('principal', 8) < -28);
  assert(overtone('reed', 4) > -6 && overtone('reed', 8) > -12 && overtone('reed', 8) < 2 && overtone('reed', 30) < -25);
  const reed = variation => context.AeImport.voice([slow], 48, RATE, {variation, kind: 'reed'}).ranks[0];
  assert(rms(reed(0).wave) < .1);
  assert.strictEqual(reed(0).wander.length, 0);
  assert.strictEqual(reed(1).wander.length, 2);
  assert(rms(reed(1).wander[0]) < .1 * rms(reed(1).wave), 'A reed may only waver slightly');

  // The stops differ in chiff, but far less than in the files.
  assert(context.AeImport.puff(2.1) / context.AeImport.puff(.17) < 3 && context.AeImport.puff(0) === 0);

  // Pipes differ a little from each other, and a pipe is the same each time it plays.
  const tuned = (pipe, n = 60) => context.AeImport.voice([slow], n, RATE, {pipe}).ranks[0].freq;
  assert.strictEqual(tuned('Great'), tuned('Great'));
  assert.notStrictEqual(tuned('Great'), tuned('Swell'));
  assert(Math.abs(1200 * Math.log2(tuned('Great') / tuned('Swell'))) < 12);

  // The player reaches the level of the model, stands off centre, releases without a jump and drops the voice.
  let Pipes;
  new Function('AudioWorkletProcessor', 'registerProcessor', 'sampleRate', '(' + context.AeImport.processor.toString() + ')();')(
    class { constructor() { this.port = {}; } }, (name, c) => { Pipes = c; }, RATE);
  const player = new Pipes(), send = data => player.port.onmessage({data}), run = blocks => {
    const l = new Float32Array(blocks * 128), r = new Float32Array(blocks * 128);
    for (let i = 0; i < blocks; i++) player.process([], [[l.subarray(i * 128, i * 128 + 128), r.subarray(i * 128, i * 128 + 128)]]);
    return [l, r];
  };
  // A stop with an audible chiff sounds its breath at once and the tone just after it; others have no gap.
  const ahead = (chiff, kind) => context.AeImport.voice([slow], 60, RATE, {chiff, variation: 0, kind}).ranks[0].lead;
  assert(ahead(.7, 'flute') > .005 && ahead(.7, 'flute') < .02 && ahead(.5, 'flute') === 0 && ahead(1, 'reed') === 0);
  // Chiff stops have a clearly stronger breath, also in the treble. The lowest pedal pipes and other stops do not.
  const puffed = (chiff, n, kind = 'flute') => context.AeImport.voice([slow], n, RATE, {chiff, variation: 0, kind}).ranks[0].chiff / chiff;
  assert(puffed(.68, 60) > 2.5 * puffed(.5, 60) && puffed(.68, 84) > 5 * puffed(.5, 84));
  assert(Math.abs(puffed(.68, 24) / puffed(.5, 24) - 1) < .01 && Math.abs(puffed(.68, 60, 'reed') / puffed(.5, 60, 'reed') - 1) < .01);
  // The breath at the start is a short, soft puff: what it adds is dark and gone within about a tenth of a second.
  {
    const note = chiff => { send({type: 'on', id: 9, plan: context.AeImport.voice([slow], 60, RATE, {chiff, variation: 0, kind: 'flute'})}); const [x] = run(150); send({type: 'clear'}); return x; };
    const random = Math.random; let seed = 1;
    Math.random = () => (seed = seed * 16807 % 2147483647) / 2147483647;
    const breath = (() => { const plan = context.AeImport.voice([slow], 60, RATE, {chiff: .6, variation: 0, kind: 'flute'}), [p] = plan.ranks; p.wave.fill(0); p.layers = []; send({type: 'on', id: 9, plan}); const [x] = run(150); send({type: 'clear'}); return x; })();
    const tone = note(0);
    Math.random = random;
    const part = (from, to) => rms(breath.slice(from * RATE, to * RATE)), jumps = breath.map((v, i) => i ? v - breath[i - 1] : 0);
    assert(part(0, .08) > rms(tone) * 1e-3 && part(0, .08) < rms(tone) * .05, 'The breath must stay far below the tone');
    assert(part(0, .008) > part(0, .08) * .5, 'The breath must be there at once');
    assert(part(.15, .2) < part(0, .08) * .1, 'The breath must not blow on');
    assert(rms(jumps) < rms(breath) * .4, 'The breath must be dark, not a hiss');
  }
  // A tremulant swings the level of its own division only, and stops when it is switched off.
  {
    const swing = (on, division) => {
      send({type: 'tremulant', division: 0, depth: on ? .15 : 0});
      send({type: 'on', id: 9, division, plan: context.AeImport.voice([slow], 60, RATE, {variation: 0})});
      run(500);
      const [x] = run(150), levels = Array.from({length: 15}, (_, i) => rms(x.slice(i * 1280, i * 1280 + 1280)));
      send({type: 'clear'});
      return (Math.max(...levels) - Math.min(...levels)) / (Math.max(...levels) + Math.min(...levels));
    };
    // The speed that is set: in one second of sound, nearly all of the swing is at 4 beats a second.
    send({type: 'tremulant', division: 0, depth: .15, hz: 4});
    send({type: 'on', id: 9, division: 0, plan: context.AeImport.voice([slow], 60, RATE, {variation: 0})});
    run(500);
    const [y] = run(375), level = Array.from({length: 75}, (_, i) => rms(y.slice(i * 640, i * 640 + 640))), mean = level.reduce((a, b) => a + b) / 75;
    const beat = hz => Math.hypot(...[Math.cos, Math.sin].map(f => level.reduce((a, v, i) => a + v * f(2 * Math.PI * hz * i / 75), 0))) * 2 / 75 / mean;
    assert(Math.abs(beat(4) - .15) < .02 && beat(6) < .03, 'The tremulant must beat 4 times a second');
    send({type: 'clear'});
    assert(Math.abs(swing(true, 0) - .15) < .02 && swing(true, 1) < .02 && swing(false, 0) < .02);
  }
  send({type: 'on', id: 1, plan: context.AeImport.voice([slow], 40, RATE, {chiff: 1, variation: 0})});
  run(400);
  const [l, r] = run(200), step = x => x.reduce((m, v, i) => i ? Math.max(m, Math.abs(v - x[i - 1])) : 0, 0);
  assert(Math.abs(Math.hypot(rms(l), rms(r)) - .1 * Math.sqrt((1 + 10 ** -1.2) / 2)) < 2e-3);
  assert(rms(l) > 1.3 * rms(r), 'An even key stands on the left');
  send({type: 'off', id: 1});
  const [end] = run(100), quiet = Math.ceil(.11 * RATE);
  assert(end.slice(quiet).every(v => Math.abs(v) < 1e-6), 'The sound must not linger after key-off');
  assert(rms(end.slice(RATE * .06, RATE * .07)) < rms(l) * .15 && rms(end.slice(0, RATE * .01 | 0)) > rms(l) * .5, 'A pipe dies away, neither cut nor lingering');
  assert(step(end) <= step(l) * 1.1, 'The release jumps');
  assert(Math.abs(end[end.length - 1]) < 1e-6);
  assert.strictEqual(player.voices.size, 0);

  // Voices are stored ahead of time. All stops of a chord then start in one block, and none of many is dropped.
  const stored = context.AeImport.voice([slow], 60, RATE, {variation: 0});
  send({type: 'plan', key: 1, plan: stored});
  send({type: 'on', notes: Array.from({length: 600}, (_, i) => ({id: 100 + i, key: 1, level: 1 / 600}))});
  run(40);
  assert.strictEqual(player.voices.size, 600);
  const ages = new Set([...player.voices.values()].map(v => v.ranks[0].age));
  assert.strictEqual(ages.size, 1);
  send({type: 'forget'});
  assert(rms(run(1)[0]) > 0, 'A sounding note keeps its voice');
  send({type: 'off', ids: Array.from({length: 600}, (_, i) => 100 + i)});
  run(100);
  assert.strictEqual(player.voices.size, 0);
}

// Pleno draws one clear stop per pitch and leaves out celestes, solo reeds, mutations and 32' stops.
{
  const {pleno} = new Function(between('const OrganStops=', '\n})();') + '\n})();return OrganStops.describe;')();
  const draw = (ch, ...names) => [...pleno(names.map(name => ({name, ch})))].map(i => names[i]).sort().join();
  assert.strictEqual(draw(2, 'Bourdon 16', 'Principal 8', 'Flute 8', 'Octave 4', 'Flute 4', 'Fifteenth 2', 'Nazard 2 2/3', 'Cornet V', 'Mixture IV', 'Trumpet 8'), 'Bourdon 16,Fifteenth 2,Mixture IV,Octave 4,Principal 8,Trumpet 8');
  assert.strictEqual(draw(3, 'Gedackt 8', 'Celeste 8', 'Cromorne 8', 'Flute 4', 'Tierce 1 3/5'), 'Flute 4,Gedackt 8');
  assert.strictEqual(draw(4, 'Bombarde 32', 'Subbass 16', 'Octave 8', 'Trombone 16'), 'Octave 8,Subbass 16,Trombone 16');
}

// Auto Bass takes the lowest key of the Great, unless it is too high or a pedal is down.
{
  const key = new Function(between('function autoBassKey', 'function voInit') + ';return autoBassKey;')();
  assert.strictEqual(key(['2:60', '2:48', '1:40']), '4:48');
  assert.strictEqual(key(['2:48', '4:40']), null);
  assert.strictEqual(key(['2:66']), null);
  assert.strictEqual(key([]), null);
}

// Automatic balance: the K-weighted meter reads a known tone correctly and each division reaches its target.
{
  const Balance = new Function('OrganStops', 'localStorage', 'ermBalanceApply', 'window', between('const Balance=(()=>{', '\nfunction ermBalanceApply') + ';return Balance;')
    ({describe: new Function(between('const OrganStops=', '\n})();') + '\n})();return OrganStops;')().describe}, {getItem: () => null, setItem() {}}, () => {}, {});
  const sine = (f, a) => Float32Array.from({length: RATE}, (_, i) => a * Math.sin(2 * Math.PI * f * i / RATE));
  assert(Math.abs(Balance.loudness(sine(997, 1), RATE) + 2.3) < .15);
  assert(Balance.loudness(sine(20, 1), RATE) < -10);
  const stops = [{name: "Octava 4'", ch: 2, a: 1}, {name: "Principal 8'", ch: 2, a: .1}, {name: "Subbas 16'", ch: 4, a: .01}];
  const sound = st => ({x: sine(440, st.a), rate: RATE});
  Balance.calibrate('organ', stops, sound).then(() => {
    assert.strictEqual(Balance.found.get(2).name, "Principal 8'");
    const at = ch => Balance.found.get(ch).level + Balance.found.get(ch).db;
    assert(Math.abs(at(2) + 30) < 1e-6 && Math.abs(at(4) + 26) < 1e-6);
    Balance.setUser(2, 6);
    assert(Math.abs(20 * Math.log10(Balance.gain(2)) - Balance.found.get(2).db - 6) < 1e-6);
  }).catch(e => { console.error(e); process.exit(1); });
}
