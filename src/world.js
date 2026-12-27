// Builds a hole's scene from the Blender exports: terrain, water, scenery instances and props.
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { DRACOLoader } from 'three/addons/loaders/DRACOLoader.js';
import { Water } from 'three/addons/objects/Water.js';
import { Terrain, TreeIndex } from './physics.js';

const draco = new DRACOLoader().setDecoderPath('https://www.gstatic.com/draco/versioned/decoders/1.5.7/');
const gltfLoader = new GLTFLoader().setDRACOLoader(draco);
const texLoader = new THREE.TextureLoader();

export const shared = { time: { value: 0 }, wind: { value: new THREE.Vector2(1, 0) } };

const gltfCache = new Map();
export function loadGLTF(name, onProgress) {
  if (!gltfCache.has(name)) {
    gltfCache.set(name, new Promise((res, rej) => gltfLoader.load(`assets/models/${name}.glb`, (g) => {
      onProgress?.();
      res(g);
    }, undefined, rej)));
  }
  return gltfCache.get(name);
}

const texCache = new Map();
export function loadTex(path, { srgb = true, repeat = true, aniso = 8 } = {}) {
  const key = path + srgb;
  if (!texCache.has(key)) {
    const t = texLoader.load(path);
    t.colorSpace = srgb ? THREE.SRGBColorSpace : THREE.NoColorSpace;
    if (repeat) t.wrapS = t.wrapT = THREE.RepeatWrapping;
    t.anisotropy = aniso;
    texCache.set(key, t);
  }
  return texCache.get(key);
}

// ---------------------------------------------------------------- shader helpers

// Adds gentle wind sway to instanced foliage, grass and the flag.
function addSway(material, { amount = 0.05, heightScale = 0.1, freq = 1.3, flag = false, upNormal = false } = {}) {
  material.onBeforeCompile = (shader) => {
    shader.uniforms.uTime = shared.time;
    shader.uniforms.uWind = shared.wind;
    if (upNormal) {
      shader.vertexShader = shader.vertexShader.replace('#include <beginnormal_vertex>',
        'vec3 objectNormal = normalize(mix(normal, vec3(0.0, 1.0, 0.0), 0.8));');
    }
    shader.vertexShader = 'uniform float uTime;\nuniform vec2 uWind;\n' + shader.vertexShader.replace(
      '#include <begin_vertex>',
      `#include <begin_vertex>
      #ifdef USE_INSTANCING
        vec3 ip = instanceMatrix[3].xyz;
      #else
        vec3 ip = vec3(0.0);
      #endif
      ${flag
        ? `float fx = clamp(position.x / 0.53, 0.0, 1.0);
           transformed.z += sin(position.x * 9.0 - uTime * 7.0 + position.y * 3.0) * 0.06 * fx;
           transformed.y += sin(position.x * 6.0 - uTime * 5.0) * 0.015 * fx;`
        : `float h = max(position.y, 0.0) * ${heightScale.toFixed(3)};
           float ph = uTime * ${freq.toFixed(2)} + ip.x * 0.21 + ip.z * 0.17;
           vec2 sw = uWind * (0.6 + 0.4 * sin(ph)) + 0.35 * vec2(sin(ph * 2.3), cos(ph * 1.7));
           transformed.xz += sw * ${amount.toFixed(3)} * h * h;`}`);
  };
  material.customProgramCacheKey = () => (flag ? 'flag' : 'sway' + amount + heightScale + upNormal);
}

const TERRAIN_VERT = /* glsl */`
varying vec3 vWPos;
varying vec3 vWNormal;
`;

const TERRAIN_FRAG = /* glsl */`
uniform sampler2D tSplat, tRough, tFair, tGreen, tSand, nRough, nFair, nGreen, nSand, tLeafy, nLeafy, tMud, nMud, tForest;
uniform vec4 uBounds;
uniform float uStripe, uTime, uGrid, uWater;
uniform vec3 uPin;
varying vec3 vWPos;
varying vec3 vWNormal;

float hash12(vec2 p) { vec3 p3 = fract(vec3(p.xyx) * .1031); p3 += dot(p3, p3.yzx + 33.33); return fract((p3.x + p3.y) * p3.z); }
float vnoise(vec2 p) {
  vec2 i = floor(p), f = fract(p); vec2 u = f * f * (3.0 - 2.0 * f);
  return mix(mix(hash12(i), hash12(i + vec2(1, 0)), u.x), mix(hash12(i + vec2(0, 1)), hash12(i + vec2(1, 1)), u.x), u.y);
}
// two scales blended by noise to hide repetition
vec4 tile(sampler2D t, vec2 uv, float m) {
  vec4 a = texture2D(t, uv);
  vec4 b = texture2D(t, uv * 0.31 + vec2(0.37, 0.71));
  return mix(a, b, smoothstep(0.35, 0.75, m) * 0.6);
}
`;

