// Game flow: hole flyover, aiming, 3-click swing, ball flight camera, scoring.
import * as THREE from 'three';
import { buildHole, disposeHole, loadGLTF, loadTex, shared, updateScenery } from './world.js';
import { Grass } from './grass.js';
import { CLUBS, SURF, SURF_NAME, SURF_PROPS, launch, step, simulate, BALL_R, PUTT_MAX } from './physics.js';
import { Sound } from './sound.js';

const YD = 0.9144;
const $ = (id) => document.getElementById(id);
const PHYS_DT = 1 / 240;
const SCORE_NAMES = { '-3': 'Albatross!', '-2': 'Eagle!', '-1': 'Birdie!', 0: 'Par', 1: 'Bogey', 2: 'Double Bogey', 3: 'Triple Bogey' };

function headingTo(from, to) { return Math.atan2(-(to.x - from.x), -(to.z - from.z)); }
function dirOf(h) { return new THREE.Vector3(-Math.sin(h), 0, -Math.cos(h)); }

export class Game {
  constructor({ renderer, scene, camera, sun, quality }) {
    Object.assign(this, { renderer, scene, camera, sun, quality });
    this.sound = new Sound();
    this.course = null;
    this.holeIdx = 0;
    this.scores = [];
    this.state = 'loading';
    this.aim = 0;
    this.clubIdx = 0;
    this.meter = { phase: 0, x: 0, power: 0, acc: 0, dir: 1 };
    this.camPos = new THREE.Vector3();
    this.camLook = new THREE.Vector3();
    this.topView = false;
    this.wind = new THREE.Vector3();
    this.stateT = 0;
    this.trail = [];
    this.swing = null;
    this.spinCtl = { back: 0, side: 0 };
    this.calibrateClubs();
    this.bindInput();
  }

  // expected carry/total for each club on flat fairway (shown in the HUD, used for auto club)
  calibrateClubs() {
    const flat = { height: () => 0, normal: (x, z, o = [0, 1, 0]) => { o[0] = 0; o[1] = 1; o[2] = 0; return o; },
      surface: () => SURF.FAIRWAY, inBounds: () => true, waterLevel: -9 };
    for (const c of CLUBS) {
      if (c.putter) { c.carry = 0; c.total = PUTT_MAX; continue; }
      const b = simulate(launch([0, 0, 0], c, 0, 1, 0), { terrain: flat, wind: [0, 0, 0] }, 1 / 120);
      c.carry = b.carry;
      c.total = Math.hypot(b.p[0], b.p[2]);
    }
  }

