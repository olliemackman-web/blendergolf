// Small synthesized sound effects (no audio files needed).
export class Sound {
  constructor() { this.ctx = null; this.ambience = null; }

  unlock() {
    if (this.ctx) { if (this.ctx.state === 'suspended') this.ctx.resume(); return; }
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    this.ctx = new AC();
    this.master = this.ctx.createGain();
    this.master.gain.value = 0.6;
    this.master.connect(this.ctx.destination);
    this.startAmbience();
  }

  noise(seconds) {
    const n = Math.floor(this.ctx.sampleRate * seconds);
    const buf = this.ctx.createBuffer(1, n, this.ctx.sampleRate);
    const d = buf.getChannelData(0);
    for (let i = 0; i < n; i++) d[i] = Math.random() * 2 - 1;
    return buf;
  }

  burst({ freq = 2000, q = 1, dur = 0.08, gain = 1, type = 'bandpass', delay = 0 }) {
    const c = this.ctx;
    const src = c.createBufferSource();
    src.buffer = this.noise(dur + 0.05);
    const f = c.createBiquadFilter();
    f.type = type; f.frequency.value = freq; f.Q.value = q;
    const g = c.createGain();
    const t = c.currentTime + delay;
    g.gain.setValueAtTime(gain, t);
    g.gain.exponentialRampToValueAtTime(0.001, t + dur);
    src.connect(f).connect(g).connect(this.master);
    src.start(t);
  }

  tone(freq, dur, gain, delay = 0, type = 'sine') {
    const c = this.ctx;
    const o = c.createOscillator();
    o.type = type; o.frequency.value = freq;
    const g = c.createGain();
    const t = c.currentTime + delay;
    g.gain.setValueAtTime(gain, t);
    g.gain.exponentialRampToValueAtTime(0.001, t + dur);
    o.connect(g).connect(this.master);
    o.start(t); o.stop(t + dur + 0.02);
  }

  hit(kind, power) {
    if (!this.ctx) return;
    if (kind === 'putt') {
      this.tone(900, 0.05, 0.25 * (0.4 + power));
      this.burst({ freq: 3000, q: 2, dur: 0.03, gain: 0.3 });
      return;
    }
    const p = 0.5 + power * 0.5;
    if (kind === 'wood') {
      this.tone(1800, 0.09, 0.35 * p, 0, 'triangle');
      this.tone(3400, 0.05, 0.2 * p);
      this.burst({ freq: 5000, q: 0.7, dur: 0.12, gain: 0.9 * p });
    } else {
      this.tone(2600, 0.04, 0.25 * p, 0, 'triangle');
      this.burst({ freq: 3500, q: 1.2, dur: 0.06, gain: 0.8 * p });
      this.burst({ freq: 400, q: 0.5, dur: 0.18, gain: 0.5 * p, type: 'lowpass', delay: 0.01 }); // divot
    }
  }

  land() {
    if (!this.ctx) return;
    this.burst({ freq: 300, q: 0.8, dur: 0.12, gain: 0.25, type: 'lowpass' });
  }

  cup() {
    if (!this.ctx) return;
    [0, 0.07, 0.15, 0.21].forEach((d, i) => {
      this.tone(1400 - i * 120, 0.06, 0.18 / (i + 1), d, 'triangle');
      this.burst({ freq: 2500, q: 3, dur: 0.03, gain: 0.25 / (i + 1), delay: d });
    });
  }

  splash() {
    if (!this.ctx) return;
    this.burst({ freq: 900, q: 0.4, dur: 0.6, gain: 0.7 });
    this.burst({ freq: 2500, q: 0.6, dur: 0.35, gain: 0.3, delay: 0.05 });
  }

  // soft wind bed plus occasional bird chirps
  startAmbience() {
    const c = this.ctx;
    const src = c.createBufferSource();
    src.buffer = this.noise(4);
    src.loop = true;
    const f = c.createBiquadFilter();
    f.type = 'lowpass'; f.frequency.value = 420;
    const g = c.createGain();
    g.gain.value = 0.05;
    src.connect(f).connect(g).connect(this.master);
    src.start();
    const chirp = () => {
      if (c.state === 'running') {
        const base = 2600 + Math.random() * 1800;
        const n = 2 + Math.floor(Math.random() * 4);
        for (let i = 0; i < n; i++) {
          const o = c.createOscillator();
          const gg = c.createGain();
          const t = c.currentTime + i * 0.11;
          o.frequency.setValueAtTime(base, t);
          o.frequency.exponentialRampToValueAtTime(base * (1.3 + Math.random() * 0.4), t + 0.07);
          gg.gain.setValueAtTime(0.0001, t);
          gg.gain.exponentialRampToValueAtTime(0.025, t + 0.01);
          gg.gain.exponentialRampToValueAtTime(0.0001, t + 0.08);
          o.connect(gg).connect(this.master);
          o.start(t); o.stop(t + 0.1);
        }
      }
      setTimeout(chirp, 2500 + Math.random() * 7000);
    };
    setTimeout(chirp, 3000);
  }
}