function terrainMaterial(hole, splat) {
  const T = (n, srgb = true) => loadTex(`assets/textures/${n}.jpg`, { srgb });
  const m = new THREE.MeshStandardMaterial({ color: 0xffffff, roughness: 0.9, metalness: 0 });
  const b = hole.bounds;
  const uniforms = {
    tSplat: { value: splat },
    tRough: { value: T('turf_rough_color') }, nRough: { value: T('turf_rough_normal', false) },
    tFair: { value: T('turf_fairway_color') }, nFair: { value: T('turf_fairway_normal', false) },
    tGreen: { value: T('turf_green_color') }, nGreen: { value: T('turf_green_normal', false) },
    tSand: { value: T('ps_sand_color') }, nSand: { value: T('ps_sand_normal', false) },
    tLeafy: { value: T('ps_leafy_color') }, nLeafy: { value: T('ps_leafy_normal', false) },
    tMud: { value: T('ps_mud_color') }, nMud: { value: T('ps_mud_normal', false) },
    tForest: { value: T('ps_forest_color') },
    uBounds: { value: new THREE.Vector4(b.x0, b.y0, b.x1, b.y1) },
    uStripe: { value: THREE.MathUtils.degToRad(hole.stripe_angle || 0) },
    uTime: shared.time,
    uGrid: { value: 0 },
    uWater: { value: hole.water_level ?? -1e4 },
    uPin: { value: new THREE.Vector3(...hole.pin) },
  };
  m.userData.uniforms = uniforms;
  m.onBeforeCompile = (shader) => {
    Object.assign(shader.uniforms, uniforms);
    shader.vertexShader = TERRAIN_VERT + shader.vertexShader.replace('#include <project_vertex>', `#include <project_vertex>
      vWPos = (modelMatrix * vec4(transformed, 1.0)).xyz;
      vWNormal = normalize(mat3(modelMatrix) * objectNormal);`);
    shader.fragmentShader = TERRAIN_FRAG + shader.fragmentShader
      .replace('#include <map_fragment>', `
        vec2 wp = vec2(vWPos.x, -vWPos.z);                         // blender xy, metres
        vec2 suv = (wp - uBounds.xy) / (uBounds.zw - uBounds.xy);
        vec4 sw = texture2D(tSplat, suv);
        float mac = vnoise(wp / 23.0) * 0.65 + vnoise(wp / 7.0) * 0.35;
        vec3 cR = tile(tRough, wp / 1.7, mac).rgb;
        vec3 cF = tile(tFair, wp / 1.25, mac).rgb;
        vec3 cG = tile(tGreen, wp / 0.9, mac).rgb;
        vec3 cS = tile(tSand, wp / 2.2, mac).rgb * vec3(1.08, 1.04, 0.98);
        // photoscanned leafy ground and forest floor broken into the rough
        float pl = smoothstep(0.5, 0.8, vnoise(wp / 17.0 + 3.1)) * 0.25;
        float pf = smoothstep(0.65, 0.9, vnoise(wp / 41.0 - 7.3)) * 0.2;
        vec3 cL = tile(tLeafy, wp / 2.5, mac).rgb;
        vec3 cFo = tile(tForest, wp / 3.0, mac).rgb;
        // macro colour variation: patchy, slightly drier rough
        cR = mix(cR, vec3(dot(cR, vec3(0.333))), 0.3) * mix(vec3(0.36, 0.52, 0.2), vec3(0.46, 0.6, 0.24), mac);
        cF *= mix(0.93, 1.05, mac);
        // large, soft patches of drier/lusher turf like a real course (irrigation, wear, soil)
        float big = vnoise(wp / 55.0 + 11.0) * 0.6 + vnoise(wp / 19.0 - 4.0) * 0.4;
        vec3 dry = vec3(1.1, 1.04, 0.82), lush = vec3(0.9, 1.0, 0.95);
        vec3 patchTint = mix(lush, dry, smoothstep(0.3, 0.75, big));
        cF *= patchTint;
        cR *= mix(vec3(0.92, 1.0, 0.98), vec3(1.12, 1.05, 0.8), smoothstep(0.35, 0.8, big));
        // mowing stripes
        float ca = cos(uStripe), sa = sin(uStripe);
        vec2 rw = vec2(ca * wp.x - sa * wp.y, sa * wp.x + ca * wp.y);
        // mown stripes are blades leaning opposite ways: light when they lean away from you, dark when
        // they lean toward you, so the pattern depends on the viewing direction (and fades side-on)
        vec2 mowDir = vec2(sa, ca);
        vec2 toCam = cameraPosition.xz - vWPos.xz; toCam = normalize(vec2(toCam.x, -toCam.y) + 1e-5);
        float vd = dot(toCam, mowDir);
        float camDist = length(cameraPosition - vWPos);
        float far = 0.55 + 0.45 * smoothstep(8.0, 60.0, camDist);
        float fs = smoothstep(0.44, 0.56, abs(fract(rw.x / 12.0) - 0.5) * 2.0) * 2.0 - 1.0;
        cF *= 1.0 + fs * (0.035 + 0.13 * vd * far);
        float g1 = smoothstep(0.46, 0.54, abs(fract(rw.x / 7.0) - 0.5) * 2.0) * 2.0 - 1.0;
        cG *= 1.0 + g1 * (0.015 + 0.07 * vd * far);
        // cross-cut on the tee and green surrounds (second direction, weaker)
        float fs2 = smoothstep(0.44, 0.56, abs(fract(rw.y / 12.0) - 0.5) * 2.0) * 2.0 - 1.0;
        cF *= 1.0 + fs2 * 0.035 * dot(toCam, vec2(ca, -sa)) * far;
        // fringe/collar is slightly darker than fairway where the green mask fades
        cR = mix(cR, cL * vec3(0.45, 0.6, 0.3), pl);
        cR = mix(cR, cFo, pf * 0.6);
        vec3 col = cR;
        col = mix(col, cF, sw.r);
        col = mix(col, cG, sw.g);
        col = mix(col, cS, sw.b);
        float wet = smoothstep(uWater + 0.25, uWater - 0.25, vWPos.y);
        vec3 cM = tile(tMud, wp / 2.0, mac).rgb;
        col = mix(col, cM * mix(1.0, 0.55, smoothstep(uWater + 0.05, uWater - 0.3, vWPos.y)), wet);
        // putting grid with flowing slope dots
        if (uGrid > 0.5 && sw.g > 0.1) {
          vec2 cell = fract(wp) - 0.5;
          vec2 g = abs(fract(wp + 0.5) - 0.5) / fwidth(wp);
          float gl = 1.0 - clamp(min(g.x, g.y) - 0.2, 0.0, 1.0);
          float fade = 1.0 - smoothstep(10.0, 28.0, length(vWPos - cameraPosition));
          vec3 n = normalize(vWNormal);
          vec2 down = vec2(n.x, -n.z);
          float slope = length(down);
          vec2 dir = slope > 1e-4 ? down / slope : vec2(0.0);
          float t = fract(uTime * (0.25 + slope * 12.0));
          vec2 dp = dir * (t - 0.5) * 0.8;
          float r = length(cell - dp);
          float dotv = (1.0 - smoothstep(0.018, 0.032, r)) * clamp(slope * 80.0, 0.2, 1.0) * sin(t * 3.14159);
          vec3 slopeCol = mix(vec3(0.55, 0.85, 1.0), vec3(1.0, 0.45, 0.3), clamp(slope * 22.0, 0.0, 1.0));
          col = mix(col, vec3(1.0), gl * 0.16 * sw.g * fade);
          col = mix(col, slopeCol, dotv * sw.g * fade);
        }
        float lum = dot(col, vec3(0.299, 0.587, 0.114));
        col = mix(vec3(lum), col, 1.1) * 1.0;
        diffuseColor.rgb *= col;
        vec2 tuvR = wp / 1.7, tuvF = wp / 1.25, tuvG = wp / 0.9, tuvS = wp / 1.6;`)
      .replace('#include <roughnessmap_fragment>', `
        float roughnessFactor = mix(mix(mix(0.97, 0.88, sw.r), 0.8, sw.g), 0.95, sw.b);`)
      .replace('#include <normal_fragment_maps>', `
        vec3 mR = texture2D(nRough, tuvR).xyz * 2.0 - 1.0;
        vec3 mF = texture2D(nFair, tuvF).xyz * 2.0 - 1.0;
        vec3 mG = texture2D(nGreen, tuvG).xyz * 2.0 - 1.0;
        vec3 mS = texture2D(nSand, wp / 2.2).xyz * 2.0 - 1.0;
        vec3 mL = texture2D(nLeafy, wp / 2.5).xyz * 2.0 - 1.0;
        mR = mix(mR, mL, pl);
        vec3 mapN = mix(mix(mix(mR, mF, sw.r), mG, sw.g), mS, sw.b);
        mapN.xy *= mix(1.0, 0.5, sw.g);
        mapN = normalize(mapN);
        vec3 Tv = normalize((viewMatrix * vec4(1.0, 0.0, 0.0, 0.0)).xyz);
        Tv = normalize(Tv - normal * dot(normal, Tv));
        vec3 Bv = cross(normal, Tv);
        normal = normalize(mat3(Tv, Bv, normal) * mapN);`);
  };
  m.customProgramCacheKey = () => 'terrain';
  return m;
}