  async init(onProgress) {
    this.course = await (await fetch('assets/holes/course.json')).json();
    // shared models
    const names = ['golf_ball', 'club_driver', 'club_iron', 'club_putter'];
    this.teePeg = (await loadGLTF('tee_peg')).scene;
    this.teePeg.visible = false;
    this.scene.add(this.teePeg);
    const [ball, ...clubs] = await Promise.all(names.map((n) => loadGLTF(n, onProgress)));
    this.ball = ball.scene;
    this.ball.traverse((o) => { if (o.isMesh) { o.castShadow = true; o.material.envMapIntensity = 1.2; } });
    this.ball.scale.setScalar(1.0);
    this.scene.add(this.ball);
    this.clubModels = {};
    names.slice(1).forEach((n, i) => {
      const s = clubs[i].scene;
      s.traverse((o) => { if (o.isMesh) o.castShadow = true; });
      // pivot at the top of the grip; head face at the origin of the club group
      const box = new THREE.Box3().setFromObject(s);
      const headBox = new THREE.Box3();
      const v = new THREE.Vector3();
      s.traverse((o) => {
        if (!o.isMesh) return;
        const p = o.geometry.attributes.position;
        for (let k = 0; k < p.count; k++) {
          v.fromBufferAttribute(p, k).applyMatrix4(o.matrixWorld);
          if (v.y < 0.07) headBox.expandByPoint(v);
        }
      });
      let grip = null;
      s.traverse((o) => {
        if (!o.isMesh) return;
        const p = o.geometry.attributes.position;
        for (let k = 0; k < p.count; k++) {
          v.fromBufferAttribute(p, k).applyMatrix4(o.matrixWorld);
          if (!grip || v.y > grip.y) grip = v.clone();
        }
      });
      const headCenter = headBox.getCenter(new THREE.Vector3());
      const inner = new THREE.Group();
      s.position.set(-headCenter.x, 0, -headBox.max.z);
      inner.add(s);
      const gripLocal = new THREE.Vector3(grip.x - headCenter.x, grip.y, grip.z - headBox.max.z);
      inner.position.copy(gripLocal).multiplyScalar(-1);
      const pivot = new THREE.Group();
      pivot.add(inner);
      pivot.rotation.order = 'YXZ';
      pivot.userData = { gripLocal, size: box.getSize(new THREE.Vector3()) };
      pivot.visible = false;
      this.scene.add(pivot);
      this.clubModels[n] = pivot;
    });
    await this.initGolfer();
    this.grass = new Grass(this.scene, this.quality === 'high' ? 160000 : 90000);
    // flight trail
    this.trailGeo = new THREE.BufferGeometry();
    this.trailGeo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(3 * 2000), 3));
    this.trailLine = new THREE.Line(this.trailGeo, new THREE.LineBasicMaterial({
      color: 0xffffff, transparent: true, opacity: 0.7, depthWrite: false }));
    this.trailLine.frustumCulled = false;
    this.scene.add(this.trailLine);
    // aim reticle and putt line
    const ring = new THREE.RingGeometry(1.6, 2.0, 48);
    ring.rotateX(-Math.PI / 2);
    this.reticle = new THREE.Mesh(ring, new THREE.MeshBasicMaterial({
      color: 0xffffff, transparent: true, opacity: 0.85, depthWrite: false, depthTest: false }));
    const dot = new THREE.Mesh(new THREE.CircleGeometry(0.35, 24).rotateX(-Math.PI / 2), this.reticle.material);
    this.reticle.add(dot);
    this.reticle.renderOrder = 5;
    this.scene.add(this.reticle);
    this.aimLine = new THREE.Line(new THREE.BufferGeometry().setAttribute('position',
      new THREE.BufferAttribute(new Float32Array(3 * 64), 3)), new THREE.LineDashedMaterial({
      color: 0xffffff, dashSize: 0.25, gapSize: 0.18, transparent: true, opacity: 0.8, depthTest: false }));
    this.aimLine.frustumCulled = false;
    this.aimLine.renderOrder = 5;
    this.scene.add(this.aimLine);
    await this.loadHole(0, onProgress);
  }

  async loadHole(idx, onProgress) {
    this.state = 'loading';
    $('loading').classList.remove('hidden');
    if (this.hole) disposeHole(this.hole, this.scene);
    this.holeIdx = idx;
    const data = await (await fetch(this.course.holes[idx])).json();
    this.data = data;
    this.hole = await buildHole(data, { scene: this.scene, sun: this.sun, onProgress, quality: this.quality });
    this.terrain = this.hole.terrain;
    this.grass.setHole(data, this.terrain, this.hole.splat, loadTex('assets/textures/turf_rough_color.jpg'),
      loadTex('assets/textures/turf_fairway_color.jpg'));
    const r = mulberry32(idx * 977 + Date.now() % 1000);
    const wd = r() * Math.PI * 2, ws = 0.5 + r() * 4.5;
    this.wind.set(Math.cos(wd) * ws, 0, Math.sin(wd) * ws);
    shared.wind.value.set(this.wind.x, this.wind.z).multiplyScalar(0.25);
    // point the flag downwind
    this.hole.flag.rotation.y = Math.atan2(-this.wind.z, this.wind.x);
    this.strokes = 0;
    this.ballPos = new THREE.Vector3(...data.tee);
    this.pin = new THREE.Vector3(...data.pin);
    this.drawMinimapBase();
    this.setClub(0);
    $('loading').classList.add('hidden');
    this.updateHud();
    this.startFlyover();
  }

  // ------------------------------------------------------------------ states

  startFlyover() {
    this.state = 'flyover';
    this.stateT = 0;
    const line = this.data.line.map((p) => new THREE.Vector3(...p));
    const pts = [new THREE.Vector3(...this.data.tee), ...line.slice(1), this.pin];
    this.flyCurve = new THREE.CatmullRomCurve3(pts.map((p) => p.clone()), false, 'centripetal');
    this.banner(`Hole ${this.data.number}`, `${this.data.name} · Par ${this.data.par} · ${this.data.yards} yds`, 4200);
    this.ball.visible = false;
    if (this.golfer) this.golfer.visible = false;
    for (const k in this.clubModels || {}) this.clubModels[k].visible = false;
  }

  startAddress() {
    this.state = 'address';
    this.stateT = 0;
    this.snapCam = this.strokes > 0; // cut straight to the next shot instead of sweeping across the hole
    this.shotCam = null;
    this.ball.visible = true;
    this.lie = this.terrain.surface(this.ballPos.x, this.ballPos.z);
    if (this.strokes === 0) this.lie = SURF.TEE;
    this.aim = headingTo(this.ballPos, this.targetFor());
    this.autoClub();
    this.placeBall();
    const onGreen = this.lie === SURF.GREEN;
    this.hole.terrainMat.userData.uniforms.uGrid.value = onGreen || this.club.putter ? 1 : 0;
    this.meter = { phase: 0, x: 0, power: 0, acc: 0 };
    this.drawMeter();
    this.setSpin(0, 0);
    this.showPad(true);
    this.placeClub(0);
    this.updateAim();
    this.updateHud();
    $('meter').classList.remove('hidden');
  }

  targetFor() {
    // aim at the pin, or along the hole's line when the pin is far around a dogleg
    const d = this.ballPos.distanceTo(this.pin);
    if (d < 230) return this.pin;
    const line = this.data.line.map((p) => new THREE.Vector3(...p));
    const reach = CLUBS[0].total * 0.95;
    let best = this.pin;
    for (let i = line.length - 1; i >= 0; i--) {
      const dd = line[i].distanceTo(this.ballPos);
      if (dd < reach && line[i].distanceTo(this.pin) < d) { best = line[i]; break; }
    }
    return best;
  }

  autoClub() {
    const d = this.ballPos.distanceTo(this.pin);
    if (this.lie === SURF.GREEN || (this.lie === SURF.FRINGE && d < 15)) { this.setClub(CLUBS.length - 1); return; }
    let pick = CLUBS.length - 2;
    for (let i = CLUBS.length - 2; i >= 0; i--) {
      if (CLUBS[i].total >= d * 0.97) { pick = i; break; }
      if (i === 0) pick = 0;
    }
    if (this.strokes > 0 && pick < 1) pick = 1; // no driver off the deck
    if (this.lie === SURF.SAND) pick = Math.max(pick, 2);
    this.setClub(pick);
  }

  // tee height: wood shots from the tee sit on a peg
  teeHeight() {
    return this.strokes === 0 && this.lie === SURF.TEE && !this.club.putter ?
      (this.club.model === 'club_driver' ? 0.03 : 0.008) : 0;
  }

  placeBall() {
    const th = this.teeHeight();
    this.ball.position.copy(this.ballPos).y += BALL_R + th;
    this.teePeg.visible = th > 0;
    this.teePeg.position.copy(this.ballPos).y += th;
  }

  setClub(i) {
    this.clubIdx = (i + CLUBS.length) % CLUBS.length;
    this.club = CLUBS[this.clubIdx];
    for (const k in this.clubModels) this.clubModels[k].visible = false;
    if (this.state === 'address') {
      this.placeBall();
      this.placeClub(0);
      this.hole.terrainMat.userData.uniforms.uGrid.value = this.club.putter || this.lie === SURF.GREEN ? 1 : 0;
      if (this.club.putter) this.setSpin(0, 0);
      this.showPad(true);
      this.updateAim();
    }
    this.updateHud();
  }

  // ------------------------------------------------------------------ golfer (third person)

  async initGolfer() {
    const g = await loadGLTF('golfer');
    this.golfer = g.scene;
    this.golfer.traverse((o) => {
      if (o.isMesh) { o.castShadow = true; o.receiveShadow = true; o.frustumCulled = false; }
    });
    this.scene.add(this.golfer);
    this.mixer = new THREE.AnimationMixer(this.golfer);
    const clip = g.animations.find((c) => c.name.includes('drive')) || g.animations[0];
    this.driveClip = clip;
    this.drive = this.mixer.clipAction(clip);
    this.drive.setLoop(THREE.LoopOnce, 1);
    this.drive.clampWhenFinished = true;
    this.putt = null; // putts are a procedural shoulder rock (see updatePutt)
    const bone = (n) => { let r = null; this.golfer.traverse((o) => { if (o.isBone && o.name === n) r = o; }); return r; };
    this.bones = { lh: bone('LeftHand'), rh: bone('RightHand'), lfa: bone('LeftForeArm'), rfa: bone('RightForeArm'),
      lf: bone('LeftFoot'), rf: bone('RightFoot'), spine: bone('Spine02') || bone('Spine01') };
    this.setPose(0);
    // stance measured from the address pose, in the golfer's own frame
    const P = (b) => b.getWorldPosition(new THREE.Vector3());
    const grip = (h, fa) => { const a = P(h), f = P(fa); return a.addScaledVector(a.clone().sub(f).normalize(), 0.06); };
    const G = grip(this.bones.lh, this.bones.lfa).add(grip(this.bones.rh, this.bones.rfa)).multiplyScalar(0.5);
    const lf = P(this.bones.lf), rf = P(this.bones.rf);
    const feet = lf.clone().add(rf).multiplyScalar(0.5);
    const target = lf.clone().sub(rf).setY(0).normalize();          // right-handed: lead foot points at the target
    const face = G.clone().sub(feet).setY(0);
    face.addScaledVector(target, -face.dot(target)).normalize();     // toward the ball, square to the target line
    const ground = Math.min(lf.y, rf.y) - 0.07;
    this.stance = { G, target, face, ground };
    this.golfer.visible = false;
  }

  setPose(t, act = this.drive) {
    this.mixer.stopAllAction();
    act.reset().play();
    act.paused = true;
    act.time = t;
    this.mixer.update(0);
    this.golfer.updateMatrixWorld(true);
  }

  // stand the golfer at the ball with the current club and attach it to his hands
  placeGolfer() {
    const st = this.stance;
    const pivot = this.clubModels[this.club.model];
    const L = pivot.userData.gripLocal.length() - 0.09; // hands sit a little below the grip end
    // ball position in the golfer frame: club head reaches the ground in front of the hands
    const Gy = st.G.y - st.ground;
    const reach = Math.sqrt(Math.max(0.04, L * L - Gy * Gy));
    const ballLocal = new THREE.Vector3(st.G.x, st.ground, st.G.z).addScaledVector(st.face, reach * 0.92)
      .addScaledVector(st.target, this.club.model === 'club_driver' ? 0.12 : 0.0);
    // rotate the golfer so his target line matches the aim, then move him so the ball lines up
    const d = dirOf(this.aim);
    const q = new THREE.Quaternion().setFromUnitVectors(st.target, d);
    const ball = this.ballPos.clone();
    ball.y += this.teeHeight();
    this.golfer.quaternion.copy(q);
    this.golfer.position.copy(ball).sub(ballLocal.clone().applyQuaternion(q));
    this.golfer.visible = true;
    this.setPose(0);
    // club: head just behind the ball, shaft running up into the hands, face square to the target
    for (const k in this.clubModels) {
      const m = this.clubModels[k];
      if (m.parent !== this.scene) this.scene.attach(m);
      m.visible = false;
    }
    const Gw = this.golfer.localToWorld(st.G.clone());
    const head = ball.clone().addScaledVector(d, -BALL_R * 1.05);
    head.y = ball.y - BALL_R + 0.002;
    const toGrip = Gw.clone().sub(head).normalize();
    const top = head.clone().addScaledVector(toGrip, pivot.userData.gripLocal.length());
    const R0 = new THREE.Quaternion().setFromEuler(new THREE.Euler(0, this.aim + Math.PI, 0, 'YXZ'));
    const s0 = pivot.userData.gripLocal.clone().negate().normalize().applyQuaternion(R0);
    const s1 = head.clone().sub(top).normalize();
    pivot.quaternion.copy(new THREE.Quaternion().setFromUnitVectors(s0, s1).multiply(R0));
    pivot.position.copy(top);
    pivot.rotation.order = 'XYZ';
    pivot.visible = true;
    pivot.updateMatrixWorld(true);
    this.bones.lh.attach(pivot);
    this.findImpact(pivot);
    this.setPose(0);
  }

  // time in the mocap where the club head returns to the ball on the downswing
  findImpact(pivot) {
    const key = this.club.model;
    this.impact = this.impact || {};
    if (this.impact[key] || this.club.putter) return;
    const headLocal = pivot.userData.gripLocal.clone().negate();
    const at = (t) => { this.setPose(t); return pivot.localToWorld(headLocal.clone()); };
    const addr = at(0);
    const dur = this.driveClip.duration;
    let topT = 0, topY = -1e9;
    // top of the backswing: furthest the head gets from the address position
    for (let t = 0; t < dur * 0.6; t += 1 / 60) { const h = at(t).distanceTo(addr); if (h > topY) { topY = h; topT = t; } }
    let best = topT, bd = 1e9;
    for (let t = topT; t < dur * 0.85; t += 1 / 240) { const dd = at(t).distanceTo(addr); if (dd < bd) { bd = dd; best = t; } }
    this.impact[key] = best;
    console.info(`[golfer] ${key}: top ${topT.toFixed(2)}s impact ${best.toFixed(3)}s miss ${(bd * 100).toFixed(1)}cm`);
  }

  placeClub() { if (this.golfer && this.state === 'address') this.placeGolfer(); }

  lieFactor() {
    const base = SURF_PROPS[Math.max(0, this.lie)].lie;
    if (this.lie === SURF.SAND && this.club.id === 'sw') return 0.92;
    if (this.club.putter) return this.lie === SURF.GREEN ? 1 : this.lie === SURF.FRINGE ? 0.85 : 0.6;
    return base;
  }

  // landing preview for full power with the current club and aim
  updateAim() {
    if (this.state !== 'address') return;
    const env = { terrain: this.terrain, wind: [this.wind.x, 0, this.wind.z], pin: null };
    const pos = this.ballPos.toArray();
    const lf = this.lieFactor();
    if (this.club.putter) {
      this.reticle.visible = false;
      const dist = Math.min(this.ballPos.distanceTo(this.pin) * 1.15 + 0.5, PUTT_MAX);
      const arr = this.aimLine.geometry.attributes.position.array;
      const d = dirOf(this.aim);
      for (let i = 0; i < 64; i++) {
        const t = (i / 63) * dist;
        const x = this.ballPos.x + d.x * t, z = this.ballPos.z + d.z * t;
        arr.set([x, this.terrain.height(x, z) + 0.02, z], i * 3);
      }
      this.aimLine.geometry.attributes.position.needsUpdate = true;
      this.aimLine.computeLineDistances();
      this.aimLine.visible = true;
      this.previewDist = dist;
      return;
    }
    this.aimLine.visible = false;
    const b = launch(pos, this.club, this.aim, 1, 0, lf, this.spinCtl);
    let n = 0;
    while (b.state === 'flight' && b.carry === null && n++ < 6000) step(b, b.t < 0.4 ? 1 / 240 : 1 / 90, env);
    this.reticle.visible = true;
    this.reticle.position.set(b.p[0], this.terrain.height(b.p[0], b.p[2]) + 0.15, b.p[2]);
    this.previewDist = b.carry ?? Math.hypot(b.p[0] - pos[0], b.p[2] - pos[2]);
  }

  swingStart() {
    if (this.state !== 'address') return;
    this.sound.unlock();
    const m = this.meter;
    if (m.phase === 0) { m.phase = 1; m.x = 0; m.dir = 1; }
    else if (m.phase === 1) { m.power = Math.max(0.02, m.x); m.phase = 2; m.dir = -1; }
    else if (m.phase === 2) { m.acc = THREE.MathUtils.clamp(m.x / 0.07, -1, 1); this.hit(); }
  }

  hit() {
    const m = this.meter;
    m.phase = 3;
    const accuracy = this.club.putter ? m.acc * 0.35 : m.acc;
    this.swing = { t: 0, power: m.power, accuracy, fired: false, started: false };
    this.state = 'swing';
    this.reticle.visible = false;
    this.aimLine.visible = false;
    this.showPad(false);
  }

  fire() {
    const { power, accuracy } = this.swing;
    this.strokes++;
    this.shotStart = this.ballPos.clone();
    const lp = this.ballPos.clone();
    lp.y += this.teeHeight();
    this.ballState = launch(lp.toArray(), this.club, this.aim, power, accuracy, this.lieFactor(), this.spinCtl);
    if (this.club.putter && this.lie !== SURF.GREEN && this.lie !== SURF.FRINGE) this.ballState.state = 'roll';
    this.sound.hit(this.club.putter ? 'putt' : this.club.id === 'driver' || this.club.id === '3w' ? 'wood' : 'iron', power);
    this.trail = [];
    this.state = 'flight';
    this.stateT = 0;
    this.camVel = new THREE.Vector3();
    this.planShotCam();
    $('meter').classList.add('hidden');
    this.updateHud();
  }

  // TV-style coverage: watch the ball leave from behind the golfer, then cut to a telephoto camera
  // set up beside the landing area before the ball comes down.
  planShotCam() {
    this.shotT = 0;
    this.shotCam = null;
    if (this.club.putter) return;
    const env = { terrain: this.terrain, wind: [this.wind.x, 0, this.wind.z], pin: this.pin.toArray(), trees: this.hole.trees };
    const b = structuredClone(this.ballState);
    let n = 0;
    while (b.state === 'flight' && b.carry === null && n++ < 20000) step(b, 1 / 120, env);
    const land = new THREE.Vector3(...b.p);
    const tLand = b.t;
    const carry = land.distanceTo(this.shotStart);
    if (carry < 55 || tLand < 2.5) return; // short shots: just follow
    const d = land.clone().sub(this.shotStart).setY(0).normalize();
    const right = new THREE.Vector3(-d.z, 0, d.x);
    // stand on the side the ball is curving away from, past the landing spot, looking back up the line
    const side = (land.clone().sub(this.shotStart).dot(right) > 0 ? -1 : 1) * (Math.random() < 0.25 ? -1 : 1);
    const cam = land.clone().addScaledVector(d, 18 + carry * 0.06).addScaledVector(right, side * (13 + carry * 0.04));
    cam.y = Math.max(this.terrain.height(cam.x, cam.z) + 2.2, land.y + 3.2);
    this.shotCam = { land, cam, cutAt: Math.max(1.3, tLand - 2.6), fovFar: 24 };
  }

  setFov(f, dt = 1) {
    const c = this.camera;
    const nf = THREE.MathUtils.lerp(c.fov, f, Math.min(1, dt));
    if (Math.abs(nf - c.fov) > 0.01) { c.fov = nf; c.updateProjectionMatrix(); }
  }

  ballStopped() {
    const b = this.ballState;
    const pos = new THREE.Vector3(...b.p);
    if (b.state === 'holed') {
      this.sound.cup();
      this.state = 'holed';
      this.stateT = 0;
      const diff = this.strokes - this.data.par;
      const name = this.strokes === 1 ? 'Hole in one!' : SCORE_NAMES[diff] ?? `+${diff}`;
      this.banner(name, `${this.strokes} stroke${this.strokes > 1 ? 's' : ''}`, 2600);
      return;
    }
    if (b.state === 'water') {
      this.sound.splash();
      this.strokes++;
      // drop on the line back toward where the shot came from, out of the hazard
      const back = this.shotStart.clone().sub(pos).setY(0).normalize();
      const p = pos.clone();
      for (let i = 0; i < 400 && this.terrain.surface(p.x, p.z) === SURF.WATER; i++) p.addScaledVector(back, 0.5);
      p.addScaledVector(back, 2.5);
      p.y = this.terrain.height(p.x, p.z);
      this.ballPos.copy(p);
      this.toast('Water hazard · penalty stroke');
    } else if (b.state === 'oob') {
      this.strokes++;
      this.ballPos.copy(this.shotStart);
      this.toast('Out of bounds · stroke and distance');
    } else {
      this.ballPos.copy(pos);
      this.ballPos.y = this.terrain.height(pos.x, pos.z);
      const s = this.terrain.surface(pos.x, pos.z);
      const carry = b.carry ? ` · carry ${Math.round(b.carry / YD)} yds` : '';
      const total = Math.round(this.shotStart.distanceTo(pos) / YD);
      if (!this.club.putter) this.toast(`${SURF_NAME[s] ?? 'Rough'} · ${total} yds${carry}`);
    }
    if (this.strokes >= this.data.par + 5) {
      this.toast('Picked up');
      this.state = 'holed';
      this.stateT = 0;
      return;
    }
    this.state = 'settle';
    this.stateT = 0;
  }

  finishHole() {
    this.scores[this.holeIdx] = this.strokes;
    this.showScorecard();
  }

  // ------------------------------------------------------------------ frame update

  update(dt) {
    this.stateT += dt;
    if (this.shotT !== undefined) this.shotT += dt;
    shared.time.value += dt;
    const m = this.meter;
    if (this.state === 'address' && (m.phase === 1 || m.phase === 2)) {
      const speed = this.club.putter ? 0.75 : 0.95;
      m.x += m.dir * speed * dt;
      if (m.phase === 1 && m.x >= 1) { m.x = 1; m.dir = -1; }
      if (m.phase === 1 && m.dir < 0 && m.x <= 0) { m.phase = 0; m.x = 0; } // never set power: cancel
      if (m.phase === 2 && m.x <= -0.12) { m.acc = -1; this.hit(); }
      this.drawMeter();
    }
    if (this.state === 'address') {
      const rate = (this.keys?.left ? 1 : 0) - (this.keys?.right ? 1 : 0);
      if (rate && m.phase === 0) {
        this.aim += rate * dt * (this.keys.shift ? 0.12 : this.club.putter ? 0.35 : 0.6);
        this.placeClub(0);
        this.updateAim();
      }
    }
    if (this.state === 'swing') this.updateSwing(dt);
    else if (this.mixer && this.state !== 'address' && !this.club.putter) this.mixer.update(dt);
    if (this.state === 'flight') {
      const env = { terrain: this.terrain, wind: [this.wind.x, 0, this.wind.z], pin: this.pin.toArray(),
        trees: this.hole.trees };
      const n = Math.ceil(Math.min(dt, 0.05) / PHYS_DT);
      let bounced = this.ballState.bounces;
      for (let i = 0; i < n; i++) {
        step(this.ballState, PHYS_DT, env);
        if (['rest', 'holed', 'water', 'oob'].includes(this.ballState.state)) break;
      }
      if (this.ballState.bounces > bounced && this.ballState.bounces === 1) this.sound.land(this.ballState.p, this.terrain);
      this.ball.position.fromArray(this.ballState.p);
      if (this.ballState.state === 'holed') this.ball.position.y = this.pin.y - 0.06;
      if (this.ballState.state === 'flight' || this.trail.length < 2) this.pushTrail(this.ball.position);
      if (['rest', 'holed', 'water', 'oob'].includes(this.ballState.state) && this.stateT > 0.3) this.ballStopped();
    }
    if (this.state === 'settle' && this.stateT > 1.6) this.startAddress();
    if (this.state === 'holed') {
      this.ball.position.y = THREE.MathUtils.lerp(this.ball.position.y, this.pin.y - 0.085, dt * 6);
      if (this.stateT > 2.8) { this.state = 'card'; this.finishHole(); }
    }
    if (this.state === 'flyover' && this.stateT > 7) this.startAddress();
    this.trailLine.material.opacity = this.state === 'flight' || this.state === 'settle' ?
      Math.max(0, 0.75 - (this.state === 'settle' ? this.stateT * 0.6 : 0)) : 0;
    this.updateCamera(dt);
    const fwd = new THREE.Vector3();
    this.camera.getWorldDirection(fwd);
    fwd.y = 0;
    fwd.normalize();
    this.grass.update(this.camera.position.clone().addScaledVector(fwd, 16), this.camera);
    updateScenery(this.hole, this.camera.position);
    this.updateSun();
    this.drawMinimap();
    this.updateLabels();
  }

  updateSwing(dt) {
    const s = this.swing;
    s.t += dt;
    if (!s.started) {
      s.started = true;
      this.mixer.stopAllAction();
      if (this.club.putter) {
        this.setPose(0);
        const sp = this.bones.spine;
        s.spineBase = sp.quaternion.clone();
        // rock about the horizontal axis from the golfer toward the ball
        s.axis = this.stance.face.clone().applyQuaternion(this.golfer.quaternion).normalize();
        s.amp = 0.05 + 0.22 * Math.sqrt(s.power);
      } else {
        this.drive.reset();
        this.drive.paused = false;
        this.drive.timeScale = 1.0;
        this.drive.setEffectiveWeight(1);
        this.drive.play();
      }
    }
    if (this.club.putter) { this.updatePutt(dt); return; }
    this.mixer.update(dt);
    const impact = this.impact[this.club.model];
    if (!s.fired && this.drive.time >= impact) {
      s.fired = true;
      this.fire();
      this.state = 'swing';
      s.firedAt = s.t;
    }
    if (s.fired) {
      const env = { terrain: this.terrain, wind: [this.wind.x, 0, this.wind.z], pin: this.pin.toArray(), trees: this.hole.trees };
      const n = Math.ceil(dt / PHYS_DT);
      for (let i = 0; i < n; i++) step(this.ballState, PHYS_DT, env);
      this.ball.position.fromArray(this.ballState.p);
      this.pushTrail(this.ball.position);
      if (s.t - s.firedAt > (this.club.putter ? 0.6 : 0.5)) this.state = 'flight';
    }
  }

  // pendulum putting stroke: rock the upper spine (arms, hands and putter follow) about the ball axis
  updatePutt(dt) {
    const s = this.swing;
    const back = 0.55 + 0.25 * s.power, down = 0.32 + 0.1 * s.power, thru = 0.5;
    let a;
    if (s.t < back) a = s.amp * easeOut(s.t / back);
    else if (s.t < back + down) a = s.amp * (1 - easeIn((s.t - back) / down));
    else a = -s.amp * 0.9 * easeOut(Math.min(1, (s.t - back - down) / thru));
    const sp = this.bones.spine;
    const parentQ = sp.parent.getWorldQuaternion(new THREE.Quaternion());
    const dq = new THREE.Quaternion().setFromAxisAngle(s.axis, a);
    sp.quaternion.copy(parentQ.clone().invert().multiply(dq).multiply(parentQ).multiply(s.spineBase));
    this.golfer.updateMatrixWorld(true);
    if (!s.fired && s.t >= back + down) {
      s.fired = true;
      s.firedAt = s.t;
      this.fire();
      this.state = 'swing';
    }
    if (s.fired) {
      const env = { terrain: this.terrain, wind: [this.wind.x, 0, this.wind.z], pin: this.pin.toArray(), trees: this.hole.trees };
      const n = Math.ceil(dt / PHYS_DT);
      for (let i = 0; i < n; i++) step(this.ballState, PHYS_DT, env);
      this.ball.position.fromArray(this.ballState.p);
      if (s.t - s.firedAt > thru + 0.3) this.state = 'flight';
    }
  }

  pushTrail(p) {
    if (this.trail.length >= 2000) return;
    this.trail.push(p.x, p.y, p.z);
    const a = this.trailGeo.attributes.position;
    a.array.set(this.trail);
    a.needsUpdate = true;
    this.trailGeo.setDrawRange(0, this.trail.length / 3);
  }

  updateCamera(dt) {
    const cam = this.camera;
    let pos, look, k = 3;
    if (this.state === 'flyover') {
      const t = Math.min(1, this.stateT / 6.5);
      const e = t * t * (3 - 2 * t);
      const p = this.flyCurve.getPointAt(Math.min(0.999, e * 0.97));
      const ahead = this.flyCurve.getPointAt(Math.min(1, e * 0.97 + 0.08));
      pos = p.clone().add(new THREE.Vector3(0, 32 - 12 * e, 0));
      look = ahead.clone();
      k = 6;
      if (this.stateT < 0.05) { this.camPos.copy(pos); this.camLook.copy(look); }
    } else if (this.state === 'address' || this.state === 'swing' || this.state === 'settle' && false) {
      const d = dirOf(this.aim);
      const putt = this.club.putter;
      if (this.topView) {
        const tgt = this.club.putter ? this.ballPos.clone().addScaledVector(d, this.previewDist * 0.5)
          : this.ballPos.clone().lerp(this.reticle.position, 0.55);
        const span = Math.max(12, (this.previewDist || 50) * 0.9);
        pos = tgt.clone().add(new THREE.Vector3(0, span * 1.25, 0)).addScaledVector(d, -span * 0.35);
        look = tgt;
      } else {
        // third person: behind the golfer and ball, looking down the target line
        const right = new THREE.Vector3(-d.z, 0, d.x);
        const back = putt ? 3.3 : 4.6, up = putt ? 1.75 : 1.85, side = putt ? 0.45 : -0.85;
        pos = this.ballPos.clone().addScaledVector(d, -back).addScaledVector(right, side).add(new THREE.Vector3(0, up, 0));
        const h = this.terrain.height(pos.x, pos.z);
        pos.y = Math.max(pos.y, h + 1.1);
        const far = putt ? Math.min(10, this.previewDist * 0.7 + 3) : 26;
        look = this.ballPos.clone().addScaledVector(d, far).addScaledVector(right, side * 0.4);
        look.y = this.ballPos.y + (putt ? -0.2 : 0.75);
      }
      k = 5;
      this.setFov(42, dt * 4);
    } else if (this.state === 'flight' || this.state === 'holed' || this.state === 'settle') {
      const b = this.ball.position;
      const v = this.ballState ? new THREE.Vector3(...this.ballState.v) : new THREE.Vector3();
      const hv = v.clone().setY(0);
      const putt = this.club.putter;
      if (putt) {
        const d = dirOf(this.aim);
        pos = this.shotStart.clone().addScaledVector(d, -2.4).add(new THREE.Vector3(0, 1.5, 0));
        pos.lerp(b.clone().add(new THREE.Vector3(0, 1.4, 0)).addScaledVector(d, -2.6), 0.6);
        look = b.clone();
        k = 2.5;
      } else if (this.shotCam) {
        const sc = this.shotCam;
        if (this.shotT < sc.cutAt) {
          // launch view: stay behind the golfer and tilt up after the ball
          const d = dirOf(this.aim);
          const right = new THREE.Vector3(-d.z, 0, d.x);
          pos = this.shotStart.clone().addScaledVector(d, -4.6).addScaledVector(right, -0.85).add(new THREE.Vector3(0, 1.85, 0));
          look = b.clone();
          k = 4;
          this.setFov(42, dt * 2);
        } else {
          if (!sc.cut) { sc.cut = true; this.camPos.copy(sc.cam); this.camLook.copy(b); }
          pos = sc.cam;
          look = b.clone();
          k = 8;
          // long lens while the ball is far away, widening as it arrives
          const dist = b.distanceTo(sc.cam);
          this.setFov(THREE.MathUtils.clamp(dist * 0.45, 16, 40), dt * 3);
          if (this.state === 'settle' && dist > 60) { this.shotCam = null; }
        }
      } else {
        this.setFov(42, dt * 2);
        const dir = hv.lengthSq() > 1 ? hv.normalize() : dirOf(this.aim);
        const lag = this.ballState?.state === 'flight' ? 11 : 7;
        pos = b.clone().addScaledVector(dir, -lag).add(new THREE.Vector3(0, 3.5, 0));
        const h = this.terrain.height(pos.x, pos.z);
        pos.y = Math.max(pos.y, h + 1.5);
        look = b.clone();
        k = this.ballState?.state === 'flight' ? 2.2 : 1.8;
      }
    } else {
      return;
    }
    if (this.snapCam) { this.snapCam = false; this.camPos.copy(pos); this.camLook.copy(look); }
    const f = 1 - Math.exp(-k * dt);
    this.camPos.lerp(pos, f);
    this.camLook.lerp(look, Math.min(1, f * 1.6));
    cam.position.copy(this.camPos);
    cam.lookAt(this.camLook);
  }

  // keep the sun's shadow box centred on the action, snapped to texels to avoid shimmer
  updateSun() {
    const focus = this.state === 'flyover' ? this.camLook : this.ball.position;
    const s = this.sun;
    const cam = s.shadow.camera;
    const size = (cam.right - cam.left) / s.shadow.mapSize.x;
    const c = focus.clone();
    c.x = Math.round(c.x / size) * size;
    c.z = Math.round(c.z / size) * size;
    s.target.position.copy(c);
    s.position.copy(c).add(this.sunDir.clone().multiplyScalar(150));
    s.target.updateMatrixWorld();
  }

  // ------------------------------------------------------------------ HUD

  updateHud() {
    if (!this.data) return;
    $('hole-title').textContent = `Hole ${this.data.number} · ${this.data.name}`;
    $('hole-sub').textContent = `Par ${this.data.par} · ${this.data.yards} yds`;
    $('stroke').textContent = `Stroke ${this.strokes + (this.state === 'address' ? 1 : 0)}`;
    const total = this.scores.reduce((a, s, i) => a + (s ?? 0), 0);
    const parSoFar = this.scores.reduce((a, s, i) => a + (s ? this.courseHoles?.[i]?.par ?? 0 : 0), 0);
    $('total').textContent = this.scores.length ? `Total ${total}` : '';
    const c = this.club;
    if (c) {
      $('club-name').textContent = c.name;
      $('club-dist').textContent = c.putter ? `up to ${Math.round(PUTT_MAX * 3.28)} ft` : `${Math.round(c.carry / YD)} yds carry`;
    }
    if (this.ballPos) {
      const d = this.ballPos.distanceTo(this.pin);
      $('to-pin').textContent = d < 30 ? `${Math.round(d * 3.281)} ft to pin` : `${Math.round(d / YD)} yds to pin`;
      const s = this.state === 'address' ? this.lie : this.terrain.surface(this.ballPos.x, this.ballPos.z);
      $('lie').textContent = `Lie: ${SURF_NAME[s] ?? 'Rough'}`;
    }
    const ws = Math.hypot(this.wind.x, this.wind.z);
    $('wind-speed').textContent = `${(ws * 2.237).toFixed(0)} mph`;
  }

  updateLabels() {
    // wind arrow relative to the camera
    const camDir = new THREE.Vector3();
    this.camera.getWorldDirection(camDir);
    const camAng = Math.atan2(camDir.x, -camDir.z);
    const windAng = Math.atan2(this.wind.x, -this.wind.z);
    $('wind-arrow').style.transform = `rotate(${windAng - camAng}rad)`;
    const lbl = $('reticle-label');
    if (this.state === 'address' && this.reticle.visible) {
      const p = this.reticle.position.clone().project(this.camera);
      if (p.z < 1) {
        lbl.style.display = 'block';
        lbl.style.left = `${(p.x * 0.5 + 0.5) * innerWidth}px`;
        lbl.style.top = `${(-p.y * 0.5 + 0.5) * innerHeight - 28}px`;
        lbl.textContent = `${Math.round(this.previewDist / YD)} yds`;
      } else lbl.style.display = 'none';
    } else if (this.state === 'address' && this.club.putter) {
      lbl.style.display = 'block';
      lbl.style.left = '50%';
      lbl.style.top = '58%';
      lbl.textContent = `Putt power: ${Math.round(PUTT_MAX * this.meter.x * 3.281)} ft`;
      if (this.meter.phase === 0) lbl.textContent = `${Math.round(this.ballPos.distanceTo(this.pin) * 3.281)} ft`;
    } else lbl.style.display = 'none';
  }

  drawMeter() {
    const m = this.meter;
    const el = $('meter-fill');
    const mark = $('meter-mark');
    const toPct = (x) => 12 + x * 88; // 0 power at 12%, accuracy zone left of it
    mark.style.left = `${toPct(m.x)}%`;
    el.style.width = `${m.phase >= 2 ? m.power * 88 : Math.max(0, m.x) * 88}%`;
    $('meter-power').textContent = m.phase >= 1 ? `${Math.round((m.phase >= 2 ? m.power : m.x) * 100)}%` : '';
  }

  drawMinimapBase() {
    const T = this.terrain, s = T.s;
    const c = document.createElement('canvas');
    const scale = 2; // surface cells per pixel
    c.width = Math.ceil(s.nx / scale);
    c.height = Math.ceil(s.ny / scale);
    const g = c.getContext('2d');
    const img = g.createImageData(c.width, c.height);
    const cols = [[52, 88, 34], [86, 140, 52], [120, 180, 80], [222, 205, 150], [40, 90, 140], [86, 140, 52], [100, 155, 62], [40, 70, 28]];
    for (let y = 0; y < c.height; y++) {
      for (let x = 0; x < c.width; x++) {
        const id = T.ids[(y * scale) * s.nx + x * scale];
        const col = cols[id] ?? cols[0];
        const o = ((c.height - 1 - y) * c.width + x) * 4;
        img.data.set([col[0], col[1], col[2], 255], o);
      }
    }
    g.putImageData(img, 0, 0);
    this.miniBase = c;
  }

  drawMinimap() {
    const cv = $('minimap');
    if (!this.miniBase || !cv) return;
    const g = cv.getContext('2d');
    const W = cv.width, H = cv.height;
    const s = this.terrain.s;
    const scale = 2 * s.cell; // metres per base pixel
    const b = this.data.bounds;
    // fit the corridor: crop to tee..green with margin
    const pts = [this.data.tee, this.data.pin, ...this.data.line];
    const xs = pts.map((p) => p[0]), ys = pts.map((p) => -p[2]);
    const x0 = Math.min(...xs) - 40, x1 = Math.max(...xs) + 40, y0 = Math.min(...ys) - 25, y1 = Math.max(...ys) + 25;
    const k = Math.min(W / (x1 - x0), H / (y1 - y0));
    const ox = (W - (x1 - x0) * k) / 2, oy = (H - (y1 - y0) * k) / 2;
    const toC = (x, z) => [ox + (x - x0) * k, H - oy - (-z - y0) * k];
    g.clearRect(0, 0, W, H);
    g.save();
    g.globalAlpha = 0.95;
    const sx = (x0 - b.x0) / scale, sy = this.miniBase.height - (y1 - b.y0) / scale;
    g.drawImage(this.miniBase, sx, sy, (x1 - x0) / scale, (y1 - y0) / scale, ox, oy, (x1 - x0) * k, (y1 - y0) * k);
    g.restore();
    // aim line, pin, ball
    const [bx, by] = toC(this.ball.position.x, this.ball.position.z);
    if (this.state === 'address') {
      const target = this.club.putter ? this.ballPos.clone().addScaledVector(dirOf(this.aim), this.previewDist)
        : this.reticle.position;
      const [tx, ty] = toC(target.x, target.z);
      g.strokeStyle = 'rgba(255,255,255,0.85)';
      g.setLineDash([4, 3]);
      g.beginPath(); g.moveTo(bx, by); g.lineTo(tx, ty); g.stroke();
      g.setLineDash([]);
      g.beginPath(); g.arc(tx, ty, 4, 0, 7); g.stroke();
    }
    const [px, py] = toC(this.pin.x, this.pin.z);
    g.fillStyle = '#d22';
    g.fillRect(px - 1, py - 10, 2, 10);
    g.beginPath(); g.moveTo(px + 1, py - 10); g.lineTo(px + 8, py - 7); g.lineTo(px + 1, py - 4); g.fill();
    g.fillStyle = '#fff';
    g.strokeStyle = '#000';
    g.beginPath(); g.arc(bx, by, 3.5, 0, 7); g.fill(); g.stroke();
  }

  banner(title, sub, ms = 2500) {
    const el = $('banner');
    $('banner-title').textContent = title;
    $('banner-sub').textContent = sub;
    el.classList.add('show');
    clearTimeout(this._bt);
    this._bt = setTimeout(() => el.classList.remove('show'), ms);
  }

  toast(text) {
    const el = $('toast');
    el.textContent = text;
    el.classList.add('show');
    clearTimeout(this._tt);
    this._tt = setTimeout(() => el.classList.remove('show'), 2600);
  }

  async showScorecard() {
    if (!this.courseHoles) {
      this.courseHoles = await Promise.all(this.course.holes.map(async (h) => {
        const j = await (await fetch(h)).json();
        return { par: j.par, yards: j.yards, name: j.name };
      }));
    }
    const H = this.courseHoles;
    const row = (label, f) => `<tr><th>${label}</th>${H.map((h, i) => `<td>${f(h, i)}</td>`).join('')}<td class="tot">${
      label === 'Hole' ? 'Tot' : label === 'Par' ? H.reduce((a, h) => a + h.par, 0) :
        label === 'Yds' ? H.reduce((a, h) => a + h.yards, 0) : this.scores.reduce((a, s) => a + (s ?? 0), 0) || ''}</td></tr>`;
    const cell = (h, i) => {
      const s = this.scores[i];
      if (s == null) return '';
      const d = s - h.par;
      return `<span class="sc ${d < 0 ? 'under' : d > 0 ? 'over' : ''} ${d <= -2 ? 'eagle' : ''} ${d >= 2 ? 'double' : ''}">${s}</span>`;
    };
    $('card-table').innerHTML = row('Hole', (h, i) => i + 1) + row('Yds', (h) => h.yards) + row('Par', (h) => h.par) +
      row('Score', cell);
    const last = this.holeIdx >= this.course.holes.length - 1;
    const total = this.scores.reduce((a, s) => a + (s ?? 0), 0);
    const par = H.slice(0, this.holeIdx + 1).reduce((a, h) => a + h.par, 0);
    const rel = total - par;
    $('card-sub').textContent = `${total} strokes · ${rel === 0 ? 'Even par' : rel > 0 ? `+${rel}` : rel}`;
    $('card-next').textContent = last ? 'Play again' : `Tee off hole ${this.holeIdx + 2}`;
    $('scorecard').classList.add('show');
  }

  async nextHole() {
    $('scorecard').classList.remove('show');
    const last = this.holeIdx >= this.course.holes.length - 1;
    if (last) this.scores = [];
    await this.loadHole(last ? 0 : this.holeIdx + 1);
  }

  // ------------------------------------------------------------------ input

  bindInput() {
    this.keys = { left: false, right: false, shift: false };
    const key = (e, down) => {
      const k = e.key;
      this.keys.shift = e.shiftKey;
      if (k === 'ArrowLeft' || k === 'a' || k === 'A') this.keys.left = down;
      if (k === 'ArrowRight' || k === 'd' || k === 'D') this.keys.right = down;
      if (!down) return;
      if (k === ' ') { e.preventDefault(); this.primary(); }
      if ((k === 'ArrowUp' || k === 'w' || k === 'W') && this.state === 'address' && this.meter.phase === 0) this.setClub(this.clubIdx - 1);
      if ((k === 'ArrowDown' || k === 's' || k === 'S') && this.state === 'address' && this.meter.phase === 0) this.setClub(this.clubIdx + 1);
      if (k === 't' || k === 'T') this.topView = !this.topView;
      if (k === 'Escape' && this.state === 'address') { this.meter.phase = 0; this.meter.x = 0; this.drawMeter(); }
      if (k === 'h' || k === 'H') $('help').classList.toggle('show');
      if (k === 'Enter' && this.state === 'card') this.nextHole();
    };
    addEventListener('keydown', (e) => key(e, true));
    addEventListener('keyup', (e) => key(e, false));
    // drag to aim
    let drag = null;
    const canvas = this.renderer.domElement;
    canvas.addEventListener('pointerdown', (e) => { drag = { x: e.clientX, moved: false }; });
    addEventListener('pointermove', (e) => {
      if (!drag || this.state !== 'address' || this.meter.phase !== 0) return;
      const dx = e.clientX - drag.x;
      if (Math.abs(dx) > 3) drag.moved = true;
      drag.x = e.clientX;
      this.aim -= dx * (this.club.putter ? 0.0018 : 0.003);
      this.placeClub(0);
      this.updateAim();
    });
    addEventListener('pointerup', () => { drag = null; });
    $('swing-btn').addEventListener('click', () => this.primary());
    $('club-prev').addEventListener('click', () => this.state === 'address' && this.meter.phase === 0 && this.setClub(this.clubIdx - 1));
    $('club-next').addEventListener('click', () => this.state === 'address' && this.meter.phase === 0 && this.setClub(this.clubIdx + 1));
    $('view-btn').addEventListener('click', () => { this.topView = !this.topView; });
    $('card-next').addEventListener('click', () => this.nextHole());
    // tap anywhere to skip the flyover
    canvas.addEventListener('pointerup', () => { if (this.state === 'flyover' && this.stateT > 0.6) this.primary(); });
    this.bindSwingPad();
    this.bindSpin();
  }

  // ------------------------------------------------------------------ touch swing pad
  // Pull down from the ball to set power (past the white line = overswing), then push straight back up.
  // Sideways drift on the way up pushes or pulls the shot; a slow or snatched transition costs a little.
  showPad(on) {
    $('swingpad').classList.toggle('hidden', !on);
    $('spin-btn').classList.toggle('hidden', !on || !!this.club?.putter);
    if (!on) $('spin-panel').classList.remove('show');
  }

  bindSwingPad() {
    const pad = $('swingpad'), track = $('pad-track'), fill = $('pad-fill'), label = $('pad-label');
    const cv = $('pad-path'), g = cv.getContext('2d');
    const FULL = 0.84; // fraction of the track that is 100 % power
    let s = null;
    const geom = () => track.getBoundingClientRect();
    const draw = () => {
      g.clearRect(0, 0, cv.width, cv.height);
      if (!s) return;
      const r = geom();
      const sx = cv.width / r.width, sy = cv.height / r.height;
      // ideal straight line
      g.strokeStyle = 'rgba(255,255,255,0.35)'; g.lineWidth = 2; g.setLineDash([5, 5]);
      g.beginPath(); g.moveTo(cv.width / 2, 0); g.lineTo(cv.width / 2, cv.height); g.stroke();
      g.setLineDash([]);
      g.lineWidth = 5; g.lineCap = 'round'; g.lineJoin = 'round';
      g.strokeStyle = s.phase === 'down' ? '#fff' : 'rgba(255,255,255,0.75)';
      g.beginPath();
      s.path.forEach(([x, y], i) => {
        const px = cv.width / 2 + (x - s.x0) * sx, py = (y - r.top) * sy;
        i ? g.lineTo(px, py) : g.moveTo(px, py);
      });
      g.stroke();
    };
    const setPower = (p) => {
      fill.style.height = `${Math.min(1, p / 1.1 * (1.1 * FULL)) * 100}%`;
      label.textContent = s?.phase === 'down' ? `${Math.round(s.power * 100)}%` : p > 0.01 ? `${Math.round(p * 100)}%` : this.club?.putter ? 'Pull down' : 'Pull down';
    };
    const reset = () => {
      s = null; pad.classList.remove('active'); fill.style.height = '0'; draw();
      label.textContent = 'Pull down';
      this.meter.phase = 0; this.meter.x = 0; this.drawMeter();
    };
    this.resetPad = reset;
    pad.addEventListener('pointerdown', (e) => {
      if (this.state !== 'address' || $('spin-panel').classList.contains('show')) return;
      e.preventDefault();
      this.sound.unlock();
      pad.setPointerCapture(e.pointerId);
      const r = geom();
      s = { id: e.pointerId, phase: 'back', x0: e.clientX, y0: Math.max(e.clientY, r.top), maxY: e.clientY, power: 0,
        path: [[e.clientX, Math.max(e.clientY, r.top)]], t0: performance.now(), tTop: 0 };
      pad.classList.add('active');
    });
    pad.addEventListener('pointermove', (e) => {
      if (!s || e.pointerId !== s.id) return;
      const r = geom();
      const L = r.height * FULL;
      const y = Math.min(e.clientY, r.bottom);
      s.path.push([e.clientX, y]);
      if (s.phase === 'back') {
        if (y > s.maxY) s.maxY = y;
        s.power = Math.min(1.1, Math.max(0, (s.maxY - s.y0) / L));
        this.meter.phase = 1; this.meter.x = Math.min(1, s.power); this.drawMeter();
        // reversing direction starts the downswing (ignore small jitters and tiny pulls)
        if (s.maxY - y > 10 && s.power > 0.04) { s.phase = 'down'; s.tTop = performance.now(); s.xTop = e.clientX; s.path = [[e.clientX, s.maxY], [e.clientX, y]]; }
        setPower(s.power);
      } else if (y <= s.y0 + 4) {
        strike(e.clientX, r);
      }
      draw();
    });
    const strike = (x, r) => {
      if (!s || s.phase !== 'down') return;
      const L = r.height * FULL;
      // drift relative to where the downswing started: right = push/slice, left = pull/hook
      let acc = (x - s.xTop) / 80;                               // ~80 px of drift = full hook/slice
      const tempo = (performance.now() - s.tTop) / 1000;       // seconds from top to impact
      if (tempo > 0.9) acc += (Math.random() - 0.5) * 0.3;      // decelerating
      let power = s.power;
      if (power > 1) acc += (Math.random() - 0.5) * (power - 1) * 8; // overswing: more power, less control
      if (this.club.putter) power = Math.min(power, 1);
      this.meter.power = Math.max(0.02, power);
      this.meter.acc = THREE.MathUtils.clamp(acc, -1, 1);
      reset();
      this.hit();
    };
    const end = (e) => {
      if (!s || e.pointerId !== s.id) return;
      if (s.phase === 'down') strike(e.clientX, geom()); else reset();
    };
    pad.addEventListener('pointerup', end);
    pad.addEventListener('pointercancel', () => reset());
  }

  // ------------------------------------------------------------------ strike point / spin
  setSpin(side, back) {
    this.spinCtl.side = side; this.spinCtl.back = back;
    const pos = (el) => { el.style.left = `${50 + side * 40}%`; el.style.top = `${50 + back * 40}%`; };
    pos($('spin-dot')); pos($('spin-mark'));
    const parts = [];
    if (back > 0.15) parts.push('Backspin'); else if (back < -0.15) parts.push('Topspin');
    if (side > 0.15) parts.push('Fade'); else if (side < -0.15) parts.push('Draw');
    $('spin-text').textContent = parts.length ? parts.join(' · ') : 'Centre strike';
    if (this.state === 'address') this.updateAim();
  }

  bindSpin() {
    const panel = $('spin-panel'), ball = $('spin-ball');
    $('spin-btn').addEventListener('click', () => panel.classList.toggle('show'));
    let down = false;
    const set = (e) => {
      const r = ball.getBoundingClientRect();
      let x = ((e.clientX - r.left) / r.width - 0.5) / 0.4, y = -((e.clientY - r.top) / r.height - 0.5) / 0.4;
      const l = Math.hypot(x, y);
      if (l > 1) { x /= l; y /= l; }
      // strike low on the ball (y < 0) gives backspin: back = -y
      this.setSpin(x, -y);
    };
    ball.addEventListener('pointerdown', (e) => { down = true; ball.setPointerCapture(e.pointerId); set(e); });
    ball.addEventListener('pointermove', (e) => down && set(e));
    ball.addEventListener('pointerup', () => { down = false; setTimeout(() => panel.classList.remove('show'), 250); });
    $('spin-reset').addEventListener('click', () => { this.setSpin(0, 0); panel.classList.remove('show'); });
  }

  primary() {
    this.sound.unlock();
    if (this.state === 'flyover') { this.startAddress(); return; }
    if (this.state === 'address') this.swingStart();
  }
}

function easeOut(t) { return 1 - (1 - t) * (1 - t); }
function easeIn(t) { return t * t * t; }
function mulberry32(a) {
  return function () {
    a |= 0; a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
