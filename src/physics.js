// Ball physics: aerodynamic flight (drag + Magnus lift), bounce, roll, hazards, cup.
// Pure math (no three.js) so it runs in node for tuning: `node tools/calibrate.mjs`.

export const BALL_R = 0.02135;
export const BALL_M = 0.04593;
export const CUP_R = 0.054;
export const PUTT_MAX = 30;
const RHO = 1.225;
const AREA = Math.PI * BALL_R * BALL_R;
const G = 9.81;

// surface ids — keep in sync with blender/course.py
export const SURF = { ROUGH: 0, FAIRWAY: 1, GREEN: 2, SAND: 3, WATER: 4, TEE: 5, FRINGE: 6, DEEP: 7 };
export const SURF_NAME = ['Rough', 'Fairway', 'Green', 'Bunker', 'Water', 'Tee', 'Fringe', 'Deep rough'];

// restitution, impact friction, rolling resistance, spin grip, and shot penalty when hitting from it
export const SURF_PROPS = [
  { e: 0.22, f: 0.45, roll: 0.42, grip: 0.4, lie: 0.85 },  // rough
  { e: 0.34, f: 0.3, roll: 0.16, grip: 0.8, lie: 1.0 },    // fairway
  { e: 0.26, f: 0.28, roll: 0.062, grip: 1.0, lie: 1.0 },  // green (about stimp 10)
  { e: 0.04, f: 0.85, roll: 1.2, grip: 0.3, lie: 0.7 },    // sand
  { e: 0.0, f: 1.0, roll: 9, grip: 0, lie: 0 },            // water
  { e: 0.34, f: 0.3, roll: 0.16, grip: 0.8, lie: 1.0 },    // tee
  { e: 0.32, f: 0.25, roll: 0.11, grip: 0.9, lie: 0.97 },  // fringe
  { e: 0.18, f: 0.55, roll: 0.6, grip: 0.3, lie: 0.7 },    // deep rough
];

function b64ToBytes(b64) {
  if (typeof atob === 'function') {
    const s = atob(b64);
    const out = new Uint8Array(s.length);
    for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i);
    return out;
  }
  return new Uint8Array(Buffer.from(b64, 'base64'));
}

// Heightfield + surface lookup from a hole JSON. Game coords: x right, y up, z = -blender_y.
export class Terrain {
  constructor(hole) {
    const g = hole.grid;
    this.g = g;
    const hb = b64ToBytes(g.heights_cm);
    const h16 = new Int16Array(hb.buffer, hb.byteOffset, hb.byteLength / 2);
    this.h = new Float32Array(h16.length);
    for (let i = 0; i < h16.length; i++) this.h[i] = h16[i] / 100;
    const s = hole.surface;
    this.s = s;
    this.ids = b64ToBytes(s.ids);
    this.waterLevel = hole.water_level ?? -1e9;
    this.bounds = hole.bounds;
  }
  height(x, z) {
    const g = this.g;
    let fx = (x - g.x0) / g.cell, fy = (-z - g.y0) / g.cell;
    fx = Math.min(Math.max(fx, 0), g.nx - 1.001);
    fy = Math.min(Math.max(fy, 0), g.ny - 1.001);
    const i = Math.floor(fx), j = Math.floor(fy);
    const u = fx - i, v = fy - j;
    const H = this.h, n = g.nx, k = j * n + i;
    return H[k] * (1 - u) * (1 - v) + H[k + 1] * u * (1 - v) + H[k + n] * (1 - u) * v + H[k + n + 1] * u * v;
  }
  normal(x, z, out = [0, 1, 0]) {
    const e = 0.35;
    const dx = this.height(x + e, z) - this.height(x - e, z);
    const dz = this.height(x, z + e) - this.height(x, z - e);
    let nx = -dx, ny = 2 * e, nz = -dz;
    const l = Math.hypot(nx, ny, nz);
    out[0] = nx / l; out[1] = ny / l; out[2] = nz / l;
    return out;
  }
  surface(x, z) {
    const s = this.s;
    const i = Math.round((x - s.x0) / s.cell), j = Math.round((-z - s.y0) / s.cell);
    if (i < 0 || j < 0 || i >= s.nx || j >= s.ny) return -1; // out of bounds
    return this.ids[j * s.nx + i];
  }
  inBounds(x, z) {
    const b = this.bounds;
    return x > b.x0 + 3 && x < b.x1 - 3 && -z > b.y0 + 3 && -z < b.y1 - 3;
  }
}