// ---------------------------------------------------------------- scenery instancing + LOD

function prepFoliageMaterial(mat, sway) {
  const m = mat.clone();
  m.alphaTest = 0.45;
  m.transparent = false;
  m.depthWrite = true;
  m.side = THREE.DoubleSide;
  m.metalness = 0;
  if (m.map) m.map.anisotropy = 8;
  if (sway) addSway(m, sway);
  return m;
}

const SWAY = {
  grass_tuft: { amount: 0.6, heightScale: 3.0, freq: 2.2, upNormal: true },
  fern: { amount: 0.12, heightScale: 1.5, freq: 1.7, upNormal: true },
  flowers: { amount: 0.4, heightScale: 3.0, freq: 2.0, upNormal: true },
  reeds: { amount: 0.08, heightScale: 1.0, freq: 1.6, upNormal: true },
  default: { amount: 0.0015, heightScale: 0.3, freq: 1.1 },
};
// how far each kind is drawn as a full mesh (beyond: impostor if it has one, else hidden)
const NEAR = { tree: 65, bush: 42, rock: 400, grass_tuft: 30, fern: 38, flowers: 28, reeds: 70 };
// small plants live on layer 1: drawn by the main camera, skipped by water reflections
export const DETAIL_LAYER = 1;
const DETAIL = new Set(['grass_tuft', 'fern', 'flowers']);
const nearFor = (kind) => NEAR[kind] ?? NEAR[kind.split('_')[0]] ?? 60;

