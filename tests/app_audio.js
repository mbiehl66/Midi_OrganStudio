// Checks on the audio code inside the application HTML. Run through test_app_audio.py or: node tests/app_audio.js
'use strict';
const assert = require('assert'), fs = require('fs'), path = require('path'), vm = require('vm');
const html = fs.readFileSync(path.join(__dirname, '..', 'Eminent_Organ_Studio_v052.html'), 'utf8');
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

// WavPack samples unpack to the exact WAV file they were made from, including its loop markers.
const {createHash} = require('crypto');
const [unpack, loopInfo] = new Function(between('function wavPackToWav', '// Run the decoder on') +
  between('function goLoopInfo', '// Crossfade loop') + 'return [wavPackToWav, goLoopInfo];')();
for (const {name, sha256, loop, wavpack} of require('./wavpack_samples.json')) {
  const raw = new Uint8Array(Buffer.from(wavpack, 'base64')), wav = unpack(raw.slice().buffer);
  assert.strictEqual(createHash('sha256').update(Buffer.from(wav)).digest('hex'), sha256, name);
  assert.deepStrictEqual(loopInfo(wav), {start: loop[0] / 44100, end: loop[1] / 44100}, name);
  raw[raw.length >> 1] ^= 4;
  assert.throws(() => unpack(raw.buffer), /WavPack/, name + ' with a damaged byte');
}