// Club table. speed = ball speed (m/s) at full power, launch = vertical launch (deg), spin = rpm.
export const CLUBS = [
  { id: 'driver', name: 'Driver', model: 'club_driver', speed: 68, launch: 11.5, spin: 2600 },
  { id: '3w', name: '3 Wood', model: 'club_driver', speed: 63, launch: 12.5, spin: 3500 },
  { id: '5i', name: '5 Iron', model: 'club_iron', speed: 55, launch: 14.5, spin: 5000 },
  { id: '7i', name: '7 Iron', model: 'club_iron', speed: 50, launch: 18, spin: 6800 },
  { id: '9i', name: '9 Iron', model: 'club_iron', speed: 44, launch: 23, spin: 8400 },
  { id: 'pw', name: 'Pitching Wedge', model: 'club_iron', speed: 40, launch: 27, spin: 9200 },
  { id: 'sw', name: 'Sand Wedge', model: 'club_iron', speed: 32, launch: 33, spin: 9800 },
  { id: 'putter', name: 'Putter', model: 'club_putter', speed: 9.5, launch: 0, spin: 0, putter: true },
];

const v3 = {
  len: (a) => Math.hypot(a[0], a[1], a[2]),
  dot: (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2],
  cross: (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]],
};

// Launch a ball. aim = heading (radians, 0 = -z), power 0..1, accuracy -1..1 (hook/slice).
// spinCtl: { back: -1..1 (top/back spin), side: -1..1 (draw/fade) } from the ball-strike widget.
export function launch(pos, club, aim, power, accuracy = 0, lieFactor = 1, spinCtl = null) {
  const p = Math.max(0.02, Math.min(power, 1.1));
  const back = spinCtl?.back ?? 0, side = spinCtl?.side ?? 0;
  // putter: power maps linearly to roll-out distance on a flat green (max PUTT_MAX metres)
  const speed = club.putter
    ? Math.sqrt(2 * SURF_PROPS[SURF.GREEN].roll * G * p * PUTT_MAX) * Math.sqrt(lieFactor)
    : club.speed * (0.35 + 0.65 * p) * lieFactor;
  // striking low on the ball (backspin) launches a touch higher, topspin lower
  const launchDeg = club.launch * (club.putter ? 1 : (0.9 + 0.1 * Math.min(p, 1)) * (1 + 0.08 * back))
    + (lieFactor < 0.8 ? 4 : 0);
  const la = (launchDeg * Math.PI) / 180;
  const heading = aim + accuracy * 0.05; // start line pushed/pulled
  const dir = [-Math.sin(heading) * Math.cos(la), Math.sin(la), -Math.cos(heading) * Math.cos(la)];
  const v = dir.map((c) => c * speed);
  const flat = [-Math.sin(heading), 0, -Math.cos(heading)];
  let axis = v3.cross(flat, [0, 1, 0]); // backspin axis
  // tilt the spin axis for curve: positive accuracy = slice (curves right)
  const tilt = -accuracy * 0.22 - side * 0.12;
  const c = Math.cos(tilt), s = Math.sin(tilt);
  axis = [axis[0] * c, s, axis[2] * c];
  // grass between club and ball kills spin from the rough (flyers); bunkers too
  const lieSpin = lieFactor < 0.8 ? 0.5 : lieFactor < 0.95 ? 0.7 : 1;
  const spin = (club.spin * (0.6 + 0.4 * Math.min(p, 1)) * 2 * Math.PI) / 60 * lieSpin * (1 + 0.45 * back);
  return {
    p: [pos[0], pos[1] + BALL_R, pos[2]], v, axis, spin,
    state: club.putter ? 'roll' : 'flight', t: 0, hitTrees: new Set(), apex: pos[1], carry: null,
    start: [...pos], lastDry: [...pos], bounces: 0,
  };
}

