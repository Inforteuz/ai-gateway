// The 3D studio of the motion renderer (docker/motion/render.py serves it as https://studio.local/studio.js).
//
// A model that writes a three.js page alone gets flat colours, ball trees and jagged edges: light, sky, materials
// and grading are long code it does not write for one clip (2026-12-26, owner: "bunaqa sifatsiz ... qilmasdan").
// They are here: an image-based sky, soft sun shadows, ambient occlusion, depth of field, bloom and film grading,
// plus fur, grass, trees, rocks and ground. The page makes its characters and moves them.
// Everything is drawn by the processor (no GPU), so each effect is chosen for what it costs there.
import * as THREE from "https://studio.local/three.module.min.js";
import { RoundedBoxGeometry } from "https://studio.local/RoundedBoxGeometry.js";
import { mergeGeometries } from "https://studio.local/BufferGeometryUtils.js";
import { journey } from "https://studio.local/gait.js";
import { actors } from "https://studio.local/actors.js";
import { audit } from "https://studio.local/audit.js";

export { THREE, RoundedBoxGeometry, mergeGeometries };

const C = (c) => new THREE.Color(c);
const V = (a) => (a && a.isVector3 ? a.clone() : new THREE.Vector3(...(a || [0, 0, 0])));
let seed = 7;
const TAU = Math.PI * 2;
export const rnd = (a = 1, b) => { seed = (seed * 16807) % 2147483647; const r = seed / 2147483647; return b === undefined ? r * a : a + r * (b - a); };
export const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x));
export const ease = (x) => { x = clamp(x); return x * x * (3 - 2 * x); };
/** 0 before `a`, 1 after `b`, smooth between. */
export const ramp = (t, a, b) => ease((t - a) / (b - a || 1e-6));

const NOISE = `
float hash(vec2 p){ p=fract(p*vec2(123.34,456.21)); p+=dot(p,p+45.32); return fract(p.x*p.y); }
float vnoise(vec2 p){ vec2 i=floor(p),f=fract(p); f=f*f*(3.-2.*f);
  return mix(mix(hash(i),hash(i+vec2(1,0)),f.x),mix(hash(i+vec2(0,1)),hash(i+vec2(1,1)),f.x),f.y); }
float fbm(vec2 p){ float a=.5,s=0.; for(int i=0;i<6;i++){ s+=a*vnoise(p); p=mat2(1.6,1.2,-1.2,1.6)*p+7.1; a*=.5; } return s; }`;

// top / horizon of the sky, colour and height of the sun, its strength, light of the sky, clouds, exposure
const LOOKS = {
  day: { top: "#2f6fc4", horizon: "#bcd9ee", sun: "#fff1dc", at: [0.55, 0.62, 0.45], power: 4.2, sky: 0.9, clouds: 0.55, exposure: 0.95, haze: 0.010 },
  sunrise: { top: "#4a78b8", horizon: "#ffcf9e", sun: "#ffbe7d", at: [-0.62, 0.26, -0.55], power: 5.0, sky: 0.85, clouds: 0.5, exposure: 1.0, haze: 0.018 },
  golden: { top: "#5b86bd", horizon: "#efdcc4", sun: "#ffcb8c", at: [0.7, 0.36, 0.35], power: 6.0, sky: 0.72, clouds: 0.45, exposure: 0.98, haze: 0.014 },
  overcast: { top: "#9fb0bf", horizon: "#dfe5e8", sun: "#ffffff", at: [0.2, 0.9, 0.35], power: 1.4, sky: 1.25, clouds: 0.95, exposure: 1.0, haze: 0.022 },
  night: { top: "#070d22", horizon: "#22345e", sun: "#a9c4ff", at: [-0.4, 0.6, 0.45], power: 1.3, sky: 0.55, clouds: 0.3, exposure: 1.35, haze: 0.020, stars: 1 },
  studio: { top: "#d9dce2", horizon: "#f3f4f6", sun: "#fff6ea", at: [0.55, 0.85, 0.6], power: 3.0, sky: 0.85, clouds: 0, exposure: 0.92, haze: 0 },
  "dark studio": { top: "#0b0c10", horizon: "#16181f", sun: "#fff1e0", at: [0.6, 0.8, 0.5], power: 4.5, sky: 0.7, clouds: 0, exposure: 1.0, haze: 0 },
};

class Quad {
  constructor(renderer) {
    this.r = renderer;
    this.cam = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
    this.mesh = new THREE.Mesh(new THREE.PlaneGeometry(2, 2));
    this.mesh.frustumCulled = false;
    this.scene = new THREE.Scene().add(this.mesh);
  }
  static mat(fragmentShader, uniforms) {
    return new THREE.ShaderMaterial({ fragmentShader, uniforms, depthTest: false, depthWrite: false, toneMapped: false,
      vertexShader: "varying vec2 vUv; void main(){ vUv=uv; gl_Position=vec4(position.xy,0.,1.); }" });
  }
  draw(material, target) {
    this.mesh.material = material;
    this.r.setRenderTarget(target);
    this.r.render(this.scene, this.cam);
  }
}
const target = (w, h, o = {}) => new THREE.WebGLRenderTarget(Math.max(1, w | 0), Math.max(1, h | 0), { type: THREE.HalfFloatType, depthBuffer: false, ...o });

/** A grey tiling noise picture: roughness and bump for plain materials. */
function noiseTexture(size, freq, contrast, stretch = 1, low = 0) {
  const g = [], n = Math.max(2, freq | 0);
  const lattice = (k) => { const m = n * k, a = new Float32Array(m * m); for (let i = 0; i < a.length; i++) a[i] = rnd(); return [m, a]; };
  for (const k of [1, 2, 4, 8]) g.push(lattice(k));
  const data = new Uint8Array(size * size * 4);
  for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
    let s = 0, a = 0.5;
    for (const [m, l] of g) {
      const u = (x / size) * m, v = (y / size) * m / stretch, i = Math.floor(u), j = Math.floor(v), f = ease(u - i), h = ease(v - j);
      const at = (p, q) => l[((q % m + m) % m) * m + (p % m)];
      s += a * ((at(i, j) * (1 - f) + at(i + 1, j) * f) * (1 - h) + (at(i, j + 1) * (1 - f) + at(i + 1, j + 1) * f) * h);
      a *= 0.55;
    }
    const c = (low + (1 - low) * clamp((s / 1.05 - 0.5) * contrast + 0.5)) * 255, o = (y * size + x) * 4;
    data[o] = data[o + 1] = data[o + 2] = c; data[o + 3] = 255;
  }
  const t = new THREE.DataTexture(data, size, size);
  t.wrapS = t.wrapT = THREE.RepeatWrapping; t.magFilter = THREE.LinearFilter; t.minFilter = THREE.LinearMipmapLinearFilter;
  t.generateMipmaps = true; t.needsUpdate = true;
  return t;
}

const within = (v, from, to, other) => (v != null && Number.isFinite(Number(v)) ? clamp(Number(v), from, to) : other);

/** The look with the page's own light, kept within what still shows a picture. */
export function lightOf(options) {
  const base = LOOKS[options.look] || LOOKS.day, look = { ...base, ...options.light };
  const keep = (name, from, to) => { look[name] = within(look[name], from, to, base[name]); };
  // Haze is per metre: 0.3 hid a hero five metres away (2026-12-26). A larger number is read as a share of the thickest.
  if (look.haze > 0.045) look.haze = Math.min(1, look.haze) * 0.045;
  keep("haze", 0, 0.045); keep("power", 0, 12); keep("sky", 0, 3); keep("clouds", 0, 1); keep("exposure", 0.3, 2.5);
  look.indoor = !base.haze;
  if (look.indoor) look.haze = 0;
  if (!Array.isArray(look.at) || look.at.length !== 3 || !look.at.every(Number.isFinite) || !look.at.some(Boolean)) look.at = base.at;
  return look;
}