let impostorMeta = null;
async function impostors() {
  if (!impostorMeta) impostorMeta = await (await fetch('assets/models/impostors.json')).json().catch(() => ({}));
  return impostorMeta;
}

// Camera-facing billboard that picks one of the Blender-rendered angles for each instance.
function impostorMaterial(info, tex, bottom) {
  const m = new THREE.MeshBasicMaterial({ map: tex, alphaTest: 0.5, side: THREE.DoubleSide, color: 0xb8b8b0 });
  m.onBeforeCompile = (sh) => {
    sh.uniforms.uSize = { value: new THREE.Vector3(info.width, info.height, bottom) };
    sh.vertexShader = 'uniform vec3 uSize;\nvarying float vFrame;\n' + sh.vertexShader
      .replace('#include <project_vertex>', `
        vec3 ip = instanceMatrix[3].xyz;
        vec3 c0 = instanceMatrix[0].xyz;
        float sc = length(c0);
        float theta = atan(-c0.z, c0.x);
        vec3 toCam = cameraPosition - ip; toCam.y = 0.0;
        vec3 dir = normalize(toCam + vec3(1e-4, 0.0, 0.0));
        vec3 right = vec3(dir.z, 0.0, -dir.x);
        // view angle in the tree's own frame -> frame index (frames rendered every 45 deg)
        float cs = cos(-theta), sn = sin(-theta);
        vec3 l = vec3(cs * dir.x + sn * dir.z, 0.0, -sn * dir.x + cs * dir.z);
        float a = atan(l.x, l.z);
        float f = mod(floor(a / 6.2831853 * ${info.frames.toFixed(1)} + 0.5), ${info.frames.toFixed(1)});
        vFrame = f;
        vec3 world = ip + right * position.x * uSize.x * sc + vec3(0.0, (position.y * uSize.y + uSize.z) * sc, 0.0);
        vec4 mvPosition = viewMatrix * vec4(world, 1.0);
        gl_Position = projectionMatrix * mvPosition;`)
      .replace('#include <uv_vertex>', `#include <uv_vertex>
        `);
    sh.fragmentShader = 'varying float vFrame;\n' + sh.fragmentShader.replace('#include <map_fragment>', `
        vec2 iuv = vec2((vFrame + vMapUv.x) / ${info.frames.toFixed(1)}, vMapUv.y);
        vec4 sampledDiffuseColor = texture2D(map, iuv);
        diffuseColor *= sampledDiffuseColor;`);
  };
  m.customProgramCacheKey = () => 'impostor' + info.frames;
  return m;
}

