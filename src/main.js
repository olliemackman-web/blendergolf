// Renderer, photographed HDRI sky + matching sun, post-processing, then the game loop.
import * as THREE from 'three';
import { RGBELoader } from 'three/addons/loaders/RGBELoader.js';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { ShaderPass } from 'three/addons/postprocessing/ShaderPass.js';
import { N8AOPass } from 'n8ao';
import { Game } from './game.js';

const params = new URLSearchParams(location.search);
const quality = params.get('quality') || (matchMedia('(pointer: coarse)').matches ? 'low' : 'high');
const high = quality === 'high';

const renderer = new THREE.WebGLRenderer({ antialias: false, powerPreference: 'high-performance', stencil: false });
renderer.setPixelRatio(Math.min(devicePixelRatio, high ? 1.5 : 1.25));
renderer.setSize(innerWidth, innerHeight);
renderer.toneMapping = THREE.AgXToneMapping;   // filmic curve that keeps greens natural instead of neon
renderer.toneMappingExposure = 1.05;
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.shadowMap.enabled = true;
renderer.shadowMap.type = THREE.PCFSoftShadowMap;
document.getElementById('app').appendChild(renderer.domElement);

const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(42, innerWidth / innerHeight, 0.03, 5000);
camera.layers.enable(1); // detail layer: grass and small plants

// sun: aimed at the sun in the photographed sky (blender/sky.py measured it)
const skyMeta = await (await fetch('assets/textures/sky.json')).json();
const phi = (skyMeta.u - 0.5) * Math.PI * 2;
const el = THREE.MathUtils.degToRad(skyMeta.elevation_deg);
const sunDir = new THREE.Vector3(Math.cos(el) * Math.cos(phi), Math.sin(el), Math.cos(el) * Math.sin(phi)).normalize();

const sun = new THREE.DirectionalLight(0xfff1dc, 4.2);
sun.castShadow = true;
const sm = high ? 4096 : 2048;
sun.shadow.mapSize.set(sm, sm);
const sc = sun.shadow.camera;
sc.left = -45; sc.right = 45; sc.top = 45; sc.bottom = -45; sc.near = 1; sc.far = 400;
sun.shadow.bias = -0.0002;
sun.shadow.normalBias = 0.025;
sun.shadow.radius = 3;
scene.add(sun, sun.target);

const hz = skyMeta.horizon;
// fog = the sky's own horizon colour (same intensity as the background) so distant ground melts into it
// aerial perspective: distance fades toward a slightly cooler, lighter horizon colour
const fogColor = new THREE.Color(hz[0], hz[1], hz[2]).multiplyScalar(0.9).lerp(new THREE.Color(0.62, 0.72, 0.85), 0.25);
scene.fog = new THREE.FogExp2(fogColor, 0.0016);

// post: AO -> bloom -> tonemap -> grade (MSAA on the composer target)
const composer = new EffectComposer(renderer, new THREE.WebGLRenderTarget(innerWidth, innerHeight, { type: THREE.HalfFloatType, samples: high ? 4 : 0 }));
composer.setPixelRatio(renderer.getPixelRatio());
composer.setSize(innerWidth, innerHeight);
const ao = new N8AOPass(scene, camera, innerWidth, innerHeight);
ao.configuration.aoRadius = 1.6;
ao.configuration.distanceFalloff = 0.6;
ao.configuration.intensity = 2.2;
ao.configuration.halfRes = !high;
ao.configuration.gammaCorrection = false;
ao.setQualityMode(high ? 'Medium' : 'Performance');
composer.addPass(ao);
const bloom = new UnrealBloomPass(new THREE.Vector2(innerWidth, innerHeight), 0.12, 0.6, 1.4);
composer.addPass(bloom);
composer.addPass(new OutputPass());
const grade = new ShaderPass({
  uniforms: { tDiffuse: { value: null }, uVig: { value: 0.32 } },
  vertexShader: 'varying vec2 vUv; void main(){ vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position,1.0); }',
  fragmentShader: `uniform sampler2D tDiffuse; uniform float uVig; varying vec2 vUv;
    void main(){
      vec4 c = texture2D(tDiffuse, vUv);
      vec3 col = c.rgb;
      float l = dot(col, vec3(0.2126, 0.7152, 0.0722));
      col = mix(vec3(l), col, 1.12);                       // a little more saturation
      col = col * col * (3.0 - 2.0 * col) * 0.25 + col * 0.75; // gentle S-curve
      vec2 d = vUv - 0.5;
      col *= 1.0 - uVig * dot(d, d) * 1.6;                  // vignette
      gl_FragColor = vec4(col, c.a);
    }`,
});
composer.addPass(grade);

const game = new Game({ renderer, scene, camera, sun, quality });
game.sunDir = sunDir;

// sky + image-based lighting from the same photographed HDRI
const pmrem = new THREE.PMREMGenerator(renderer);
const skyTex = await new RGBELoader().loadAsync('assets/textures/sky.hdr');
skyTex.mapping = THREE.EquirectangularReflectionMapping;
scene.background = skyTex;
scene.backgroundIntensity = 0.85;
scene.environment = pmrem.fromEquirectangular(skyTex).texture;
scene.environmentIntensity = 0.6;
game.skyTex = skyTex;

let loaded = 0;
const bar = document.getElementById('load-bar');
const onProgress = () => { loaded++; bar.style.width = `${Math.min(100, (loaded / 30) * 100)}%`; };

addEventListener('resize', () => {
  camera.aspect = innerWidth / innerHeight;
  camera.updateProjectionMatrix();
  renderer.setSize(innerWidth, innerHeight);
  composer.setSize(innerWidth, innerHeight);
});

// dynamic resolution: phones drop render scale when the frame rate sags (heat, older chips), and
// recover it when there is headroom. Never above the starting ratio.
const maxRatio = renderer.getPixelRatio();
let slow = 0, fast = 0;
function adaptResolution(fps) {
  if (game.state === 'loading') return;
  slow = fps < 38 ? slow + 1 : 0;
  fast = fps > 56 ? fast + 1 : 0;
  let r = renderer.getPixelRatio();
  if (slow >= 2 && r > 0.6) { r = Math.max(0.6, r - 0.1); slow = 0; }
  else if (fast >= 4 && r < maxRatio) { r = Math.min(maxRatio, r + 0.1); fast = 0; }
  else return;
  renderer.setPixelRatio(r);
  composer.setPixelRatio(r);
  renderer.setSize(innerWidth, innerHeight);
  composer.setSize(innerWidth, innerHeight);
}

const clock = new THREE.Clock();
let fpsT = 0, frames = 0;
renderer.setAnimationLoop(() => {
  const dt = Math.min(clock.getDelta(), 0.1);
  if (game.state !== 'loading') game.update(dt);
  composer.render(dt);
  frames++; fpsT += dt;
  if (fpsT > 1) {
    document.getElementById('fps').textContent = `${frames} fps`;
    adaptResolution(frames / fpsT);
    frames = 0; fpsT = 0;
  }
});

game.init(onProgress).catch((e) => {
  console.error(e);
  document.getElementById('load-text').textContent = `Failed to load: ${e.message}`;
});
window.game = game;
window.post = { composer, ao, bloom, grade };