export async function studio(options = {}) {
  window.__studio = true; window.__studioStarted = false;
  const look = lightOf(options);
  // Two layers: characters and props are drawn in every pixel of the picture; the land and what grows on it at `ratio`
  // (the renderer sets a lower one when the scene is too slow for its time limit), and mostly out of focus anyway.
  const width = innerWidth, height = innerHeight, ratio = window.__studioRatio || options.ratio || 1;
  const W = Math.round(width * ratio), H = Math.round(height * ratio), FW = Math.max(W, Math.round(width * devicePixelRatio)), FH = Math.max(H, Math.round(height * devicePixelRatio));
  const LAND = 1, scenery = (...list) => { for (const o of list) o.traverse((x) => x.layers.set(LAND)); return list[0]; };
  const renderer = new THREE.WebGLRenderer({ antialias: false, powerPreference: "high-performance", preserveDrawingBuffer: true });
  renderer.setPixelRatio(devicePixelRatio);
  renderer.setSize(width, height);
  renderer.toneMapping = THREE.NoToneMapping;             // graded in the last pass
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  Object.assign(renderer.domElement.style, { position: "fixed", inset: 0, width: "100vw", height: "100vh", zIndex: 0 });
  document.documentElement.style.cssText += ";margin:0;background:#000";
  document.body.style.cssText += ";margin:0;overflow:hidden";
  document.body.prepend(renderer.domElement);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(within(options.fov, 10, 90, 32), width / height, 0.1, 400);
  camera.position.set(0, 1.6, 8);
  const quad = new Quad(renderer);
  const sunDir = V(look.at).normalize();
  const time = { value: 0 };
  const sunX = new THREE.Vector3(0, 1, 0).cross(sunDir).normalize(), sunY = sunDir.clone().cross(sunX);
  const indoor = look.indoor;

  // --- sky: drawn once into a panorama, then used as background and as the light of the whole scene
  const skyMat = Quad.mat(`varying vec2 vUv; uniform vec3 top,horizon,sun,sunDir; uniform float clouds,stars,disc,indoor; ${NOISE}
    void main(){
      float a=(vUv.x-.5)*6.2831853, e=(vUv.y-.5)*3.14159265; vec3 d=vec3(cos(a)*cos(e),sin(e),sin(a)*cos(e));
      float h=max(d.y,0.), s=max(dot(d,sunDir),0.);
      vec3 c=mix(horizon,top,1.-exp(-h*3.6));
      if(indoor>.5){
        // soft boxes: a big one at the sun, a long one behind, a weak fill
        vec3 q=d-sunDir*dot(d,sunDir); c+=sun*3.*smoothstep(.36,.30,max(abs(q.x)+.0,abs(q.y)))*step(0.,dot(d,sunDir))*disc;
        c+=vec3(.75,.85,1.)*1.6*smoothstep(.10,.06,abs(d.y-.45))*smoothstep(.55,.75,-d.z)*disc;
        c*=mix(.55,1.,smoothstep(-.6,.4,d.y));
      } else {
        c+=sun*(pow(s,5.)*.22+pow(s,48.)*.55);
        if(clouds>.01&&d.y>.0){
          vec2 p=d.xz/(d.y+.16)*1.15; float n=fbm(p+3.), cover=1.-clouds*.62;
          float m=smoothstep(cover,cover+.28,n+.12)*smoothstep(.0,.16,d.y);
          float lit=clamp(.62+(n-fbm(p+3.+normalize(sunDir.xz+1e-4)*.16))*3.2,0.,1.);
          vec3 cloud=mix(mix(top,horizon,.62)*.86,mix(vec3(1.),sun,.45)*1.12,lit); c=mix(c,cloud+sun*pow(s,8.)*.3,m*.92);
        }
        if(stars>.5){ vec2 g=vec2(a,e)*90.; vec2 k=floor(g); float r=hash(k); c+=vec3(.9,.95,1.)*step(.985,r)*smoothstep(.35,.0,length(fract(g)-.5))*(.4+r)*smoothstep(.02,.3,d.y); }
        c+=sun*disc*smoothstep(.99955,.9998,s)*18.;
        c=mix(c,horizon*mix(vec3(.55),vec3(.40,.46,.30),.6),smoothstep(.0,-.12,d.y));
      }
      gl_FragColor=vec4(c,1.); }`,
    { top: { value: C(look.top) }, horizon: { value: C(look.horizon) }, sun: { value: C(look.sun) }, sunDir: { value: sunDir },
      clouds: { value: look.clouds }, stars: { value: look.stars || 0 }, disc: { value: 1 }, indoor: { value: indoor ? 1 : 0 } });
  const panorama = (w, disc) => {
    const t = target(w, w / 2, { wrapS: THREE.RepeatWrapping });
    skyMat.uniforms.disc.value = disc;
    quad.draw(skyMat, t);
    t.texture.mapping = THREE.EquirectangularReflectionMapping;
    return t.texture;
  };
  const pmrem = new THREE.PMREMGenerator(renderer);
  scene.environment = pmrem.fromEquirectangular(panorama(1024, indoor ? 1 : 0)).texture;
  scene.environmentIntensity = look.sky;
  if (indoor) {
    scene.background = C(look.horizon);
    scene.fog = new THREE.Fog(look.horizon, 9, 24);        // the floor runs into the backdrop without a line
  } else {
    scene.background = panorama(4096, 1);
    scene.fog = new THREE.FogExp2(C(look.horizon).lerp(C(look.top), 0.18), look.haze);
  }
  renderer.setRenderTarget(null);

  const sun = new THREE.DirectionalLight(look.sun, look.power);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  sun.shadow.radius = 5;
  sun.shadow.bias = -0.0004;
  sun.shadow.normalBias = 0.025;
  const rim = new THREE.DirectionalLight(C(look.sun).lerp(C("#fff"), 0.4), look.power * 0.28);
  scene.add(sun, sun.target, rim, rim.target);
  // Both layers cast shadows, whichever of them is being drawn
  const castShadows = renderer.shadowMap.render;
  renderer.shadowMap.render = function (lights, world, eye) { const kept = eye.layers.mask; eye.layers.enableAll(); castShadows.call(this, lights, world, eye); eye.layers.mask = kept; };
  const reach = options.reach || 14;                      // metres around the target that get sun shadows
  Object.assign(sun.shadow.camera, { left: -reach, right: reach, top: reach, bottom: -reach, near: 1, far: 120 });

  // --- materials
  const grain = noiseTexture(256, 8, 1.3), bark = noiseTexture(256, 6, 1.8, 5), barkTint = noiseTexture(256, 6, 1.6, 5, 0.45), stain = noiseTexture(256, 5, 1.3, 1, 0.5);
  const physical = (o) => new THREE.MeshPhysicalMaterial({ roughness: 0.5, ...o });
  const mat = {
    plastic: (color, o) => physical({ color, roughness: 0.34, clearcoat: 0.6, clearcoatRoughness: 0.18, roughnessMap: grain, ...o }),
    paint: (color, o) => physical({ color, roughness: 0.42, metalness: 0.25, clearcoat: 1, clearcoatRoughness: 0.05, ...o }),
    metal: (color = "#b9bec6", o) => physical({ color, metalness: 1, roughness: 0.3, roughnessMap: grain, ...o }),
    rubber: (color = "#22252a", o) => physical({ color, roughness: 0.85, bumpMap: grain, bumpScale: 0.6, ...o }),
    cloth: (color, o) => physical({ color, roughness: 0.95, sheen: 1, sheenRoughness: 0.5, sheenColor: C(color).lerp(C("#fff"), 0.4), bumpMap: grain, bumpScale: 1.2, ...o }),
    skin: (color = "#e3a98a", o) => physical({ color, roughness: 0.52, sheen: 0.6, sheenColor: C("#ff8a70"), sheenRoughness: 0.4, bumpMap: grain, bumpScale: 0.25, ...o }),
    glass: (color = "#ffffff", o) => physical({ color, roughness: 0.04, metalness: 0, transparent: true, opacity: 0.28, clearcoat: 1, clearcoatRoughness: 0.02, envMapIntensity: 1.8, ...o }),
    screen: (color = "#0a0d12", o) => physical({ color, roughness: 0.12, clearcoat: 1, clearcoatRoughness: 0.03, ...o }),
    glow: (color, power = 4) => new THREE.MeshStandardMaterial({ color: "#000", emissive: color, emissiveIntensity: power }),
    wood: (color = "#8a5a34", o) => physical({ color, roughness: 0.8, bumpMap: bark, bumpScale: 3, map: barkTint, ...o }),
    stone: (color = "#8d8a84", o) => physical({ color, roughness: 0.92, bumpMap: grain, bumpScale: 3, map: stain, ...o }),
  };

  /** Painted metal that has been used: lighter and duller in patches, not one flat colour. */
  const worn = (color, o) => { const m = physical({ color, roughness: 0.40, metalness: 0.12, clearcoat: 0.55, clearcoatRoughness: 0.22, ...o });
    m.onBeforeCompile = (s) => { s.uniforms.uGrain = { value: grain };
      s.vertexShader = s.vertexShader.replace("#include <common>", "#include <common>\nvarying vec3 vRest,vRestN;").replace("#include <begin_vertex>", "#include <begin_vertex>\nvRest=position; vRestN=normal;");
      s.fragmentShader = s.fragmentShader.replace("#include <common>", `#include <common>\nvarying vec3 vRest,vRestN; uniform sampler2D uGrain; float used(float k){ vec3 w=abs(vRestN); w/=w.x+w.y+w.z+1e-4; return texture2D(uGrain,vRest.zy*k).r*w.x+texture2D(uGrain,vRest.xz*k).r*w.y+texture2D(uGrain,vRest.xy*k).r*w.z; }`)
        .replace("#include <color_fragment>", `#include <color_fragment>\nfloat wear=used(1.1)*.6+used(6.)*.4; diffuseColor.rgb*=mix(.80,1.06,wear)*mix(vec3(1.,.95,.86),vec3(1.),smoothstep(.25,.6,wear)); diffuseColor.rgb*=1.-.35*smoothstep(.66,.74,used(9.))*smoothstep(.5,.62,used(1.7));`)
        .replace("#include <roughnessmap_fragment>", "#include <roughnessmap_fragment>\nroughnessFactor=clamp(roughnessFactor+(.55-wear)*.5,.12,1.);"); };
    return m; };
  /** A white rectangle with round corners on black: what shows of a glass or a sticker. */
  const rounded = (corner) => { const c = document.createElement("canvas"); c.width = 256; c.height = 160; const g = c.getContext("2d"); g.fillStyle = "#000"; g.fillRect(0, 0, 256, 160); g.fillStyle = "#fff"; g.beginPath(); g.roundRect(2, 2, 252, 156, 256 * corner); g.fill(); return new THREE.CanvasTexture(c); };

  const solid = (mesh, cast = true) => { mesh.castShadow = cast; mesh.receiveShadow = true; return mesh; };
  const add = (geometry, material, at, parent = scene) => {
    const m = solid(new THREE.Mesh(geometry, material));
    if (at) m.position.copy(V(at));
    parent.add(m);
    return m;
  };
  const sphere = (r, material, at, parent) => add(new THREE.SphereGeometry(r, 64, 48), material, at, parent);
  const capsule = (r, len, material, at, parent) => add(new THREE.CapsuleGeometry(r, len, 12, 32), material, at, parent);
  const box = (w, h, d, r, material, at, parent) => add(new RoundedBoxGeometry(w, h, d, 6, r), material, at, parent);

  /** An eye that looks along +z: white, coloured iris, pupil, wet highlight. */
  function eye(r, iris = "#3a7bd5", at, parent, animal = 0) {      // animal: the iris fills the eye, the pupil this share of it
    const c = document.createElement("canvas"); c.width = c.height = 512;
    const g = c.getContext("2d"), hex = "#" + C(iris).getHexString();
    g.fillStyle = "#f7f4ef"; g.fillRect(0, 0, 512, 512);
    const x = 128, y = 256;                               // u = .25 looks at +z on a three.js sphere
    const ring = (rad, style) => { g.fillStyle = style; g.beginPath(); g.ellipse(x, y, rad / 2, rad, 0, 0, 7); g.fill(); };
    const k = animal ? 1.62 : 1; ring(104 * k, "#1b1b20"); ring(97 * k, hex);
    g.save(); g.beginPath(); g.ellipse(x, y, 47 * k, 94 * k, 0, 0, 7); g.clip();
    for (let i = 0; i < 150; i++) { const a = rnd(6.283), l = rnd(50, 97) * k; g.strokeStyle = i % 2 ? "rgba(255,255,255,.17)" : "rgba(0,0,0,.2)"; g.lineWidth = 1.4; g.beginPath(); g.moveTo(x, y); g.lineTo(x + Math.cos(a) * l / 2, y + Math.sin(a) * l); g.stroke(); }
    g.restore(); ring(animal ? 97 * k * animal : 52, "#050507");
    const map = new THREE.CanvasTexture(c); map.colorSpace = THREE.SRGBColorSpace; map.anisotropy = 4;
    const e = sphere(r, physical({ map, roughness: 0.08, clearcoat: 1, clearcoatRoughness: 0.02 }), at, parent);
    const shine = new THREE.Mesh(new THREE.SphereGeometry(r * 0.13, 16, 12), new THREE.MeshBasicMaterial({ color: "#fff" }));
    shine.position.set(r * 0.3, r * 0.36, r * 0.87); e.add(shine);
    return e;
  }

  /** Grows fur on a mesh: shells over its surface. `length` is in the mesh's own units. */
  function fur(mesh, o = {}) {
    const { color = "#e8893a", tip = null, length = 0.16, density = 130, layers = 28, droop = 0.75 } = o;
    const base = C(color), end = tip ? C(tip) : base.clone().lerp(C("#fff"), 0.28);
    mesh.material = physical({ color: base.clone().multiplyScalar(0.42), roughness: 1 });
    const m = new THREE.MeshLambertMaterial();
    m.onBeforeCompile = (s) => {
      lit(s); Object.assign(s.uniforms, { uLen: { value: length }, uDen: { value: density }, uDroop: { value: droop }, uA: { value: base }, uB: { value: end }, uTime: time });
      s.vertexShader = s.vertexShader.replace("#include <common>", `#include <common>
        attribute float layer; uniform float uLen,uDroop,uTime; varying float vL; varying vec3 vP;`)
        .replace("#include <begin_vertex>", `vL=layer; vP=normalize(position); float wob=sin(uTime*2.2+position.x*5.+position.y*4.)*.10;
        vec3 transformed=position+normal*uLen*layer+vec3(wob,-uDroop,wob*.5)*uLen*layer*layer;`);
      s.fragmentShader = s.fragmentShader.replace("#include <common>", `#include <common>
        uniform float uDen; uniform vec3 uA,uB; varying float vL; varying vec3 vP;
        float h3(vec3 p){ p=fract(p*vec3(.1031,.1030,.0973)); p+=dot(p,p.yxz+33.33); return fract((p.x+p.y)*p.z); }`)
        .replace("#include <map_fragment>", `
        vec3 q=vP*uDen*.5; q+=2.2*sin(q.yzx*.21+1.7*sin(q.zxy*.13)); vec3 c=floor(q); float r=h3(c), d=length(fract(q)-.5+.28*(vec3(h3(c+7.),h3(c+13.),h3(c+19.))-.5));
        if(d>mix(.62,.10,vL)||vL>.45+.55*r) discard;
        diffuseColor.rgb=mix(uA*.38,mix(uA,uB,r*.7+vL*.3),smoothstep(0.,.75,vL))*(.93+.14*r)*(.9+.2*h3(floor(vP*9.)));`);
    };
    const g = new THREE.InstancedBufferGeometry();
    g.index = mesh.geometry.index; for (const k of ["position", "normal", "uv"]) if (mesh.geometry.attributes[k]) g.setAttribute(k, mesh.geometry.attributes[k]);
    g.setAttribute("layer", new THREE.InstancedBufferAttribute(Float32Array.from({ length: layers }, (_, i) => (i + 1) / layers), 1));
    g.instanceCount = layers;
    const shells = new THREE.Mesh(g, m); shells.frustumCulled = false; shells.receiveShadow = true;
    mesh.add(shells);
    return mesh;
  }

  // Thin and furry things cover most of the picture: a plain matt surface, with the sky's light added by hand
  // (the full material costs four times as much there)
  const ambient = { uUp: { value: C(look.top).lerp(C(look.horizon), 0.55).multiplyScalar(look.sky * 1.15) }, uDown: { value: C(look.horizon).multiply(C("#8a8060")).multiplyScalar(look.sky * 0.45) } };
  const lit = (s) => {
    Object.assign(s.uniforms, ambient);
    s.fragmentShader = s.fragmentShader.replace("#include <common>", "#include <common>\nuniform vec3 uUp,uDown;")
      .replace("#include <lights_fragment_end>", `#include <lights_fragment_end>
        reflectedLight.indirectDiffuse+=diffuseColor.rgb*mix(uDown,uUp,inverseTransformDirection(normal,viewMatrix).y*.5+.5);`);
  };
  /** Leaves, grass and anything thin that moves in the wind. */
  function foliage(material, sway) {
    material.customProgramCacheKey = () => `foliage ${sway}`;      // or everything sways like the first plant drawn
    material.onBeforeCompile = (s) => {
      s.uniforms.uTime = time; lit(s);
      s.vertexShader = s.vertexShader.replace("#include <common>", "#include <common>\nuniform float uTime;")
        .replace("#include <begin_vertex>", `vec3 transformed=position;
          #ifdef USE_INSTANCING
          vec3 at=instanceMatrix[3].xyz; float w=sin(uTime*1.7+at.x*.55+at.z*.4)+.45*sin(uTime*4.3+at.x*2.1+at.z*1.7);
          transformed.xz+=w*${sway};
          #endif`);
      s.fragmentShader = s.fragmentShader.replace("#include <normal_fragment_begin>", "#include <normal_fragment_begin>\nnormal=normalize(vNormal);");      // both sides of a blade are lit as one
      // light that comes through from behind, and no black side
      s.fragmentShader = s.fragmentShader.replace("#include <lights_fragment_begin>", `#include <lights_fragment_begin>
          #if NUM_DIR_LIGHTS > 0
          reflectedLight.directDiffuse+=directionalLights[0].color*diffuseColor.rgb*vec3(.9,1.,.45)*.22*pow(clamp(dot(-directionalLights[0].direction,geometryViewDir)*.5+.5,0.,1.),3.);
          #endif`);
    };
    return material;
  }

  const ground = { y: () => 0, kind: "" };
  // Prints: a picture of the ground from above (0.5 = untouched, darker = pressed down) that the land bends its light by
  const PRINT_PX = 2048, printCanvas = document.createElement("canvas"); printCanvas.width = printCanvas.height = 4;
  const print = { g: printCanvas.getContext("2d"), at: new THREE.Vector4(0, 0, 1, 0), map: new THREE.CanvasTexture(printCanvas) };
  print.map.flipY = false; print.map.generateMipmaps = false; print.map.minFilter = THREE.LinearFilter;
  const SOFT = { snow: 1, sand: 0.85, forest: 0.45, grass: 0.35 };       // how deep a foot goes in
  const standing = { value: 0 }, furs = [];
  const contacts = Array.from({ length: 24 }, () => new THREE.Vector4(0, 9, 0, 0));      // x, height, z, radius of what stands on the ground
  function openPrints(x0, z0, x1, z1) {                    // the ground the characters cross, at most 5 mm to 1 cm a pixel
    if (print.at.w) { const h = print.at.z / 2; x0 = Math.min(x0, print.at.x - h); x1 = Math.max(x1, print.at.x + h); z0 = Math.min(z0, print.at.y - h); z1 = Math.max(z1, print.at.y + h); }
    printCanvas.width = printCanvas.height = PRINT_PX; print.map.dispose(); print.map.needsUpdate = true;
    print.g.fillStyle = "rgb(128,128,128)"; print.g.fillRect(0, 0, PRINT_PX, PRINT_PX);
    print.at.set((x0 + x1) / 2, (z0 + z1) / 2, clamp(Math.max(x1 - x0, z1 - z0) + 3, 6, 26), SOFT[ground.kind] || 0);
  }
  const again = () => { for (const w of travellers) w.pressed = 0; };      // a new sheet of ground: the old prints go on it too
  function press(x, z, turn, w, l, paw) {
    const g = print.g, k = PRINT_PX / print.at.z, blob = (bx, bz, bw, bl) => {
      g.save(); g.translate((x - print.at.x) * k + PRINT_PX / 2, (z - print.at.y) * k + PRINT_PX / 2); g.rotate(-turn);
      g.translate(bx * k, bz * k); g.scale(bw * k * 0.78, bl * k * 0.78);
      const f = g.createRadialGradient(0, 0, 0, 0, 0, 1);
      f.addColorStop(0, "rgba(18,18,18,1)"); f.addColorStop(0.55, "rgba(26,26,26,1)"); f.addColorStop(0.70, "rgba(128,128,128,.9)"); f.addColorStop(0.80, "rgba(200,200,200,.75)"); f.addColorStop(1, "rgba(150,150,150,0)");
      g.fillStyle = f; g.beginPath(); g.arc(0, 0, 1, 0, 7); g.fill(); g.restore();
    };
    if (paw) { blob(0, -l * 0.12, w * 0.95, l * 0.8); for (const a of [-0.36, -0.12, 0.12, 0.36]) blob(a * w, l * (0.44 - Math.abs(a) * 0.35), w * 0.3, l * 0.3); }
    else { blob(0, l * 0.18, w, l * 0.72); blob(0, -l * 0.27, w * 0.86, l * 0.5); }
    print.map.needsUpdate = true;
  }
  /** The land: "grass" | "forest" | "sand" | "snow" | "asphalt" | "floor". Gentle hills far away, flat near 0. */
  function land(kind = "grass", o = {}) {
    const colors = { grass: ["#4c6b27", "#7d8f3d"], forest: ["#4a4327", "#6d7a35"], sand: ["#c9a56b", "#e3c48f"], snow: ["#dfe8f2", "#ffffff"], asphalt: ["#2b2d30", "#3d4044"], floor: [look.horizon, look.horizon] }[kind] || ["#4c6b27", "#7d8f3d"];
    ground.kind = kind; if (print.at.w) print.at.w = SOFT[kind] || 0;
    const flat = kind === "floor" || kind === "asphalt", rough = { snow: 0.55, sand: 0.7, forest: 0.9, grass: 0.8 }[kind] || 0, hill = o.hills ?? (flat ? 0 : 1);
    ground.y = (x, z) => hill * (Math.sin(x * 0.11 + 1) * Math.cos(z * 0.09) * 1.5 + Math.sin(x * 0.31) * Math.sin(z * 0.27) * 0.25) * ease((Math.hypot(x, z) - 5) / 22);
    const g = new THREE.PlaneGeometry(220, 220, flat ? 1 : 110, flat ? 1 : 110); g.rotateX(-Math.PI / 2);
    const p = g.attributes.position;
    for (let i = 0; i < p.count; i++) p.setY(i, ground.y(p.getX(i), p.getZ(i)));
    g.computeVertexNormals();
    const tones = { uA: { value: C(o.color || colors[0]) }, uB: { value: C(o.color2 || o.color || colors[1]) } }; ground.uniforms = tones; ground.own = !!o.color;
    const wet = flat, m = wet ? new THREE.MeshStandardMaterial({ roughness: kind === "floor" ? 0.38 : 0.7 }) : new THREE.MeshLambertMaterial();
    const path = o.path ? [C(o.path.color || { snow: "#c3cedb", sand: "#b8935a" }[kind] || "#b08d5e"), o.path.width || 1.6, o.path.bend ?? 0.6] : null;
    m.onBeforeCompile = (s) => {
      if (!wet) lit(s);
      Object.assign(s.uniforms, { uN: { value: grain }, uA: { value: C(o.color || colors[0]) }, uB: { value: C(o.color2 || o.color || colors[1]) }, uP: { value: path ? path[0] : C("#000") }, uW: { value: path ? path[1] : 0 }, uBend: { value: path ? path[2] : 0 }, uPrint: { value: print.map }, uPrintAt: { value: print.at }, uC: { value: contacts }, uCn: standing, uShine: { value: kind === "snow" ? look.power * 0.5 : 0 } });
      s.uniforms.uA = tones.uA; s.uniforms.uB = tones.uB;
      s.vertexShader = s.vertexShader.replace("#include <common>", "#include <common>\nvarying vec3 vW;").replace("#include <begin_vertex>", "#include <begin_vertex>\nvW=position;");
      s.fragmentShader = s.fragmentShader.replace("#include <common>", `#include <common>\nvarying vec3 vW; uniform vec3 uA,uB,uP; uniform float uW,uBend,uShine; uniform sampler2D uN,uPrint; uniform vec4 uPrintAt; uniform vec4 uC[24]; uniform int uCn;
        float hash(vec2 p){ p=fract(p*vec2(123.34,456.21)); p+=dot(p,p+45.32); return fract(p.x*p.y); }
        float printed(vec2 p){ vec2 u=(p-uPrintAt.xy)/uPrintAt.z+.5; return uPrintAt.w>0.&&u.x>0.&&u.y>0.&&u.x<1.&&u.y<1.?texture2D(uPrint,u).r-.502:0.; }
        float grit(vec2 p,float k){ p*=k; vec2 g=floor(p); float r=hash(g); vec2 q=fract(p)-.5-(vec2(hash(g+7.),hash(g+3.))-.5)*.55; q.x*=.75+.5*r; return smoothstep(.09+.17*r,.05+.10*r,length(q))*step(.45,r)*(r*1.6-.3); }
        float stones(vec2 p){ return grit(p,17.)+grit(p+3.7,41.)*.6; }
        float bumps(vec2 p){ return texture2D(uN,p*.11).r*.62+texture2D(uN,p.yx*.43).r*.26+texture2D(uN,p*1.9).r*.12; }`)
        .replace("#include <map_fragment>", `float n=texture2D(uN,vW.xz*.045).r*.6+texture2D(uN,vW.zx*.21).r*.4, f=texture2D(uN,vW.xz*1.3).r; vec3 c=mix(uA,uB,smoothstep(.3,.7,n))*(${kind === "snow" ? ".90+.2*f" : ".62+.76*f"});
          if(uW>0.){ float e=abs(vW.z-sin(vW.x*.22)*uBend)+(n-.5)*.7; float st=stones(vW.xz)*smoothstep(16.,5.,length(vViewPosition)), fine=texture2D(uN,vW.xz*5.).r; c=mix(uP*(.60+.75*f)*(.72+.56*n)*(.80+.40*fine)*(1.+st*.42),c,smoothstep(uW*.42,uW*.62,e)); }
          diffuseColor.rgb=${kind === "floor" ? "uA" : "c"};
          float pr=printed(vW.xz); diffuseColor.rgb*=mix(vec3(1.),${kind === "snow" ? "vec3(.46,.56,.76)" : "vec3(.52)"},clamp(-pr*2.6,0.,1.)*uPrintAt.w);
          float under=0.; for(int i=0;i<24;i++){ if(i>=uCn) break; vec2 q=(vW.xz-uC[i].xz)/uC[i].w; under+=exp(-dot(q,q)*1.4)*exp(-max(uC[i].y,0.)/uC[i].w*1.6); }
          diffuseColor.rgb*=1.-.6*min(under,1.);`);
      if (rough) s.fragmentShader = s.fragmentShader.replace("#include <normal_fragment_maps>", `{ float e=.012+.0015*length(vViewPosition), h0=bumps(vW.xz), far=1./(1.+.05*length(vViewPosition));
          vec2 slope=vec2(bumps(vW.xz+vec2(e,0.))-h0,bumps(vW.xz+vec2(0.,e))-h0)/e*${(0.055 * rough).toFixed(3)}*far;
          float p0=printed(vW.xz), w=uPrintAt.z/2048.*1.5; slope+=vec2(printed(vW.xz+vec2(w,0.))-p0,printed(vW.xz+vec2(0.,w))-p0)/w*.085*uPrintAt.w;
          slope=clamp(slope,-1.6,1.6); normal=normalize(normal-(viewMatrix*vec4(slope.x,0.,slope.y,0.)).xyz); }`)
        .replace("#include <emissivemap_fragment>", `if(uShine>0.){ vec2 g=floor(vW.xz*130.); float s=hash(g), a=hash(g+floor(cameraPosition.xz*9.)); totalEmissiveRadiance+=vec3(.9,.95,1.)*step(.9965,s)*step(.55,a)*uShine*smoothstep(7.,2.,length(vViewPosition)); }`);
    };
    ground.path = path;
    const mesh = new THREE.Mesh(g, m); mesh.receiveShadow = true; scene.add(scenery(mesh));
    return mesh;
  }
  const offPath = (x, z, gap = 0.6) => !ground.path || Math.abs(z - Math.sin(x * 0.22) * ground.path[2]) > ground.path[1] * 0.5 + gap;
  const place = (mesh, i, x, y, z, s, ry = 0, rx = 0, rz = 0) => { D.position.set(x, y, z); D.rotation.set(rx, ry, rz); typeof s === "number" ? D.scale.setScalar(s) : D.scale.set(...s); D.updateMatrix(); mesh.setMatrixAt(i, D.matrix); };
  const D = new THREE.Object3D();
  /** Instances by cell, a mesh each: what is outside the picture is not drawn. `put(add)` calls add(key, matrix, color). */
  const cells = (geometry, material, cast, put) => {
    const by = new Map(), group = new THREE.Group();
    put((key, matrix, color) => { let c = by.get(key); if (!c) by.set(key, c = [[], []]); c[0].push(matrix.clone()); c[1].push(color.clone()); });
    for (const [ms, cs] of by.values()) {
      const m = new THREE.InstancedMesh(geometry, material, ms.length);
      ms.forEach((x, i) => { m.setMatrixAt(i, x); m.setColorAt(i, cs[i]); });
      m.castShadow = cast; m.receiveShadow = true; m.computeBoundingSphere(); m.boundingSphere.radius += 0.3; group.add(m);
    }
    scene.add(scenery(group));
    return group;
  };

  /** Tufts of grass (and small flowers) around `center`. */
  function grass(o = {}) {
    const { count = 20000, radius = 13, height = 0.17, color = "#5d8a2a", color2 = "#a9b955", flowers = 0, center = [0, 0, 0] } = o;
    const g = new THREE.BufferGeometry(), pos = [], nor = [], col = [], idx = [], BLADES = 4;
    for (let k = 0; k < BLADES; k++) {
      const q = k * 1.9 + 0.4, ox = Math.cos(k * 2.4) * 0.035 * k * 0.6, oz = Math.sin(k * 2.4) * 0.035 * k * 0.6, h = 1 - k * 0.13, w = 0.0062, c = Math.cos(q), d = Math.sin(q), out = 0.05 + 0.035 * k, base = pos.length / 3;
      for (const [x, y, z, l] of [[-w, 0, 0, 0.50], [w, 0, 0, 0.50], [-w * 0.8, 0.5, 0.25, 0.86], [w * 0.8, 0.5, 0.25, 0.86], [0, 1, 1, 1.2]]) { pos.push(ox + x * c + z * out * d, y * h, oz - x * d + z * out * c); nor.push(d * 0.25, 1, c * 0.25); col.push(l, l, l * 0.96); }
      idx.push(base, base + 1, base + 2, base + 1, base + 3, base + 2, base + 2, base + 3, base + 4);
    }
    g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3)); g.setAttribute("normal", new THREE.Float32BufferAttribute(nor, 3)); g.setAttribute("color", new THREE.Float32BufferAttribute(col, 3)); g.setIndex(idx);
    const m = foliage(new THREE.MeshLambertMaterial({ side: THREE.DoubleSide, vertexColors: true }), "position.y*.10");
    const a = C(color), b = C(color2), c = new THREE.Color(), tufts = Math.round(Math.min(count, 40000) / BLADES * 1.9);
    if (ground.uniforms && !ground.own) { ground.uniforms.uA.value.copy(a).multiplyScalar(0.50).lerp(C("#4a3d26"), 0.35); ground.uniforms.uB.value.copy(b).multiplyScalar(0.62).lerp(C("#5a4a2c"), 0.25); }
    const mesh = cells(g, m, false, (put) => { for (let i = 0, k = 0; i < tufts; i++) {
      let x, z; do { const r = Math.pow(rnd(), 0.62) * radius, q = rnd(6.283); x = center[0] + Math.cos(q) * r * 1.2; z = center[2] + Math.sin(q) * r; } while (!offPath(x, z, -0.12 + rnd(0.3)) && k++ < count * 4);
      const patch = 0.75 + 0.5 * Math.sin(x * 1.3 + 2 * Math.sin(z * 0.9)) * Math.cos(z * 1.1), h = height * rnd(0.5, 1.25) * patch;
      D.position.set(x, ground.y(x, z) - 0.01, z); D.rotation.set(rnd(-0.2, 0.2), rnd(6.283), 0); D.scale.set(1 + h, h, 1 + h); D.updateMatrix();
      put(`${Math.round(x / 3)},${Math.round(z / 3)}`, D.matrix, c.copy(a).lerp(b, clamp(rnd() * 0.8 + 0.25 * Math.sin(x * 0.7 + z * 0.5))));
    } });
    if (flowers) {
      const petals = []; for (let i = 0; i < 6; i++) { const p = new THREE.CircleGeometry(0.5, 8); p.scale(0.42, 0.8, 1); p.translate(0, 0.5, 0); p.rotateX(-1.15); p.rotateY(i * 1.047); petals.push(p); }
      const f = new THREE.InstancedMesh(mergeGeometries(petals), foliage(new THREE.MeshLambertMaterial({ side: THREE.DoubleSide }), ".02"), flowers);
      const heart = new THREE.InstancedMesh(new THREE.SphereGeometry(0.2, 10, 8), foliage(new THREE.MeshLambertMaterial({ color: "#e8b52c" }), ".02"), flowers);
      const tones = (o.flowerColors || ["#ffffff", "#ffd9ec", "#c9b3ff", "#ffe27a"]).map(C);
      for (let i = 0; i < flowers; i++) {
        let x, z, k = 0; do { const r = Math.sqrt(rnd()) * radius * 0.8, q = rnd(6.283); x = center[0] + Math.cos(q) * r; z = center[2] + Math.sin(q) * r; } while (!offPath(x, z, 0.1) && k++ < 30);
        const y = ground.y(x, z) + height * rnd(0.8, 1.3), s = rnd(0.035, 0.06), ry = rnd(6.283), rx = rnd(-0.4, 0.4);
        place(f, i, x, y, z, s, ry, rx); place(heart, i, x, y + s * 0.1, z, s, ry, rx); f.setColorAt(i, tones[i % tones.length]);
      }
      f.castShadow = true; scene.add(f, heart); scenery(f, heart);
    }
    return mesh;
  }

  /** Trees with bark and thousands of leaves. `at`: [[x, z, height], ...] (on forest land the rest grows by itself); or `count` of them behind `near` metres. */
  function trees(o = {}) {
    const { count = 46, near = 5, far = 32, kind = "leaf", color = kind === "pine" ? "#33552f" : "#4f7f2c", color2 = kind === "pine" ? "#5b7d42" : "#93a93a", leaves = 700, height = 5.5 } = o;
    const spots = o.at ? o.at.map(([x, z, h]) => [x, z, h || height]) : [], others = woods.flatMap((w) => w.spots);
    for (let k = 0; !o.at && spots.length < count && k < count * 60; k++) {
      const q = rnd(6.283), r = near + (far - near) * Math.sqrt(rnd()), x = Math.cos(q) * r, z = Math.sin(q) * r;
      if (offPath(x, z, 1.3) && [...others, ...spots].every(([a, b]) => Math.hypot(a - x, b - z) > 2)) spots.push([x, z, height * rnd(0.75, 1.35)]);
    }
    const trunkGeo = new THREE.CylinderGeometry(0.35, 1, 1, 14, 10); trunkGeo.translate(0, 0.5, 0);
    const tp = trunkGeo.attributes.position;
    for (let i = 0; i < tp.count; i++) { const y = tp.getY(i), a = Math.atan2(tp.getZ(i), tp.getX(i)), k = 1 + 0.10 * Math.sin(a * 5 + y * 3) + 0.55 * Math.exp(-y * 16) * (1 + 0.4 * Math.sin(a * 4)); tp.setX(i, tp.getX(i) * k + Math.sin(y * 3.1) * 0.35); tp.setZ(i, tp.getZ(i) * k); }
    trunkGeo.computeVertexNormals();
    const barkMat = mat.wood(o.bark || "#8d6f52"); barkMat.map = bark.clone(); barkMat.map.repeat.set(3, 2); barkMat.map.needsUpdate = true; barkMat.bumpMap = barkMat.map; barkMat.bumpScale = 8;
    const trunk = solid(new THREE.InstancedMesh(trunkGeo, barkMat, spots.length));
    // Several leaves on a card: the same look for fewer instances
    const L = new THREE.BufferGeometry(), pos = [], nor = [];
    const n = kind === "pine" ? 5 : 4;
    for (let i = 0; i < n; i++) {
      const a = i * 2.4, s = kind === "pine" ? 0.16 : 0.34, ox = Math.cos(a) * 0.55, oz = Math.sin(a) * 0.55, oy = (i % 3 - 1) * 0.35, dx = Math.cos(a + 0.6), dz = Math.sin(a + 0.6), len = kind === "pine" ? 1.1 : 0.85;
      const tipv = [ox + dx * len, oy - 0.18, oz + dz * len], l = [ox - dz * s + dx * len * 0.45, oy + 0.1, oz + dx * s + dz * len * 0.45], r = [ox + dz * s + dx * len * 0.45, oy + 0.1, oz - dx * s + dz * len * 0.45], b = [ox, oy, oz];
      pos.push(...b, ...l, ...tipv, ...b, ...tipv, ...r); for (let j = 0; j < 6; j++) nor.push(0, 1, 0);
    }
    L.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3)); L.setAttribute("normal", new THREE.Float32BufferAttribute(nor, 3));
    const leafMat = foliage(new THREE.MeshLambertMaterial({ side: THREE.DoubleSide }), ".045");
    const a = C(color), b = C(color2), c = new THREE.Color(), white = C("#eef4fb"), up = new THREE.Vector3(0, 1, 0), dir = new THREE.Vector3(), qn = new THREE.Quaternion(), tw = new THREE.Quaternion();
    const crown = cells(L, leafMat, true, (put) => spots.forEach(([x, z, h], t) => {
      const y = ground.y(x, z), lean = rnd(-0.05, 0.05), w = h * 0.045, far2 = Math.hypot(x, z) > 18, n = Math.round(leaves * (far2 ? 0.4 : 1)), tone = rnd(-0.25, 0.25);
      place(trunk, t, x, y - 0.05, z, [w, h * (kind === "pine" ? 0.95 : 0.72), w], rnd(6.283), 0, lean);
      const puffs = []; for (let k = 0; k < 9; k++) puffs.push([rnd(-1, 1) * h * 0.23, h * rnd(0.5, 0.92), rnd(-1, 1) * h * 0.23, h * rnd(0.13, 0.21)]);
      for (let k = 0; k < n; k++) {
        const u = rnd(-1, 1), v = rnd(6.283), s = Math.sqrt(1 - u * u), lift = Math.cbrt(rnd(0.35, 1));
        dir.set(Math.cos(v) * s, u, Math.sin(v) * s);
        if (kind === "pine") {
          const f = Math.pow(rnd(), 0.75), tier = 1 - ((f * 9) % 1) * 0.45, r = (1 - f) * h * 0.30 * tier * Math.sqrt(rnd(0.25, 1)); dir.set(Math.cos(v), 0.35, Math.sin(v)).normalize();
          D.position.set(x + Math.cos(v) * r, y + h * (0.16 + f * 0.86) - r * 0.35, z + Math.sin(v) * r);
        } else { const p = puffs[k % 9]; D.position.set(x + p[0] + dir.x * p[3] * lift, y + p[1] + dir.y * p[3] * 0.8 * lift, z + p[2] + dir.z * p[3] * lift); }
        qn.setFromUnitVectors(up, dir); tw.setFromAxisAngle(up, rnd(6.283)); D.quaternion.copy(qn).multiply(tw);
        D.scale.setScalar(h * (kind === "pine" ? 0.030 : 0.026) * rnd(0.7, 1.3) * (far2 ? 1.65 : 1)); D.updateMatrix();
        c.copy(a).lerp(b, clamp(rnd() * 0.75 + dir.y * 0.2 + tone + 0.1)).multiplyScalar(0.55 + 0.45 * lift);
        if (ground.kind === "snow" && rnd() < (kind === "pine" ? 0.42 : 0.3 + 0.4 * dir.y)) c.lerp(white, rnd(0.55, 0.95));
        put(t, D.matrix, c);
      }
    }));
    trunk.frustumCulled = false; scene.add(scenery(trunk)); woods.push({ trunk, crown, spots, asked: o });
    if (o.forest !== false && ground.kind !== "floor" && !woods.far && (woods.far = true)) {      // the rest of the forest, far off; behind a meadow with a few placed trees too
      const pine = kind === "pine", n2 = 520, board = new THREE.PlaneGeometry(1, 1).translate(0, 0.5, 0), up = board.attributes.normal; for (let i = 0; i < up.count; i++) up.setXYZ(i, 0, 1, 0);
      const paper = new THREE.MeshBasicMaterial({ map: painted(pine), alphaTest: 0.42, side: THREE.DoubleSide, color: C(look.sun).multiplyScalar(look.power * 0.17).add(C(look.top).lerp(C(look.horizon), 0.55).multiplyScalar(look.sky * 0.45)) });
      const far3 = new THREE.InstancedMesh(board, paper, n2);
      for (let i = 0; i < n2; i++) { const q = i / n2 * TAU * 3 + rnd(0.05), r = far + 2 + 36 * Math.pow(rnd(), 0.8), x = Math.cos(q) * r, z = Math.sin(q) * r, h = height * rnd(0.8, 1.45), w2 = h * (pine ? 0.55 : 0.85) * (rnd() < 0.5 ? -1 : 1); place(far3, i, x, ground.y(x, z) - 0.15, z, [w2, h, 1], Math.atan2(-x, -z)); far3.setColorAt(i, c.copy(a).lerp(b, rnd()).multiplyScalar(rnd(0.75, 1.15))); }
      far3.frustumCulled = false; scene.add(scenery(far3));
    }
    if (kind !== "pine" && ground.kind !== "snow" && ground.kind !== "asphalt" && o.litter !== 0) {
      const leaf = new THREE.BufferGeometry(); leaf.setAttribute("position", new THREE.Float32BufferAttribute([0, 0, -1, 0.5, 0.12, -0.1, 0, 0.02, 1, -0.5, 0.12, -0.1], 3)); leaf.setAttribute("normal", new THREE.Float32BufferAttribute([0, 1, 0, 0.3, 1, 0, 0, 1, 0, -0.3, 1, 0], 3)); leaf.setIndex([0, 3, 1, 1, 3, 2]);
      const N = o.litter ?? 4200, fallen = new THREE.InstancedMesh(leaf, foliage(new THREE.MeshLambertMaterial({ side: THREE.DoubleSide }), ".0"), N), dry = C("#8a5a2a");
      for (let i = 0; i < N; i++) { const q = rnd(6.283), r = Math.pow(rnd(), 0.6) * 12, x = Math.cos(q) * r, z = Math.sin(q) * r; place(fallen, i, x, ground.y(x, z) + 0.008 + rnd(0.01), z, rnd(0.013, 0.036), rnd(6.283), rnd(-0.6, 0.6), rnd(-0.6, 0.6)); fallen.setColorAt(i, c.copy(a).lerp(b, rnd()).lerp(dry, rnd(0.1, 0.8))); }
      fallen.receiveShadow = true; fallen.frustumCulled = false; scene.add(scenery(fallen));
    }
    return { trunk, crown, spots };
  }

  /** A tree painted on paper, for the forest far off: leaf by leaf, lit from above. */
  function painted(pine) {
    const c = document.createElement("canvas"); c.width = c.height = 512; const g = c.getContext("2d"), dab = (x, y, r, l) => { g.fillStyle = `rgb(${l},${l},${l})`; g.beginPath(); g.ellipse(x, y, r, r * 0.62, rnd(3.1), 0, 7); g.fill(); };
    g.fillStyle = "rgb(52,44,40)"; g.beginPath(); g.moveTo(246, 200); g.lineTo(266, 200); g.lineTo(272, 512); g.lineTo(240, 512); g.fill();
    if (pine) for (let i = 0; i < 5200; i++) { const v = rnd(), y = 14 + v * 440, tier = 0.55 + 0.45 * ((v * 8) % 1), x = 256 + rnd(-1, 1) * v * 215 * tier; dab(x, y, rnd(3, 7), 70 + 120 * (1 - ((v * 8) % 1)) * rnd(0.5, 1) + 30 * rnd()); }
    else {
      const puffs = Array.from({ length: 26 }, () => { const q = rnd(TAU), r = Math.sqrt(rnd()); return [256 + Math.cos(q) * r * 175, 178 + Math.sin(q) * r * 125, rnd(38, 78)]; }).sort((m, n) => n[1] - m[1]);
      g.strokeStyle = "rgb(52,44,40)"; g.lineWidth = 6; for (const [x, y] of puffs) { g.beginPath(); g.moveTo(256, 330); g.quadraticCurveTo(256 + (x - 256) * 0.3, y + 60, x, y); g.stroke(); g.lineWidth = rnd(2, 6); }
      for (const [x, y, r] of puffs) for (let i = 0; i < 300; i++) { const q = rnd(TAU), d = Math.pow(rnd(), 0.6) * r * 1.12, dx = Math.cos(q) * d, dy = Math.sin(q) * d; dab(x + dx, y + dy, rnd(3, 7.5), clamp(150 - dy / r * 75 + rnd(-38, 38), 40, 255)); }
    }
    const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t;
  }
  const woods = [];
  /** Hides the trees that stand between the camera and what a shot shows. */
  function clearSight(s) {
    const zero = new THREE.Matrix4().makeScale(0, 0, 0), looks = [s.t + 0.05, (s.t + s.end) / 2, s.end - 0.05].map((t) => framed(s, t));
    for (const w of woods) {
      w.kept = w.kept || w.spots.map((_, i) => { const m = new THREE.Matrix4(); w.trunk.getMatrixAt(i, m); return m; });
      w.spots.forEach(([x, z, h], i) => {
        const hide = looks.some(({ from, look, fov }) => { const dx = look.x - from.x, dz = look.z - from.z, l = Math.hypot(dx, dz) || 1, along = ((x - from.x) * dx + (z - from.z) * dz) / l, off = Math.abs((x - from.x) * dz - (z - from.z) * dx) / l; return Math.hypot(x - from.x, z - from.z) < 0.6 + h * 0.26 || (along > 0 && along < l + 0.5 && off < 0.5 + along * Math.tan(fov * Math.PI / 360) * camera.aspect * 0.8); });
        w.crown.children[i].visible = !hide; w.trunk.setMatrixAt(i, hide ? zero : w.kept[i]);
      });
      w.trunk.instanceMatrix.needsUpdate = true;
    }
  }

  /** Snow lying on whatever faces up. */
  function snowy(material, amount = 1) {
    material.customProgramCacheKey = () => `snowy ${amount}`;
    material.onBeforeCompile = (s) => {
      s.fragmentShader = s.fragmentShader.replace("#include <color_fragment>", `#include <color_fragment>
        { float up=inverseTransformDirection(normalize(vNormal),viewMatrix).y; diffuseColor.rgb=mix(diffuseColor.rgb,vec3(.86,.91,.97),smoothstep(.35,.62,up)*${amount.toFixed(2)}); }`);
    };
    return material;
  }

  /** Stones lying around. */
  function rocks(o = {}) {
    const { count = 26, radius = 11, size = 0.22, color = "#8b867c" } = o, g = new THREE.IcosahedronGeometry(1, 4), p = g.attributes.position, v = new THREE.Vector3();
    for (let i = 0; i < p.count; i++) { v.fromBufferAttribute(p, i); const k = 1 + 0.2 * Math.sin(v.x * 3.1 + 1) * Math.cos(v.y * 2.7) + 0.13 * Math.sin(v.z * 5.3 + v.x * 4); p.setXYZ(i, v.x * k * 1.25, v.y * k * 0.7, v.z * k); }
    g.computeVertexNormals();
    const mesh = solid(new THREE.InstancedMesh(g, ground.kind === "snow" ? snowy(mat.stone(color)) : mat.stone(color), count));
    for (let i = 0; i < count; i++) { let x, z, k = 0; do { const q = rnd(6.283), r = rnd(1.5, radius); x = Math.cos(q) * r; z = Math.sin(q) * r; } while (!offPath(x, z, 0.1) && k++ < 30); place(mesh, i, x, ground.y(x, z), z, size * rnd(0.3, 1.4), rnd(6.283), rnd(-0.2, 0.2)); }
    scene.add(scenery(mesh)); stones.push(mesh); clearWay();
    return mesh;
  }

  /** Dust, pollen, fireflies or snow in the air around the camera's target. */
  function motes(o = {}) {
    const { count = 160, size = o.fall ? 0.011 : 0.007, color = look.sun, power = 2.2, area = [12, 4, 8], speed = 0.15, fall = 0 } = o;
    const m = new THREE.InstancedMesh(new THREE.SphereGeometry(1, 8, 6), new THREE.MeshBasicMaterial({ color: C(color).multiplyScalar(power) }), count), p = [];
    for (let i = 0; i < count; i++) p.push([rnd(-0.5, 0.5) * area[0], rnd(area[1]), rnd(-0.5, 0.5) * area[2], rnd(6.283), rnd(0.4, 1)]);
    m.frustumCulled = false; scene.add(m);
    ticks.push((t) => { p.forEach(([x0, y, z0, a, s], i) => { const x = x0 + area[0] * Math.round((focusAt.x - x0) / area[0]), z = z0 + area[2] * Math.round((focusAt.z - z0) / area[2]); const h = fall ? ((y - t * fall * s) % area[1] + area[1]) % area[1] : y + Math.sin(t * speed * 3 + a) * 0.3; place(m, i, x + Math.sin(t * speed * 2 + a) * 0.5, h + 0.1, z + Math.cos(t * speed + a) * 0.4, size * s); }); m.instanceMatrix.needsUpdate = true; });
    return m;
  }

  // --- camera
  const ticks = [], focusAt = new THREE.Vector3(0, 1, 0), lookAt = new THREE.Vector3(0, 1, 0);
  let keys = null, chase = null;
  /** Camera keys: [{ t: 0, from: [x,y,z], look: [x,y,z], fov }, ...], smooth between them. */
  const shot = (list) => { keys = list.map((k) => ({ ...k, from: V(k.from), look: V(k.look) })).sort((a, b) => a.t - b.t); };
  const move = (t) => {
    if (film) return filmed(t);
    if (chase) {
      const { who, from, to, look: aim, fov } = chase, p = who.at(t), f = ramp(t, who.from, who.to);
      camera.position.lerpVectors(from, to, f).add(p); lookAt.copy(aim).add(p);
      camera.position.y = Math.max(camera.position.y, ground.y(camera.position.x, camera.position.z) + 0.12);
      camera.position.x += Math.sin(t * 0.9) * 0.012; camera.position.y += Math.sin(t * 1.3 + 1) * 0.009;
      if (fov && camera.fov !== fov) { camera.fov = fov; camera.updateProjectionMatrix(); }
      camera.lookAt(lookAt); focusAt.copy(lookAt);
      return;
    }
    if (!keys) return;
    let i = keys.findIndex((k) => k.t > t); if (i < 0) i = keys.length; const a = keys[Math.max(0, i - 1)], b = keys[Math.min(keys.length - 1, i)];
    const f = ramp(t, a.t, b.t === a.t ? a.t + 1 : b.t);
    camera.position.lerpVectors(a.from, b.from, f); lookAt.lerpVectors(a.look, b.look, f);
    camera.position.x += Math.sin(t * 0.9) * 0.012; camera.position.y += Math.sin(t * 1.3 + 1) * 0.009;      // held by a hand
    if (a.fov && b.fov) { camera.fov = a.fov + (b.fov - a.fov) * f; camera.updateProjectionMatrix(); }
    camera.lookAt(lookAt); focusAt.copy(lookAt);
  };

  // Shots of a story: who is in the picture and how large; the camera works out where to stand
  const SIZES = { wide: [2.5, 0.5, 34], full: [1.42, 0.5, 30], medium: [0.80, 0.70, 28], close: [0.36, 0.90, 24], detail: [0.17, 0.90, 22] };      // height of the picture in heights of the hero, where it looks, lens
  const SIDES = { front: 0, "three quarter": 0.65, "three-quarter": 0.65, left: 1.45, right: -1.45, "back left": 2.4, back: 2.75, "back right": -2.4, "three quarter right": -0.65, "over shoulder": 2.6 };
  let film = null, asked = null, seenShot = -1;
  // The things the page built (benches, tables, walls), without the land, the people and what they hold
  const ray = new THREE.Raycaster(), solids = (many) => {
    const list = [], walk = (o) => { if (!o.visible || o.userData.someone || o.userData.held) return; if (o.isMesh && (many || !o.isInstancedMesh) && !o.isSkinnedMesh && o.layers.mask === 1 && !(o.material.transparent && o.material.opacity < 0.6) && o.material.side !== THREE.BackSide) list.push(o); o.children.forEach(walk); };
    scene.updateMatrixWorld(true); walk(scene); return list;
  };
  const meets = (from, to, list) => { const d = to.clone().sub(from), far = d.length(); ray.set(from, d.divideScalar(far || 1)); ray.near = 0.02; ray.far = far; const hit = ray.intersectObjects(list, false)[0]; return hit ? hit.distance : Infinity; };
  /** The middle of the real seat nearest to where somebody was told to sit: { x, z, high }, or null when nothing is there. */
  const seatNear = (x, z, high, way) => {
    const list = solids(), sx = Math.sin(way), sz = Math.cos(way), y0 = ground.y(x, z), down = new THREE.Vector3(0, -1, 0); if (!list.length) return null;
    const top = (a, b) => { ray.set(new THREE.Vector3(x + sx * a + sz * b, y0 + high + 0.3, z + sz * a - sx * b), down); ray.near = 0; ray.far = 0.45; const hit = ray.intersectObjects(list, false)[0]; return hit ? hit.point.y - y0 : null; };
    let best = null;
    for (const side of [0, 0.12, -0.12, 0.25, -0.25, 0.4, -0.4, 0.6, -0.6, 0.8, -0.8]) {
      const runs = []; let run = null;                        // stretches of seat from back to front; slats may have gaps
      for (let a = -0.7; a <= 0.701; a += 0.035) { const h = top(a, side); if (h === null) continue; if (run && a - run.b < 0.09) { run.b = a; run.h.push(h); } else runs.push(run = { a, b: a, h: [h] }); }
      for (const r of runs) {
        if (r.b - r.a < 0.18) continue; const deep = Math.min(r.b - r.a, 0.55), mid = r.b - deep / 2, half = top(mid, side + 0.16) === null || top(mid, side - 0.16) === null;
        const cost = Math.abs(mid) + Math.abs(side) + (half ? 0.3 : 0); if (!best || cost < best.cost) best = { cost, x: x + sx * mid + sz * side, z: z + sz * mid - sx * side, high: r.h.sort((p, q) => p - q)[r.h.length >> 1] };
      }
    }
    return best;
  };
  /** How much of the people of a shot is hidden, 0 to 1: by a thing, or by somebody who stands in front. */
  const hidden = (s, people, list) => {
    let sum = 0, worst = 0; const times = [0, 0.25, 0.5, 0.75, 1].map((u) => s.t + 0.1 + (s.end - s.t - 0.2) * u), right = new THREE.Vector3(), up = new THREE.Vector3(0, 1, 0);
    for (const t of times) {
      let lost = 0, all = 0;
      const { from, look, fov } = framed(s, t), away = from.distanceTo(look), half = Math.tan(fov * Math.PI / 360) * away; right.copy(look).sub(from).normalize().cross(up);
      for (const w of people) {
        const p = w.at(t), tall = w.height || w.leg * 2.2, low = w.lowered ? w.lowered(t) : 0, eye = w.eye ? w.eye(t) : p.clone().setY(p.y + tall * 0.9);
        for (const [q, weight] of [[eye, 2], [p.clone().setY(p.y + Math.max(0.15, tall * 0.62 - low)), 1]]) {
          all += weight; const dx = q.x - from.x, dz = q.z - from.z, long = Math.hypot(dx, dz) || 1;
          const behind = cast.cast.some((o) => { if (o === w) return false; const b = o.at(t), along = ((b.x - from.x) * dx + (b.z - from.z) * dz) / long; if (along < 0.1 || along > long - 0.08) return false; const off = Math.abs((b.x - from.x) * dz - (b.z - from.z) * dx) / long, y = from.y + (q.y - from.y) * along / long; return off < (o.radius || 0.25) * 1.05 && y < b.y + (o.height || o.leg * 2.2) - (o.lowered ? o.lowered(t) : 0); });
          if (behind || meets(from, q, list) < from.distanceTo(q) - 0.25) lost += weight;
        }
      }
      for (const [a, b] of [[-0.6, 0], [0.6, 0], [0, -0.5], [0, 0.5]]) { all += 0.5; if (meets(from, look.clone().addScaledVector(right, a * half * camera.aspect).addScaledVector(up, b * half), list) < away * 0.55) lost += 0.5; }      // something right before the lens
      sum += lost / all / times.length; worst = Math.max(worst, lost / all);
    }
    return sum * 0.5 + worst * 0.5;
  };
  /** Where a shot shows its people: the side that was asked for, or the nearest one from which nothing hides them. */
  const clearView = (s, people, list) => {
    if (!people.length || s.clear === false) return s; let best = null;
    for (const near2 of [1, 0.6]) {
      for (const d of [0, 0.35, -0.35, 0.7, -0.7, 1.1, -1.1, 1.6, -1.6, 2.2, -2.2, Math.PI]) {
        const q = { ...s, turn: s.turn + d, range: s.range * near2 }, lost = hidden(q, people, list), cost = lost * 4 + Math.abs(d) * 0.3 + (1 - near2);
        if (!d && near2 === 1 && lost < 0.15) return s; if (!best || cost < best.cost) best = { cost, q, lost };
      }
      if (best.lost < 0.25) break;
    }
    return best.q;
  };
  /**
   * [{ t, on: actor | [actors] | [x,y,z], size: "wide"|"full"|"medium"|"close"|"detail", side: "front"|"three quarter"|"left"|"right"|"back"| angle,
   *    height: "eye"|"low"|"high"| metres, move: "push"|"pull"|"orbit"|"rise"|"still", fov, blend: seconds }]: a cut at every t.
   */
  const shots = (list) => {
    asked = list; const things = solids();
    film = list.map((s) => ({ ...s, t: Number(s.t) || 0 })).sort((a, b) => a.t - b.t).map((s, i, all) => {
      const end = all[i + 1] ? all[i + 1].t : s.t + Math.max(3, window.__studioSeconds ? window.__studioSeconds - s.t : 5), middle = (s.t + end) / 2;
      const who = (Array.isArray(s.on) && !(typeof s.on[0] === "number") ? s.on : [s.on]).filter(Boolean).map((w) => (typeof w === "string" ? travellers.find((x) => x.name === w) || cast.cast.find((x) => x.name === w) : w)).filter(Boolean);
      const [share, up, lens] = SIZES[s.size] || SIZES.full, people = who.filter((w) => w.at && !Array.isArray(w)), place = who.find((w) => Array.isArray(w) || w.isVector3);
      const tall = people.length ? Math.max(...people.map((w) => w.height || w.leg * 2.2)) : (s.height3 || 1.6), fov = s.fov || lens;
      const aim = (t) => {                                  // the middle of everybody in the shot, at the height the size looks at
        if (!people.length) return place ? V(place) : new THREE.Vector3(0, 0.8, 0);
        const p = new THREE.Vector3(), close = share < 1; for (const w of people) { const q = w.at(t), h = w.height || w.leg * 2.2, low = w.lowered ? w.lowered(t) : 0; if (close && w.eye) { const e = w.eye(t); q.x = e.x; q.z = e.z; q.y = share < 0.5 ? e.y : e.y - h * 0.16; } else q.y += Math.max(h * 0.25, h * up - low * 0.5); p.add(q); } return p.divideScalar(people.length);
      };
      const wide = (t) => { let far = 0; const c = aim(t); for (const w of people) far = Math.max(far, Math.hypot(w.at(t).x - c.x, w.at(t).z - c.z) + (w.radius || 0.3) * (share < 0.5 ? 0.5 : 1.2)); return far; };
      const half = Math.tan(fov / 2 * Math.PI / 180), spread = people.length > 1 ? Math.max(wide(s.t), wide(middle)) : 0, four = people.length === 1 && people[0].four;
      const range = s.distance || Math.max(tall * share * (four && share < 1 ? 1.5 : 1) / 2 / half, spread * 1.12 / (half * camera.aspect), four && share >= 1 ? people[0].radius * 2.6 / (half * camera.aspect) : 0, 0.35);
      const facing = people.length === 1 && people[0].facing ? (people[0].gaze ? people[0].gaze(middle, share < 1 ? 0.75 : 0) : people[0].facing(middle)) : people.length > 1 ? Math.PI / 2 - Math.atan2(people[1].at(middle).z - people[0].at(middle).z, people[1].at(middle).x - people[0].at(middle).x) - Math.PI / 2 : 0;
      let turn = facing + (typeof s.side === "number" ? s.side : SIDES[String(s.side || "three quarter").toLowerCase()] ?? 0.65);
      if (people.length > 1 && s.side === undefined) {      // from where both faces are seen best, the first one's above all
        const seen = (a) => people.slice(0, 2).reduce((sum, w, k) => { const c = w.facing ? Math.cos(a - (w.gaze ? w.gaze(middle, 0.6) : w.facing(middle))) : 1; return sum + (k ? 1 : 1.5) * c - (c < -0.5 ? 1 : 0); }, 0) + 0.05 * Math.cos(a);
        turn = [0.35, -0.35, 0, Math.PI + 0.35, Math.PI - 0.35, Math.PI].map((d) => facing + d).reduce((m, a) => (seen(a) > seen(m) + 0.01 ? a : m));
      }
      const at0 = aim(s.t), gone = at0.distanceTo(aim(end)), rides = s.follow ?? gone > range * 0.35;
      const h = s.height === "low" ? -0.32 * tall * Math.min(share, 1) - 0.10 * tall : s.height === "high" ? 0.75 * tall * Math.max(share, 0.6) : typeof s.height === "number" ? null : 0.06 * tall * share + (share > 2 ? 0.25 * tall : 0) - (share < 0.5 && people.length === 1 && people[0].bowed ? people[0].bowed(middle) * range * 0.7 : 0);
      return clearView({ ...s, end, aim, range, turn, fov, h, rides, at0, atm: aim(middle), key: `${i}` }, people, things);
    });
    seenShot = -1;
    return film;
  };
  const framed = (s, t) => {                                // where the camera of a shot stands at second t
    const u = clamp((t - s.t) / Math.max(0.5, s.end - s.t)), k = u - 0.5, look = s.aim(t), base = s.rides ? look : s.atm, m = s.move || (s.size === "wide" ? "push" : "drift");
    const range = s.range * ({ push: 1.10 - 0.22 * u, pull: 0.90 + 0.24 * u }[m] || 1 - 0.05 * u), turn = s.turn + ({ orbit: 0.75 * k, drift: 0.08 * k }[m] || 0), up = m === "rise" ? range * 0.32 * u : 0;
    const from = new THREE.Vector3(base.x + Math.sin(turn) * range, s.h === null ? s.height : base.y + s.h + up, base.z + Math.cos(turn) * range);
    from.y = Math.max(from.y, ground.y(from.x, from.z) + 0.14);
    if (!s.rides) look.lerp(s.atm, 0.35);
    return { from, look, fov: s.fov };
  };
  const filmed = (t) => {
    const i = Math.max(0, film.findIndex((s, n) => t >= s.t - 1e-4 && (n === film.length - 1 || t < film[n + 1].t - 1e-4))), s = film[i], a = framed(s, t), into = s.blend ? ramp(t, s.t, s.t + s.blend) : 1;
    if (i && into < 1) { const b = framed(film[i - 1], t); a.from.lerpVectors(b.from, a.from, into); a.look.lerpVectors(b.look, a.look, into); a.fov = b.fov + (a.fov - b.fov) * into; }
    if (seenShot !== i) { seenShot = i; clearSight(s); }
    camera.position.copy(a.from); lookAt.copy(a.look); const shake = s.range * 0.0022;
    camera.position.x += Math.sin(t * 0.9 + i) * shake; camera.position.y += Math.sin(t * 1.3 + 1 + i * 2) * shake * 0.8;
    if (camera.fov !== a.fov) { camera.fov = a.fov; camera.updateProjectionMatrix(); }
    camera.lookAt(lookAt); focusAt.copy(s.aim(t)); if (s.focus && s.focus.eye) focusAt.copy(s.focus.eye(t));
  };
  /** Black at the start and at the end: s.fade({ in: 0.6, out: 0.8 }). */
  const dark = { in: 0, out: 0 }, fade = (o = {}) => Object.assign(dark, { in: o.in ?? 0.6, out: o.out ?? 0.8 });
  /** When line n (from 0) of the voiceover is spoken: the second it starts, or ends. Known before the page runs. */
  const spoken = window.__studioVoice || [], line = (n, other = 0) => (spoken[n] ? spoken[n].at : other), lineEnd = (n, other = 0) => (spoken[n] ? spoken[n].end : other);

  /** The camera goes along with a traveller: `from` (and `to`, reached at the end) is where it is relative to him. */
  const follow = (who, o = {}) => { const from = V(o.from || [2.2, 0.9, 4.2]); chase = { who, from, to: o.to ? V(o.to) : from, look: V(o.look || [0, 0.75, 0]), fov: o.fov }; };

  // --- characters that really walk
  const travellers = [], stones = [], ways = [], limbUp = new THREE.Vector3(0, 1, 0);
  window.__studioSteps = [];
  const debris = { list: [], mesh: null };
  /**
   * Takes `hero` (a Group that stands on y = 0, faces +z and has no legs of its own) along a path, on legs that step:
   * { path: [[x,z],...], t: [from, to], gait: "walk"|"run"|"trot"|"hop", name,
   *   legs: { height, gap, r, mat, joint, foot: [w,h,l], footMat, length, paw }, arms: [left, right], head, tail, ears: [..] }
   * `legs.length` (front to hind) makes it four-legged.
   */
  function travel(hero, o = {}) {
    const L = { height: 0.45, gap: 0.24, ...(o.legs || {}) }, four = L.length > 0, leg = L.height, r = L.r || leg * 0.13;
    const size = L.foot || (four || L.paw ? [r * 2.5, r * 1.7, r * 3] : [r * 2.4, r * 1.7, r * 4]), paw = L.paw ?? four, skin = L.mat || mat.rubber("#2a2d33");
    const points = (o.path || [[-2, 0], [2, 0]]).map(([x, z]) => new THREE.Vector3(x, 0, z));
    const curve = points.length > 2 ? new THREE.CatmullRomCurve3(points, false, "centripetal") : new THREE.LineCurve3(points[0], points[points.length - 1]);
    curve.arcLengthDivisions = 400;
    const length = curve.getLength(), [from, to] = o.t || [0, 8];
    const go = journey({ length, from, to, leg, gait: o.gait || (four ? "trot" : "walk"), feet: four ? 4 : 2, height: o.height });
    const at = (d) => { const u = clamp(d / length), p = curve.getPointAt(u), dir = curve.getTangentAt(u); p.addScaledVector(dir, d < 0 ? d : Math.max(0, d - length)); return { p, turn: Math.atan2(dir.x, dir.z) }; };
    const side = (x, z, turn, off) => [x + Math.cos(turn) * off, z - Math.sin(turn) * off];
    const hips = four ? [[1, 1], [-1, 1], [1, -1], [-1, -1]].map(([a, b]) => new THREE.Vector3(a * L.gap / 2, leg, b * L.length / 2)) : [1, -1].map((a) => new THREE.Vector3(a * L.gap / 2, leg, 0));
    const ankle = size[1] * 0.75, bone = (leg - ankle) * 0.56, limbs = hips.map(() => {
      const upper = capsule(r, bone, skin, null, hero), lower = capsule(r * 0.82, bone, skin, null, hero), knee = sphere(r * 1.08, L.joint || skin, null, hero);
      const foot = new THREE.Group(); hero.add(foot);
      if (paw) sphere(1, L.footMat || skin, [0, -ankle + size[1] / 2, size[2] * 0.15], foot).scale.set(size[0] / 2, size[1] / 2, size[2] / 2);
      else box(size[0], size[1], size[2], Math.min(...size) * 0.42, L.footMat || skin, [0, -ankle + size[1] / 2, size[2] * 0.18], foot);
      return { upper, lower, knee, foot };
    });
    // the ground he crosses, and every landing on it
    let x0 = Infinity, z0 = Infinity, x1 = -Infinity, z1 = -Infinity;
    const steps = go.landings.map((s) => {
      const { p, turn } = at(s.d + (four ? hips[s.foot].z : 0)), [x, z] = side(p.x, p.z, turn, hips[s.foot].x * (four ? 1 : 0.8));
      x0 = Math.min(x0, x); x1 = Math.max(x1, x); z0 = Math.min(z0, z); z1 = Math.max(z1, z);
      return { ...s, x, z, turn };
    });
    if (steps.length) { openPrints(x0, z0, x1, z1); again(); }
    for (const s of steps) ways.push([s.x, s.z]);
    clearWay();
    const name = o.name || `walker${travellers.length + 1}`, depth = () => Math.min(0.055, leg * 0.13) * (SOFT[ground.kind] || 0);
    for (const s of steps) if (s.t >= 0) window.__studioSteps.push({ t: Math.round(s.t * 1000) / 1000, name, power: go.jump ? 1 : 0.8 });
    const slot = travellers.reduce((n, w) => n + (w.cast ? w.hips.length : w.hips) + 1, 0), inverse = new THREE.Matrix4(), tilt = new THREE.Euler(), pivot = new THREE.Vector3(), bent = new THREE.Vector3();
    const a = new THREE.Vector3(), b = new THREE.Vector3(), knee = new THREE.Vector3(), dir = new THREE.Vector3(), pole = new THREE.Vector3();
    const between = (m, p, q) => { m.position.lerpVectors(p, q, 0.5); m.quaternion.setFromUnitVectors(limbUp, dir.subVectors(q, p).normalize()); m.scale.y = p.distanceTo(q) / (bone * 1.0 + 1e-6); };
    const update = (t) => {
      const d = go.dist(t), here = at(d), body = go.body(t), turn = here.turn;
      const [bx, bz] = side(here.p.x, here.p.z, turn, body.sway), sink = depth(), swing = Math.cos(TAU * body.cycle) * body.moving;
      tilt.set(body.pitch, turn + (four ? 0 : swing * 0.07), -body.sway / leg * 0.5, "YXZ");
      pivot.set(0, leg, 0); bent.copy(pivot).applyEuler(tilt);
      hero.position.set(bx, ground.y(here.p.x, here.p.z) + body.up - sink * 0.6 + Math.sin(t * 1.9) * leg * 0.006, bz).add(pivot).sub(bent);
      hero.rotation.copy(tilt); hero.scale.set(1 - body.squash * 0.5, 1 + body.squash, 1 - body.squash * 0.5);
      hero.updateMatrixWorld(true); inverse.copy(hero.matrixWorld).invert();
      hips.forEach((hip, i) => {
        const f = go.foot(i, t), q = at(f.d + (four ? hip.z : 0)), [fx, fz] = side(q.p.x, q.p.z, q.turn, hip.x * (four ? 1 : 0.8)), y = ground.y(fx, fz) + f.up - (f.down ? sink : sink * (1 - clamp(f.up / (sink * 2 + 1e-6))));
        const l = limbs[i];
        a.copy(hip); b.set(fx, y + ankle, fz).applyMatrix4(inverse); dir.subVectors(b, a);
        const far = clamp(dir.length(), bone * 0.5, bone * 1.998); dir.normalize(); b.copy(a).addScaledVector(dir, far);
        pole.set(0, 0, four && i > 1 ? -1 : 1); pole.addScaledVector(dir, -pole.dot(dir)).normalize();
        knee.copy(a).addScaledVector(dir, far / 2).addScaledVector(pole, Math.sqrt(Math.max(0, bone * bone - far * far / 4)));
        between(l.upper, a, knee); between(l.lower, knee, b); l.knee.position.copy(knee); l.foot.position.copy(b);
        l.foot.rotation.set(f.pitch - body.pitch, q.turn - turn, 0);
        contacts[slot + i]?.set(fx, f.up, fz, size[2] * 0.75);
      });
      contacts[slot + hips.length]?.set(bx, leg * 0.6 + body.up, bz, Math.max(L.gap, L.length || 0) * 0.9 + 0.12);
      if (o.arms) o.arms.forEach((m, i) => { if (m) m.rotation.x = (i ? -1 : 1) * swing * (go.stance < 0.5 ? 0.85 : 0.5) + (go.jump ? -body.up / leg * 0.8 : 0); });
      if (o.head) { o.head.rotation.x = -body.pitch * 0.7 + Math.cos(2 * TAU * body.cycle) * 0.025 * body.moving; o.head.rotation.z = body.sway / leg * 0.4; }
      const late = go.body(t - 0.09);                      // what hangs on the body comes after it
      if (o.tail) { o.tail.rotation.x = (late.up - body.up) / leg * 0.55 + late.pitch * 0.5; o.tail.rotation.y = Math.sin(TAU * body.cycle * (go.jump ? 0.5 : 1)) * 0.22 * (0.3 + body.moving); }
      if (o.ears) o.ears.forEach((m) => { if (m) m.rotation.x = clamp((late.up - body.up) / leg * 0.9, -0.35, 0.35); });
      for (; who.pressed < steps.length && steps[who.pressed].t <= t; who.pressed++) {
        const s = steps[who.pressed]; if (!SOFT[ground.kind]) continue;
        press(s.x, s.z, s.turn, size[0] * 1.12, size[2] * 1.1, paw);
        if (s.t >= 0) kick(s, leg, go.jump ? 1.25 : 0.8);
      }
    };
    const who = { name, from: go.from, to: go.to, at: (t) => { const { p } = at(go.dist(t)); p.y = ground.y(p.x, p.z); return p; }, facing: (t) => at(go.dist(t)).turn, landings: steps, hips: hips.length, hero, leg, update, pressed: 0, jumps: !!go.jump };
    hero.userData.someone = true; travellers.push(who); update(0);
    return who;
  }
  /** No stone lies where somebody walks. */
  function clearWay() {
    const m = new THREE.Matrix4(), p = new THREE.Vector3(), q = new THREE.Quaternion(), k = new THREE.Vector3();
    for (const mesh of stones) {
      for (let i = 0; i < mesh.count; i++) { mesh.getMatrixAt(i, m); m.decompose(p, q, k); if (k.x > 0 && ways.some(([x, z]) => Math.hypot(x - p.x, z - p.z) < k.x * 1.3 + 0.25)) { m.makeScale(0, 0, 0); mesh.setMatrixAt(i, m); } }
      mesh.instanceMatrix.needsUpdate = true;
    }
  }
  /** What a landing foot throws up. */
  function kick(s, leg, force) {
    const n = ground.kind === "snow" ? 34 : 9, v = Math.sqrt(leg) * force, y = ground.y(s.x, s.z);
    for (let i = 0; i < n; i++) { const q = rnd(6.283), out = rnd(0.15, 0.75) * v; debris.list.push({ t: s.t, x: s.x + Math.cos(q) * 0.03, y, z: s.z + Math.sin(q) * 0.03, vx: Math.cos(q) * out + Math.sin(s.turn) * 0.35 * v, vy: rnd(0.5, 1.7) * v, vz: Math.sin(q) * out + Math.cos(s.turn) * 0.35 * v, r: 0.0022 + 0.0055 * Math.pow(rnd(), 3) }); }
  }
  function throwDebris(t) {
    debris.list = debris.list.filter((p) => t - p.t < 0.9);
    if (!debris.mesh) {
      if (!debris.list.length) return;
      debris.mesh = new THREE.InstancedMesh(new THREE.IcosahedronGeometry(1, 1), new THREE.MeshLambertMaterial({ color: { snow: "#ffffff", sand: "#d9bd88", forest: "#5b4a30", grass: "#5b4a30" }[ground.kind] || "#888", emissive: ground.kind === "snow" ? "#8fa3bd" : "#000", emissiveIntensity: 0.35 }), 400);
      debris.mesh.frustumCulled = false; debris.mesh.castShadow = true; scene.add(debris.mesh);
    }
    for (let i = 0; i < 400; i++) {
      const p = debris.list[i], u = p ? t - p.t : 0, y = p ? p.y + p.vy * u - 4.9 * u * u : -9;
      place(debris.mesh, i, p ? p.x + p.vx * u : 0, y, p ? p.z + p.vz * u : 0, p && y > p.y - 0.02 && u >= 0 ? p.r * (1 - u * 0.6) : 0);
    }
    debris.mesh.instanceMatrix.needsUpdate = true;
  }
  /** What is wrong with the picture now: a traveller who is not in it, or too small to see (asked by the renderer). */
  window.__studioCheck = () => travellers.flatMap((w) => {
    camera.updateMatrixWorld();
    if (film && !film.some((s) => { const on = Array.isArray(s.on) ? s.on : [s.on]; return time.value >= s.t && time.value < s.end && (on.includes(w) || on.includes(w.name)); })) return [];      // not in this shot
    const p = w.hero.getWorldPosition(new THREE.Vector3()), tip = p.clone().add(new THREE.Vector3(0, w.cast ? w.height - w.lowered(time.value) : w.leg * 2.2, 0)), low = (film ? tip.clone().lerp(p, 0.35) : p.clone()).project(camera), high = tip.project(camera);
    const x = (low.x + high.x) / 2, y = (low.y + high.y) / 2, tall = Math.abs(high.y - low.y) / 2;
    return [{ name: w.name, seen: low.z < 1 && Math.abs(x) < 0.97 && Math.abs(y) < 0.97, tall: Math.round(tall * 1000) / 1000 }];
  });

  // --- picture: scene, ambient occlusion, depth of field, bloom, grading
  // R11F: half the bytes to average, a fifth off every frame
  const layer = (w, h) => { const t = target(w, h, { samples: options.samples ?? 4, depthBuffer: true, format: THREE.RGBFormat, type: THREE.HalfFloatType, internalFormat: "R11F_G11F_B10F" }); t.depthTexture = new THREE.DepthTexture(w, h, THREE.UnsignedIntType); return t; };
  const back = layer(W, H), main = layer(FW, FH);
  const lay = Quad.mat(`varying vec2 vUv; uniform sampler2D tC,tD; void main(){ gl_FragColor=texture2D(tC,vUv); gl_FragDepth=texture2D(tD,vUv).x; }`, { tC: { value: back.texture }, tD: { value: back.depthTexture } });
  const under = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), lay); under.renderOrder = -1e9; under.frustumCulled = false; under.matrixAutoUpdate = false;
  Object.assign(lay, { depthTest: true, depthWrite: true, depthFunc: THREE.AlwaysDepth });
  const half = [W / 2, H / 2], quarter = [W / 4, H / 4];
  const ao = target(...half, { type: THREE.UnsignedByteType }), ao2 = target(...half, { type: THREE.UnsignedByteType }), soft = target(...half), soft2 = target(...half);
  const glow = [target(...quarter), target(...quarter), target(W / 12, H / 12), target(W / 12, H / 12)];
  const near = { value: camera.near }, far = { value: camera.far }, proj = { value: camera.projectionMatrix }, inv = { value: camera.projectionMatrixInverse };
  const depth = { value: main.depthTexture }, focus = { value: 8 }, aperture = { value: within(options.blur, 0, 2, 1) };
  const DEPTH = `uniform sampler2D tD; uniform float near,far; float z(vec2 u){ float d=texture2D(tD,u).x; return near*far/(far-d*(far-near)); }`;
  const aoMat = Quad.mat(`varying vec2 vUv; uniform mat4 proj,inv; uniform vec2 px; ${DEPTH}
    vec3 P(vec2 u){ float d=texture2D(tD,u).x; vec4 p=inv*vec4(vec3(u,d)*2.-1.,1.); return p.xyz/p.w; }
    void main(){ vec3 p=P(vUv); if(-p.z>60.){ gl_FragColor=vec4(1.); return; }
      vec3 n=normalize(cross(dFdx(p),dFdy(p))); vec2 k4=mod(floor(gl_FragCoord.xy),4.); float a=mod(k4.x*5.+k4.y*7.,16.)/16.*6.283, r=.55, o=0.;
      for(int i=0;i<9;i++){ float k=(float(i)+.6)/9.; vec2 dir=vec2(cos(a+float(i)*2.4),sin(a+float(i)*2.4))*k*r*proj[1][1]*.5/-p.z;
        dir.x*=px.y>0.?px.x/px.y:1.; vec3 q=P(vUv+dir)-p; float l=length(q)+1e-4; o+=max(dot(n,q/l)-.12,0.)*smoothstep(r*1.6,r*.3,l); }
      gl_FragColor=vec4(vec3(1.-clamp(o/9.*2.3,0.,.9)),1.); }`, { tD: depth, near, far, proj, inv, px: { value: new THREE.Vector2(H, W) } });
  // The circle of confusion in pixels of the half picture; the near side blurs less
  const COC = `uniform float focus,aperture; float coc(float d){ float c=(d-focus)/d; return clamp((c>0.?c*1.0:-c*.7)-.05,0.,1.)*aperture*${(H / 2 * 0.013).toFixed(2)}; }`;
  const dofMat = Quad.mat(`varying vec2 vUv; uniform sampler2D tC; uniform vec2 px; ${DEPTH} ${COC}
    void main(){ float c0=coc(z(vUv)); vec3 s=min(texture2D(tC,vUv).rgb,vec3(9.)); float w=1.; 
      for(int i=0;i<18;i++){ float k=sqrt((float(i)+.5)/18.), a=float(i)*2.39996; vec2 u=vUv+vec2(cos(a),sin(a))*k*max(c0,.6)*px; float c=coc(z(u)), m=step(k*max(c0,.6)-1.2,c); s+=min(texture2D(tC,u).rgb,vec3(9.))*m; w+=m; }
      gl_FragColor=vec4(s/w,1.); }`, { tC: { value: main.texture }, tD: depth, near, far, focus, aperture, px: { value: new THREE.Vector2(2 / W, 2 / H) } });
  const half1 = { value: new THREE.Vector2(2 / W, 2 / H) };
  const smooth = Quad.mat(`varying vec2 vUv; uniform sampler2D tC; uniform vec2 px; ${DEPTH} void main(){ float d=z(vUv), s=0., w=0.; for(int y=0;y<4;y++) for(int x=0;x<4;x++){ vec2 u=vUv+(vec2(float(x),float(y))-1.5)*px; float k=exp(-abs(z(u)-d)/(d*.02+.02))+1e-3; s+=texture2D(tC,u).r*k; w+=k; } gl_FragColor=vec4(vec3(s/w),1.); }`, { tC: { value: ao.texture }, tD: depth, near, far, px: half1 });
  const melt = Quad.mat(`varying vec2 vUv; uniform sampler2D tC; uniform vec2 px; ${DEPTH} ${COC} void main(){ float c0=min(coc(z(vUv)),4.)*.55; vec3 s=texture2D(tC,vUv).rgb; float w=1.; for(int i=0;i<8;i++){ float a=float(i)*.7854+.39; vec2 u=vUv+vec2(cos(a),sin(a))*c0*px; float m=step(.35*c0,coc(z(u))+.01); s+=texture2D(tC,u).rgb*m; w+=m; } gl_FragColor=vec4(s/w,1.); }`, { tC: { value: soft.texture }, tD: depth, near, far, focus, aperture, px: half1 });
  const bright = Quad.mat(`varying vec2 vUv; uniform sampler2D tC; void main(){ vec3 c=min(texture2D(tC,vUv).rgb,vec3(14.)); float l=max(c.r,max(c.g,c.b)); gl_FragColor=vec4(c*smoothstep(.95,2.2,l),1.); }`, { tC: { value: soft.texture } });
  const blur = Quad.mat(`varying vec2 vUv; uniform sampler2D tC; uniform vec2 d; void main(){ vec3 s=texture2D(tC,vUv).rgb*.1964; s+=(texture2D(tC,vUv+d*1.41).rgb+texture2D(tC,vUv-d*1.41).rgb)*.2969; s+=(texture2D(tC,vUv+d*3.29).rgb+texture2D(tC,vUv-d*3.29).rgb)*.0945; s+=(texture2D(tC,vUv+d*5.2).rgb+texture2D(tC,vUv-d*5.2).rgb)*.0104; gl_FragColor=vec4(s,1.); }`, { tC: { value: null }, d: { value: new THREE.Vector2() } });
  const grade = Quad.mat(`varying vec2 vUv; uniform sampler2D tC,tS,tA,tB,tG; uniform vec2 px,fine; uniform float exposure,uTime,saturation,contrast,fade; ${DEPTH} ${COC}
    vec3 aces(vec3 v){ v=mat3(.59719,.07600,.02840,.35458,.90834,.13383,.04823,.01566,.83777)*v; v=(v*(v+.0245786)-.000090537)/(v*(.983729*v+.4329510)+.238081); return clamp(mat3(1.60475,-.10208,-.00327,-.53108,1.10813,-.07276,-.07367,-.00605,1.07602)*v,0.,1.); }
    vec3 soft(vec2 u){ vec2 e=px*.75; return (texture2D(tS,u+e).rgb+texture2D(tS,u-e).rgb+texture2D(tS,u+vec2(e.x,-e.y)).rgb+texture2D(tS,u+vec2(-e.x,e.y)).rgb)*.25; }
    vec3 T(vec2 u){ return min(texture2D(tC,u).rgb,vec3(30.)); }
    void main(){ float d=z(vUv); vec2 e=fine; vec3 m=T(vUv), near4=(T(vUv+vec2(e.x,0.))+T(vUv-vec2(e.x,0.))+T(vUv+vec2(0.,e.y))+T(vUv-vec2(0.,e.y)))*.25;
      vec3 c=mix(clamp(m+(m-near4)*.55,min(m,near4)*.8,max(m,near4)*1.2),soft(vUv),smoothstep(.5,1.6,coc(d)));
      float a=texture2D(tA,vUv).r;
      c*=mix(vec3(1.),mix(vec3(.16,.15,.19),vec3(1.),a),.72);
      c+=texture2D(tB,vUv).rgb*.10+texture2D(tG,vUv).rgb*.13;
      c=aces(c*exposure*1.75); float l=dot(c,vec3(.2126,.7152,.0722)); c=mix(vec3(l),c,saturation); c=mix(c,c*c*(3.-2.*c),contrast);
      vec2 q=vUv-.5; c*=1.-dot(q,q)*.55; c=mix(c*12.92,1.055*pow(max(c,1e-5),vec3(.41666))-.055,step(.0031308,c));
      c*=fade; c+=(fract(sin(dot(gl_FragCoord.xy+uTime*61.,vec2(12.9898,78.233)))*43758.5453)-.5)*.007; gl_FragColor=vec4(c,1.); }`,
    { tC: { value: main.texture }, tS: { value: soft2.texture }, tA: { value: ao2.texture }, tB: { value: glow[0].texture }, tG: { value: glow[2].texture }, tD: depth, near, far, focus, aperture,
      px: { value: new THREE.Vector2(1 / W, 1 / H).multiplyScalar(2) }, fine: { value: new THREE.Vector2(0.7 / FW, 0.7 / FH) }, exposure: { value: within(options.exposure, 0.3, 2.5, look.exposure) }, uTime: time, saturation: { value: within(options.saturation, 0, 1.6, 0.94) }, contrast: { value: within(options.contrast, 0, 1, 0.35) }, fade: { value: 1 } });
  const blurInto = (from, tmp, to, w, h, k) => { blur.uniforms.tC.value = from.texture; blur.uniforms.d.value.set(k / w, 0); quad.draw(blur, tmp); blur.uniforms.tC.value = tmp.texture; blur.uniforms.d.value.set(0, k / h); quad.draw(blur, to); };

  grade.uniforms.tS.value = soft2.texture;
  function draw() {
    standing.value = contacts.reduce((n, c, i) => (c.w > 0 ? i + 1 : n), 0);
    const texel = reach * 2 / 2048, sx = focusAt.dot(sunX), sy = focusAt.dot(sunY);      // whole steps of the shadow map, or its edges crawl
    sun.target.position.copy(focusAt).addScaledVector(sunX, Math.round(sx / texel) * texel - sx).addScaledVector(sunY, Math.round(sy / texel) * texel - sy); sun.position.copy(sun.target.position).addScaledVector(sunDir, 50);
    // from the camera's side when the sun is behind the scene, so that faces are never black
    rim.target.position.copy(focusAt); rim.position.copy(camera.position).add(new THREE.Vector3(-3, 4, 0));
    camera.updateMatrixWorld(); for (const f of furs) f();
    focus.value = Math.max(0.3, camera.position.distanceTo(focusAt));
    const sky = scene.background, shadows = renderer.shadowMap;
    camera.layers.set(LAND); renderer.setRenderTarget(back); renderer.render(scene, camera);
    // the land is the first thing drawn in the same pass: every pass into a smoothed picture is averaged again, and that is the dearest step
    camera.layers.set(0); scene.background = null; shadows.autoUpdate = false; scene.add(under); renderer.setRenderTarget(main); renderer.render(scene, camera);
    scene.remove(under); scene.background = sky; shadows.autoUpdate = true;
    quad.draw(aoMat, ao); quad.draw(smooth, ao2); quad.draw(dofMat, soft); quad.draw(melt, soft2);
    quad.draw(bright, glow[0]); blurInto(glow[0], glow[1], glow[0], W / 4, H / 4, 1.2); blurInto(glow[0], glow[3], glow[2], W / 12, H / 12, 2.2);
    quad.draw(grade, null);
  }

  /** Runs the clip: `frame(t)` moves things, t in seconds from 0. Call it last. */
  function start(frame) {
    // A forest has trees all round, also when the page placed only the one its story needs
    if (ground.kind === "forest" && woods.every((w) => w.asked.at && w.asked.forest !== false)) trees({ ...(woods[0] || {}).asked, at: undefined });
    scene.traverse((o) => { if (o.isLight) o.layers.enable(LAND); });
    cast.settle(); if (asked) shots(asked);             // now that every chair and wall stands
    window.__studioStarted = true; if (film) window.__studioShots = film.map((s) => (s.t + Math.min(s.end, window.__studioSeconds || s.end)) / 2);
    const play = (t) => { time.value = t; move(t); for (const w of travellers) w.update(t); move(t); if (frame) frame(t); for (const f of ticks) f(t); };
    // Asked once by the renderer, on a page that is thrown away afterwards: every frame is played, none is drawn
    window.__studioAudit = (seconds, fps) => audit({ THREE, scene, camera, ground, cast: cast.cast, travellers, held: cast.held, solids, film, step: play, seconds, fps, shotSees: (s) => hidden(s, (Array.isArray(s.on) ? s.on : [s.on]).map((w) => (typeof w === "string" ? travellers.find((x) => x.name === w) : w)).filter((w) => w && w.hero && w.eye), solids()) });
    const from = performance.now();
    const tick = () => {
      requestAnimationFrame(tick);
      if (window.__motionSkip) return;                    // only the picture that is recorded is worth drawing
      const t = Math.max(0, performance.now() - from) / 1000;
      play(t); throwDebris(t);
      const end = window.__studioSeconds; grade.uniforms.fade.value = (dark.in ? ramp(t, -0.02, dark.in) : 1) * (dark.out && end ? 1 - ramp(t, end - dark.out, end - 0.04) : 1);
      draw();
    };
    tick();
  }

  const cast = actors({ furs, scene, camera, mat, physical, ground, time, lit, grain, press, kick, openPrints, again, contacts, SOFT, ways, clearWay, travellers, add, sphere, box, eye, worn, rounded, seatNear });
  return { actor: cast.actor, film: shots, fade, line, lineEnd, voice: spoken, seconds: window.__studioSeconds || 0, worn, THREE, scene, camera, renderer, sun, mat, look, main, grain, add, sphere, capsule, box, eye, fur, land, grass, trees, rocks, motes, travel, follow, shot, start, draw,
    groundY: (x, z) => ground.y(x, z), focus: (v) => focusAt.copy(v.isObject3D ? v.getWorldPosition(new THREE.Vector3()) : V(v)), onFrame: (f) => ticks.push(f) };
}