// Advance the ball by dt seconds. env: { terrain, wind:[x,0,z], pin:[x,y,z], trees: TreeIndex?, flagIn:bool }
export function step(b, dt, env) {
  const T = env.terrain;
  if (b.state === 'rest' || b.state === 'holed' || b.state === 'water' || b.state === 'oob') return b;
  b.t += dt;
  const p = b.p, v = b.v;
  if (b.state === 'flight') {
    const hAbove = Math.max(0.1, p[1] - b.start[1]);
    const wf = Math.min(1.35, Math.max(0.25, Math.log(hAbove / 0.05) / Math.log(10 / 0.05)));
    const rel = [v[0] - env.wind[0] * wf, v[1], v[2] - env.wind[2] * wf];
    const sp = v3.len(rel) || 1e-6;
    const S = (BALL_R * b.spin) / sp;
    const Cd = 0.21 + 0.25 * Math.min(S, 0.3);
    const Cl = Math.min(0.32, 0.04 + 1.35 * S);
    const k = (0.5 * RHO * AREA) / BALL_M;
    const m = v3.cross(b.axis, rel);
    const ml = v3.len(m) || 1;
    for (let i = 0; i < 3; i++) {
      v[i] += (-k * Cd * sp * rel[i] + (k * Cl * sp * sp * m[i]) / ml) * dt;
    }
    v[1] -= G * dt;
    b.spin *= Math.exp(-dt / 22);
    for (let i = 0; i < 3; i++) p[i] += v[i] * dt;
    b.apex = Math.max(b.apex, p[1]);
    if (env.trees) treeHit(b, env.trees);
  } else {
    // rolling on the surface
    const n = T.normal(p[0], p[2]);
    const surf = T.surface(p[0], p[2]);
    const sp0 = surf < 0 ? SURF_PROPS[0] : SURF_PROPS[surf];
    const vn = v3.dot(v, n);
    for (let i = 0; i < 3; i++) v[i] -= vn * n[i];
    const gt = [-G * -n[1] * n[0], -G + G * n[1] * n[1], -G * -n[1] * n[2]]; // gravity along slope
    // proper tangential gravity: g - (g.n)n with g = (0,-G,0)
    const gdn = -G * n[1];
    gt[0] = -gdn * n[0]; gt[1] = -G - gdn * n[1]; gt[2] = -gdn * n[2];
    let speed = v3.len(v);
    // skid: leftover backspin after landing fights the roll until it wears off (checks up on greens)
    if (b.spin > 1 && speed > 0.05) {
      const mu = 0.4 * sp0.grip;
      const dv = Math.min(speed, mu * G * dt);
      for (let i = 0; i < 3; i++) v[i] -= (v[i] / speed) * dv;
      b.spin = Math.max(0, b.spin - (5 * mu * G) / (2 * BALL_R) * dt);
      speed = v3.len(v);
    }
    const rr = sp0.roll * G * n[1];
    if (speed > 1e-4) {
      for (let i = 0; i < 3; i++) v[i] += (gt[i] * (5 / 7) - (rr * v[i]) / speed) * dt;
      // friction must not reverse the motion
      if (v3.dot(v, v) > 0 && speed < rr * dt && v3.len(gt) * (5 / 7) < rr) v.fill(0);
    } else {
      for (let i = 0; i < 3; i++) v[i] += gt[i] * (5 / 7) * dt;
    }
    for (let i = 0; i < 3; i++) p[i] += v[i] * dt;
    p[1] = T.height(p[0], p[2]) + BALL_R;
    const slopeAcc = v3.len(gt) * (5 / 7);
    if (v3.len(v) < 0.045 && slopeAcc < rr * 1.15) {
      v.fill(0);
      b.state = 'rest';
    }
    if (b.t > 60) b.state = 'rest';
  }

  if (!T.inBounds(p[0], p[2])) { b.state = 'oob'; return b; }
  const surf = T.surface(p[0], p[2]);
  // water
  if (surf === SURF.WATER && p[1] - BALL_R < T.waterLevel + 0.02) { b.state = 'water'; return b; }
  if (surf !== SURF.WATER && b.state !== 'flight') b.lastDry = [p[0], p[1], p[2]];

  // cup
  if (env.pin) {
    const dx = p[0] - env.pin[0], dz = p[2] - env.pin[2];
    const d = Math.hypot(dx, dz);
    const hs = Math.hypot(v[0], v[2]);
    if (d < CUP_R && p[1] < env.pin[1] + 0.25) {
      if (b.state !== 'flight' && hs < 1.55) { b.state = 'holed'; return b; }
      if (b.state === 'flight' && hs < 6 && p[1] < env.pin[1] + 0.06) { b.state = 'holed'; return b; }
      if (b.state !== 'flight') { // lip out: deflect and slow
        const a = (Math.random() - 0.5) * 1.2;
        const c = Math.cos(a), s = Math.sin(a);
        const nx = v[0] * c - v[2] * s, nz = v[0] * s + v[2] * c;
        v[0] = nx * 0.7; v[2] = nz * 0.7;
      }
    }
  }

  // ground contact while flying
  if (b.state === 'flight') {
    const h = T.height(p[0], p[2]);
    if (p[1] - BALL_R <= h) {
      p[1] = h + BALL_R;
      const n = T.normal(p[0], p[2]);
      const vn = v3.dot(v, n);
      if (b.carry === null) b.carry = Math.hypot(p[0] - b.start[0], p[2] - b.start[2]);
      if (vn < 0) {
        const props = SURF_PROPS[Math.max(0, surf)];
        const vt = [v[0] - vn * n[0], v[1] - vn * n[1], v[2] - vn * n[2]];
        const vtl = v3.len(vt) || 1e-6;
        // impact friction, plus backspin biting into the turf (can check or spin back on greens)
        const steep = -vn / Math.hypot(vtl, vn);            // sin(landing angle)
        if (b.landAngle === undefined) b.landAngle = Math.asin(steep) * 180 / Math.PI;
        const f = props.f + (1 - props.f) * 0.55 * steep * steep;
        const bite = (b.spin * BALL_R * props.grip * 0.75) * steep * Math.min(1, -vn / 8);
        let nt = vtl * (1 - f) - bite;
        nt = Math.max(nt, -0.12 * vtl);
        const scale = nt / vtl;
        const ne = -vn * props.e * (1 - Math.min(0.5, -vn / 60));
        for (let i = 0; i < 3; i++) v[i] = vt[i] * scale + n[i] * ne;
        b.spin *= 0.7;
        b.bounces++;
        if (ne < 0.9 || surf === SURF.SAND) {
          b.state = 'roll';
          const vn2 = v3.dot(v, n);
          for (let i = 0; i < 3; i++) v[i] -= vn2 * n[i];
        }
      }
    }
  }
  return b;
}

