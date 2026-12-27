// GPU grass: instanced blades in a square that wraps around the camera, so blades stay put in the
// world. Height and colour come from the terrain heightfield and the Blender splat map.
import * as THREE from 'three';
import { shared } from './world.js';

const SIZE = 56;           // metres covered around the focus point
let COUNT = 160000;        // blades (fewer on phones)

function bladeGeometry() {
  // 4 segments, tapered; x in [-0.5, 0.5], y in [0, 1]
  const pos = [], uv = [], idx = [];
  const seg = 4;
  for (let i = 0; i <= seg; i++) {
    const t = i / seg;
    const w = 0.5 * (1 - t) ** 0.85;
    if (i < seg) {
      pos.push(-w, t, 0, w, t, 0);
      uv.push(0, t, 1, t);
    } else {
      pos.push(0, 1, 0);
      uv.push(0.5, 1);
    }
  }
  for (let i = 0; i < seg - 1; i++) {
    const a = i * 2;
    idx.push(a, a + 1, a + 3, a, a + 3, a + 2);
  }
  const a = (seg - 1) * 2;
  idx.push(a, a + 1, a + 2);
  const g = new THREE.InstancedBufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  g.setAttribute('uv', new THREE.Float32BufferAttribute(uv, 2));
  g.setIndex(idx);
  const offsets = new Float32Array(COUNT * 4);
  for (let i = 0; i < COUNT; i++) {
    offsets[i * 4] = Math.random() * SIZE;
    offsets[i * 4 + 1] = Math.random() * SIZE;
    offsets[i * 4 + 2] = Math.random();           // random
    offsets[i * 4 + 3] = Math.random() * Math.PI * 2; // facing
  }
  g.setAttribute('aOffset', new THREE.InstancedBufferAttribute(offsets, 4));
  g.instanceCount = COUNT;
  g.boundingSphere = new THREE.Sphere(new THREE.Vector3(), 1e5);
  return g;
}

