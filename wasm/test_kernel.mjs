import { readFile } from 'node:fs/promises';
import assert from 'node:assert/strict';
import { performance } from 'node:perf_hooks';

const bytes = await readFile(new URL('./voice_kernel.wasm', import.meta.url));
const { instance } = await WebAssembly.instantiate(bytes);
const e = instance.exports;
const mem = new Float32Array(e.memory.buffer);
const view = (ptr, len) => new Float32Array(e.memory.buffer, ptr, len);
const N = 128, T = 4096;
const ea = view(e.buffer_ptr(0), N), eb = view(e.buffer_ptr(1), N);
const l = view(e.buffer_ptr(2), N), r = view(e.buffer_ptr(3), N);
for (let slot = 0; slot < 128; slot++) {
  const a = view(e.table_ptr(slot, 0), T), b = view(e.table_ptr(slot, 1), T);
  for (let i = 0; i < T; i++) {
    a[i] = Math.sin(2 * Math.PI * i / T) * 0.02;
    b[i] = Math.sin(4 * Math.PI * i / T) * 0.01;
  }
}
for (let i = 0; i < N; i++) { ea[i] = i / N; eb[i] = 0.2; }
const a = view(e.table_ptr(0, 0), T), b = view(e.table_ptr(0, 1), T);
let phase = 0.92, step = 0.013;
e.clear_block(N);
const next = e.render_voice(0, N, phase, step, 0.7, 1);
for (let i = 0; i < N; i++) {
  const pos = phase * T, k = Math.floor(pos), t = pos - k;
  const j = k & (T - 1), m = (j + 1) & (T - 1);
  const value = (a[j] + t * (a[m] - a[j])) * ea[i] + (b[j] + t * (b[m] - b[j])) * eb[i];
  assert.ok(Math.abs(l[i] - value * Math.fround(0.7)) < 1e-7, 'left sample ' + i);
  assert.ok(Math.abs(r[i] - value) < 1e-7, 'right sample ' + i);
  phase += step; if (phase >= 1) phase -= 1;
}
assert.ok(Math.abs(next - phase) < 1e-12, 'phase continuity');
e.clear_block(N);
assert.ok(l.every(x => x === 0) && r.every(x => x === 0), 'clear');
console.log('PASS: interpolation, stereo, phase and clearing');


const A = [], B = [];
for (let v = 0; v < 128; v++) {
  A.push(view(e.table_ptr(v, 0), T)); B.push(view(e.table_ptr(v, 1), T));
}
for (const voices of [8, 32, 64, 128]) {
  const phases = new Float64Array(voices);
  const jl = new Float32Array(N), jr = new Float32Array(N);
  const js = () => {
    jl.fill(0); jr.fill(0);
    for (let v = 0; v < voices; v++) {
      let p = phases[v], step = 0.003 + v * 0.0001;
      const a = A[v], b = B[v];
      for (let i = 0; i < N; i++) {
        const pos = p*T, k = Math.floor(pos), t = pos-k;
        const j = k & (T-1), m = (j+1) & (T-1);
        const s = (a[j]+t*(a[m]-a[j]))*ea[i] + (b[j]+t*(b[m]-b[j]))*eb[i];
        jl[i] += s; jr[i] += s;
        p += step; if (p >= 1) p -= 1;
      }
      phases[v] = p;
    }
  };
  const wasm = () => {
    e.clear_block(N);
    for (let v = 0; v < voices; v++)
      phases[v] = e.render_voice(v, N, phases[v], 0.003 + v * 0.0001, 1, 1);
  };
  phases.fill(0); js();
  const reference = jl.slice();
  phases.fill(0); wasm();
  for (let i = 0; i < N; i++) assert.ok(Math.abs(reference[i]-l[i]) < 2e-5);
  const measure = (fn) => {
    phases.fill(0);
    for (let i=0;i<100;i++) fn();
    const times = [];
    for (let i=0;i<500;i++) {
      const t=performance.now(); fn(); times.push(performance.now()-t);
    }
    times.sort((a,b)=>a-b);
    return {median:times[250],p95:times[475],p99:times[495]};
  };
  console.log(JSON.stringify({voices, block:N, js_ms:measure(js), wasm_ms:measure(wasm)}));
}
console.log('PASS: multi-voice parity');