// Tree collisions: crowns slow and scatter the ball; trunks knock it back.
function treeHit(b, trees) {
  const p = b.p, v = b.v;
  const near = trees.query(p[0], p[2]);
  for (const t of near) {
    const dx = p[0] - t.x, dz = p[2] - t.z;
    const dh = Math.hypot(dx, dz);
    if (dh < t.trunkR && p[1] < t.y + t.trunkH) {
      const nx = dx / (dh || 1), nz = dz / (dh || 1);
      const vn = v[0] * nx + v[2] * nz;
      if (vn < 0) { v[0] -= 1.6 * vn * nx; v[2] -= 1.6 * vn * nz; v[0] *= 0.5; v[2] *= 0.5; }
      continue;
    }
    if (b.hitTrees.has(t.id)) continue;
    const ey = (p[1] - t.cy) / t.ry, ex = dh / t.rx;
    if (ex * ex + ey * ey < 1) {
      b.hitTrees.add(t.id);
      const damp = 0.35 + Math.random() * 0.35;
      const a = (Math.random() - 0.5) * 1.4;
      const c = Math.cos(a), s = Math.sin(a);
      const nx = v[0] * c - v[2] * s, nz = v[0] * s + v[2] * c;
      v[0] = nx * damp; v[2] = nz * damp; v[1] = v[1] * damp - Math.random() * 2;
      b.spin *= 0.3;
    }
  }
}

// Uniform-grid index of tree colliders.
export class TreeIndex {
  constructor(cell = 12) { this.cell = cell; this.map = new Map(); this.n = 0; }
  key(i, j) { return i * 73856093 ^ j * 19349663; }
  add(t) {
    t.id = this.n++;
    const c = this.cell, r = t.rx;
    for (let i = Math.floor((t.x - r) / c); i <= Math.floor((t.x + r) / c); i++) {
      for (let j = Math.floor((t.z - r) / c); j <= Math.floor((t.z + r) / c); j++) {
        const k = this.key(i, j);
        if (!this.map.has(k)) this.map.set(k, []);
        this.map.get(k).push(t);
      }
    }
  }
  query(x, z) { return this.map.get(this.key(Math.floor(x / this.cell), Math.floor(z / this.cell))) || []; }
}

// Run a shot to completion (used for AI caddie hints and tuning). Returns the final ball.
export function simulate(b, env, dt = 1 / 240, maxT = 40) {
  let n = 0;
  while (!['rest', 'holed', 'water', 'oob'].includes(b.state) && b.t < maxT && n++ < 1e6) step(b, dt, env);
  return b;
}
