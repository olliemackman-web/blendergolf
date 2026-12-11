// Prints carry/total for each club on flat fairway and the roll of putts on a flat green.
//   node tools/calibrate.mjs
import { CLUBS, launch, simulate, SURF } from '../src/physics.js';

const flat = (surf) => ({
  height: () => 0, normal: (x, z, o = [0, 1, 0]) => { o[0] = 0; o[1] = 1; o[2] = 0; return o; },
  surface: () => surf, inBounds: () => true, waterLevel: -10,
});
const env = (surf) => ({ terrain: flat(surf), wind: [0, 0, 0], pin: null });
const yd = (m) => (m / 0.9144).toFixed(0).padStart(4);
for (const c of CLUBS) {
  if (c.putter) continue;
  const b = simulate(launch([0, 0, 0], c, 0, 1, 0), env(SURF.FAIRWAY));
  const g = simulate(launch([0, 0, 0], c, 0, 1, 0), env(SURF.GREEN));
  const total = Math.hypot(b.p[0], b.p[2]);
  console.log(`${c.name.padEnd(15)} carry ${yd(b.carry)} yd  total ${yd(total)} yd  apex ${b.apex.toFixed(1)} m  ` +
    `green total ${yd(Math.hypot(g.p[0], g.p[2]))} yd  time ${b.t.toFixed(1)}s`);
}
const put = CLUBS.find((c) => c.putter);
for (const pw of [0.1, 0.25, 0.5, 1]) {
  const b = simulate(launch([0, 0, 0], put, 0, pw, 0), env(SURF.GREEN));
  console.log(`putt ${pw}: ${Math.hypot(b.p[0], b.p[2]).toFixed(1)} m`);
}
const s = simulate(launch([0, 0, 0], CLUBS[0], 0, 1, 0.6), env(SURF.FAIRWAY));
console.log(`driver slice 0.6: offline ${s.p[0].toFixed(1)} m`);
