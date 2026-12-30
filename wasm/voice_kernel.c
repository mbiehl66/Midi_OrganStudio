// Block mixer for periodic A/B organ tables. No libc or heap allocation.
#define VOICES 256
#define TABLE 4096
#define BLOCK 2048
static float tables[VOICES][2][TABLE];
static float env_a[BLOCK], env_b[BLOCK], out_l[BLOCK], out_r[BLOCK];

unsigned table_ptr(int slot, int bank) {
    if (slot < 0 || slot >= VOICES || bank < 0 || bank > 1) return 0;
    return (unsigned long)&tables[slot][bank][0];
}
unsigned buffer_ptr(int which) {
    switch (which) {
        case 0: return (unsigned long)env_a;
        case 1: return (unsigned long)env_b;
        case 2: return (unsigned long)out_l;
        case 3: return (unsigned long)out_r;
        default: return 0;
    }
}
void clear_block(int n) {
    if (n < 0 || n > BLOCK) return;
    for (int i = 0; i < n; ++i) out_l[i] = out_r[i] = 0.0f;
}
// Phase and step are in cycles. Return the next phase for the following block.
double render_voice(int slot, int n, double phase, double step, float left, float right) {
    if (slot < 0 || slot >= VOICES || n < 0 || n > BLOCK) return phase;
    const float *a = tables[slot][0], *b = tables[slot][1];
    for (int i = 0; i < n; ++i) {
        double pos = phase * TABLE;
        int k = (int)pos;
        float t = (float)(pos - k);
        int j = k & (TABLE - 1), next = (j + 1) & (TABLE - 1);
        float av = a[j] + t * (a[next] - a[j]);
        float bv = b[j] + t * (b[next] - b[j]);
        float s = av * env_a[i] + bv * env_b[i];
        out_l[i] += s * left;
        out_r[i] += s * right;
        phase += step;
        if (phase >= 1.0) phase -= 1.0;
    }
    return phase;
}