export class Grass {
  constructor(scene, count = COUNT) {
    COUNT = count;
    this.scene = scene;
    this.focus = { value: new THREE.Vector2() };
    this.uniforms = {
      uFocus: this.focus,
      uSize: { value: SIZE },
      uTime: shared.time,
      uWind: shared.wind,
      tHeight: { value: null },
      tSplat: { value: null },
      tRough: { value: null },
      tFair: { value: null },
      uGrid: { value: new THREE.Vector4() },
      uBounds: { value: new THREE.Vector4() },
      uWater: { value: -1e4 },
      uCam: { value: new THREE.Vector3() },
    };
    const m = new THREE.MeshStandardMaterial({ side: THREE.DoubleSide, roughness: 0.92, metalness: 0, envMapIntensity: 0.6 });
    m.onBeforeCompile = (sh) => {
      Object.assign(sh.uniforms, this.uniforms);
      sh.vertexShader = /* glsl */`
        attribute vec4 aOffset;
        uniform vec2 uFocus, uWind;
        uniform float uSize, uTime, uWater;
        uniform sampler2D tHeight, tSplat, tRough, tFair;
        uniform vec4 uGrid, uBounds;
        uniform vec3 uCam;
        varying vec3 vGrassCol;
        varying float vTip;
        float hgt(vec2 bxy) { // blender xy -> height, manual bilinear over the float heightfield
          vec2 f = (bxy - uGrid.xy) / uGrid.z;
          ivec2 n = ivec2(uGrid.w, textureSize(tHeight, 0).y);
          n = textureSize(tHeight, 0);
          ivec2 i = clamp(ivec2(floor(f)), ivec2(0), n - 2);
          vec2 t = clamp(f - vec2(i), 0.0, 1.0);
          float a = texelFetch(tHeight, i, 0).r, b = texelFetch(tHeight, i + ivec2(1, 0), 0).r;
          float c = texelFetch(tHeight, i + ivec2(0, 1), 0).r, d = texelFetch(tHeight, i + ivec2(1, 1), 0).r;
          return mix(mix(a, b, t.x), mix(c, d, t.x), t.y);
        }
      ` + sh.vertexShader
        .replace('#include <beginnormal_vertex>', `
          vec2 wrapped = aOffset.xy + floor((uFocus - aOffset.xy) / uSize + 0.5) * uSize; // world xz
          vec2 bxy = vec2(wrapped.x, -wrapped.y);
          vec2 suv = (bxy - uBounds.xy) / (uBounds.zw - uBounds.xy);
          vec3 sw = texture2D(tSplat, suv).rgb;
          float ground = hgt(bxy);
          float rnd = aOffset.z;
          float dist = length(vec3(wrapped.x, ground, wrapped.y) - uCam);
          // height by surface: rough tall, fairway short, none on green/sand/water
          float h = mix(mix(0.06 + 0.06 * rnd, 0.018 + 0.01 * rnd, sw.r), 0.0, max(sw.g, sw.b));
          h *= step(uWater + 0.05, ground);
          h *= 1.0 - smoothstep(uSize * 0.32, uSize * 0.48, dist); // fade out at the edge
          float wid = mix(0.011, 0.006, sw.r) * (0.7 + 0.6 * rnd) * smoothstep(0.0, 0.01, h);
          float ang = aOffset.w;
          vec3 objectNormal = normalize(vec3(sin(ang) * 0.3, 1.0, cos(ang) * 0.3));
          vTip = position.y;
          vec3 fc = texture2D(tFair, bxy / 1.25).rgb;
          // rough blades take the colour of the turf they grow from (same tint as the terrain shader), darker
          // at the root where they meet the ground and lit at the tip, so they read as grass, not specks
          vec3 tr = texture2D(tRough, bxy / 1.7).rgb;
          tr = mix(tr, vec3(dot(tr, vec3(0.333))), 0.3) * vec3(0.41, 0.56, 0.22);
          vec3 rc = tr * mix(0.78, 1.25 + 0.25 * rnd, position.y);
          rc = mix(rc, rc * vec3(1.12, 1.05, 0.8), step(0.8, rnd) * position.y); // a few drier tips
          vGrassCol = mix(rc, fc * mix(0.55, 1.0, position.y), sw.r);
        `)
        .replace('#include <begin_vertex>', `
          float c = cos(ang), s = sin(ang);
          vec3 transformed = vec3(position.x * wid * c, position.y * h, position.x * wid * s);
          // bend: lean plus wind gust travelling across the course
          float gust = sin(uTime * 1.6 + wrapped.x * 0.35 + wrapped.y * 0.22) * 0.5 + 0.5;
          vec2 lean = vec2(cos(ang * 1.7), sin(ang * 1.3)) * 0.35 + uWind * (0.8 + 1.6 * gust);
          float bend = position.y * position.y;
          transformed.xz += lean * bend * h * 0.9;
          transformed.y -= bend * h * 0.18 * length(lean);
          transformed += vec3(wrapped.x, ground - 0.01, wrapped.y);
        `);
      sh.fragmentShader = 'varying vec3 vGrassCol;\nvarying float vTip;\n' + sh.fragmentShader
        .replace('#include <color_fragment>', '#include <color_fragment>\n diffuseColor.rgb *= vGrassCol;')
        // both sides of a blade are lit as if facing up (the default flips back faces to face down = black)
        .replace('#include <normal_fragment_begin>', `
          float faceDirection = 1.0;
          vec3 normal = normalize(vNormal);
          vec3 nonPerturbedNormal = normal;`);
    };
    this.mesh = new THREE.Mesh(bladeGeometry(), m);
    this.mesh.frustumCulled = false;
    this.mesh.receiveShadow = true;
    this.mesh.castShadow = false;
    this.mesh.layers.set(1); // not drawn into water reflections
    scene.add(this.mesh);
  }

  setHole(hole, terrain, splat, roughTex, fairTex) {
    const g = terrain.g;
    const tex = new THREE.DataTexture(terrain.h, g.nx, g.ny, THREE.RedFormat, THREE.FloatType);
    tex.minFilter = tex.magFilter = THREE.NearestFilter;
    tex.needsUpdate = true;
    this.uniforms.tHeight.value?.dispose?.();
    this.uniforms.tHeight.value = tex;
    // texel centres: uv = (bxy - x0 + cell/2) / (n * cell)
    this.uniforms.uGrid.value.set(g.x0, g.y0, g.cell, g.nx);
    const b = hole.bounds;
    this.uniforms.uBounds.value.set(b.x0, b.y0, b.x1, b.y1);
    this.uniforms.tSplat.value = splat;
    this.uniforms.tRough.value = roughTex;
    this.uniforms.tFair.value = fairTex;
    this.uniforms.uWater.value = hole.water_level ?? -1e4;
  }

  update(focus, camera) {
    this.focus.value.set(focus.x, focus.z);
    this.uniforms.uCam.value.copy(camera.position);
  }
}