class ScatterSet {
  constructor(kind, list, group, opts) {
    Object.assign(this, { kind, list, group, opts });
    this.near = nearFor(kind);
    this.meshes = [];
    this.imp = null;
    this.ready = false;
  }

  async build(treeIndex) {
    const { kind, list, group, opts } = this;
    const gltf = await loadGLTF(kind);
    gltf.scene.updateMatrixWorld(true);
    const bbox = new THREE.Box3().setFromObject(gltf.scene);
    const leafBox = new THREE.Box3();
    gltf.scene.traverse((mesh) => {
      if (!mesh.isMesh) return;
      const mat = Array.isArray(mesh.material) ? mesh.material[0] : mesh.material;
      const n = (mat.name + mesh.name).toLowerCase();
      const leafy = mat.alphaTest > 0 || mat.transparent || /twig|leaf|leaves|grass|fern|flower|dandelion|reed/.test(n);
      const material = leafy ? prepFoliageMaterial(mat, SWAY[kind] || SWAY.default) : mat;
      if (leafy) leafBox.expandByObject(mesh);
      const im = new THREE.InstancedMesh(mesh.geometry, material, list.length);
      im.count = 0;
      im.frustumCulled = false;
      im.castShadow = opts.shadow !== false;
      im.receiveShadow = true;
      im.userData.local = mesh.matrixWorld.clone();
      if (DETAIL.has(kind)) im.layers.set(DETAIL_LAYER);
      group.add(im);
      this.meshes.push(im);
    });
    const info = (await impostors())[kind];
    if (info) {
      const tex = loadTex(info.texture, { repeat: false, aniso: 4 });
      tex.wrapS = tex.wrapT = THREE.ClampToEdgeWrapping;
      const geo = new THREE.PlaneGeometry(1, 1).translate(0, 0.5, 0);
      const bottom = (bbox.max.y - info.height) / 2;
      this.imp = new THREE.InstancedMesh(geo, impostorMaterial(info, tex, bottom), list.length);
      this.imp.count = 0;
      this.imp.frustumCulled = false;
      group.add(this.imp);
    }
    // world matrices for every placement
    const p = new THREE.Vector3(), q = new THREE.Quaternion(), s = new THREE.Vector3(), up = new THREE.Vector3(0, 1, 0);
    this.mats = list.map((t) => {
      p.set(t[0], t[1] - (opts.sink ?? 0.1) * t[4], t[2]);
      q.setFromAxisAngle(up, t[3]);
      s.setScalar(t[4]);
      return new THREE.Matrix4().compose(p, q, s);
    });
    if (treeIndex && opts.collide) {
      const lb = leafBox.isEmpty() ? bbox : leafBox;
      const c = lb.getCenter(new THREE.Vector3()), sz = lb.getSize(new THREE.Vector3());
      for (const t of list) {
        treeIndex.add({
          x: t[0], z: t[2], y: t[1], trunkR: Math.max(0.15, 0.022 * bbox.max.y) * t[4], trunkH: lb.min.y * t[4],
          cy: t[1] + c.y * t[4], rx: Math.max(sz.x, sz.z) * 0.4 * t[4], ry: sz.y * 0.48 * t[4],
        });
      }
    }
    this.ready = true;
  }

  // split placements between full meshes (near) and impostors (far)
  update(cam) {
    if (!this.ready) return;
    const r2 = this.near * this.near;
    const m4 = new THREE.Matrix4();
    let n = 0, f = 0;
    for (let i = 0; i < this.list.length; i++) {
      const t = this.list[i];
      const dx = t[0] - cam.x, dz = t[2] - cam.z;
      if (dx * dx + dz * dz < r2) {
        for (const im of this.meshes) im.setMatrixAt(n, m4.multiplyMatrices(this.mats[i], im.userData.local));
        n++;
      } else if (this.imp) {
        this.imp.setMatrixAt(f++, this.mats[i]);
      }
    }
    for (const im of this.meshes) { im.count = n; im.instanceMatrix.needsUpdate = true; }
    if (this.imp) { this.imp.count = f; this.imp.instanceMatrix.needsUpdate = true; }
  }
}

export function updateScenery(h, camPos, force = false) {
  if (!h?.sets) return;
  if (!force && h.lastLod && h.lastLod.distanceToSquared(camPos) < 4) return;
  h.lastLod = camPos.clone();
  for (const s of h.sets) s.update(camPos);
}

// ---------------------------------------------------------------- props

function labelTexture(text) {
  const c = document.createElement('canvas');
  c.width = 128; c.height = 128;
  const g = c.getContext('2d');
  g.fillStyle = '#f2efe6'; g.fillRect(0, 0, 128, 128);
  g.fillStyle = '#1d3b24'; g.font = 'bold 64px Georgia, serif'; g.textAlign = 'center'; g.textBaseline = 'middle';
  g.fillText(text, 64, 68);
  const t = new THREE.CanvasTexture(c);
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

async function placeProps(hole, group) {
  for (const pr of hole.props) {
    const g = await loadGLTF(pr.model);
    const o = g.scene.clone(true);
    o.position.set(...pr.pos);
    o.rotation.y = pr.rot;
    o.scale.setScalar(pr.scale || 1);
    o.traverse((m) => {
      if (!m.isMesh) return;
      m.castShadow = true;
      m.receiveShadow = true;
      if (pr.tint && m.material) {
        m.material = m.material.clone();
        if (m.material.name.includes('tee_marker') && !m.material.name.includes('ring')) m.material.color.set(pr.tint);
      }
    });
    if (pr.label) {
      for (const side of [1, -1]) {
        const plate = new THREE.Mesh(new THREE.PlaneGeometry(0.1, 0.1),
          new THREE.MeshStandardMaterial({ map: labelTexture(pr.label), roughness: 0.6 }));
        plate.position.set(0, 0.72, 0.0565 * side);
        if (side < 0) plate.rotation.y = Math.PI;
        o.add(plate);
      }
    }
    group.add(o);
  }
}

// ---------------------------------------------------------------- hole

export async function buildHole(hole, { scene, sun, onProgress, quality = 'high' }) {
  const group = new THREE.Group();
  group.name = `hole${hole.number}`;
  const terrain = new Terrain(hole);
  const trees = new TreeIndex();

  const splat = await new Promise((res) => texLoader.load(hole.splat, (t) => {
    t.colorSpace = THREE.NoColorSpace;
    t.wrapS = t.wrapT = THREE.ClampToEdgeWrapping;
    t.generateMipmaps = true;
    t.anisotropy = 8;
    res(t);
  }));
  const tg = await new Promise((res, rej) => gltfLoader.load(hole.terrain, res, undefined, rej));
  const terrainMat = terrainMaterial(hole, splat);
  tg.scene.traverse((o) => {
    if (o.isMesh) {
      o.material = terrainMat;
      o.receiveShadow = true;
      o.castShadow = false;
    }
  });
  group.add(tg.scene);
  onProgress?.();

  // far ground and hills so the edge of the hole is never visible
  const b = hole.bounds;
  const cx = (b.x0 + b.x1) / 2, cz = -(b.y0 + b.y1) / 2;
  const skirtGeo = new THREE.RingGeometry(10, 2600, 96, 8);
  skirtGeo.rotateX(-Math.PI / 2);
  const pos = skirtGeo.attributes.position;
  const minH = Math.min(...terrain.h) - 1.5;
  const halfW = (b.x1 - b.x0) / 2, halfL = (b.y1 - b.y0) / 2;
  for (let i = 0; i < pos.count; i++) {
    const x = pos.getX(i), z = pos.getZ(i);
    const inside = Math.max(Math.abs(x) / (halfW - 2), Math.abs(z) / (halfL - 2));
    const r = Math.hypot(x, z);
    const ang = Math.atan2(z, x);
    const hill = r > 450 ? Math.min(1, (r - 450) / 1500) ** 2 * (3 + 2 * Math.sin(ang * 5 + 1.3)) : 0;
    pos.setY(i, inside < 1 ? minH - 6 : minH + hill);
  }
  skirtGeo.computeVertexNormals();
  const skirt = new THREE.Mesh(skirtGeo, new THREE.MeshStandardMaterial({
    color: 0x2a4220, roughness: 1, map: loadTex('assets/textures/turf_rough_color.jpg'),
  }));
  skirt.material.map = skirt.material.map.clone();
  skirt.material.map.repeat.set(400, 400);
  skirt.material.map.needsUpdate = true;
  skirt.position.set(cx, 0, cz);
  skirt.receiveShadow = true;
  group.add(skirt);

  // water
  if (hole.water_level !== null && hole.water?.length) {
    const wn = loadTex('assets/textures/water_normal.jpg', { srgb: false });
    for (const w of hole.water) {
      const r = Math.max(...w.r) * 2.6;
      const water = new Water(new THREE.PlaneGeometry(r * 2, r * 2), {
        textureWidth: quality === 'high' ? 1024 : 512, textureHeight: quality === 'high' ? 1024 : 512,
        waterNormals: wn, sunDirection: sun.position.clone().normalize(), sunColor: 0xfff2dd,
        waterColor: 0x1f4a48, distortionScale: 1.6, fog: true, alpha: 1.0,
      });
      water.material.uniforms.size.value = 4;
      water.rotation.x = -Math.PI / 2;
      water.position.set(w.c[0], hole.water_level, w.c[1]);
      water.userData.isWater = true;
      group.add(water);
    }
  }

  // scenery (Poly Haven photoscans processed in Blender), with distance LOD
  const collide = new Set(['tree_oak_a', 'tree_oak_b', 'tree_pine_a', 'tree_pine_b', 'tree_birch_a']);
  const sets = Object.entries(hole.scenery).filter(([, l]) => l.length).map(([kind, list]) => new ScatterSet(kind, list, group, {
    collide: collide.has(kind),
    shadow: !['grass_tuft', 'flowers'].includes(kind),
    sink: kind === 'grass_tuft' || kind === 'flowers' ? 0.0 : kind.startsWith('rock') ? 0.25 : 0.05,
  }));
  await Promise.all(sets.map((s) => s.build(trees).then(() => onProgress?.())));

  await placeProps(hole, group);

  // flagstick and cup at the pin
  const pin = new THREE.Vector3(...hole.pin);
  const cup = (await loadGLTF('cup')).scene.clone(true);
  cup.position.copy(pin);
  group.add(cup);
  const flag = (await loadGLTF('flagstick')).scene.clone(true);
  flag.position.copy(pin).y -= 0.06;
  flag.traverse((o) => {
    if (!o.isMesh) return;
    o.castShadow = true;
    if (o.name.includes('Flag')) {
      o.material = o.material.clone();
      o.material.side = THREE.DoubleSide;
      addSway(o.material, { flag: true });
    }
  });
  group.add(flag);
  onProgress?.();

  scene.add(group);
  return { group, terrain, trees, pin, flag, cup, terrainMat, sets, splat };
}

export function disposeHole(h, scene) {
  scene.remove(h.group);
  h.group.traverse((o) => {
    if (o.isInstancedMesh) o.dispose();
    if (o.userData.isWater) { o.geometry.dispose(); o.material.dispose(); }
  });
}
