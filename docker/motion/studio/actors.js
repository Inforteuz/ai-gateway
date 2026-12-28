// Ready characters that act (2026-12-28). A script says "he stops, kneels and holds out his hand"; the models could
// only write a page where somebody slides past, because every pose had to be built from sin(t). Here are people, a
// robot and animals with one skin over a skeleton (sculpt.js), and a list of actions in plain words: actor.play([...]).
import * as THREE from "https://studio.local/three.module.min.js";
import { mergeGeometries } from "https://studio.local/BufferGeometryUtils.js";
import { RoundedBoxGeometry } from "https://studio.local/RoundedBoxGeometry.js";
import { sculpt } from "https://studio.local/sculpt.js";
import { journey } from "https://studio.local/gait.js";

const TAU = Math.PI * 2, UP = new THREE.Vector3(0, 1, 0);
const V = (x = 0, y = 0, z = 0) => (Array.isArray(x) ? new THREE.Vector3(...x) : x && x.isVector3 ? x.clone() : new THREE.Vector3(x, y, z));
const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x)), mix = (a, b, f) => a + (b - a) * f;
const ease = (x) => { x = clamp(x); return x * x * (3 - 2 * x); }, ramp = (t, a, b) => ease((t - a) / (b - a || 1e-6));
const near = (a) => Math.atan2(Math.sin(a), Math.cos(a));         // an angle as the short way round
const rgb = (c) => { const k = new THREE.Color(c); return [k.r, k.g, k.b]; };
const shade = (c, k, to = "#000") => "#" + new THREE.Color(c).lerp(new THREE.Color(to), k).getHexString();
const Q = (x = 0, y = 0, z = 0, order = "YXZ") => new THREE.Quaternion().setFromEuler(new THREE.Euler(x, y, z, order));

/** The turn that takes the rest pose of a bone (direction d0, side r0) to direction d, side r. */
const basis = (d, r) => { const y = d.clone().normalize(), x = r.clone().addScaledVector(y, -r.dot(y)); if (x.lengthSq() < 1e-8) x.set(y.y, -y.x, y.z + 0.01).addScaledVector(y, -(y.y * y.x - y.x * y.y + (y.z + 0.01) * y.z)); x.normalize(); return new THREE.Quaternion().setFromRotationMatrix(new THREE.Matrix4().makeBasis(x, y, new THREE.Vector3().crossVectors(x, y))); };
const from = (d0, r0, d, r) => basis(d, r).multiply(basis(d0, r0).invert());
/** Two bones from a towards b: the joint between them, bent to the side of `pole`, and where the end really is. */
function reach(a, b, l1, l2, pole) {
  const dir = b.clone().sub(a), far = clamp(dir.length(), Math.abs(l1 - l2) + 0.02 * l1, (l1 + l2) * 0.9995); dir.normalize();
  const x = (l1 * l1 - l2 * l2 + far * far) / (2 * far), side = pole.clone().addScaledVector(dir, -pole.dot(dir)).normalize();
  return { mid: a.clone().addScaledVector(dir, x).addScaledVector(side, Math.sqrt(Math.max(0, l1 * l1 - x * x))), end: a.clone().addScaledVector(dir, far) };
}

// What each word does: the group it belongs to (one of a group at a time), seconds it lasts (0: until the next of its
// group), and whether it turns the character towards `at`
const VERBS = {
  walk: ["go"], run: ["go"], hop: ["go"], trot: ["go"], sneak: ["go"], turn: ["turn"],
  stand: ["posture", 0], kneel: ["posture", 0, 1], crouch: ["posture", 0, 1], sit: ["posture", 0], lie: ["posture", 0], sleep: ["posture", 0], bow: ["bend", 1.8, 1],
  look: ["look", 0], talk: ["talk", 2.5, 1], say: ["talk", 2.5, 1], bark: ["talk", 1.2],
  wave: ["hand", 2.2, 1], point: ["hand", 2, 1], reach: ["hand", 0, 1], give: ["hand", 0, 1], pet: ["hand", 0, 1], hug: ["hand", 0, 1], hold: ["hand", 0], carry: ["hand", 0], drop: ["hand", 0.6],
  think: ["hand", 0], clap: ["hand", 2.2], cheer: ["hand", 2.2], shrug: ["hand", 1.4], cry: ["hand", 0], "cover face": ["hand", 0], "hands on hips": ["hand", 0], "cross arms": ["hand", 0], pray: ["hand", 0], eat: ["hand", 0], write: ["hand", 0], "wipe tears": ["hand", 1.8],
  nod: ["head", 1.4], "shake head": ["head", 1.6], tilt: ["head", 0], sniff: ["head", 2, 1], nuzzle: ["head", 0, 1], howl: ["head", 2.2],
  smile: ["mood", 0], happy: ["mood", 0], laugh: ["mood", 2.4], sad: ["mood", 0], angry: ["mood", 0], surprised: ["mood", 0], scared: ["mood", 0], calm: ["mood", 0], sleepy: ["mood", 0], love: ["mood", 0],
  jump: ["jump", 0.9], dance: ["dance", 0], tremble: ["shiver", 0], wag: ["tail", 0], breathe: ["breath", 0], blink: ["blink", 0.3],
};
const SAME = { smiles: "smile", grin: "smile", joy: "happy", kneels: "kneel", squat: "crouch", "sit down": "sit", "lie down": "lie", "stand up": "stand", rise: "stand", stop: "stand", idle: "stand", stare: "look", watch: "look", "look at": "look", "look around": "look", speak: "talk", stroke: "pet", touch: "reach", offer: "give", take: "reach", grab: "reach", pick: "reach", "pick up": "reach", applaud: "clap", celebrate: "cheer", "raise arms": "cheer", weep: "cry", fear: "scared", afraid: "scared", shiver: "tremble", shake: "tremble", go: "walk", move: "walk", come: "walk", approach: "walk", gallop: "run", head: "nod", neutral: "calm", surprise: "surprised", wonder: "surprised", anger: "angry", sadness: "sad", greet: "wave", hello: "wave" };
const MOODS = { // smile, eyes wide open, brows: height and slant (inner ends up = sad), lids
  calm: [0.05, 0, 0, 0, 0], smile: [0.8, 0, 0.25, 0, 0.1], happy: [1, 0.05, 0.4, 0, 0.16], laugh: [1, 0, 0.5, 0, 0.5], love: [0.8, 0, 0.4, 0.25, 0.28], sad: [-0.75, 0, 0.1, 0.9, 0.3],
  angry: [-0.5, 0, -0.7, -0.9, 0.22], surprised: [0, 0.35, 1, 0.1, -0.1], scared: [-0.45, 0.3, 0.9, 0.8, -0.06], sleepy: [0, 0, -0.1, 0.1, 0.55],
};

export function actors(K) {
  const { scene, mat, physical, ground, time, lit, grain, press, kick, openPrints, again, contacts, SOFT, ways, clearWay, travellers, seatNear } = K;
  const cast = [];
  window.__studioSteps = window.__studioSteps || [];

  // --- surfaces ------------------------------------------------------------------------------------------------------
  /** Pores, weave or strands from the rest position: a sculpted body has no picture wrapped round it. */
  function textured(m, { scale = 60, depth = 0.0006, weave = 0, streak = null, tint = 0.12, folds = 0 }) {
    // three.js tells programs apart by the text of the function below, which is the same for skin, hair and cloth
    m.customProgramCacheKey = () => `textured ${[scale, depth, weave, streak, tint, folds].join("|")}`;
    m.onBeforeCompile = (s) => {
      s.uniforms.uGrain = { value: grain };
      s.vertexShader = s.vertexShader.replace("#include <common>", "#include <common>\nvarying vec3 vRest,vRestN;").replace("#include <begin_vertex>", "#include <begin_vertex>\nvRest=position; vRestN=normal;");
      const p = streak ? `vRest*vec3(${streak.join(",")})` : `vRest*${scale.toFixed(1)}`;
      s.fragmentShader = s.fragmentShader.replace("#include <common>", `#include <common>\nvarying vec3 vRest,vRestN; uniform sampler2D uGrain;
        float rough3(vec3 q){ vec3 w=abs(vRestN); w=w*w; w/=w.x+w.y+w.z; return texture2D(uGrain,q.zy*.1).r*w.x+texture2D(uGrain,q.xz*.1).r*w.y+texture2D(uGrain,q.xy*.1).r*w.z; }
        float crease(float x){ float r=.5+.5*sin(x); return r*r*r; }
        float folds3(vec3 q){ float w=sin(q.y*5.+q.z*6.)+.5*sin(q.y*11.-q.x*8.); return .75*crease(q.x*19.+2.4*w)+.75*crease(q.z*21.+q.y*4.+2.2*w)+.55*crease(q.y*26.+3.4*sin(q.x*7.+q.z*8.)+w)*smoothstep(-.3,.7,sin(q.y*8.+q.x*4.))+.25*sin(q.x*9.+q.z*7.); }
        float relief(){ float h=rough3(${p}); ${weave ? `h=h*.5+.25*(sin(vRest.y*${(weave * 6.283).toFixed(1)})*sin((vRest.x+vRest.z)*${(weave * 6.283).toFixed(1)}));` : ""} ${folds ? "h=h*.5+folds3(vRest)*17.;" : ""} return h; }`)
        .replace("#include <color_fragment>", `#include <color_fragment>\ndiffuseColor.rgb*=1.+(rough3(${p})-.5)*${(tint * 2).toFixed(3)};`)
        .replace("#include <normal_fragment_maps>", `{ float h=relief(); vec2 dh=vec2(dFdx(h),dFdy(h))*${depth.toFixed(5)}; vec3 sx=dFdx(-vViewPosition), sy=dFdy(-vViewPosition), r1=cross(sy,normal), r2=cross(normal,sx); float det=dot(sx,r1)*faceDirection;
          vec3 g=sign(det)*(dh.x*r1+dh.y*r2); normal=normalize(abs(det)*normal-g); }`);
    };
    return m;
  }
  const flesh = (o) => textured(physical({ color: "#fff", vertexColors: true, roughness: 0.5, sheen: 0.7, sheenColor: new THREE.Color("#ff7a5c"), sheenRoughness: 0.45, ...o }), { scale: 260, depth: 0.00035, tint: 0.10 });
  const fabric = (color, { weave = 0, ...o } = {}) => textured(physical({ color, roughness: 0.92, sheen: 0.6, sheenRoughness: 0.5, sheenColor: new THREE.Color(color).lerp(new THREE.Color("#fff"), 0.25), ...o }), { scale: 1500, depth: 0.0006, weave, tint: 0.10, folds: 1 });

  // --- a skeleton: bones by name, each with a rest position; pose() gives where it is now
  function rig(names, rest, hero) {
    const id = Object.fromEntries(names.map((n, i) => [n, i]));
    const bones = names.map(() => { const b = new THREE.Bone(); b.matrixAutoUpdate = false; b.matrixWorldAutoUpdate = false; return b; });
    const skeleton = new THREE.Skeleton(bones, names.map((n) => new THREE.Matrix4().makeTranslation(...rest[n].map((v) => -v))));
    const sockets = {}, one = new THREE.Vector3(1, 1, 1), local = names.map(() => new THREE.Matrix4());
    const socket = (n) => { if (!sockets[n]) { sockets[n] = new THREE.Group(); sockets[n].matrixAutoUpdate = false; hero.add(sockets[n]); } return sockets[n]; };
    const set = (n, p, q, s) => { const i = id[n]; local[i].compose(p, q, s || one); };
    const done = () => { hero.updateMatrixWorld(true); for (const n of names) { const i = id[n]; bones[i].matrixWorld.multiplyMatrices(hero.matrixWorld, local[i]); if (sockets[n]) { sockets[n].matrix.copy(local[i]).multiply(new THREE.Matrix4().makeTranslation(...rest[n].map((v) => -v))); sockets[n].matrixWorldNeedsUpdate = true; } } hero.updateMatrixWorld(true); };
    const geometry = (parts, cell, blend) => {
      const m = sculpt(parts.map((p) => ({ ...p, bone: id[p.bone] ?? 0, color: p.color === undefined ? undefined : Array.isArray(p.color) ? p.color : rgb(p.color) })), cell, blend), g = new THREE.BufferGeometry();
      for (const [k, n] of [["position", 3], ["normal", 3], ["color", 3], ["skinIndex", 4], ["skinWeight", 4], ["fur", 1]]) g.setAttribute(k, new THREE.BufferAttribute(m[k], n));
      g.setIndex(new THREE.BufferAttribute(m.index, 1)); return g;
    };
    const wear = (g, material) => { const m = new THREE.SkinnedMesh(g, material); m.bind(skeleton, new THREE.Matrix4()); m.frustumCulled = false; m.castShadow = m.receiveShadow = true; hero.add(m); return m; };
    const skin = (parts, material, cell, blend) => wear(geometry(parts, cell, blend), material);
    return { id, rest, set, done, socket, skin, wear, geometry, local, world: (n) => bones[id[n]].matrixWorld };
  }

  /** Cloth under the arm: next to each other one point hung on the arm and one on the chest, and the arm coming down folded
   *  them into a black pocket. Here every point near those places takes the mean of its neighbours' bones. */
  function soften(g, places, times) {
    const P = g.attributes.position.array, I = g.attributes.skinIndex.array, W = g.attributes.skinWeight.array, near2 = new Map(), n = P.length / 3;
    for (let v = 0; v < n; v++) for (const { at, r } of places) { const d = Math.hypot(P[v * 3] - at[0], P[v * 3 + 1] - at[1], P[v * 3 + 2] - at[2]); if (d < r) near2.set(v, { k: 1 - ramp(d, r * 0.55, r), next: new Set(), w: null }); }
    const of = (v) => { const m = new Map(); for (let i = 0; i < 4; i++) if (W[v * 4 + i] > 0) m.set(I[v * 4 + i], (m.get(I[v * 4 + i]) || 0) + W[v * 4 + i]); return m; }, all = new Map(), get = (v) => { if (!all.has(v)) all.set(v, of(v)); return all.get(v); };
    const ix = g.index.array; for (let i = 0; i < ix.length; i += 3) for (let k = 0; k < 3; k++) { const e = near2.get(ix[i + k]); if (e) { e.next.add(ix[i + (k + 1) % 3]); e.next.add(ix[i + (k + 2) % 3]); } }
    for (let q = 0; q < times; q++) {
      for (const [v, e] of near2) { const m = new Map(); for (const [b, w] of get(v)) m.set(b, w * (1 - 0.6 * e.k)); for (const o of e.next) for (const [b, w] of get(o)) m.set(b, (m.get(b) || 0) + w * 0.6 * e.k / e.next.size); e.w = m; }
      for (const [v, e] of near2) all.set(v, e.w);
    }
    for (const v of near2.keys()) { const top = [...get(v)].sort((a, b) => b[1] - a[1]).slice(0, 4), sum = top.reduce((a, b) => a + b[1], 0) || 1; for (let i = 0; i < 4; i++) { I[v * 4 + i] = top[i] ? top[i][0] : 0; W[v * 4 + i] = top[i] ? top[i][1] / sum : 0; } }
    return g;
  }

  const furs = K.furs;
  /** Fur or hair over a sculpted skin: thin shells, each strand rooted in one place. `length` in metres. */
  function coat(r, g, { shell = g, length = 0.03, density = 420, layers = 20, comb = [0, -0.5, -0.7], thin = 0.55, gloss = 0, root = 0.42 }) {
    const under = r.wear(g, physical({ vertexColors: true, color: new THREE.Color(root, root, root), roughness: 1 }));
    const many = { value: layers }, m = new THREE.MeshLambertMaterial({ vertexColors: true });
    m.customProgramCacheKey = () => `coat ${[length, density, comb, thin, gloss].join("|")}`;      // two animals, two coats
    m.onBeforeCompile = (s) => {
      lit(s); Object.assign(s.uniforms, { uTime: time, uLayers: many });
      s.vertexShader = s.vertexShader.replace("#include <common>", "#include <common>\nattribute float fur; uniform float uTime,uLayers; varying float vL; varying vec3 vP;")
        .replace("#include <begin_vertex>", `float layer=float(gl_InstanceID+1)/uLayers; vL=layer; vP=position; float long_=${length.toFixed(4)}*fur; float gust=sin(uTime*2.1+position.x*9.+position.y*7.)*.06;
          vec3 lay=vec3(${comb.map((v) => v.toFixed(3)).join(",")}); lay-=normal*dot(lay,normal)*.8; vec3 transformed=position+(normal*(layer-.12*layer*layer)+(lay+vec3(gust,0.,gust))*layer*layer)*long_; if(fur<.04) transformed=position-normal*.002;`);
      s.fragmentShader = s.fragmentShader.replace("#include <common>", `#include <common>\nvarying float vL; varying vec3 vP;
          float h3(vec3 p){ p=fract(p*vec3(.1031,.1030,.0973)); p+=dot(p,p.yxz+33.33); return fract((p.x+p.y)*p.z); }`)
        .replace("#include <color_fragment>", `#include <color_fragment>
          { vec3 q=vP*${density.toFixed(1)}; q+=1.7*sin(q.yzx*.13+1.3*sin(q.zxy*.09)); vec3 c=floor(q); float r=h3(c), d=length(fract(q)-.5+.3*(vec3(h3(c+7.),h3(c+13.),h3(c+19.))-.5));
            if(d>mix(.72,${(0.10 + (1 - thin) * 0.2).toFixed(2)},vL)||vL>.5+.5*r) discard;
            float coatTone=.5+.5*sin(vP.x*13.+2.*sin(vP.y*11.+vP.z*5.))*sin(vP.z*9.+1.7*sin(vP.y*7.)); diffuseColor.rgb=mix(vec3(dot(diffuseColor.rgb,vec3(.3,.59,.11))),diffuseColor.rgb,.86)*mix(.80,1.10,coatTone);
            float tuft=h3(floor(vP*${(density * 0.12).toFixed(1)})); diffuseColor.rgb*=mix(${root.toFixed(2)},1.06,smoothstep(0.,.8,vL))*(.80+.30*r)*(.90+.18*tuft); ${gloss ? `diffuseColor.rgb+=${gloss.toFixed(2)}*vL*r*r;` : ""} }`);
    };
    const shells = new THREE.InstancedBufferGeometry(); shells.index = shell.index;
    for (const k of Object.keys(shell.attributes)) shells.setAttribute(k, shell.attributes[k]);
    shells.instanceCount = layers;
    const hair = r.wear(shells, m); hair.castShadow = false;
    const eye = new THREE.Vector3(), place = new THREE.Vector3();
    furs.push(() => { const far = eye.setFromMatrixPosition(K.camera.matrixWorld).distanceTo(place.setFromMatrixPosition(under.matrixWorld)), px = length / Math.max(0.3, far) / Math.tan(K.camera.fov * Math.PI / 360) * 540; many.value = shells.instanceCount = Math.round(clamp(px * 0.75, 5, layers)); });
    return [under, hair];
  }

  /** Eyeballs with lids that close. Returns set({ yaw, pitch, lid, wide }). */
  function eyes(r, bone, list, { iris, size, lid, lashes = "#1c1512", pupil }) {
    const s = r.socket(bone), made = list.map(({ at, out = 0 }) => {
      const g = new THREE.Group(); g.position.set(...at); g.rotation.y = out; s.add(g);
      const ball = K.eye(size, iris, [0, 0, 0], g, pupil), skin = lid.isMaterial ? lid : physical({ color: lid, roughness: 0.6 });
      const dome = (k, a) => new THREE.SphereGeometry(size * k, 32, 14, 0, TAU, 0, a);
      const top = new THREE.Group(), low = new THREE.Group(); g.add(top, low);
      const cap = new THREE.Mesh(dome(1.085, Math.PI / 2), skin); cap.castShadow = cap.receiveShadow = true; top.add(cap);
      const lash = new THREE.Mesh(new THREE.TorusGeometry(size * 1.09, size * 0.045, 8, 40, Math.PI), new THREE.MeshStandardMaterial({ color: lashes, roughness: 0.8 })); lash.rotation.x = Math.PI / 2; top.add(lash);
      const under = new THREE.Mesh(dome(1.07, Math.PI / 2), skin); under.rotation.x = Math.PI; low.add(under);
      return { ball, top, low, out };
    });
    return ({ yaw = 0, pitch = 0, lid: close = 0, wide = 0, smile = 0 }) => { for (const e of made) { e.ball.rotation.set(clamp(pitch, -0.45, 0.45), clamp(yaw, -0.6, 0.6) - e.out * 0.6, 0); e.top.rotation.x = mix(-0.46 - wide * 0.45 + clamp(pitch, -0.3, 0.4) * 0.5, 0.42, clamp(close)); e.low.rotation.x = mix(0.50 + wide * 0.2, 0.36, clamp(close * 0.4 + Math.max(0, smile) * 0.35)); } };
  }

  /** A mouth on a sculpted face: lips that follow the speech and the mood, dark between them, teeth. Returns set(open, smile). */
  function mouth(face, parent, { hh, y0, lip, full = 1, wide = 0.09 }) {
    const at = face.attributes.position, Y = y0 + 0.248 * hh, near2 = [];
    for (let i = 0; i < at.count; i++) if (at.getZ(i) > 0 && Math.abs(at.getX(i)) < 0.2 * hh && Math.abs(at.getY(i) - Y) < 0.22 * hh) near2.push([at.getX(i), at.getY(i), at.getZ(i)]);
    const N = 26, M = 26, grid = new Float32Array(N * M);     // how far the face comes forward, looked up while he talks
    for (let j = 0; j < M; j++) for (let i = 0; i < N; i++) { const x = (i / (N - 1) - 0.5) * 0.32 * hh, y = Y + (j / (M - 1) - 0.5) * 0.36 * hh; let z = 0, w = 0; for (const p of near2) { const d = ((p[0] - x) ** 2 + (p[1] - y) ** 2) / (0.016 * hh) ** 2; if (d > 9) continue; const k = Math.exp(-d) * (p[2] > 0.12 * hh ? 1 : 0); z += p[2] * k; w += k; } grid[j * N + i] = w ? z / w : 0.2 * hh; }
    const surface = (x, y) => { const u = clamp((x / (0.32 * hh) + 0.5) * (N - 1), 0, N - 1.001), v = clamp(((y - Y) / (0.36 * hh) + 0.5) * (M - 1), 0, M - 1.001), i = Math.floor(u), j = Math.floor(v), f = u - i, g = v - j, q = (a, b) => grid[(j + b) * N + i + a]; return mix(mix(q(0, 0), q(1, 0), f), mix(q(0, 1), q(1, 1), f), g); };
    const S = 28, T = 12, tube = () => { const g = new THREE.BufferGeometry(), idx = []; g.setAttribute("position", new THREE.BufferAttribute(new Float32Array((S + 1) * T * 3), 3)); for (let i = 0; i < S; i++) for (let k = 0; k < T; k++) { const a = i * T + k, b = i * T + (k + 1) % T; idx.push(a, a + T, b, b, a + T, b + T); } g.setIndex(idx); return g; };
    const lips = physical({ color: lip, roughness: 0.36, clearcoat: 0.25, clearcoatRoughness: 0.4, side: THREE.DoubleSide }), up = new THREE.Mesh(tube(), lips), low = new THREE.Mesh(tube(), lips), R = 7, hole = new THREE.BufferGeometry(), idx = [], tint = [];
    hole.setAttribute("position", new THREE.BufferAttribute(new Float32Array((S + 1) * (R + 1) * 3), 3));
    for (let i = 0; i <= S; i++) for (let k = 0; k <= R; k++) { const side = Math.abs(i / S * 2 - 1); tint.push(...rgb(k <= 2 && side < 0.82 ? "#efe9df" : k >= 6 && side < 0.6 ? "#a8443f" : "#2a0d0d")); if (i < S && k < R) { const a = i * (R + 1) + k; idx.push(a, a + 1, a + R + 1, a + 1, a + R + 2, a + R + 1); } }
    hole.setAttribute("color", new THREE.Float32BufferAttribute(tint, 3)); hole.setIndex(idx); const inner = new THREE.Mesh(hole, new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.4, side: THREE.DoubleSide }));
    for (const m of [up, low, inner]) { m.frustumCulled = false; m.receiveShadow = true; parent.add(m); }
    return (open, smile) => {
      open = clamp(open); const w = wide * hh * (1 + 0.24 * Math.max(0, smile) - 0.16 * open * (1 - Math.max(0, smile)) - 0.06 * Math.max(0, -smile)), corner = 0.042 * smile * hh, P = up.geometry.attributes.position, Q2 = low.geometry.attributes.position, H = hole.attributes.position;
      const top = (u) => Y + corner * u * u + (0.006 + 0.020 * open - 0.016 * Math.max(0, smile)) * hh * (1 - u * u) + 0.009 * hh * Math.exp(-(((Math.abs(u) - 0.24) / 0.16) ** 2)) - 0.004 * hh * Math.exp(-((u / 0.1) ** 2)), bottom = (u) => Y + corner * u * u - (0.008 + 0.105 * open + 0.016 * Math.max(0, smile)) * hh * (1 - Math.abs(u) ** 2.3);
      for (let i = 0; i <= S; i++) {
        const u = i / S * 2 - 1, x = u * w, thin = Math.pow(Math.max(0, 1 - u * u), 0.55), yu = top(u), yl = Math.min(bottom(u), yu - 0.0005 * hh);
        for (const [pos, y, r, s] of [[P, yu, (0.0165 * thin + 0.0035) * hh * full, 1], [Q2, yl, (0.0205 * thin + 0.0035) * hh * full, -1]]) { const yc = y + s * r * 0.55, z = surface(x, yc) - r * 0.10; for (let k = 0; k < T; k++) { const a = k / T * TAU; pos.setXYZ(i * T + k, x, yc + Math.sin(a) * r * 0.92, z + Math.cos(a) * r * 0.80); } }
        for (let k = 0; k <= R; k++) { const f = k / R, teeth = 0.030 * hh, y = k <= 2 ? Math.max(yl, yu - teeth * f * R / 2) : mix(Math.max(yl, yu - teeth), yl, (k - 2) / (R - 2)); H.setXYZ(i * (R + 1) + k, x, y, surface(x, y) + 0.0045 * hh); }
      }
      P.needsUpdate = Q2.needsUpdate = H.needsUpdate = true; for (const g of [up.geometry, low.geometry, hole]) g.computeVertexNormals();
    };
  }

  // --- the timeline: where he is, what he does ----------------------------------------------------------------------
  const pointOf = (at, t, from) => { // a place: [x,z], [x,y,z], another character (his face, or his hand's height)
    if (!at) return null;
    if (typeof at === "string") at = cast.find((a) => a.name === at) || null;
    if (!at) return null;
    if (at.eye) return at.eye(t);
    if (at.isObject3D) return at.getWorldPosition(new THREE.Vector3());
    if (at.isVector3) return at.clone();
    return at.length === 2 ? new THREE.Vector3(at[0], from ?? 0.8, at[1]) : V(at);
  };

  const whoOf = (at) => (typeof at === "string" ? cast.find((a) => a.name === at) : at && at.eye ? at : null);

  /** How far apart two people stand who hug: a body's width, more when one bends down to the other. */
  const near2 = (a, b) => 0.088 * (a.height + b.height) + 0.14 * Math.abs(a.height - b.height);
  function director(who, o) {
    const four = who.four, leg = who.leg, acts = [];
    let segments = [], turns = [], steps = [], shifts = [], rooms = {}, ready = false, busy = false, stands = [];
    const start = { x: (o.at || [0, 0])[0], z: (o.at || [0, 0]).length === 3 ? o.at[2] : (o.at || [0, 0])[1], turn: 0 }, told = { x: start.x, z: start.z };
    const facing = (a, p, t) => { if (typeof a === "number") return a; const q = pointOf(a, t); return q ? Math.atan2(q.x - p.x, q.z - p.z) : 0; };
    const play = (list) => {
      for (const a of Array.isArray(list) ? list : [list]) {
        let verb = String(a.do || a.action || "").toLowerCase().trim(); verb = SAME[verb] || verb;
        if (!VERBS[verb]) throw new Error(`${who.name}: there is no action "${a.do}". Known actions: ${Object.keys(VERBS).join(", ")}`);
        const t = Number(a.t ?? 0); if (!Number.isFinite(t)) throw new Error(`${who.name}: "${verb}" needs t, the second it starts`);
        acts.push({ ...a, do: verb, t, group: VERBS[verb][0] });
      }
      acts.sort((p, q) => p.t - q.t); ready = false;
      return who;
    };
    function compile() {
      if (ready || busy) return; busy = true;
      segments = []; turns = []; steps = []; shifts = []; Object.assign(start, told, { stand: undefined });
      const chair = (a) => !four && a && a.do === "sit" && Number(a.seat ?? a.on) > 0.2, reachOut = who.thigh || 0; let seated = null;
      const nextPose = (n) => { for (let i = n + 1; i < acts.length; i++) { if (acts[i].group === "posture") return acts[i]; if (acts[i].group === "go") return null; } return null; };
      // the seat as it was built, not as it was guessed: its middle and its height
      const onSeat = (a, p, way) => { a.told = a.told ?? Number(a.seat ?? a.on); const q = seatNear(p.x, p.z, a.told, way); if (!q) return p; a.seat = q.high; return { x: q.x, z: q.z }; };
      const step = (t, dx, dz) => { shifts.push({ from: t, to: t + 0.55, dx, dz }); turns.push({ from: t, to: t + 0.5, a: turn, b: turn, x: here.x, z: here.z }); here = { x: here.x + dx, z: here.z + dz }; };
      const makeRoom = (t) => { for (const r of Object.values(rooms)) if (!r.done && r.t <= t) { r.done = true; step(Math.max(r.t, free), r.x - here.x, r.z - here.z); } };
      for (const r of Object.values(rooms)) r.done = false; for (const a of acts) a.risen = false;
      const rise = (t) => { if (!seated) return; const t0 = Math.max(t, free), dx = Math.sin(turn) * reachOut, dz = Math.cos(turn) * reachOut; seated.end = t0 + 0.9; seated.risen = true; shifts.push({ from: t0 + 0.3, to: t0 + 0.9, dx, dz }); here = { x: here.x + dx, z: here.z + dz }; free = t0 + 0.9; seated = null;
        for (const c of cast) if (c !== who && !c.four) {       // whoever stands right before the seat steps back for him
          const p = c.at(free), was = { x: here.x - dx, z: here.z - dz }, gap = near2(who, c) + 0.02; let ax = p.x - was.x, az = p.z - was.z; const far = Math.hypot(ax, az) || 1;
          if (Math.hypot(p.x - here.x, p.z - here.z) >= gap - 0.03 || far > 1.2) continue; if ((ax * dx + az * dz) / far < 0.02) { ax = dx; az = dz; } const l = Math.hypot(ax, az) || 1;
          let k = 0; while (k < 2 && Math.hypot(was.x + ax / l * k - here.x, was.z + az / l * k - here.z) < gap || k < reachOut) k += 0.02;
          c.d.room(who.name, { t: t0 + 0.05, x: was.x + ax / l * k, z: was.z + az / l * k });
        }
      };
      let here = { x: start.x, z: start.z }, turn = o.face === undefined ? (start.turn = four ? 0.9 : 0.35) : (start.turn = facing(o.face, start, 0)), free = -1;
      { const first = acts.find((a) => a.group === "posture" || a.group === "go"); if (chair(first)) { if (first.face !== undefined) turn = start.turn = facing(first.face, start, 0); Object.assign(start, onSeat(first, start, turn)); here = { x: start.x, z: start.z }; if (first.t > 0.05) { here = { x: start.x + Math.sin(turn) * reachOut, z: start.z + Math.cos(turn) * reachOut }; first.place = { x: start.x, z: start.z }; first.way = turn; start.stand = here; } } }
      const wheel = (t, to) => { const d = near(to - turn); if (Math.abs(d) < 0.12) return t; const long = clamp(Math.abs(d) * 0.42, 0.3, 1.2), a = Math.max(t, free); turns.push({ from: a, to: a + long, a: turn, b: turn + d, x: here.x, z: here.z }); turn += d; free = a + long; return free; };
      acts.forEach((a, n) => {
        if (seated && seated !== a && seated.end < 1e8 && a.t >= seated.end - 0.5) rise(seated.end - 0.25);      // `until` ends the sitting as well as `stand`
        makeRoom(a.t + 0.6);
        const later = (f) => acts.slice(n + 1).find(f), usual = VERBS[a.do][1] || 0;
        if (seated && (["go", "jump", "dance"].includes(a.group) || (a.group === "posture" && !chair(a)))) rise(a.t);
        if (a.group === "go") {
          let to = a.path ? a.path.map((p) => (Array.isArray(p) ? p : [p.x, p.z])) : null;
          if (!to) {
            const other = typeof a.to === "string" ? cast.find((c) => c.name === a.to) : a.to && a.to.eye ? a.to : null, goal = other ? other.at(a.t + (a.for || 2)) : a.to ? pointOf(a.to, a.t) : null;
            if (!goal) throw new Error(`${who.name}: "${a.do}" needs to: [x, z], a character, or path: [[x, z], ...]`);
            if (other) { const d = Math.hypot(goal.x - here.x, goal.z - here.z), gap = a.gap ?? (who.radius + other.radius + 0.12); if (d <= gap + 0.05) return; 
              // who sits is met from the front, not in his bench
              const when = a.t + (a.for || 2), seat = other.four ? null : other.d.acts.filter((b) => b.group === "posture" && b.t <= when).pop();
              if (chair(seat) && !(seat.end <= when) && a.gap === undefined) { const f = other.facing(seat.start ?? seat.t), far = other.thigh + other.radius * 0.5 + 0.06, k = clamp(near(Math.atan2(here.x - goal.x, here.z - goal.z) - f), -0.35, 0.35); goal.x += Math.sin(f + k) * far; goal.z += Math.cos(f + k) * far; }
              else { goal.x = mix(goal.x, here.x, gap / d); goal.z = mix(goal.z, here.z, gap / d); } }
            to = [[goal.x, goal.z]];
          }
          const seat = nextPose(n);
          if (chair(seat)) {       // he stops in front of the chair, not in it
            let end = to[to.length - 1], back2 = { x: end[0], z: end[1] }; const was = to.length > 1 ? to[to.length - 2] : [here.x, here.z];
            seat.place = back2; seat.way = seat.face !== undefined ? facing(seat.face, back2, seat.t) : Math.atan2(was[0] - end[0], was[1] - end[1]); seat.place = back2 = onSeat(seat, back2, seat.way); end = [back2.x, back2.z];
            to = [...to.slice(0, -1), [end[0] + Math.sin(seat.way) * reachOut, end[1] + Math.cos(seat.way) * reachOut]];
          }
          const pts = [[here.x, here.z], ...to.filter((p, i) => i || Math.hypot(p[0] - here.x, p[1] - here.z) > 0.05)];
          if (pts.length < 2) return;
          const points = pts.map(([x, z]) => new THREE.Vector3(x, 0, z)), curve = points.length > 2 ? new THREE.CatmullRomCurve3(points, false, "centripetal") : new THREE.LineCurve3(points[0], points[1]);
          curve.arcLengthDivisions = 300;
          const length = curve.getLength(), dir = curve.getTangentAt(0), gait = a.do === "sneak" ? "walk" : a.do === "walk" && four ? "walk" : a.do;
          let t0 = Math.max(a.t, free); const edge = a.t <= 0.05 && free < 0 && a.enter !== false;
          if (edge) { turn = Math.atan2(dir.x, dir.z); start.turn = turn; t0 = 0; } else { const d = Math.abs(near(Math.atan2(dir.x, dir.z) - turn)); if (d > 0.5) t0 = wheel(t0, Math.atan2(dir.x, dir.z)) - Math.min(0.15, d * 0.1); }
          const pace = { walk: 1.55, sneak: 0.8, trot: 3.2, run: 4.6, hop: 3.4 }[a.do] * Math.sqrt(leg) * (four && a.do === "walk" ? 0.8 : 1), end = a.until ?? (a.for ? a.t + a.for : t0 + length / (pace * (a.speed || 1)) + 0.3);
          const go = journey({ length, from: t0, to: Math.max(end, t0 + 0.3), leg, gait, feet: four ? 4 : 2, height: a.height });
          const at = (d) => { const u = clamp(d / length), p = curve.getPointAt(u), g = curve.getTangentAt(u); p.addScaledVector(g, d < 0 ? d : Math.max(0, d - length)); return { x: p.x, z: p.z, turn: Math.atan2(g.x, g.z) }; };
          const last = at(length); segments.push({ from: t0, to: go.to, go, at, first: turn, sneak: a.do === "sneak" });
          here = { x: last.x, z: last.z }; turn = last.turn; free = go.to; a.start = t0; a.end = go.to;
          return;
        }
        a.start = a.t;
        if (chair(a)) { if (a.place) a.start = Math.max(a.t, free, Math.abs(near(a.way - turn)) > 0.12 ? wheel(Math.max(a.t, free), a.way) : 0); seated = a; a.side = turn; }
        const held = a.do === "hug" && !four ? whoOf(a.at) : null, low = (acts, t) => acts.filter((b) => b.group === "posture" && b.t <= t + 0.05 && !(b.risen && b.end - 1 <= t)).pop();
        if (held && !["sit", "kneel", "lie", "sleep"].includes((low(acts, a.t) || {}).do)) {
          held.at(a.t); const back = held.d.acts.find((b) => b.do === "hug" && Math.abs(b.t - a.t) < 3), goal = held.at(Math.max(a.t + 1, back && back.start ? back.start + 0.6 : 0)), d = Math.hypot(goal.x - here.x, goal.z - here.z), his = (low(held.d.acts, a.t) || {}).do, gap = near2(who, held) + (his === "sit" ? 0.15 * held.height : his === "kneel" ? 0.05 * held.height : 0);
          if (d > gap + 0.04) {
            const from = here, dir = { x: (goal.x - from.x) / d, z: (goal.z - from.z) / d }, length = d - gap, way = Math.atan2(dir.x, dir.z), t0 = Math.abs(near(way - turn)) > 0.4 ? wheel(a.t, way) - 0.1 : Math.max(a.t, free);
            const go = journey({ length, from: t0, to: t0 + Math.max(0.6, length / 1.1), leg, gait: "walk", feet: 2 });
            segments.push({ from: t0, to: go.to, go, at: (q) => ({ x: from.x + dir.x * q, z: from.z + dir.z * q, turn: way }), first: turn });
            here = { x: from.x + dir.x * length, z: from.z + dir.z * length }; turn = way; free = go.to; a.start = Math.max(a.t, go.to - 0.55);
          } else if (d < gap - 0.06) {      // the script put them into each other: a step back, to where he can be held
            const f = held.facing(a.t), away = d > 0.2 ? { x: (here.x - goal.x) / d, z: (here.z - goal.z) / d } : { x: Math.sin(f), z: Math.cos(f) }, t0 = Math.max(a.t, free);
            step(t0, goal.x + away.x * gap - here.x, goal.z + away.z * gap - here.z); wheel(t0 + 0.2, Math.atan2(-away.x, -away.z)); a.start = t0 + 0.3;
          }
        }
        if (a.group === "turn") { a.end = wheel(a.t, facing(a.at ?? a.to ?? 0, here, a.t)); return; }
        const facesIt = a.at && (VERBS[a.do][2] || (a.group === "look" && a.body !== false)) && a.at !== "camera";
        if (facesIt) { let want = facing(a.at, here, a.t + 0.3); if (seated && seated.end > a.t + 0.5) want = seated.side + clamp(near(want - seated.side), -0.45, 0.45);      // on a bench the back and the head turn, the legs stay before it
          const off = Math.abs(near(want - turn)); if (off > (a.group === "look" ? 1.25 : 0.55)) { const on = wheel(a.t, want); if (a.group !== "look") a.start = Math.max(a.t, on - 0.35); } }
        const next = later((b) => b.group === a.group || (a.group === "posture" && ["go", "jump", "dance"].includes(b.group)) || (["hand", "head"].includes(a.group) && !["hold", "carry"].includes(a.do) && !a.for && (b.group === "go" || (b.do === "stand" && a.do !== "wave"))) || (a.group === "dance" && ["go", "posture"].includes(b.group)));
        a.end = a.for ? a.start + a.for : a.until ?? (usual ? a.start + usual : 1e9); if (next) a.end = Math.min(a.end, Math.max(next.t + 0.25, a.start + 0.3));
        if (chair(a) && a.place) { shifts.push({ from: a.start, to: a.start + Math.min(0.75, (a.end - a.start) / 2), dx: a.place.x - here.x, dz: a.place.z - here.z }); here = { ...a.place }; free = Math.max(free, a.start + 0.75); }
      });
      // Feet between the walks: they step after every turn and come to rest side by side
      stands = []; const all = [...segments].sort((p, q) => p.from - q.from);
      for (let i = 0; i <= all.length; i++) stands.push({ from: i ? all[i - 1].to : -1e3, to: all[i] ? all[i].from : 1e9, before: all[i - 1], after: all[i] });
      for (const s of all) for (const l of s.go.landings) { const b = s.at(l.d + (four ? who.hips[l.foot].z : 0)), k = who.hips[l.foot].x * (four ? 1 : 0.8); steps.push({ t: l.t, foot: l.foot, x: b.x + Math.cos(b.turn) * k, z: b.z - Math.sin(b.turn) * k, turn: b.turn, power: s.go.jump ? 1 : s.sneak ? 0.3 : 0.8 }); }
      makeRoom(1e9); if (seated && seated.end < 1e8) rise(seated.end - 0.25);
      const spots = steps.length ? steps : [start];
      openPrints(Math.min(...spots.map((s) => s.x)) - 0.5, Math.min(...spots.map((s) => s.z)) - 0.5, Math.max(...spots.map((s) => s.x)) + 0.5, Math.max(...spots.map((s) => s.z)) + 0.5); again();
      for (const s of spots) ways.push([s.x, s.z]); clearWay();
      steps.sort((p, q) => p.t - q.t); window.__studioSteps = window.__studioSteps.filter((s) => s.name !== who.name);
      for (const s of steps) if (s.t >= 0) window.__studioSteps.push({ t: Math.round(s.t * 1000) / 1000, name: who.name, power: s.power });
      who.steps = steps; busy = false; ready = true;
    }
    const moved = (t, since) => shifts.reduce(([x, z], s) => { const k = !since || s.from >= since.from ? ramp(t, s.from, s.to) : 0; return [x + s.dx * k, z + s.dz * k]; }, [0, 0]);
    /** Where he is at second t: { x, z, turn }, without the sway of the walk. */
    const base = (t) => {
      compile(); let p = { x: (start.stand || start).x, z: (start.stand || start).z, turn: start.turn };
      for (const s of segments) { if (t < s.from) break; const q = s.at(s.go.dist(t)); p = q; const f = ramp(t, s.from, s.from + 0.35); p.turn = s.first + near(q.turn - s.first) * (s.from <= 0 ? 1 : f); }
      let latest = segments.filter((s) => t >= s.from).pop();
      for (const w of turns) if (t >= w.from && (!latest || w.from >= latest.to - 0.2)) p.turn = w.a + (w.b - w.a) * ramp(t, w.from, w.to);
      const [dx, dz] = moved(t, latest); p.x += dx; p.z += dz;
      return p;
    };
    const walking = (t) => segments.find((s) => t >= s.from && t <= s.to);
    /** Foot i in the world: { x, z, up, turn, pitch }. */
    const home = (i, t) => { const b = base(t), h = who.hips[i], ox = h.x * (four ? 1 : 0.92), oz = four ? h.z : (i ? -0.05 : 0.05) * leg; return { x: b.x + Math.cos(b.turn) * ox + Math.sin(b.turn) * oz, z: b.z - Math.sin(b.turn) * ox + Math.cos(b.turn) * oz, turn: b.turn + (four ? 0 : (i ? -0.16 : 0.16)) }; };
    const striding = (s, i, t) => { const f = s.go.foot(i, t), h = who.hips[i], q = s.at(f.d + (four ? h.z : 0)), ox = h.x * (four ? 1 : 0.8); return { x: q.x + Math.cos(q.turn) * ox, z: q.z - Math.sin(q.turn) * ox, turn: q.turn, up: f.up * (s.sneak ? 1.3 : 1), pitch: f.pitch, down: f.down }; };
    const foot = (i, t) => {
      compile(); const s = walking(t);
      if (s) return striding(s, i, t);
      const st = stands.find((x) => t >= x.from && t <= x.to) || stands[stands.length - 1], order = four ? [0, 3, 1, 2].indexOf(i) : i;
      // moments he puts this foot anew: after arriving, during each turn, before leaving
      const moves = [];
      if (st.before) moves.push([st.from + 0.03 + order * 0.13, 0.26, (at) => home(i, at + 0.26)]);
      for (const w of turns) if (w.from >= st.from - 0.2 && w.from <= st.to) { const n = Math.max(1, Math.ceil(Math.abs(w.b - w.a) / 0.75)), long = (w.to - w.from + 0.15) / n; for (let k = 0; k < n; k++) moves.push([w.from - 0.05 + (k + (order % 2) * 0.45) * long, long * 0.52, (at) => home(i, at + long * 0.9)]); }
      if (st.after && st.after.from > 0.3) moves.push([st.after.from - 0.3 + (order % 2) * 0.12, 0.18, () => striding(st.after, i, st.after.from)]);
      moves.sort((a, b) => a[0] - b[0]);
      let since = st.before ? st.before.to : Math.max(-1, Math.min(...turns.map((w) => w.from), 0) - 0.5), p = st.before ? striding(st.before, i, since) : home(i, since);
      for (const [at, long, goal] of moves) {
        if (t < at) break; const q = goal(at), u = clamp((t - at) / long), e = ease(u);
        p = { x: mix(p.x, q.x, e), z: mix(p.z, q.z, e), turn: p.turn + near(q.turn - p.turn) * e, up: Math.sin(Math.PI * u) * leg * 0.11, pitch: Math.sin(Math.PI * u) * 0.25, down: u >= 1 }; since = Math.min(t, at + long);
      }
      const now2 = moved(t, st.before), then = moved(since, st.before); p = { ...p, x: p.x + now2[0] - then[0], z: p.z + now2[1] - then[1] };      // on the way up from a chair
      return { up: 0, pitch: 0, down: true, ...p };
    };
    const still = { cycle: 0, moving: 0, pitch: 0, sway: 0, up: 0, squash: 0 };
    const gait = (t) => { const s = walking(t); return s ? { ...s.go.body(t), stance: s.go.stance, jump: s.go.jump } : { ...still, stance: 1, jump: 0 }; };
    /** The actions that count at second t, each with its strength 0 to 1 and its own clock. */
    const now = (t) => { compile(); return acts.filter((a) => a.group !== "go" && a.group !== "turn" && t >= a.start && t <= a.end + 0.01).map((a) => { const long = a.end - a.start, soft = Math.min(a.group === "posture" ? 0.75 : a.group === "mood" ? 0.45 : 0.5, long / 2); return { ...a, w: ramp(t, a.start, a.start + soft) * (a.end > 1e8 ? 1 : 1 - ramp(t, a.end - soft * 0.8, a.end)), u: t - a.start, long }; }); };
    return { renew: () => { ready = false; }, room: (from, r) => { const q = rooms[from]; if (q && Math.hypot(q.x - r.x, q.z - r.z) < 0.03 && Math.abs(q.t - r.t) < 0.05) return; rooms[from] = r; ready = false; }, play, base, foot, gait, now, walking, compile, acts, get steps() { compile(); return steps; } };
  }

  /** The voice at second t for this character: how far the mouth is open, 0 to 1. */
  const speaking = (who, t, said) => {
    const v = (window.__studioVoice || []).find((l) => l.by && String(l.by).toLowerCase() === who.name.toLowerCase() && t >= l.at && t <= l.end);
    if (v) { if (v.level && v.level.length) { const x = (t - v.at) / (v.end - v.at) * (v.level.length - 1), i = Math.floor(x); return clamp(mix(v.level[i], v.level[Math.min(i + 1, v.level.length - 1)], x - i)); } said = 1; }
    return said ? said * clamp(0.42 + 0.35 * Math.sin(t * 21) + 0.3 * Math.sin(t * 13.3 + 1) - 0.25 * (Math.sin(t * 3.1) > 0.82 ? 1 : 0)) : 0;
  };
  const blinkAt = (who, t) => { const every = 3.1 + (who.seed % 7) * 0.17, u = (t + who.seed * 0.7) % every; return u < 0.16 ? Math.sin(u / 0.16 * Math.PI) : 0; };

  /** Everything of a pose but the bones: sums up the actions. */
  function feel(who, t) {
    const P = { smile: 0.05, wide: 0, brow: 0, slant: 0, lid: 0, jaw: 0, nod: 0, yaw: 0, roll: 0, lean: 0, twist: 0, side: 0, shrug: 0, up: 0, kneel: 0, crouch: 0, sit: 0, lie: 0, seat: 0, shiver: 0, wag: 0, look: null, lookW: 0, hands: [[], []], sleep: 0, dance: 0, acts: who.d.now(t), curl: 0.35 };
    for (const a of P.acts) {
      const w = a.w, u = a.u;
      if (MOODS[a.do]) { const [s, wide, brow, slant, lid] = MOODS[a.do]; P.smile = mix(P.smile, s, w); P.wide = mix(P.wide, wide, w); P.brow = mix(P.brow, brow, w); P.slant = mix(P.slant, slant, w); P.lid = mix(P.lid, lid, w); }
      if (a.do === "sad") { P.nod += 0.28 * w; P.lean += 0.10 * w; P.shrug -= 0.3 * w; }
      if (a.do === "scared") { P.shrug += 0.7 * w; P.lean += 0.08 * w; P.shiver += 0.35 * w; P.crouch += 0.10 * w; }
      if (a.do === "surprised") { P.lean -= 0.07 * w; P.jaw += 0.35 * w; }
      if (a.do === "laugh") { P.jaw += w * (0.35 + 0.2 * Math.sin(t * 17)); P.nod -= 0.16 * w; P.up += 0.012 * w * Math.sin(t * 17); P.shrug += 0.2 * w * (1 + Math.sin(t * 17)); }
      if (["kneel", "crouch", "sit", "lie"].includes(a.do)) { P[a.do] = Math.max(P[a.do], w); if (a.do === "sit") P.seat = Number(a.seat ?? a.on) || 0; }
      if (a.do === "sleep") { P.lie = Math.max(P.lie, w); P.sleep = Math.max(P.sleep, w); }
      if (a.do === "bow") P.lean += 0.85 * w;
      if (a.do === "hug" && whoOf(a.at)) { const q = whoOf(a.at), low = who.eye(t).y - q.eye(t).y; P.lean += w * clamp(0.05 + (P.sit > 0.5 ? 0.38 : 0) + clamp(low, 0, 0.6) * 0.55 + (q.lowered(t) > 0.2 ? 0.12 : 0), 0, 0.5); P.yaw += 0.30 * w; P.roll += 0.12 * w; }
      if (a.group === "look") { P.look = a.at === "camera" ? K.camera.position.clone() : a.at === "ahead" ? null : a.at ? pointOf(a.at, t, who.height * 0.8) : null; P.lookW = P.look ? w : 0; if (!a.at) { P.yaw += w * 0.7 * Math.sin(u * 1.5); P.nod -= w * 0.05; } if (a.at === "up") { P.look = null; P.nod -= 0.5 * w; } if (a.at === "down") { P.look = null; P.nod += 0.5 * w; } }
      else if (a.at && !P.look && ["hand", "talk", "head", "posture"].includes(a.group)) { const q = pointOf(a.at === "camera" ? K.camera.position : a.at, t, who.height * 0.8); if (q) { P.look = q; P.lookW = w; } }
      if (a.do === "nod") P.nod += w * 0.22 * Math.sin(u * 8.5);
      if (a.do === "shake head") P.yaw += w * 0.38 * Math.sin(u * 9);
      if (a.do === "tilt") P.roll += w * 0.3;
      if (a.do === "tremble") P.shiver += w;
      if (a.do === "wag") P.wag += w;
      if (a.do === "blink") P.lid = Math.max(P.lid, w);
      if (a.do === "dance") P.dance = Math.max(P.dance, w);
      if (a.do === "jump") { const h = a.height || who.leg * 0.55, q = clamp((u - 0.22) / Math.max(0.2, a.long - 0.44)); P.up += u > 0.22 && u < a.long - 0.22 ? 4 * h * q * (1 - q) : 0; P.crouch += 0.45 * (u < 0.22 ? Math.sin(u / 0.22 * Math.PI / 2) * (1 - ramp(u, 0.17, 0.24)) : 0) + 0.35 * Math.sin(clamp((u - a.long + 0.22) / 0.22) * Math.PI); P.hopping = P.up; }
      if (["talk", "say"].includes(a.do)) P.said = Math.max(P.said || 0, w);
      if (a.do === "bark") P.jaw += w * Math.max(0, Math.sin(u * 15)) * 0.9;
    }
    P.jaw = clamp(P.jaw + speaking(who, t, P.said || 0) * 0.62); P.talking = P.said || ((window.__studioVoice || []).some((l) => l.by && String(l.by).toLowerCase() === who.name.toLowerCase() && t >= l.at - 0.1 && t <= l.end + 0.1) ? 1 : 0);
    P.lid = Math.max(clamp(P.lid, -0.1, 1), P.sleep, blinkAt(who, t));
    return P;
  }

  // --- people and the robot ------------------------------------------------------------------------------------------
  const TWO = ["pelvis", "spine", "chest", "neck", "head", "jaw", "lipL", "lipR", "armL", "armR", "foreL", "foreR", "handL", "handR", "curlL", "curlR", "thighL", "thighR", "shinL", "shinR", "footL", "footR"];
  function biped(o) {
    const H = o.height, hh = H * o.head, chin = H - hh, body = (H - hh) / (H * 0.84);
    const m = { H, hh, chin, hip: H * o.leg, gap: H * o.hips * 0.5, shoulder: H * o.shoulders * 0.5 };
    const neck = chin - 0.028 * H * body, sh = neck - 0.030 * H, la = 0.158 * H * body * (o.arm || 1), lf = 0.142 * H * body * (o.arm || 1), a = 0.72, dir = [Math.sin(a), -Math.cos(a), 0];
    const ankle = 0.046 * H, thigh = (m.hip - ankle) * 0.5, spread = 0.06;
    const J = { pelvis: [0, m.hip + 0.02 * H, 0], spine: [0, mix(m.hip, sh, 0.30), 0.004 * H], chest: [0, mix(m.hip, sh, 0.62), -0.004 * H], neck: [0, neck, -0.012 * H], head: [0, chin + 0.17 * hh, -0.02 * hh], jaw: [0, chin + 0.40 * hh, 0.02 * hh], lipL: [0.085 * hh, chin + 0.245 * hh, 0.33 * hh], lipR: [-0.085 * hh, chin + 0.245 * hh, 0.33 * hh] };
    for (const [s, n] of [[1, "L"], [-1, "R"]]) {
      const S = [s * m.shoulder, sh, -0.008 * H], E = [S[0] + s * dir[0] * la, S[1] + dir[1] * la, S[2]], W = [E[0] + s * dir[0] * lf, E[1] + dir[1] * lf, E[2]], G = [W[0] + s * dir[0] * 0.05 * H, W[1] + dir[1] * 0.05 * H, W[2]];
      Object.assign(J, { ["arm" + n]: S, ["fore" + n]: E, ["hand" + n]: W, ["curl" + n]: G });
      const T = [s * m.gap, m.hip, 0], Kn = [T[0] + s * spread * thigh, T[1] - thigh, 0.012 * H], F = [Kn[0] + s * spread * thigh * 0.5, ankle, 0];
      Object.assign(J, { ["thigh" + n]: T, ["shin" + n]: Kn, ["foot" + n]: F });
    }
    const len = (p, q) => Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]);
    return Object.assign(m, { J, la, lf, l1: len(J.thighL, J.shinL), l2: len(J.shinL, J.footL), ankle, sh, neck, body });
  }

  /** Poses a two-legged skeleton at second t. */
  function poseTwo(who, r, m, t) {
    const { J } = m, P = feel(who, t), g = who.d.gait(t), b = who.d.base(t), H = m.H, hip = m.hip, D = (n, k) => V(J[n]).sub(V(J[k]));
    const hero = who.hero, calm = 1 - g.moving, y0 = ground.y(b.x, b.z);
    hero.position.set(b.x, y0, b.z); hero.rotation.set(0, b.turn, 0); hero.scale.setScalar(1); hero.updateMatrixWorld(true);
    const toLocal = new THREE.Matrix4().copy(hero.matrixWorld).invert(), local = (v) => v.clone().applyMatrix4(toLocal);
    const swing = Math.cos(TAU * g.cycle) * g.moving, beat = t * 4.4 * (who.tempo || 1), dance = P.dance, breath = Math.sin(t * 1.7 + who.seed) * (1 + P.sleep * 0.8);
    const sit = P.sit, kneel = P.kneel, crouch = clamp(P.crouch), lie = P.lie, seat = P.seat > 0.05 ? P.seat - y0 * 0 : 0.055 * H;
    let drop = hip * (0.50 * kneel + 0.52 * crouch * (1 - kneel)); drop = mix(drop, hip - seat, sit); drop = mix(drop, hip - 0.07 * H, lie);
    const shiver = P.shiver * Math.sin(t * 61) * 0.0035 * H, weight = calm * (1 - sit) * (1 - lie) * (1 - kneel) * Math.sin(t * 0.55 + who.seed * 2) * 0.012 * H;
    const Rp = Q(g.pitch * 0.45 + P.lean * 0.45 + crouch * 0.35 + kneel * 0.05 - sit * 0.10 + Math.sin(beat) * 0.03 * dance - lie * Math.PI / 2, swing * -0.09 + Math.sin(beat * 0.5) * 0.25 * dance, -g.sway / hip * 0.6 + weight / hip * 1.4 + Math.sin(beat * 0.5) * 0.10 * dance);
    const pelvis = V(g.sway + weight + shiver + Math.sin(beat * 0.5) * 0.03 * H * dance, J.pelvis[1] - drop + g.up + P.up + Math.abs(Math.sin(beat * 0.5)) * -0.03 * H * dance, -crouch * 0.06 * H - lie * 0.25 * H * 0);
    const look = P.look && P.lookW > 0.001 ? local(P.look) : null, headY = pelvis.y + (J.head[1] - J.pelvis[1]) * 0.96;
    let yaw = P.yaw, pitch = P.nod, gaze = [0, 0];
    if (look) { const d = look.sub(V(0, headY + 0.12 * m.hh, 0.1 * m.hh)), y = clamp(Math.atan2(d.x, d.z), -1.45, 1.45), p = clamp(-Math.atan2(d.y, Math.hypot(d.x, d.z)), -0.8, 0.85); yaw += y * P.lookW * 0.86; pitch += p * P.lookW * 0.82; gaze = [y * P.lookW * 0.16, p * P.lookW * 0.2]; }
    else { const w = calm * (1 - P.sleep); yaw += w * 0.10 * Math.sin(t * 0.43 + who.seed); pitch += w * 0.03 * Math.sin(t * 0.61 + who.seed * 2); }
    if (P.talking) { pitch += 0.045 * Math.sin(t * 5.1 + who.seed); yaw += 0.05 * Math.sin(t * 2.3); P.roll += 0.03 * Math.sin(t * 1.9); }
    const bend = (k) => Q(P.lean * 0.3 * k + g.pitch * 0.2 * k + crouch * 0.12 * k - lie * 0.02, (yaw * 0.16 + swing * 0.11 + P.twist) * k, (weight / hip * -0.9 + P.side - Math.sin(beat * 0.5) * 0.09 * dance) * k);
    const Rs = Rp.clone().multiply(bend(1)), Rc = Rs.clone().multiply(bend(1)).multiply(Q(breath * 0.007));
    const spine = pelvis.clone().add(D("spine", "pelvis").applyQuaternion(Rp)), chest = spine.clone().add(D("chest", "spine").applyQuaternion(Rs)), neck = chest.clone().add(D("neck", "chest").applyQuaternion(Rc));
    neck.y += breath * 0.0012 * H;
    // The head keeps level whatever the back does
    const level = Rc.clone().slerp(Q(-lie * 1.35, 0, 0), 0.72), Rn = Rc.clone().slerp(level.clone().multiply(Q(pitch * 0.5, yaw * 0.45, P.roll * 0.4)), 0.6), Rh = level.clone().multiply(Q(pitch + (g.jump ? 0 : Math.cos(2 * TAU * g.cycle) * 0.018 * g.moving), yaw * 0.84, P.roll + Math.sin(beat * 0.5) * 0.12 * dance));
    const head = neck.clone().add(D("head", "neck").applyQuaternion(Rn));
    r.set("pelvis", pelvis, Rp); r.set("spine", spine, Rs); r.set("chest", chest, Rc, V(1, 1, 1 + breath * 0.008)); r.set("neck", neck, Rn); r.set("head", head, Rh);
    // mouth: sculpted open, so closing it is a turn of the jaw
    const jaw = 0.15 * P.jaw, smile = P.smile, off = (n) => head.clone().add(D(n, "head").applyQuaternion(Rh));
    r.set("jaw", off("jaw"), Rh.clone().multiply(Q(jaw)));
    for (const [s, n] of [[1, "lipL"], [-1, "lipR"]]) r.set(n, head.clone().add(D(n, "head").add(V(s * m.hh * (0.022 * Math.max(0, smile) - 0.018 * P.jaw * (1 - Math.abs(smile))), m.hh * (0.034 * smile + 0.016 * (1 - P.jaw)), -m.hh * 0.012 * Math.abs(smile))).applyQuaternion(Rh)), Rh);
    if (who.face) who.face(P, gaze, t);

    // arms: the hand goes somewhere, the elbow follows
    const reachMax = (m.la + m.lf) * 0.985;
    [1, -1].forEach((s, i) => {
      const n = i ? "R" : "L", S = chest.clone().add(D("arm" + n, "chest").add(V(0, (P.shrug * 0.022 + 0.0) * H, 0)).applyQuaternion(Rc));
      const back = (i ? 1 : -1) * swing, run = g.stance < 0.5 ? 1 : 0, amp = run ? 0.75 : 0.42;
      let ang = back * amp - (run ? 0.12 * g.moving : 0), bendE = 0.16 + (run ? 1.25 : 0.22) * g.moving + 0.1 * Math.max(0, back);
      const armDir = V(s * (0.075 + 0.03 * P.shrug), -Math.cos(ang), -Math.sin(ang)).normalize();
      const L = m.la + m.lf, hang = S.clone().addScaledVector(armDir, L * 0.62).add(V(0, -L * 0.37 * Math.cos(bendE + ang * -1), L * 0.37 * Math.sin(bendE - ang)));
      hang.lerp(S.clone().add(V(s * 0.03 * H, -L * 0.72, L * 0.42)), Math.max(sit, crouch * 0.8)); if (kneel > 0) hang.lerp(S.clone().add(V(-s * 0.02 * H, -L * 0.70, L * 0.45)), kneel * (i ? 0.35 : 0.9));
      if (lie > 0) hang.lerp(S.clone().add(V(s * 0.09 * H, 0.0, L * 0.9).applyQuaternion(Q(0))), lie * 0);
      let hand = hang, pole = V(s * 0.45, -0.25, -0.9), palm = V(-s, 0, 0.1), curl = 0.38 + run * 0.7 * g.moving, wrist = null, wristW = 0;
      const C = (x, y, z) => chest.clone().add(V(s * x * H, y * H, z * H).applyQuaternion(Rc));
      const to = (p, w, k = {}) => { hand = hand.clone().lerp(p, w); if (k.pole) pole.lerp(k.pole, w); if (k.palm) palm.lerp(k.palm, w); if (k.curl !== undefined) curl = mix(curl, k.curl, w); if (k.dir) { wrist = wrist ? wrist.lerp(k.dir, w) : k.dir.clone(); wristW = Math.max(wristW, w); } };
      if (dance > 0) to(C(0.20 + 0.05 * Math.sin(beat), 0.06 + 0.12 * Math.sin(beat * 0.5 + (i ? Math.PI : 0)), 0.14), dance, { curl: 0.5 });
      if (P.talking && !P.acts.some((a) => a.group === "hand")) to(C(0.10 + 0.02 * Math.sin(t * 2.1 + i), -0.02 + 0.035 * Math.sin(t * 3.3 + i * 2.2), 0.20 + 0.02 * Math.sin(t * 2.7 + i)), P.talking * (i ? 0.85 : 0.45) * calm, { palm: V(-s * 0.4, 0.8, 0.2), curl: 0.3 });
      const grasp = who.grasp ? who.grasp(i, t) : 0, up = V(-s, 0.1, 0.05);      // a stem, a stick: a fist round it, the forearm up
      if (grasp > 0) to(C(0.075, -0.075 + 0.01 * Math.sin(t * 1.7), 0.185), grasp * (1 - lie), { palm: up, pole: V(s * 0.7, -1, -0.3) });
      for (const a of P.acts) {
        if (a.group !== "hand") continue;
        const w = a.w * (["reach", "give"].includes(a.do) && who.passed ? who.passed(i, t, a) : 1), u = a.u, main = (a.hand === "left" ? 0 : 1) === i, at = a.at ? pointOf(a.at === "camera" ? K.camera.position : a.at, t, 0.7 * H) : null, goal = at ? local(at) : C(0.02, 0, 0.6), aim = goal.clone().sub(S).normalize();
        if (a.do === "wave" && main) { const k = Math.sin(u * 9.5); to(C(0.20 + 0.05 * k, 0.235, 0.09), w, { pole: V(s, -0.5, -0.15), palm: V(0, 0, 1), curl: 0.05, dir: V(s * 0.45 * k, 1, 0.1) }); }
        if (a.do === "point" && main) to(S.clone().addScaledVector(aim, reachMax * 0.97), w, { palm: V(-s, -0.3, 0), curl: 0.9, dir: aim, pole: V(s * 0.6, -0.9, -0.2) });
        if (["reach", "give"].includes(a.do) && (main || a.both)) { const low = goal.clone(), from3 = who.source ? who.source(i, t, a) : null; low.y = Math.min(low.y - 0.04 * H, S.y + 0.02 * H); low.x += s * 0.012 * H; if (from3) low.copy(local(from3)); const d = low.clone().sub(S); if (from3) d.setLength(Math.min(Math.max(d.length() - 0.045 * H, 0.1 * H), reachMax * 0.97)); else if (at) d.setLength(Math.min(d.length() - 0.055 * H - (a.do === "give" ? 0.04 * H : 0), reachMax * 0.96)); else d.setLength(reachMax * 0.9); to(S.clone().add(d), w, { palm: V(0, 1, 0.1).lerp(up, grasp), curl: 0.16, dir: d.clone().normalize().add(V(0, 0.12, 0)), pole: V(s * 0.5, -1, -0.3) }); }
        if (a.do === "pet" && main) { const p = goal.clone().add(V(0, 0.045 * H, 0)), k = Math.sin(u * 3.4); p.z += 0.028 * H * k - 0.02 * H; p.y += 0.008 * H * Math.abs(k); const d = p.clone().sub(S); d.setLength(Math.min(d.length() - 0.03 * H, reachMax * 0.97)); to(S.clone().add(d), w, { palm: V(0, -1, -0.1), curl: 0.28, dir: V(-s * 0.15, -0.12, 1), pole: V(s * 0.8, -0.6, -0.3) }); }
        if (a.do === "hug") {
          const q = whoOf(a.at); let p;
          if (q && !q.four) { const back = q.at(t); back.y += 0.70 * q.height - q.lowered(t); p = local(back).add(V(s * 0.045 * q.height, ((i ? -0.05 : 0.03) - 0.13 * grasp) * q.height, 0.085 * q.height)); } else p = at ? goal.clone().add(V(s * 0.05 * H, -0.1 * H, 0.07 * H)) : C(-0.03, 0.02, 0.17);
          const d = p.sub(S); d.setLength(Math.min(d.length(), reachMax * 0.97)); to(S.clone().add(d), w, { palm: V(-s * 0.3, 0.75 * grasp, -1 + 0.3 * grasp), curl: 0.3, dir: V(-s, 0.1, 0.15), pole: V(s, -0.35, 0.1) });      // what he holds leans away from the one he hugs
          hand.x += s * (grasp > 0.1 ? 0.21 : 0.10) * H * Math.sin(Math.PI * w);      // the arms open and close round the other, not through
        }
        if (["hold", "carry", "eat", "write"].includes(a.do) && (main || a.do === "carry" || a.both)) { const k = a.do === "eat" ? ramp(Math.sin(u * 2.2), 0, 0.9) : 0; to(C(a.do === "carry" ? 0.075 : 0.05, mix(-0.06, 0.13, k), mix(0.19, 0.12, k)), w, { palm: V(-s, 0.2, 0), curl: 0.75, pole: V(s * 0.7, -1, -0.3) }); }
        if (a.do === "think" && main) to(head.clone().add(V(s * 0.012 * H, -0.075 * m.hh / 0.16, 0.42 * m.hh).applyQuaternion(Rh)), w, { palm: V(-s * 0.3, 0.3, -1), curl: 0.8, pole: V(s * 0.3, -1, 0.1), dir: V(-s * 0.2, 1, 0) });
        if (a.do === "think" && !main) to(C(-0.06, -0.075, 0.13), w * 0.95, { palm: V(0, 0.4, -1), dir: V(-s, 0.1, 0.2) });
        if (a.do === "clap") { const k = Math.abs(Math.sin(u * 10)); to(C(0.018 + 0.055 * k, 0.03, 0.20), w, { palm: V(-s, 0, 0), curl: 0.08, dir: V(-s * 0.1, 0.8, 0.7), pole: V(s, -0.7, -0.2) }); }
        if (a.do === "cheer") to(C(0.17 + 0.015 * Math.sin(u * 11), 0.33 + 0.02 * Math.sin(u * 11), 0.05), w, { palm: V(0, 0, 1), curl: 0.95, pole: V(s, 0, -0.4), dir: V(s * 0.1, 1, 0.1) });
        if (a.do === "shrug") to(C(0.20, -0.05, 0.13), w, { palm: V(0, 1, 0.3), curl: 0.12, dir: V(s * 0.8, 0.1, 0.6), pole: V(s * 0.1, -1, -0.4) });
        if (["cry", "cover face"].includes(a.do) || (a.do === "wipe tears" && main)) to(head.clone().add(V(s * 0.17 * m.hh, (a.do === "wipe tears" ? 0.30 : 0.16) * m.hh, (0.60 + 0.01 * Math.sin(u * 8)) * m.hh).applyQuaternion(Rh)).add(V(0, -0.05 * H, 0)), w, { palm: V(0, 0.1, -1), curl: 0.22, dir: V(-s * 0.18, 1, -0.1), pole: V(s * 0.7, -1, 0.2) });
        if (a.do === "hands on hips") to(pelvis.clone().add(V(s * 0.098 * H, 0.055 * H, 0.03 * H).applyQuaternion(Rp)), w, { palm: V(-s, 0, -0.2), curl: 0.4, pole: V(s, 0.1, -0.5), dir: V(-s * 0.7, -0.5, 0.6) });
        if (a.do === "cross arms") to(C(main ? -0.055 : -0.075, main ? 0.0 : -0.03, main ? 0.125 : 0.10), w, { palm: V(0, 0, -1), curl: 0.4, pole: V(s, -0.8, 0), dir: V(-s, 0.15, -0.1) });
        if (a.do === "pray") to(C(0.014, 0.04, 0.17), w, { palm: V(-s, 0, 0), curl: 0.02, dir: V(0, 1, 0.25), pole: V(s, -0.8, 0) });
      }
      curl = mix(curl, 1.15, grasp);
      const arm = reach(S, hand, m.la, m.lf, pole.clone().applyQuaternion(Rc)), d0 = V(J["fore" + n]).sub(V(J["arm" + n])), out = V(0, 0, 1);
      const bendAxis = arm.mid.clone().sub(S).cross(arm.end.clone().sub(arm.mid)); if (bendAxis.lengthSq() < 1e-7) bendAxis.copy(V(-1, 0, 0)); bendAxis.normalize();
      const side0 = V(-1, 0, 0).addScaledVector(d0.clone().normalize(), d0.clone().normalize().x).normalize();      // the axis the elbow turns about when the arm hangs
      const Ra = from(d0, side0, arm.mid.clone().sub(S), bendAxis), fd = arm.end.clone().sub(arm.mid).normalize(), hd = wrist ? fd.clone().lerp(wrist.normalize(), wristW * 0.85).normalize() : fd;
      const palm0 = V(-s * Math.cos(0.72), -Math.sin(0.72), 0), Rhand = from(d0, palm0, hd, palm.normalize()), Rf = from(d0, side0, fd, bendAxis).slerp(from(d0, palm0, fd, palm), 0.35);
      r.set("arm" + n, S, Ra); r.set("fore" + n, arm.mid, Rf); r.set("hand" + n, arm.end, Rhand);
      const knuckle = arm.end.clone().add(D("curl" + n, "hand" + n).applyQuaternion(Rhand)), about = new THREE.Vector3().crossVectors(d0.clone().normalize(), palm0).normalize();
      r.set("curl" + n, knuckle, Rhand.clone().multiply(new THREE.Quaternion().setFromAxisAngle(about, curl * 1.35)));
      who.grip[i].copy(arm.end).addScaledVector(hd, 0.055 * H).addScaledVector(palm.clone().normalize(), 0.028 * H).applyMatrix4(hero.matrixWorld);
      if (who.fist) { const f = who.fist[i], side = palm.clone().addScaledVector(hd, -palm.dot(hd)).normalize(); f.at.copy(arm.end).addScaledVector(hd, 0.040 * H).addScaledVector(side, 0.021 * H).applyMatrix4(hero.matrixWorld); f.up.set(0, 0, 1).applyQuaternion(Rhand).transformDirection(hero.matrixWorld); }
    });

    // legs
    [1, -1].forEach((s, i) => {
      const n = i ? "R" : "L", T = pelvis.clone().add(D("thigh" + n, "pelvis").applyQuaternion(Rp)), f = who.d.foot(i, t), y = ground.y(f.x, f.z), sink = who.sink();
      const F = local(new THREE.Vector3(f.x, y + f.up - (f.down ? sink : 0) + m.ankle + P.up, f.z)); let ft = near(f.turn - b.turn), fp = f.pitch, pole = V(s * 0.10, 0, 1);
      if (P.hopping) fp += 0.6 * clamp(P.hopping / (0.2 * m.hip));
      if (kneel > 0) { const k = i ? V(-0.0 * H + s * m.gap, m.ankle + 0.035 * H, -m.l2 * 0.93) : V(s * m.gap * 1.1, m.ankle, m.l1 * 0.80); F.lerp(k, kneel); F.y += Math.sin(Math.PI * kneel) * 0.05 * H; fp = mix(fp, i ? 1.15 : 0, kneel); if (i) pole.lerp(V(s * 0.12, -0.75, 0.75), kneel); }
      if (sit > 0) { const high = seat > 0.12 * H, k = high ? V(s * m.gap * 1.25, m.ankle, m.l1 * 0.98) : V(s * m.gap * 1.5, m.ankle, m.l1 * 1.30); F.lerp(k, sit); if (!high) fp = mix(fp, -0.25, sit); }
      if (crouch > 0) { F.x += s * 0.02 * H * crouch; pole.lerp(V(s * 0.5, 0, 1), crouch); }
      if (dance > 0) { const k = Math.max(0, Math.sin(beat * 0.5 + (i ? Math.PI : 0))); F.y += 0.045 * H * k * dance; fp += 0.35 * k * dance; }
      if (lie > 0) F.lerp(V(s * m.gap * 1.2, 0.05 * H, m.l1 + m.l2 - 0.01).applyQuaternion(Q(0)), lie), fp = mix(fp, -0.9, lie);
      const l = reach(T, F, m.l1, m.l2, pole), d1 = D("shin" + n, "thigh" + n), d2 = D("foot" + n, "shin" + n), ref = V(0, 0, 1), fwd = l.mid.clone().sub(T.clone().add(l.end).multiplyScalar(0.5)); if (fwd.length() < 0.004 * H) fwd.copy(pole); const kneeRef = fwd.clone().lerp(pole, 0.35).normalize();
      r.set("thigh" + n, T, from(d1, ref, l.mid.clone().sub(T), kneeRef)); r.set("shin" + n, l.mid, from(d2, ref, l.end.clone().sub(l.mid), kneeRef)); r.set("foot" + n, l.end, Q(fp, ft, 0));
      contacts[who.slot + i]?.set(f.x, f.up + P.up, f.z, 0.075 * H);
    });
    const mid = pelvis.clone().applyMatrix4(hero.matrixWorld); contacts[who.slot + 2]?.set(mid.x, pelvis.y - 0.12 * H, mid.z, 0.15 * H);
    r.done(); who.headPos.copy(head).add(V(0, 0.35 * m.hh, 0).applyQuaternion(Rh)).applyMatrix4(hero.matrixWorld);
  }

  // Age and build: share of the height that is head, leg, shoulders...
  const BUILD = {
    man: { height: 1.76, head: 0.150, leg: 0.500, hips: 0.108, shoulders: 0.222 }, woman: { height: 1.66, head: 0.152, leg: 0.505, hips: 0.108, shoulders: 0.196 },
    boy: { height: 1.24, head: 0.196, leg: 0.462, hips: 0.112, shoulders: 0.200 }, girl: { height: 1.20, head: 0.200, leg: 0.462, hips: 0.112, shoulders: 0.192 },
    "old man": { height: 1.68, head: 0.156, leg: 0.482, hips: 0.112, shoulders: 0.212 }, "old woman": { height: 1.58, head: 0.158, leg: 0.482, hips: 0.114, shoulders: 0.196 },
  };

  function person(o, who) {
    const kind = o.kind, b = { ...BUILD[kind] }; if (o.height) b.height = clamp(o.height, 0.5, 2.6);
    const m = biped(b), { J, H, hh, chin } = m, female = /woman|girl/.test(kind), old = /old/.test(kind), child = /boy|girl/.test(kind), stout = clamp(o.build ?? (old ? 1.12 : 1), 0.8, 1.6);
    m.shut = 0;
    const r = rig(TWO, J, who.hero), tone = o.skin || "#d9a384", lipC = shade(tone, female ? 0.62 : 0.42, "#a8322c");
    const h = (x, y, z) => [x * hh, chin + (0.5 + y) * hh, z * hh], R = (a, b2, c) => [a * hh, b2 * hh, c * hh], fat = child ? 1.08 : stout > 1.2 ? 1.1 : 1;
    const eyeY = child ? -0.035 : 0.0, eyeR = (child ? 0.092 : female ? 0.080 : 0.074) * hh, eyeX = child ? 0.158 : 0.148, eyeZ = 0.268;
    // --- head and neck
    const face = [
      { at: h(0, 0.15, -0.055), r: R(0.355, 0.35, 0.415), bone: "head", color: tone }, { at: h(0, -0.06, 0.055), r: R(0.292 * fat, 0.33, 0.305), bone: "head", color: tone, k: 0.10 * hh },
      { at: h(0, -0.37, 0.155), r: R((female || child ? 0.115 : 0.145), 0.10, 0.12), bone: "jaw", color: tone, k: 0.13 * hh }, { a: h(0.21 * fat, -0.21, 0.02), b: h(0.07, -0.385, 0.16), ra: 0.075 * hh, rb: 0.07 * hh, bone: "jaw", color: tone, k: 0.09 * hh }, { a: h(-0.21 * fat, -0.21, 0.02), b: h(-0.07, -0.385, 0.16), ra: 0.075 * hh, rb: 0.07 * hh, bone: "jaw", color: tone, k: 0.09 * hh },
      ...[1, -1].flatMap((s) => [
        { at: h(s * 0.175, -0.135, 0.205), r: R(0.115 * fat, 0.095, 0.10), bone: "head", color: shade(tone, child ? 0.16 : 0.09, "#e0513f"), k: 0.08 * hh },
        { a: h(s * 0.05, 0.128, 0.325), b: h(s * 0.225, 0.115, 0.235), ra: 0.034 * hh, rb: 0.036 * hh, bone: "head", color: tone, k: 0.06 * hh },
        { at: h(s * eyeX, eyeY, 0.355), r: [eyeR * 1.12, eyeR * 0.88, eyeR * 0.9], bone: "head", cut: true, k: 0.045 * hh },
        { at: h(s * 0.345, -0.015, -0.035), r: R(0.034, 0.105, 0.066), turn: [0.12, s * 0.35, 0], bone: "head", color: shade(tone, 0.10, "#d0453a"), k: 0.03 * hh }, { at: h(s * 0.378, -0.005, -0.012), r: R(0.018, 0.062, 0.036), turn: [0.12, s * 0.35, 0], cut: true, k: 0.02 * hh },
        { at: h(s * 0.036, -0.128, 0.352), r: R(0.030, 0.024, 0.034), bone: "head", color: shade(tone, 0.06, "#c23"), k: 0.022 * hh },
      ]),
      { a: h(0, 0.06, 0.318), b: h(0, -0.085, 0.392 + (child ? -0.02 : 0.012)), ra: 0.026 * hh, rb: (child ? 0.036 : female ? 0.036 : 0.044) * hh, bone: "head", color: shade(tone, 0.05, "#c33"), k: 0.05 * hh },
      { at: h(0, -0.250, 0.205), r: R(0.135, 0.088, 0.112), bone: "head", color: tone, k: 0.07 * hh },
      { a: [0, chin + 0.16 * hh, -0.06 * hh], b: [0, m.neck - 0.03 * H, -0.018 * H], ra: (female || child ? 0.145 : 0.175) * hh, rb: (female || child ? 0.155 : 0.190) * hh, bone: "neck", color: tone, k: 0.06 * hh },
      { a: [0, m.neck - 0.015 * H, -0.012 * H], b: [0, m.neck - 0.045 * H, -0.002 * H], ra: 0.034 * H, rb: 0.034 * H, bone: "chest", color: tone, k: 0.04 * H },
    ];
    const faceG = r.geometry(face, Math.max(0.0032, hh * 0.0175), 0.05 * hh); r.wear(faceG, flesh());
    const lids = flesh({ vertexColors: false, color: shade(tone, 0.07, "#b03a2a") }); const inside = r.socket("head");
    const speak = mouth(faceG, inside, { hh, y0: chin, lip: lipC, full: female ? 1.15 : child ? 0.9 : 0.85, wide: child ? 0.082 : 0.094 });
    const see = eyes(r, "head", [1, -1].map((s) => ({ at: h(s * eyeX, eyeY, eyeZ), out: s * 0.10 })), { iris: o.eyes || "#5a3a20", size: eyeR, lid: lids, lashes: female ? "#120c0a" : shade(tone, 0.6) });
    // --- hair
    const hairC = o.hairColor || (old ? "#d9d6d0" : "#2a1c14"), style = o.hair || (old && !female ? "short" : female ? "long" : "short"), hat = o.hat;
    const strands = (color, dir = [240, 20, 200]) => textured(physical({ color: shade(color, 0.04, "#fff"), roughness: 0.44, sheen: 0.25, sheenRoughness: 0.35, sheenColor: new THREE.Color(color).lerp(new THREE.Color("#ffd9b0"), 0.12) }), { streak: dir, depth: 0.0022, tint: 0.55 });
    if (style !== "bald" && hat !== "scarf") {
      const lock = (a2, b2, ra, rb, bone = "head", k = 0.035) => ({ a: h(...a2), b: h(...b2), ra: ra * hh, rb: rb * hh, bone, k: k * hh }), full = ["long", "ponytail", "bun", "braids"].includes(style), cap = [{ at: h(0, 0.178, -0.075), r: R(0.392, 0.368, 0.450), bone: "head" }, lock([0, 0.02, -0.36], [0, -0.24, -0.30], 0.17, 0.10, "head", 0.1)];
      const brow = { at: h(0, -0.10, 0.30), r: R(0.318, full ? 0.42 : 0.405, 0.32), cut: true, k: 0.03 * hh };
      if (!full) {                                          // cut short: locks swept to the side over the forehead, clear of the ears
        for (const s of [1, -1]) cap.push(lock([s * 0.335, 0.12, -0.02], [s * 0.345, -0.045, 0.045], 0.050, 0.018));
        cap.push(brow, ...[1, -1].map((s) => ({ at: h(s * 0.40, -0.08, -0.01), r: R(0.10, 0.125, 0.10), cut: true, k: 0.015 * hh })));
        for (let i = 0; i < 9; i++) { const f = i / 8, x = -0.27 + f * 0.54; cap.push(lock([x * 0.55 - 0.10, 0.52 - Math.abs(f - 0.4) * 0.10, 0.02], [x + 0.10, 0.335 - f * f * 0.09 + (i % 2) * 0.025, 0.335 - Math.pow(Math.abs(x) * 1.7, 2) * 0.45], 0.070, 0.032 + (i % 3) * 0.006, "head", 0.022)); }
        if (style === "curly") for (let i = 0; i < 70; i++) { const u = 1 - 0.95 * i / 69, a2 = i * 2.4, q = Math.sqrt(1 - u * u), z = Math.sin(a2) * q; if (z > 0.55 && u < 0.62) continue; cap.push({ at: h(Math.cos(a2) * q * 0.40, 0.19 + u * 0.385, -0.075 + z * 0.455), r: R(0.082, 0.082, 0.082), bone: "head", k: 0.018 * hh }); }
      } else {
        cap.push(brow); for (const s of [1, -1]) for (let i = 0; i < 4; i++) cap.push(lock([s * 0.05, 0.475 - i * 0.015, 0.12 - i * 0.13], [s * (0.335 + (i % 2) * 0.012), 0.07 - i * 0.05, 0.155 - i * 0.12], 0.045, 0.052, "head", 0.022));
        if (style === "long") for (const s of [1, -1]) for (let i = 0; i < 6; i++) { const z = 0.05 - i * 0.075, x = s * (0.345 - i * i * 0.0105); cap.push(lock([x, 0.08, z], [x * 0.98, -0.32, z - 0.055], 0.062, 0.066, "head", 0.03), lock([x * 0.98, -0.32, z - 0.055], [x * 0.93, -0.70 - (i % 2) * 0.05, z - 0.04], 0.066, 0.024, "neck", 0.03)); }
        if (style === "bun") cap.push({ at: h(0, 0.40, -0.42), r: R(0.16, 0.15, 0.15), bone: "head", k: 0.03 * hh });
        if (style === "ponytail") for (let i = 0; i < 4; i++) { const x = (i - 1.5) * 0.05; cap.push(lock([x * 0.4, 0.26, -0.46], [x, 0.02, -0.64], 0.05, 0.065, "head", 0.02), lock([x, 0.02, -0.64], [x * 1.2, -0.55 + (i % 2) * 0.05, -0.55], 0.065, 0.02, "head", 0.02)); }
        if (style === "braids") for (const s of [1, -1]) for (let k = 0; k < 8; k++) cap.push({ at: h(s * (0.345 + (k % 2 ? 0.014 : -0.014)), -0.10 - k * 0.092, 0.07 + k * 0.010), r: R(0.062, 0.066, 0.060), turn: [0, 0, s * (k % 2 ? 0.5 : -0.5)], bone: k > 2 ? "chest" : "head", k: 0.012 * hh });
      }
      r.skin(cap.map((p) => ({ ...p, color: p.cut ? undefined : "#fff" })), strands(hairC, full ? [260, 16, 260] : [230, 40, 60]), hh * 0.0215, 0.03 * hh);
    }
    if (o.beard || (kind === "old man" && o.beard !== false)) {
      const c = o.beardColor || hairC, long = o.beard === "long" || kind === "old man" ? 1 : 0;
      coat(r, r.geometry([...[1, -1].flatMap((s) => [{ a: h(s * 0.265, -0.16, 0.05), b: h(s * 0.10, -0.385, 0.185), ra: 0.040 * hh, rb: 0.075 * hh, bone: "jaw", color: c, k: 0.05 * hh }, { a: h(s * 0.015, -0.178, 0.375), b: h(s * 0.105, -0.235, 0.325), ra: 0.022 * hh, rb: 0.019 * hh, bone: "head", color: c, k: 0.015 * hh, fur: 0.42 }]), { a: h(0, -0.40, 0.20), b: h(0, -0.44 - long * 0.17, 0.20), ra: 0.085 * hh, rb: 0.05 * hh, bone: "jaw", color: c, k: 0.05 * hh }], hh * 0.022, 0.03 * hh), { length: (0.05 + long * 0.06) * hh, density: 620, layers: 14, comb: [0, -0.9, 0.15], thin: 0.45, root: 0.86 });
    }
    // brows
    const brows = [1, -1].map((s) => { const g = new THREE.Group(); g.position.set(...h(s * eyeX, eyeY + 0.135, 0.352)); inside.add(g); const c = new THREE.CatmullRomCurve3([V(-s * 0.075 * hh, -0.008 * hh, 0.022 * hh), V(0, 0.016 * hh, 0.008 * hh), V(s * 0.095 * hh, -0.006 * hh, -0.055 * hh)]); const b2 = new THREE.Mesh(new THREE.TubeGeometry(c, 16, (female ? 0.0115 : 0.0165) * hh, 8), textured(physical({ color: shade(old ? hairC : hairC, 0.12), roughness: 1 }), { scale: 500, depth: 0.001, tint: 0.4 })); b2.scale.set(1, 1, 0.8); g.add(b2); return { g, s, y: g.position.y }; });
    who.face = (P, gaze) => { speak(P.jaw, P.smile); see({ yaw: gaze[0], pitch: gaze[1], lid: P.lid, wide: P.wide, smile: P.smile }); for (const e of brows) { e.g.position.y = e.y + hh * 0.032 * P.brow; e.g.rotation.z = e.s * P.slant * -0.34; } };
    // --- hands
    for (const [s, n] of [[1, "L"], [-1, "R"]]) {
      const W = V(J["hand" + n]), d = V(s * Math.sin(0.72), -Math.cos(0.72), 0), palm = V(-s * Math.cos(0.72), -Math.sin(0.72), 0), across = V(0, 0, 1), k = H * (child ? 0.0105 : 0.0100) * (female ? 0.88 : 1) * m.body, P3 = (a2, b2, c2) => W.clone().addScaledVector(d, a2 * H * m.body).addScaledVector(across, b2 * H * m.body).addScaledVector(palm, c2 * H * m.body).toArray(), parts = [{ a: P3(-0.05, 0, 0), b: P3(0.004, 0, 0), ra: 0.0165 * H * m.body, rb: 0.0150 * H * m.body, bone: "fore" + n, color: tone }];
      parts.push({ a: P3(0.018, -0.008, 0), b: P3(0.043, -0.012, 0), ra: 0.0150 * H * m.body, rb: 0.0135 * H * m.body, bone: "hand" + n, color: tone, k: 0.014 * H }, { a: P3(0.018, 0.008, 0), b: P3(0.044, 0.012, 0), ra: 0.0150 * H * m.body, rb: 0.0130 * H * m.body, bone: "hand" + n, color: tone, k: 0.014 * H });
      [[-0.0205, 0.031], [-0.0070, 0.036], [0.0065, 0.0375], [0.0195, 0.034]].forEach(([z, l], f) => parts.push({ a: P3(0.048, z, 0.001), b: P3(0.048 + l, z * 1.08, 0.004), ra: k * 0.80, rb: k * 0.62, bone: "curl" + n, color: tone, k: 0.0035 * H }));
      parts.push({ a: P3(0.014, 0.016, 0.004), b: P3(0.040, 0.034, 0.012), ra: k * 1.05, rb: k * 0.80, bone: "hand" + n, color: tone, k: 0.008 * H }, { a: P3(0.040, 0.034, 0.012), b: P3(0.056, 0.036, 0.017), ra: k * 0.80, rb: k * 0.66, bone: "hand" + n, color: tone, k: 0.004 * H });
      r.skin(parts, flesh(), Math.max(0.0026, H * 0.0021), 0.006 * H);
    }
    // --- clothes, each a skin of its own with a real edge
    const c = { ...{ man: { top: "#3f5f78", bottom: "#3a3f4a" }, woman: { top: "#9c4a52", bottom: "#3a3f4a" }, boy: { top: "#c9862f", bottom: "#3d5673" }, girl: { top: "#c75a72", bottom: "#4a4f78" }, "old man": { top: "#6d6a4c", bottom: "#43403c" }, "old woman": { top: "#5d6f8a", bottom: "#3a3f4a" } }[kind], shoes: "#3b2a20", ...(o.clothes || {}) }, wear = c.style || (female && !child ? "dress" : "shirt"), long = ["dress", "robe", "coat", "chopon"].includes(wear), chestR = 0.082 * H * stout * (female || child ? 0.92 : 1), neckK = Math.sqrt(hh / (0.15 * H)), T = (y) => mix(m.hip, m.sh, y);
    const sleeve = c.sleeves === "short" ? 0.62 : 1, broad = m.shoulder - 0.030 * H, waist = (m.gap * 1.52 + 0.004 * H) * stout, seatW = (m.gap * 1.70 + 0.008 * H) * stout, top = [
      { at: [0, T(0.74), -0.004 * H], r: [broad * 1.02, 0.100 * H, chestR * 0.86], bone: "chest", k: 0.03 * H }, { a: [0, T(0.62), -0.002 * H], b: [0, T(0.30), 0.002 * H], ra: chestR * 0.80, rb: chestR * 0.76 * stout, bone: "spine", k: 0.03 * H }, { at: [0, T(0.36), 0.004 * H * stout], r: [waist * (female && !child ? 0.86 : 1), 0.11 * H, chestR * (0.80 + (stout - 1) * 1.7)], bone: "spine", k: 0.03 * H },
      { at: [0, T(0.02), 0], r: [seatW * (long ? 1.02 : 1), 0.060 * H, chestR * 0.90], bone: "pelvis", k: 0.03 * H }, ...[1, -1].map((s) => ({ a: [s * broad * 1.02, m.sh - 0.004 * H, -0.008 * H], b: [s * 0.030 * H, m.neck - 0.010 * H, -0.012 * H], ra: 0.030 * H, rb: 0.030 * H, bone: "chest", k: 0.02 * H })),
      { a: [0, m.neck - 0.022 * H, -0.010 * H], b: [0, m.neck + 0.002 * H, -0.010 * H], ra: 0.046 * H * neckK, rb: 0.026 * H * neckK, bone: "chest", k: 0.015 * H },
      ...(female && !child ? [1, -1].map((s) => ({ at: [s * 0.036 * H, T(0.68), chestR * 0.52], r: [0.036 * H, 0.038 * H, 0.034 * H], bone: "chest", k: 0.03 * H })) : []),
      ...[[1, "L"], [-1, "R"]].flatMap(([s, n]) => { const S = J["arm" + n], E = J["fore" + n], W = J["hand" + n], w = V(E).lerp(V(W), 0.93).toArray(), e = V(S).lerp(V(E), sleeve).toArray(); return [{ a: [S[0] - s * 0.012 * H, S[1] - 0.004 * H, S[2]], b: e, ra: 0.0315 * H * Math.sqrt(stout), rb: 0.0265 * H, bone: "arm" + n, k: 0.022 * H }, ...(sleeve < 1 ? [] : [{ a: E, b: w, ra: 0.0265 * H, rb: 0.0215 * H, bone: "fore" + n, k: 0.012 * H }])]; }),
      ...(long ? [] : [{ a: [0, T(0.02), 0], b: [0, m.hip - 0.055 * H, 0.002 * H], ra: chestR * 0.80, rb: chestR * 0.82, bone: "pelvis", k: 0.02 * H }, ...[1, -1].map((s) => ({ a: [s * seatW * 0.42, T(0.05), 0], b: [s * seatW * 0.46, m.hip - 0.055 * H, 0.002 * H], ra: chestR * 0.78, rb: chestR * 0.80, bone: "pelvis", k: 0.03 * H })), { at: [0, m.hip - 0.040 * H - 2 * H, 0], r: [9 * H, 2 * H, 9 * H], cut: true, k: 0.003 * H }]),
    ];
    if (long) { const hem = m.hip * (c.length === "knee" ? 0.50 : 0.17), flare = c.length === "knee" ? 0.9 : 1.15; for (const [s, n] of [[1, "L"], [-1, "R"]]) for (const z of [1, -1]) {      // over the knee it goes on with the shin, or it sticks out like a pipe when she sits
      const up = V(s * m.gap * 0.55, m.hip + 0.02 * H, z * 0.008 * H), low = V(s * m.gap * 1.10 * flare, hem - 0.05 * H, z * 0.052 * H * flare), f = clamp((up.y - J["shin" + n][1]) / (up.y - low.y), 0.2, 0.98), knee = up.clone().lerp(low, f).toArray(), rk = mix(0.050 * H * stout, 0.066 * H * flare, f);
      top.push({ a: up.toArray(), b: knee, ra: 0.050 * H * stout, rb: rk, bone: "thigh" + n, k: 0.07 * H }, { a: knee, b: low.toArray(), ra: rk, rb: 0.066 * H * flare, bone: "shin" + n, k: 0.07 * H });
    } top.push({ at: [0, hem - 2 * H, 0], r: [9 * H, 2 * H, 9 * H], cut: true, k: 0.004 * H }, { a: [0, hem - 0.06 * H, 0], b: [0, hem + 0.05 * H, 0], ra: 0.075 * H * flare, rb: 0.05 * H, cut: true, k: 0.01 * H }); }
    { const rib = fabric(shade(c.top, 0.16)), ring = new THREE.Mesh(new THREE.TorusGeometry(0.0360 * H * neckK, 0.0064 * H, 12, 48).rotateX(Math.PI / 2 + 0.16), rib); ring.position.set(0, m.neck - 0.012 * H, -0.0095 * H); ring.scale.set(1, 1.2, 1.08); ring.castShadow = ring.receiveShadow = true; r.socket("chest").add(ring);
      if (sleeve === 1) for (const n of ["L", "R"]) { const E = V(J["fore" + n]), W = V(J["hand" + n]), cuff = new THREE.Mesh(new THREE.CylinderGeometry(0.0225 * H, 0.0215 * H, 0.020 * H, 32), rib); cuff.position.copy(E).lerp(W, 0.96); cuff.quaternion.setFromUnitVectors(UP, W.sub(E).normalize()); cuff.castShadow = cuff.receiveShadow = true; r.socket("fore" + n).add(cuff); } }
    r.wear(soften(r.geometry(top.map((p) => ({ ...p, color: p.cut ? undefined : "#fff" })), H * 0.0078, 0.03 * H), [1, -1].map((s) => ({ at: [s * (m.shoulder - 0.005 * H), m.sh - 0.060 * H, 0], r: 0.105 * H })), 110), fabric(c.top));
    if (sleeve < 1) for (const n of ["L", "R"]) r.skin([{ a: V(J["arm" + n]).lerp(V(J["fore" + n]), sleeve * 0.72).toArray(), b: J["fore" + n], ra: 0.0225 * H, rb: 0.0225 * H, bone: "arm" + n, color: tone, k: 0.01 * H }, { a: J["fore" + n], b: J["hand" + n], ra: 0.0225 * H, rb: 0.0155 * H, bone: "fore" + n, color: tone, k: 0.012 * H }], flesh(), H * 0.0055, 0.01 * H);
    const legs = [{ at: [0, m.hip + 0.012 * H, -0.004 * H], r: [(m.gap * 1.62 + 0.004 * H) * stout, 0.058 * H, chestR * 0.84], bone: "pelvis", k: 0.03 * H }, ...[[1, "L"], [-1, "R"]].flatMap(([s, n]) => [{ a: J["thigh" + n], b: J["shin" + n], ra: 0.0465 * H * Math.sqrt(stout), rb: 0.0335 * H, bone: "thigh" + n, k: 0.022 * H }, { a: J["shin" + n], b: V(J["foot" + n]).add(V(0, -0.012 * H, 0)).toArray(), ra: 0.0335 * H, rb: 0.0300 * H, bone: "shin" + n, k: 0.015 * H }, { at: V(J["shin" + n]).add(V(0, 0.012 * H, 0.012 * H)).toArray(), r: [0.030 * H, 0.034 * H, 0.030 * H], bone: "thigh" + n, k: 0.02 * H }])];
    r.skin(legs.map((p) => ({ ...p, color: "#fff" })), fabric(c.bottom), H * 0.0078, 0.02 * H);
    const leather = textured(physical({ color: c.shoes, roughness: 0.42, clearcoat: 0.25, clearcoatRoughness: 0.4 }), { scale: 160, depth: 0.0008, tint: 0.2 });
    for (const [s, n] of [[1, "L"], [-1, "R"]]) {
      const F = J["foot" + n], k = child ? 1.06 : 1, at = (x, y, z) => [F[0] + x * H * k, y * H * k, F[2] + z * H * k];
      r.skin([{ a: at(0, 0.050, -0.006), b: at(0, 0.030, 0.004), ra: 0.031 * H, rb: 0.030 * H, bone: "foot" + n, color: "#fff" }, { a: at(0, 0.024, -0.020), b: at(s * 0.004, 0.019, 0.078), ra: 0.024 * H, rb: 0.020 * H, bone: "foot" + n, color: "#fff", k: 0.02 * H }, { at: at(s * 0.003, 0.018, 0.074), r: [0.027 * H, 0.0185 * H, 0.032 * H], bone: "foot" + n, color: "#fff", k: 0.015 * H }], leather, H * 0.0050, 0.012 * H);
      const sole = r.socket("foot" + n), slab = new THREE.Mesh(new RoundedBoxGeometry(0.050 * H * k, 0.011 * H, 0.138 * H * k, 4, 0.0052 * H), physical({ color: "#1c1714", roughness: 0.9 })); slab.position.set(F[0] + s * 0.002 * H, 0.006 * H, F[2] + 0.029 * H * k); slab.castShadow = slab.receiveShadow = true; sole.add(slab);
    }
    // --- belt, collar, hat
    if (c.belt || wear === "chopon" || wear === "robe") { const g = new THREE.TorusGeometry(1, 0.10, 10, 48), belt = new THREE.Mesh(g, fabric(c.belt || "#a8322c")); belt.rotation.x = Math.PI / 2; belt.scale.set(waist * 1.10, chestR * (0.92 + (stout - 1) * 1.6), 0.10 * H); belt.position.set(0, T(0.17), 0.002 * H); belt.castShadow = true; r.socket("spine").add(belt); }
    if (hat === "doppi" || hat === "doppa") {
      const cv = document.createElement("canvas"); cv.width = 512; cv.height = 128; const g = cv.getContext("2d"); g.fillStyle = o.hatColor || "#14161c"; g.fillRect(0, 0, 512, 128); g.strokeStyle = g.fillStyle = "#f2efe6"; g.lineWidth = 5;
      for (let i = 0; i < 4; i++) { const x = 64 + i * 128; g.beginPath(); g.ellipse(x, 62, 13, 34, 0.35, 0, 7); g.stroke(); g.beginPath(); g.arc(x + 12, 30, 8, 0, 7); g.fill(); g.beginPath(); g.ellipse(x - 30, 70, 7, 18, -0.5, 0, 7); g.stroke(); g.beginPath(); g.ellipse(x + 34, 70, 7, 18, 0.5, 0, 7); g.stroke(); } g.fillRect(0, 112, 512, 7);
      const tx = new THREE.CanvasTexture(cv); tx.colorSpace = THREE.SRGBColorSpace; tx.wrapS = THREE.RepeatWrapping; const side = new THREE.Mesh(new THREE.CylinderGeometry(0.335 * hh, 0.385 * hh, 0.20 * hh, 48, 1, true), physical({ map: tx, roughness: 0.95, side: THREE.DoubleSide })), lid = new THREE.Mesh(new THREE.SphereGeometry(0.336 * hh, 40, 12, 0, TAU, 0, Math.PI / 2), fabric(o.hatColor || "#14161c")); lid.scale.y = 0.22; lid.position.y = 0.10 * hh; const g2 = new THREE.Group(); g2.add(side, lid); g2.position.set(...h(0, 0.415, -0.075)); g2.scale.set(1, 1, 1.12); g2.rotation.x = -0.12; g2.traverse((x) => { x.castShadow = x.receiveShadow = true; }); inside.add(g2);
    } else if (hat === "scarf") r.skin([{ at: h(0, 0.16, -0.07), r: R(0.405, 0.385, 0.455), bone: "head" }, { a: h(0, -0.05, -0.22), b: h(0, -0.55, -0.24), ra: 0.33 * hh, rb: 0.30 * hh, bone: "head", k: 0.15 * hh }, { a: h(0.20, -0.42, 0.04), b: h(-0.20, -0.42, 0.04), ra: 0.13 * hh, rb: 0.13 * hh, bone: "head", k: 0.1 * hh }, { at: h(0, -0.55, -0.02), r: R(0.62, 0.17, 0.42), bone: "chest", k: 0.15 * hh }, { at: h(0, -0.045, 0.30), r: R(0.292, 0.375, 0.34), cut: true, k: 0.03 * hh }].map((p) => ({ ...p, color: p.cut ? undefined : "#fff" })), fabric(o.hatColor || "#b8323a"), hh * 0.024, 0.05 * hh);
    else if (hat) { const straw = hat === "straw", cap = hat === "cap", cm = straw ? textured(physical({ color: o.hatColor || "#d8b56a", roughness: 0.95 }), { scale: 90, depth: 0.002, weave: 120, tint: 0.3 }) : fabric(o.hatColor || "#7a2f2a"), g = new THREE.Group(), dome = new THREE.Mesh(new THREE.SphereGeometry(0.40 * hh, 40, 20, 0, TAU, 0, Math.PI / 2), cm); dome.scale.set(1, cap ? 0.80 : 0.86, 1.14); const brim = new THREE.Mesh(cap ? new THREE.CylinderGeometry(0.30 * hh, 0.30 * hh, 0.022 * hh, 40) : new THREE.CylinderGeometry(0.74 * hh, 0.80 * hh, 0.025 * hh, 48), cm); if (cap) { brim.position.set(0, 0.01 * hh, 0.36 * hh); brim.scale.set(0.95, 1, 0.9); brim.rotation.x = 0.12; } g.add(dome, brim); g.position.set(...h(0, 0.245, -0.07)); g.rotation.x = -0.10; g.traverse((x) => { x.castShadow = x.receiveShadow = true; }); inside.add(g); }
    if (o.glasses) { const f = mat.metal("#2b2b2e"); for (const s of [1, -1]) { const g = new THREE.Mesh(new THREE.TorusGeometry(0.105 * hh, 0.0085 * hh, 10, 40), f); g.position.set(...h(s * eyeX, eyeY - 0.005, 0.40)); g.rotation.y = s * 0.12; inside.add(g); const bar = new THREE.Mesh(new THREE.CylinderGeometry(0.007 * hh, 0.007 * hh, 0.40 * hh, 8), f); bar.rotation.x = Math.PI / 2; bar.position.set(...h(s * 0.268, eyeY + 0.03, 0.19)); inside.add(bar); } const br = new THREE.Mesh(new THREE.CylinderGeometry(0.007 * hh, 0.007 * hh, 0.09 * hh, 8), f); br.rotation.z = Math.PI / 2; br.position.set(...h(0, eyeY + 0.02, 0.415)); inside.add(br); }
    return { r, m };
  }

  function robot(o, who) {
    const m = biped({ height: clamp(o.height || 1.35, 0.4, 4), head: 0.235, leg: 0.430, hips: 0.150, shoulders: 0.300, arm: 1.08 }), { J, H, hh, chin } = m; m.shut = 0;
    const r = rig(TWO, J, who.hero), shell = K.worn(o.color || "#e9e6df"), accent = K.worn(o.accent || "#e0762e"), dark = mat.rubber("#23262b"), steel = mat.metal("#9aa1ab"), light = o.light || "#7fe3ff";
    const S = (n) => r.socket(n), lathe = (pts, material, at, p, sx = 1, sz = 1) => { const g = new THREE.LatheGeometry(new THREE.SplineCurve(pts.map(([x, y]) => new THREE.Vector2(x * H, y * H))).getPoints(40), 64), b = K.add(g, material, at, p); b.scale.set(sx, 1, sz); return b; };
    const tube = (n, k, ra, rb, material, f0 = 0, f1 = 1) => { const a = V(J[n]), b = V(J[k]), p = a.clone().lerp(b, f0), q = a.clone().lerp(b, f1), g = new THREE.CylinderGeometry(rb * H, ra * H, p.distanceTo(q), 40, 1), c = K.add(g, material, p.clone().add(q).multiplyScalar(0.5), S(n)); c.quaternion.setFromUnitVectors(UP, q.sub(p).normalize()); return c; };
    const rings = (n, k, ra, count, f0, f1) => { const a = V(J[n]), b = V(J[k]); for (let i = 0; i < count; i++) { const c = K.add(new THREE.TorusGeometry(ra * H, 0.006 * H, 10, 32), dark, a.clone().lerp(b, mix(f0, f1, i / (count - 1))), S(n)); c.quaternion.setFromUnitVectors(V(0, 0, 1), b.clone().sub(a).normalize()); } };
    // body
    const c = J.chest[1], bodyC = lathe([[0.001, 0.142], [0.050, 0.140], [0.108, 0.118], [0.134, 0.060], [0.132, 0.0], [0.108, -0.060], [0.074, -0.090]], shell, [0, c, 0], S("chest"), 1.06, 0.84);
    lathe([[0.078, -0.088], [0.086, -0.096], [0.080, -0.104]], accent, [0, c, 0], S("chest"), 1.06, 0.84); K.box(0.115 * H, 0.075 * H, 0.020 * H, 0.009 * H, mat.screen("#10141a"), [0, c + 0.032 * H, 0.105 * H], S("chest")).rotation.x = -0.10;
    const lamps = [0, 1, 2].map((i) => K.sphere(0.0085 * H, mat.glow(i ? shade(light, 0.2) : light, 3), [(-0.03 + i * 0.03) * H, c + 0.032 * H, 0.1175 * H], S("chest")));
    for (const s of [1, -1]) for (const y of [0.075, -0.045]) K.sphere(0.0052 * H, steel, [s * 0.088 * H, c + y * H, 0.082 * H], S("chest"));
    K.box(0.15 * H, 0.17 * H, 0.055 * H, 0.022 * H, accent, [0, c + 0.02 * H, -0.112 * H], S("chest"));
    for (let i = 0; i < 6; i++) K.add(new THREE.TorusGeometry((0.066 - 0.004 * Math.abs(i - 2.5)) * H, 0.0125 * H, 12, 48).rotateX(Math.PI / 2), dark, [0, mix(J.pelvis[1] + 0.028 * H, c - 0.092 * H, i / 5), 0], S("spine"));
    lathe([[0.001, 0.048], [0.080, 0.042], [0.104, 0.012], [0.094, -0.030], [0.052, -0.056], [0.001, -0.060]], shell, J.pelvis, S("pelvis"), 1.08, 0.82);
    for (let i = 0; i < 4; i++) K.add(new THREE.TorusGeometry(0.036 * H, 0.0085 * H, 10, 40).rotateX(Math.PI / 2), dark, [0, mix(J.neck[1] - 0.012 * H, chin + 0.035 * hh, i / 3), 0], S("neck"));
    // head: a shell with a glass face
    const hc = [0, chin + 0.52 * hh, 0], hr = [0.56 * hh, 0.46 * hh, 0.50 * hh], squarer = (g, k = 0.78) => { const p = g.attributes.position; for (let i = 0; i < p.count; i++) { const v = V(p.getX(i), p.getY(i), p.getZ(i)), n = Math.pow(Math.pow(Math.abs(v.x), 2 / k) + Math.pow(Math.abs(v.y), 2 / k) + Math.pow(Math.abs(v.z), 2 / k), -k / 2); p.setXYZ(i, v.x * n, v.y * n, v.z * n); } g.computeVertexNormals(); return g; };
    const head = K.add(squarer(new THREE.SphereGeometry(1, 96, 72)), shell, hc, S("head")); head.scale.set(...hr);
    const cv = document.createElement("canvas"); cv.width = 512; cv.height = 320; const g = cv.getContext("2d"), tx = new THREE.CanvasTexture(cv); tx.colorSpace = THREE.SRGBColorSpace; tx.anisotropy = 4;
    const patch = (w, ht) => squarer(new THREE.SphereGeometry(1, 64, 40, Math.PI / 2 - w / 2, w, Math.PI / 2 - ht / 2, ht));
    const glass = physical({ color: "#05070a", roughness: 0.09, clearcoat: 1, clearcoatRoughness: 0.02, emissive: "#ffffff", emissiveMap: tx, emissiveIntensity: 2.4, alphaMap: K.rounded(0.24), alphaTest: 0.5 }), visor = K.add(patch(1.92, 1.22), glass, hc, S("head")); visor.scale.set(hr[0] * 1.012, hr[1] * 1.012, hr[2] * 1.022);
    const frame = K.add(patch(2.08, 1.38), physical({ color: "#1c2026", roughness: 0.5, alphaMap: K.rounded(0.26), alphaTest: 0.5 }), hc, S("head")); frame.scale.set(hr[0] * 1.006, hr[1] * 1.006, hr[2] * 1.010);
    for (const s of [1, -1]) { const e = K.add(new THREE.CylinderGeometry(0.15 * hh, 0.17 * hh, 0.10 * hh, 40).rotateZ(Math.PI / 2), accent, [s * 0.565 * hh, hc[1], 0], S("head")); e.rotation.y = 0; K.add(new THREE.CylinderGeometry(0.085 * hh, 0.085 * hh, 0.11 * hh, 32).rotateZ(Math.PI / 2), steel, [s * 0.58 * hh, hc[1], 0], S("head")); }
    K.add(new THREE.CylinderGeometry(0.012 * hh, 0.018 * hh, 0.24 * hh, 12), steel, [0.22 * hh, hc[1] + 0.52 * hh, -0.05 * hh], S("head")); const tip = K.sphere(0.042 * hh, mat.glow(o.accent || "#ff8a3c", 2.5), [0.22 * hh, hc[1] + 0.65 * hh, -0.05 * hh], S("head"));
    // limbs
    for (const [s, n] of [[1, "L"], [-1, "R"]]) {
      K.sphere(0.047 * H, accent, J["arm" + n], S("arm" + n)); tube("arm" + n, "fore" + n, 0.024, 0.022, dark, 0.05, 1); rings("arm" + n, "fore" + n, 0.024, 4, 0.36, 0.72); K.sphere(0.030 * H, steel, J["fore" + n], S("fore" + n));
      const E = V(J["fore" + n]), W = V(J["hand" + n]), dir = W.clone().sub(E), cuff = lathe([[0.001, 0.002], [0.026, 0.006], [0.040, 0.030], [0.044, 0.075], [0.036, 0.118], [0.030, 0.124]], shell, E.clone().lerp(W, 0.10), S("fore" + n)); cuff.quaternion.setFromUnitVectors(UP, dir.clone().normalize()); cuff.scale.setScalar(dir.length() / (0.142 * H)); const band = K.add(new THREE.TorusGeometry(0.0425 * H * dir.length() / (0.142 * H), 0.005 * H, 10, 40), accent, E.clone().lerp(W, 0.70), S("fore" + n)); band.quaternion.setFromUnitVectors(V(0, 0, 1), dir.clone().normalize());
      const d = dir.clone().normalize(), palm = V(-s * Math.cos(0.72), -Math.sin(0.72), 0), P3 = (a, b, k) => W.clone().addScaledVector(d, a * H).add(V(0, 0, b * H)).addScaledVector(palm, k * H), stick = (a, b, rad, material, sock) => { const c2 = K.add(new THREE.CapsuleGeometry(rad * H, a.distanceTo(b), 8, 20), material, a.clone().add(b).multiplyScalar(0.5), S(sock)); c2.quaternion.setFromUnitVectors(UP, b.clone().sub(a).normalize()); };
      K.sphere(0.022 * H, steel, W, S("hand" + n)); stick(P3(0.022, -0.012, 0), P3(0.022, 0.012, 0), 0.021, dark, "hand" + n); stick(P3(0.036, -0.012, 0), P3(0.036, 0.012, 0), 0.018, dark, "hand" + n);
      for (const z of [-0.021, 0, 0.021]) { stick(P3(0.052, z, 0), P3(0.074, z, 0.004), 0.0098, shell, "curl" + n); stick(P3(0.080, z, 0.006), P3(0.095, z, 0.014), 0.0090, dark, "curl" + n); } stick(P3(0.020, 0.028, 0.008), P3(0.044, 0.046, 0.016), 0.0100, shell, "hand" + n); stick(P3(0.048, 0.047, 0.018), P3(0.058, 0.045, 0.024), 0.0090, dark, "hand" + n);
      K.sphere(0.045 * H, dark, J["thigh" + n], S("thigh" + n)); tube("thigh" + n, "shin" + n, 0.034, 0.029, dark, 0, 1); rings("thigh" + n, "shin" + n, 0.034, 4, 0.30, 0.66); K.sphere(0.039 * H, steel, J["shin" + n], S("shin" + n));
      const A = V(J["shin" + n]), B = V(J["foot" + n]), down = B.clone().sub(A), shin = lathe([[0.001, 0.010], [0.034, 0.014], [0.048, 0.040], [0.052, 0.090], [0.046, 0.150], [0.040, 0.166]], shell, A.clone().lerp(B, 0.06), S("shin" + n)); shin.quaternion.setFromUnitVectors(UP, down.clone().normalize()); shin.scale.set(1, down.length() / (0.196 * H), 1);
      const F = J["foot" + n]; r.skin([{ at: [F[0], 0.040 * H, F[2]], r: [0.050 * H, 0.034 * H, 0.052 * H], bone: "foot" + n, color: "#fff" }, { a: [F[0], 0.030 * H, F[2] + 0.02 * H], b: [F[0], 0.026 * H, F[2] + 0.078 * H], ra: 0.043 * H, rb: 0.034 * H, bone: "foot" + n, color: "#fff", k: 0.03 * H }, { at: [F[0], -0.030 * H, F[2] + 0.03 * H], r: [0.2 * H, 0.040 * H, 0.2 * H], cut: true, k: 0.004 * H }], accent, H * 0.0062, 0.02 * H);
      K.box(0.092 * H, 0.016 * H, 0.158 * H, 0.0075 * H, dark, [F[0], 0.008 * H, F[2] + 0.028 * H], S("foot" + n));
    }
    who.face = (P, gaze, t) => {
      g.fillStyle = "#000"; g.fillRect(0, 0, 512, 320); g.fillStyle = g.strokeStyle = light; g.shadowColor = light; g.shadowBlur = 16; g.lineCap = "round";
      const shut = clamp(P.lid), happy = clamp(P.smile), sad = clamp(P.slant), mad = clamp(-P.slant), open = 1 + P.wide * 0.5;
      for (const s of [-1, 1]) {
        const x = 256 + s * 92 + gaze[0] * 130, y = 138 + gaze[1] * 110 - P.brow * 6, w = 34 * open, ht = Math.max(5, 48 * open * (1 - shut)); g.save(); g.translate(x, y);
        if (happy > 0.55 && shut < 0.7) { const k = (happy - 0.55) / 0.45; g.lineWidth = 17; g.beginPath(); g.ellipse(0, 16, 36, 34 - 6 * (1 - k), 0, Math.PI * 1.08, Math.PI * 1.92); if (k > 0.5 || P.lid > 0.12) g.stroke(); else { g.beginPath(); g.roundRect(-w, -ht, w * 2, ht * 2, w * 0.95); g.fill(); g.globalCompositeOperation = "destination-out"; g.shadowBlur = 0; g.beginPath(); g.ellipse(0, ht * 1.35 - k * 30, w * 1.5, ht * 0.75, 0, 0, 7); g.fill(); g.globalCompositeOperation = "source-over"; g.globalCompositeOperation = "destination-over"; g.fillStyle = "#000"; g.fillRect(-60, -80, 120, 180); } }
        else { g.beginPath(); g.roundRect(-w, -ht, w * 2, ht * 2, Math.min(w, ht) * 0.95); g.fill(); g.shadowBlur = 0; g.fillStyle = "#000"; const cut = Math.max(sad, mad); if (cut > 0.05) { g.beginPath(); const inner = -s, up = sad > mad ? 1 : -1; g.moveTo(inner * 60, -90); g.lineTo(-inner * 60, -90); g.lineTo(-inner * 60, -ht + (up > 0 ? 52 : 4) * cut); g.lineTo(inner * 60, -ht + (up > 0 ? 4 : 52) * cut); g.fill(); } }
        g.restore(); g.fillStyle = light;
      }
      g.lineWidth = 9; g.shadowBlur = 12; const my = 246 + gaze[1] * 80, mx = 256 + gaze[0] * 110; g.beginPath();
      if (P.jaw > 0.06) { g.ellipse(mx, my, 26 + 8 * P.jaw, 5 + 22 * P.jaw, 0, 0, 7); g.fill(); } else { g.moveTo(mx - 32, my - P.smile * 9); g.quadraticCurveTo(mx, my + P.smile * 22, mx + 32, my - P.smile * 9); g.stroke(); }
      tx.needsUpdate = true; const pulse = 0.75 + 0.35 * Math.sin(t * 2.4); lamps[0].material.emissiveIntensity = 3 * pulse; tip.material.emissiveIntensity = 2.5 * (0.6 + 0.5 * Math.max(0, Math.sin(t * 3.1)));
    };
    return { r, m };
  }

  // --- animals on four legs ------------------------------------------------------------------------------------------
  const FOUR = ["hips", "belly", "chest", "neck", "head", "jaw", "earL", "earR", "tail1", "tail2", "tail3", "tail4", ...["FL", "FR", "HL", "HR"].flatMap((n) => ["up" + n, "low" + n, "paw" + n])];
  // size: height of the back; long: body; neck: length and rise; head, snout, ear (length, width, rounded), tail (length, thickness), leg thickness, body depth, fur, colours
  const BEAST = {
    fox: { size: 0.40, long: 1.10, neck: [0.27, 0.90], head: 0.215, snout: 0.62, ear: [0.66, 0.50], tail: [1.05, 0.155], limb: 0.060, deep: 0.185, fur: 0.050, color: "#b8622a", under: "#efe4d4", socks: "#2b1a14", ears: "#2b1a14", tip: "#f6efe4", mask: true },
    wolf: { size: 0.72, long: 1.12, neck: [0.40, 0.85], head: 0.205, snout: 0.66, ear: [0.50, 0.44], tail: [0.72, 0.105], limb: 0.066, deep: 0.20, fur: 0.042, color: "#6f6c69", under: "#cfc8bd", socks: "#a39a8d", ears: "#4a4643", tip: "#3a3735", mask: true },
    dog: { size: 0.54, long: 1.08, neck: [0.38, 1.05], head: 0.220, snout: 0.58, ear: [0.62, 0.62, "drop"], tail: [0.66, 0.062], limb: 0.066, deep: 0.195, fur: 0.026, color: "#c08a4a", under: "#efe0c6", socks: "#e9d9bd", ears: "#8d5a2b", tip: "#efe0c6", mask: true },
    cat: { size: 0.27, long: 1.20, neck: [0.30, 0.95], head: 0.250, snout: 0.30, ear: [0.46, 0.54], tail: [1.05, 0.046], limb: 0.060, deep: 0.175, fur: 0.050, color: "#8c8078", under: "#efe9e0", socks: "#efe9e0", ears: "#70655e", tip: "#5c524c", mask: true, round: 1 },
    rabbit: { size: 0.24, long: 1.05, neck: [0.22, 1.05], head: 0.300, snout: 0.34, ear: [1.30, 0.44, "tall"], tail: [0.18, 0.10], limb: 0.070, deep: 0.23, fur: 0.060, color: "#a58a70", under: "#f2ebe0", socks: "#b79c82", ears: "#927860", tip: "#ffffff", round: 1, gait: "hop" },
    bear: { size: 0.95, long: 1.05, neck: [0.30, 0.55], head: 0.235, snout: 0.48, ear: [0.26, 0.30, "round"], tail: [0.08, 0.05], limb: 0.118, deep: 0.29, fur: 0.045, color: "#5a3a22", under: "#6b4a2e", socks: "#3f2817", ears: "#4a2f1b", tip: "#5a3a22", round: 1 },
    lion: { size: 0.98, long: 1.10, neck: [0.36, 0.80], head: 0.215, snout: 0.52, ear: [0.24, 0.26, "round"], tail: [0.85, 0.028], limb: 0.080, deep: 0.205, fur: 0.014, color: "#c69a5a", under: "#ead6ae", socks: "#cfa668", ears: "#a87c44", tip: "#5a3a1e", mane: "#7a4a22" },
    deer: { size: 0.98, long: 0.98, neck: [0.56, 1.10], head: 0.150, snout: 0.72, ear: [0.66, 0.42], tail: [0.13, 0.05], limb: 0.038, deep: 0.175, fur: 0.012, color: "#a4703f", under: "#ecdcc2", socks: "#8a5d36", ears: "#8a5d36", tip: "#ffffff", hoof: true, antlers: true },
    horse: { size: 1.45, long: 0.98, neck: [0.56, 0.92], head: 0.165, snout: 0.95, ear: [0.30, 0.26], tail: [0.50, 0.05], limb: 0.044, deep: 0.19, fur: 0.005, color: "#6b3f22", under: "#7a4a2a", socks: "#2a1a12", ears: "#5c3620", tip: "#1c1210", hoof: true, crest: "#1c1210" },
    sheep: { size: 0.66, long: 1.02, neck: [0.32, 0.85], head: 0.200, snout: 0.62, ear: [0.42, 0.24, "drop"], tail: [0.14, 0.07], limb: 0.046, deep: 0.235, fur: 0.075, color: "#efe8da", under: "#efe8da", socks: "#5a4c40", ears: "#4a3d33", tip: "#efe8da", hoof: true, facec: "#5a4c40", round: 1 },
  };

  function beast(o, who) {
    const B = { ...BEAST[o.kind] }, S = clamp(o.height || B.size, 0.08, 3); B.color = o.color || B.color; if (o.color && !o.under) B.under = shade(o.color, 0.72, "#fff"); for (const k of ["under", "socks", "ears", "tip"]) if (o[k]) B[k] = o[k];
    const leg = S * 0.80, L = S * B.long, hl = L * 0.5, back = S * 0.93, deep = S * B.deep, hs = S * B.head * ({ horse: 1.05, deer: 1.12, bear: 1.28, rabbit: 1.22, lion: 1.22 }[o.kind] || 1.26), gap = Math.max(S * 0.15, deep * 0.62), limb = S * B.limb, foot = B.hoof ? limb * 1.0 : limb * 1.15;
    const nk = [Math.cos(B.neck[1]) * B.neck[0] * S, Math.sin(B.neck[1]) * B.neck[0] * S], N = [0, back + S * 0.01, hl * 0.86], HD = [0, N[1] + nk[1], N[2] + nk[0]], sn = B.snout * hs;
    const J = { hips: [0, back - S * 0.05, -hl * 0.80], belly: [0, back - S * 0.06, 0], chest: [0, back - S * 0.07, hl * 0.62], neck: N, head: HD, jaw: [0, HD[1] - hs * 0.10, HD[2] + hs * 0.10] };
    for (const [s, n] of [[1, "L"], [-1, "R"]]) J["ear" + n] = [s * hs * (B.ear[2] === "round" ? 0.40 : 0.27), HD[1] + hs * 0.42, HD[2] - hs * 0.08];
    const TL = B.tail[0] * S, tb = [0, back - S * 0.03, -hl * 0.98], droop = o.kind === "cat" ? 0.5 : o.kind === "rabbit" ? 0.6 : -0.35; for (let i = 0; i < 4; i++) J["tail" + (i + 1)] = [0, tb[1] + Math.sin(droop) * TL * i / 4, tb[2] - Math.cos(droop) * TL * i / 4];
    const hips = [], pasF = leg * (B.hoof ? 0.26 : 0.12), pasH = leg * (B.hoof ? 0.38 : 0.30);
    [["FL", 1, 1], ["FR", -1, 1], ["HL", 1, -1], ["HR", -1, -1]].forEach(([n, s, f]) => {
      const z = f > 0 ? hl * 0.66 : -hl * 0.74, top = [s * gap * 0.5, f > 0 ? S * 0.70 : S * 0.74, z], pas = f > 0 ? pasF : pasH, ank = [s * gap * 0.5, foot * 0.5 + pas, z - (f > 0 ? 0 : S * 0.085)], l = V(top).distanceTo(V(ank)), kn = reach(V(top), V(ank), l * (f > 0 ? 0.50 : 0.56), l * (f > 0 ? 0.54 : 0.56), V(0, 0, f > 0 ? -1 : 1)).mid;
      J["up" + n] = top; J["low" + n] = kn.toArray(); J["paw" + n] = ank; hips.push(new THREE.Vector3(s * gap / 2, leg, z));
    });
    who.hips = hips; const r = rig(FOUR, J, who.hero), c = B.color, u = B.under, P = [], h = (x, y, z) => [HD[0] + x * hs, HD[1] + y * hs, HD[2] + z * hs], f1 = B.facec || c, sf = B.hoof || B.fur < 0.02 ? 1 : 0.42;
    // body
    P.push({ at: J.hips, r: [deep * 0.86, deep * 0.98, hl * 0.36], bone: "hips", color: c }, { a: J.hips, b: J.belly, ra: deep * 0.90, rb: deep * 0.90, bone: "belly", color: c, k: deep * 0.5 }, { a: J.belly, b: J.chest, ra: deep * 0.90, rb: deep * 1.0, bone: "belly", color: c, k: deep * 0.5 }, { at: [0, J.chest[1] - deep * 0.06, J.chest[2]], r: [deep * 0.90, deep * 1.12, hl * 0.40], bone: "chest", color: c, k: deep * 0.5 },
      { a: [0, J.neck[1] - deep * 0.40, J.neck[2] - deep * 0.25], b: h(0, -0.08, -0.12), ra: deep * 0.80, rb: hs * (B.round ? 0.42 : 0.36), bone: "neck", color: c, k: deep * 0.55 });
    P.push({ at: [0, J.belly[1] - deep * 0.95, 0], r: [deep * 0.60, deep * 0.24, hl * 0.62], bone: "belly", color: u, paint: 1.2, k: deep * 0.3 }, { a: [0, J.chest[1] - deep * 0.4, J.chest[2] + hl * 0.42], b: h(0, -0.62, 0.10), ra: deep * 0.55, rb: hs * 0.34, bone: "chest", color: u, paint: 1.4, k: deep * 0.3 });
    // head
    const w = B.round ? 1.14 : 1, sr = B.kind === "horse" ? 0.24 : B.round ? 0.26 : 0.20, tipR = B.hoof ? 0.17 : B.round ? 0.15 : 0.105, face = [{ at: h(0, 0.08, 0), r: [0.43 * w * hs, 0.42 * hs, 0.46 * hs], bone: "head", color: f1, fur: sf }, { a: h(0, -0.04, 0.24), b: [HD[0], HD[1] - 0.13 * hs, HD[2] + 0.30 * hs + sn], ra: sr * 1.30 * hs, rb: tipR * hs, bone: "head", color: f1, fur: sf * 0.35, k: 0.20 * hs },
      { a: h(0, -0.25, 0.14), b: [HD[0], HD[1] - 0.30 * hs, HD[2] + 0.18 * hs + sn], ra: 0.15 * hs, rb: 0.075 * hs, bone: "jaw", color: B.mask ? u : f1, fur: sf * 0.35, k: 0.05 * hs }, ...[1, -1].map((s) => ({ at: h(s * 0.29 * w, -0.10, 0.06), r: [0.17 * hs, 0.20 * hs, 0.20 * hs], bone: "head", color: B.mask ? u : f1, fur: sf * 1.5, k: 0.12 * hs })), ...[1, -1].map((s) => ({ a: h(s * 0.10, 0.20, 0.34), b: h(s * 0.27, 0.22, 0.24), ra: 0.055 * hs, rb: 0.055 * hs, bone: "head", color: f1, fur: sf * 0.3, k: 0.08 * hs }))];
    if (B.mask) face.push(...[1, -1].map((s) => ({ a: h(s * 0.26, -0.18, 0.16), b: [HD[0] + s * 0.07 * hs, HD[1] - 0.17 * hs, HD[2] + 0.28 * hs + sn], ra: 0.17 * hs, rb: 0.075 * hs, bone: "head", color: u, paint: 1.6, k: 0.05 * hs, fur: sf * 0.3 })), ...[1, -1].map((s) => ({ at: h(s * 0.17, 0.27, 0.36), r: [0.05 * hs, 0.045 * hs, 0.05 * hs], bone: "head", color: u, paint: 0.7, k: 0.04 * hs, fur: 0.2 })));
    const eyeR = hs * (B.hoof ? 0.085 : B.round ? 0.118 : 0.105), ex = (B.hoof ? 0.33 : B.round ? 0.235 : 0.215), ey = 0.115, ez = B.hoof ? 0.24 : B.round ? 0.365 : 0.345;
    face.push(...[1, -1].map((s) => ({ at: h(s * ex, ey, ez + 0.07), r: [eyeR * 1.10, eyeR * 0.95, eyeR * 1.0], cut: true, k: 0.03 * hs })), ...[1, -1].map((s) => ({ at: h(s * ex, ey, ez + 0.03), r: [eyeR * 1.35, eyeR * 1.2, eyeR * 1.3], bone: "head", color: shade(f1, 0.6), paint: 1.2, k: 0.02 * hs, fur: 0.05 })));
    // ears
    for (const [s, n] of [[1, "L"], [-1, "R"]]) {
      const E = J["ear" + n], el = B.ear[0] * hs, ew = B.ear[1] * hs, drop = B.ear[2] === "drop", round = B.ear[2] === "round", e = drop ? [E[0] + s * el * 0.42, E[1] - el * 0.80, E[2] + el * 0.10] : [E[0] + s * el * (B.ear[2] === "tall" ? 0.10 : 0.22), E[1] + el * (round ? 0.45 : 0.96), E[2] - el * 0.06];
      if (round) face.push({ at: [E[0], E[1] + el * 0.2, E[2]], r: [ew * 0.62, ew * 0.62, ew * 0.26], bone: "ear" + n, color: B.ears, fur: sf * 0.5, k: 0.05 * hs }, { at: [E[0], E[1] + el * 0.22, E[2] + ew * 0.26], r: [ew * 0.36, ew * 0.38, ew * 0.18], cut: true, color: shade(B.ears, 0.4, "#c98a78"), k: 0.02 * hs });
      else for (let i = 0; i < 4; i++) { const q = i / 3, w2 = ew * 0.5 * (B.ear[2] ? Math.sin(Math.PI * (0.30 + 0.62 * q)) : 1 - q * 0.86); face.push({ at: V(E).lerp(V(e), q * 0.92).toArray(), r: [Math.max(w2, 0.02 * hs), el * 0.24, Math.max(w2 * 0.36, 0.018 * hs)], turn: [0, 0, s * (drop ? 0.5 : -0.2)], bone: "ear" + n, color: i > 1 ? B.ears : f1, fur: sf * 0.4, k: 0.05 * hs }); if (!drop && i < 3) face.push({ at: V(E).lerp(V(e), q * 0.85 + 0.06).add(V(0, 0, Math.max(w2 * 0.40, 0.02 * hs))).toArray(), r: [w2 * 0.60, el * 0.22, w2 * 0.30], turn: [0, 0, s * -0.2], bone: "ear" + n, color: shade(u, 0.35, "#c98a78"), paint: 2.4, k: 0.02 * hs, fur: sf * 0.5 }); }
    }
    // tail
    for (let i = 0; i < 4; i++) { const a = J["tail" + (i + 1)], b = i < 3 ? J["tail" + (i + 2)] : [0, a[1] + Math.sin(droop) * TL / 4, a[2] - Math.cos(droop) * TL / 4], fat = B.tail[1] * S, k = o.kind === "fox" || o.kind === "wolf" ? [0.50, 0.92, 1, 0.80, 0.22] : [1, 0.95, 0.9, 0.8, 0.6]; P.push({ a, b, ra: fat * 0.62 * k[i], rb: fat * 0.62 * k[i + 1], bone: "tail" + (i + 1), color: i === 3 || (i === 2 && o.kind === "lion" && false) ? B.tip : c, fur: ["fox", "wolf"].includes(o.kind) ? 1.5 : o.kind === "rabbit" ? 1.6 : 0.7, k: fat * 0.4 }); }
    // legs
    [["FL", 1, 1], ["FR", -1, 1], ["HL", 1, -1], ["HR", -1, -1]].forEach(([n, s, f]) => {
      const a = J["up" + n], b = J["low" + n], k = J["paw" + n], g = [k[0], foot * 0.62, hips[f > 0 ? 0 : 2].z + foot * 0.2], sock = B.socks, thick = f > 0 ? 1.55 : 2.35;
      P.push({ a: [a[0] * 0.92, a[1], a[2]], b, ra: limb * thick, rb: limb * (f > 0 ? 1.12 : 1.35), bone: "up" + n, color: c, k: deep * 0.30, fur: 0.7 }, { a: b, b: k, ra: limb * (f > 0 ? 1.06 : 1.22), rb: limb * 0.70, bone: "low" + n, color: f > 0 ? shade(c, 0.35, sock) : c, k: limb * 0.9, fur: 0.32 }, { a: k, b: g, ra: limb * 0.70, rb: limb * 0.72, bone: "paw" + n, color: sock, k: limb * 0.5, fur: 0.15 });
      if (B.hoof) P.push({ a: [g[0], foot * 0.95, g[2]], b: [g[0], foot * 0.30, g[2] + foot * 0.30], ra: limb * 0.74, rb: limb * 0.98, bone: "paw" + n, color: "#2a211b", k: limb * 0.15, fur: 0 }); else P.push({ at: [g[0], foot * 0.46, g[2] + foot * 0.42], r: [foot * 0.82, foot * 0.48, foot * 1.10], bone: "paw" + n, color: sock, k: limb * 0.5, fur: 0.18 });
    });
    if (B.mane) P.push(...[0, 1, 2, 3, 4, 5, 6, 7].map((i) => { const a = i / 8 * TAU; return { a: h(Math.sin(a) * 0.35, 0.05 + Math.cos(a) * 0.35, -0.18), b: h(Math.sin(a) * 0.66, 0.0 + Math.cos(a) * 0.62, -0.50), ra: 0.24 * hs, rb: 0.26 * hs, bone: i % 2 ? "neck" : "head", color: B.mane, k: 0.2 * hs, fur: B.fur > 0.03 ? 2 : 5 }; }), { a: h(0, -0.55, -0.20), b: [0, J.chest[1] - deep * 0.2, J.chest[2] + hl * 0.40], ra: 0.42 * hs, rb: 0.42 * hs, bone: "neck", color: B.mane, k: 0.2 * hs, fur: B.fur > 0.03 ? 2 : 5 });
    if (B.crest) P.push(...[0, 1, 2, 3, 4].map((i) => ({ at: V(h(0, 0.42, -0.10)).lerp(V(J.neck).add(V(0, deep * 0.55, 0)), i / 4).toArray(), r: [hs * 0.10, hs * 0.30, hs * 0.26], bone: i < 2 ? "head" : "neck", color: B.crest, k: 0.1 * hs, fur: 7 })));
    const fl = B.fur * S * (o.kind === "bear" ? 1 : 1), cell = clamp(S * 0.0165, 0.0055, 0.03), headParts = [...face, { a: [0, J.neck[1], J.neck[2]], b: h(0, -0.06, -0.10), ra: deep * 0.70, rb: hs * (B.round ? 0.40 : 0.34), bone: "neck", color: c, k: deep * 0.4 }], G = r.geometry(P, cell, deep * 0.3), F = r.geometry(headParts, hs * 0.030, 0.10 * hs), den = clamp(150 / S, 90, 640);
    coat(r, G, { shell: r.geometry(P, cell * 1.75, deep * 0.3), length: fl, density: den, layers: fl / S > 0.03 ? 22 : 12, comb: [0, -0.55, -0.85], thin: 0.5, root: 0.46 }); coat(r, F, { shell: r.geometry(headParts, hs * 0.046, 0.10 * hs), length: fl * 0.85, density: den * 1.35, layers: fl / S > 0.03 ? 18 : 10, comb: [0, -0.35, -0.95], thin: 0.5, root: 0.5 });
    // nose, mouth, eyes
    const nose = K.sphere(1, physical({ color: "#17110f", roughness: 0.28, clearcoat: 0.8, clearcoatRoughness: 0.25, bumpMap: grain, bumpScale: 0.8 }), [HD[0], HD[1] - 0.10 * hs, HD[2] + 0.30 * hs + sn + tipR * hs * 0.80], r.socket("head")); nose.scale.set((B.hoof ? 0.13 : 0.078) * hs, 0.060 * hs, 0.060 * hs); if (B.hoof) nose.scale.set(0.10 * hs, 0.05 * hs, 0.03 * hs);
    const tongue = K.sphere(1, physical({ color: "#c9605c", roughness: 0.35 }), [HD[0], HD[1] - 0.235 * hs, HD[2] + 0.20 * hs + sn * 0.62], r.socket("jaw")); tongue.scale.set(0.065 * hs, 0.018 * hs, 0.20 * hs);
    const see = eyes(r, "head", [1, -1].map((s) => ({ at: h(s * ex, ey, ez), out: s * (B.hoof ? 0.75 : 0.30) })), { iris: o.eyes || { fox: "#b5721d", wolf: "#c8a13a", cat: "#8fae3f", lion: "#b98a2c" }[o.kind] || "#4a2d18", size: eyeR, lid: shade(f1, 0.38), lashes: "#120d0a", pupil: 0.74 });
    if (B.antlers && o.antlers !== false) for (const s of [1, -1]) { const horn = (pts, ra) => K.add(new THREE.TubeGeometry(new THREE.CatmullRomCurve3(pts.map((p) => V(h(s * p[0], p[1], p[2])))), 28, ra * hs, 10), mat.wood("#8c6f50"), null, r.socket("head")); horn([[0.18, 0.40, -0.10], [0.42, 0.95, -0.30], [0.75, 1.45, -0.20], [0.62, 2.0, 0.05]], 0.055); horn([[0.36, 0.82, -0.26], [0.50, 1.05, 0.10], [0.48, 1.35, 0.25]], 0.040); horn([[0.68, 1.36, -0.22], [0.98, 1.60, -0.25], [1.02, 1.95, -0.10]], 0.036); }
    who.face = (E, gaze) => see({ yaw: gaze[0], pitch: gaze[1], lid: E.lid, wide: E.wide, smile: E.smile });
    if (B.fur > 0.02 && !B.round && !B.hoof) for (const s of [1, -1]) for (let i = 0; i < 4; i++) { const p = V([HD[0] + s * 0.09 * hs, HD[1] - (0.15 + 0.02 * i) * hs, HD[2] + 0.26 * hs + sn * (0.85 + 0.04 * i)]), q = p.clone().add(V(s * 0.36 * hs, (0.05 - i * 0.05) * hs, -0.10 * hs)); K.add(new THREE.TubeGeometry(new THREE.QuadraticBezierCurve3(p, p.clone().lerp(q, 0.5).add(V(0, 0.03 * hs, 0)), q), 8, 0.0035 * hs, 4), physical({ color: "#1c1512", roughness: 0.6 }), null, r.socket("head")).castShadow = false; }
    const D = (a, b) => V(J[a]).distanceTo(V(J[b]));
    const lim = ["FL", "FR", "HL", "HR"].map((n, i) => ({ l1: D("up" + n, "low" + n), l2: D("low" + n, "paw" + n), pas: i < 2 ? pasF : pasH, lean: i < 2 ? 0 : S * 0.085 }));
    return { r, m: { J, S, hs, sn, leg, deep, hl, foot, lim, back, TL, droop, tailUp: o.kind === "cat" ? 0.55 : ["dog", "horse"].includes(o.kind) ? 0.25 : 0 } };
  }

  /** Poses an animal at second t. */
  function poseFour(who, r, m, t) {
    const { J, S } = m, P = feel(who, t), g = who.d.gait(t), b = who.d.base(t), hero = who.hero, y0 = ground.y(b.x, b.z), calm = 1 - g.moving, D = (n, k) => V(J[n]).sub(V(J[k]));
    hero.position.set(b.x, y0, b.z); hero.rotation.set(0, b.turn, 0); hero.updateMatrixWorld(true);
    const inv = new THREE.Matrix4().copy(hero.matrixWorld).invert(), local = (v) => v.clone().applyMatrix4(inv), beat = t * 4.4;
    const act = (n) => P.acts.reduce((w, a) => (a.do === n ? Math.max(w, a.w) : w), 0), sit = P.sit, lie = Math.max(P.lie, 0), low = clamp(P.crouch + P.kneel * 0.9), sniff = act("sniff"), nuzzle = act("nuzzle"), howl = act("howl"), eat = act("eat"), down = Math.max(sniff, eat), breath = Math.sin(t * (2.1 + P.shiver * 3) + who.seed) * (1 + P.sleep * 0.6);
    const shiver = P.shiver * Math.sin(t * 58) * 0.007 * S, dance = P.dance, wob = Math.sin(TAU * g.cycle) * g.moving;
    const pitch = g.pitch * 0.8 + low * 0.22 - howl * 0.10 + down * 0.06;                          // the front goes down
    const hipsY = J.hips[1] + g.up + P.up - S * (0.50 * sit + 0.63 * lie + 0.16 * low * 0.4) - sit * 0, frontY = J.chest[1] + g.up + P.up - S * (0.03 * sit + 0.62 * lie + 0.34 * low + 0.05 * down) + Math.abs(Math.sin(beat)) * 0.05 * S * dance;
    const len = J.chest[2] - J.hips[2], tilt = Math.asin(clamp((hipsY - J.hips[1] - (frontY - J.chest[1])) / len, -0.95, 0.95)) + pitch * 0.6, sway = shiver + wob * 0.012 * S;
    const Rh = Q(tilt, wob * 0.05 + Math.sin(beat * 0.5) * 0.1 * dance, wob * 0.03), hips = V(sway, hipsY, J.hips[2] + sit * 0.10 * S), belly = hips.clone().add(D("belly", "hips").applyQuaternion(Rh)), Rb = Rh.clone().multiply(Q(g.jump ? -g.pitch * 0.5 : 0, -wob * 0.05, breath * 0)), chest = belly.clone().add(D("chest", "belly").applyQuaternion(Rb));
    const look = P.look && P.lookW > 0.001 ? local(P.look) : null; let yaw = P.yaw, nod = P.nod, gaze = [0, 0];
    const neck = chest.clone().add(D("neck", "chest").applyQuaternion(Rb)), headY = neck.y + (J.head[1] - J.neck[1]);
    if (look) { const d = look.sub(V(0, headY, neck.z)), y = clamp(Math.atan2(d.x, d.z), -1.3, 1.3), p = clamp(-Math.atan2(d.y, Math.hypot(d.x, d.z)), -0.9, 0.7); yaw += y * P.lookW * 0.85; nod += p * P.lookW * 0.7; gaze = [y * P.lookW * 0.18, p * P.lookW * 0.15]; } else { yaw += calm * (1 - P.sleep) * 0.14 * Math.sin(t * 0.5 + who.seed); nod += calm * 0.04 * Math.sin(t * 0.7 + who.seed); }
    if (nuzzle) { nod += nuzzle * (0.18 + 0.10 * Math.sin(t * 4)); P.roll += nuzzle * (0.22 + 0.12 * Math.sin(t * 2.6)); P.lid = Math.max(P.lid, nuzzle * 0.75); }
    const Rk = Q(clamp(nod * 0.35, -0.5, 0.5) + down * 1.25 + lie * 0.35 + P.sleep * 0.75 - howl * 0.35 + (P.smile < -0.3 ? 0.18 : 0) + g.moving * 0.10 + P.shiver * 0.12, yaw * 0.50, 0), Rn = Rb.clone().slerp(new THREE.Quaternion(), 0.65).multiply(Rk);
    const head = neck.clone().add(D("head", "neck").applyQuaternion(Rn)), Rd = Q(nod * 0.75 + down * 0.55 - howl * 0.95 + P.sleep * 0.10 + Math.cos(2 * TAU * g.cycle) * 0.03 * g.moving + (P.smile < -0.3 ? 0.20 : 0), yaw * 0.95, P.roll);
    r.set("hips", hips, Rh); r.set("belly", belly, Rb, V(1 + breath * 0.012, 1 + breath * 0.010, 1)); r.set("chest", chest, Rb, V(1 + breath * 0.008, 1, 1)); r.set("neck", neck, Rn); r.set("head", head, Rd);
    const off = (n) => head.clone().add(D(n, "head").applyQuaternion(Rd)), open = clamp(P.jaw + howl * 0.35 + (g.moving > 0.5 && g.stance < 0.5 ? 0.25 : 0) + Math.max(0, P.smile - 0.4) * 0.3);
    r.set("jaw", off("jaw"), Rd.clone().multiply(Q(open * 0.55 - 0.10)));
    const flat = clamp(P.slant * 0.9 + P.shiver * 0.6 + act("scared")), prick = P.wide + act("surprised") * 0.3, flick = Math.max(0, Math.sin(t * 1.3 + who.seed) - 0.93) * 6;
    for (const [s, n] of [[1, "earL"], [-1, "earR"]]) r.set(n, off(n), Rd.clone().multiply(Q(-flat * 0.95 - (g.moving > 0.4 && g.stance < 0.5 ? 0.35 : 0) + prick * 0.15 + (s > 0 ? flick * 0.3 : 0), s * -0.1 * flat, -s * (flat * 0.55 - prick * 0.1))));
    if (who.face) who.face(P, gaze, t);
    // tail: each joint a little after the one before
    let at = hips.clone().add(D("tail1", "hips").applyQuaternion(Rh)), Rt = Rh.clone(); const happy = clamp(P.wag + Math.max(0, P.smile - 0.3) * 0.7 + nuzzle * 0.5);
    for (let i = 0; i < 4; i++) { const lag = t - i * 0.07, w = Math.sin(lag * (7 + 5 * happy)) * 0.38 * happy + Math.sin(lag * 1.3 + who.seed) * 0.10 * calm + Math.sin(TAU * g.cycle - i * 0.5) * 0.08 * g.moving; Rt = Rt.clone().multiply(Q((m.tailUp * (0.5 + i * 0.2) + happy * 0.12) - flat * 0.35 + (g.moving ? 0.10 : 0) * g.moving - (sit || lie ? 0 : 0) + sit * (i ? 0.02 : 0.55) + lie * (i ? 0.03 : 0.42) - (g.up / S) * 0.8, w * (0.7 + i * 0.15) + (sit + lie) * 0.42, 0)); r.set("tail" + (i + 1), at, Rt); if (i < 3) { at = at.clone().add(D("tail" + (i + 2), "tail" + (i + 1)).applyQuaternion(Rt)); at.y = Math.max(at.y, S * 0.05); } }
    // legs
    ["FL", "FR", "HL", "HR"].forEach((n, i) => {
      const front = i < 2, s = i % 2 ? -1 : 1, L = m.lim[i], T = (front ? chest : hips).clone().add(D("up" + n, front ? "chest" : "hips").applyQuaternion(front ? Rb : Rh)), f = who.d.foot(i, t), y = ground.y(f.x, f.z), F = local(new THREE.Vector3(f.x, y + f.up - (f.down ? who.sink() : 0) + m.foot * 0.5 + P.up, f.z));
      let fp = f.pitch, pas = L.pas, lean = L.lean, pd = 0;
      if (P.hopping) { const k = clamp(P.hopping / (0.2 * S)); F.z += (front ? 0.10 : -0.16) * S * k; fp += (front ? 0.4 : 0.9) * k; }
      if (sit > 0 && !front) { F.lerp(V(s * m.deep * 0.95, m.foot * 0.5, hips.z + S * 0.34), sit); pd = 1.25 * sit; }
      if (lie > 0) { F.lerp(front ? V(s * m.deep * 0.55, m.foot * 0.5, chest.z + S * 0.40) : V(s * m.deep * 1.15, m.foot * 0.5, hips.z + S * 0.36), lie); pd = Math.max(pd, (front ? 1.35 : 1.4) * lie); }
      if (low > 0 && front) { F.z += 0.12 * S * low; pd = Math.max(pd, 0.8 * low); }
      const up = V(0, Math.cos(pd), -Math.sin(pd)), lift = clamp(fp, -0.6, 1.2), ank = F.clone().addScaledVector(up, pas).add(V(0, 0, -lean * (1 - pd / 1.6))).add(V(0, 0.0, -Math.max(0, lift) * pas * (front ? 0.9 : 0.6)));
      const l = reach(T, ank, L.l1, L.l2, V(s * (sit + lie) * (front ? 0 : 0.35), 0, front ? -1 : 1)), side = V(1, 0, 0), d1 = D("low" + n, "up" + n), d2 = D("paw" + n, "low" + n), d3 = V(J["paw" + n]).negate().add(V(J["paw" + n][0], m.foot * 0.5, who.hips[i].z)), end = F.clone().sub(l.end);
      r.set("up" + n, T, from(d1, side, l.mid.clone().sub(T), side)); r.set("low" + n, l.mid, from(d2, side, l.end.clone().sub(l.mid), side)); r.set("paw" + n, l.end, from(d3, side, end, side).multiply(Q(pd * -0.0, 0, 0)));
      contacts[who.slot + i]?.set(f.x, f.up + P.up, f.z, 0.10 * S);
    });
    const mid = belly.clone().applyMatrix4(hero.matrixWorld); contacts[who.slot + 4]?.set(mid.x, Math.max(0, belly.y - m.deep - 0.1 * S), mid.z, 0.42 * S);
    r.done(); who.headPos.copy(head).add(V(0, 0.1 * m.hs, 0.1 * m.hs).applyQuaternion(Rd)).applyMatrix4(hero.matrixWorld); who.grip[0].copy(head).add(V(0, -0.2 * m.hs, 0.3 * m.hs + m.sn).applyQuaternion(Rd)).applyMatrix4(hero.matrixWorld); who.grip[1].copy(who.grip[0]);
  }

  const KINDS = { robot: "robot", ...Object.fromEntries(Object.keys(BUILD).map((k) => [k, "person"])), ...Object.fromEntries(Object.keys(BEAST).map((k) => [k, "beast"])) };
  const ALIAS = { person: "man", human: "man", grandpa: "old man", grandfather: "old man", grandma: "old woman", grandmother: "old woman", child: "boy", kid: "boy", puppy: "dog", kitten: "cat", hare: "rabbit", bunny: "rabbit", cub: "bear", foal: "horse", lamb: "sheep", android: "robot" };

  /** A character: s.actor("fox", { name, at: [x, z], face: angle | [x, z] | actor, height, ... }). */
  function actor(kind, o = {}) {
    let k = String(kind || "").toLowerCase().trim(); k = ALIAS[k] || k;
    if (!KINDS[k]) throw new Error(`there is no character "${kind}". Known: ${Object.keys(KINDS).join(", ")}`);
    const hero = new THREE.Group(); hero.userData.someone = true; scene.add(hero);
    const four = KINDS[k] === "beast", who = { kind: k, four, name: o.name || `${k}${cast.length + 1}`, hero, grip: [new THREE.Vector3(), new THREE.Vector3()], headPos: new THREE.Vector3(), seed: cast.length * 1.7 + 0.4, pressed: 0, tempo: o.tempo };
    const made = { robot, person, beast }[KINDS[k]]({ ...o, kind: k }, who), { r, m } = made;
    who.leg = four ? m.leg : m.hip; who.height = four ? m.J.head[1] + m.hs * 0.5 : m.H; who.thigh = four ? 0 : m.l1 * 0.98; who.radius = four ? m.S * 0.62 : m.H * 0.16; who.hips = who.hips || [new THREE.Vector3(m.gap, m.hip, 0), new THREE.Vector3(-m.gap, m.hip, 0)];
    who.slot = cast.reduce((n, c) => n + c.hips.length + 1, travellers.reduce((n, w) => n + (w.cast ? 0 : w.hips + 1), 0));
    who.sink = () => Math.min(0.05, who.leg * 0.09) * (SOFT[ground.kind] || 0);
    who.d = director(who, o); who.play = who.d.play; who.bones = r; who.size = m;
    who.at = (t) => { const p = who.d.base(t); return new THREE.Vector3(p.x, ground.y(p.x, p.z), p.z); };
    who.facing = (t) => who.d.base(t).turn;
    // where the face is turned: the body's side, and `share` of the way to what he looks at
    const watched = (t) => { let q = null; for (const a of who.d.now(t)) if (a.at && a.w > 0.3 && a.at !== "camera" && ["look", "hand", "talk", "head", "posture"].includes(a.group)) { const p = pointOf(a.at, t, who.height * 0.8); if (p && (!q || a.group === "look")) q = p; } return q; };
    who.gaze = (t, share = 1) => { const b = who.d.base(t), q = watched(t); return q ? b.turn + clamp(near(Math.atan2(q.x - b.x, q.z - b.z) - b.turn), -1.3, 1.3) * share : b.turn; };
    who.bowed = (t) => { const q = watched(t); if (!q) return 0; const e = who.eye(t); return clamp(Math.atan2(e.y - q.y, Math.hypot(q.x - e.x, q.z - e.z)), -0.3, 0.6); };
    who.lowered = (t) => { let d = 0; for (const a of who.d.now(t)) if (a.group === "posture") d = Math.max(d, a.w * (four ? { sit: 0.02, lie: 0.55, sleep: 0.62, crouch: 0.3 }[a.do] || 0 : ({ kneel: 0.50, crouch: 0.52, sit: 1 - (Number(a.seat ?? a.on) || 0.05 * m.H) / m.hip, lie: 0.95, sleep: 0.95 }[a.do] || 0)) * who.leg); return d; };
    who.eye = (t) => { const p = who.at(t), y = four ? m.J.head[1] : m.chin + 0.5 * m.hh; p.y += y - who.lowered(t); if (four) { const a = who.facing(t); p.x += Math.sin(a) * m.J.head[2]; p.z += Math.cos(a) * m.J.head[2]; } return p; };
    const pressAll = (t) => { const list = who.d.steps, size = four ? [m.foot * 1.7, m.foot * 2.2] : [0.060 * m.H, 0.155 * m.H]; for (; who.pressed < list.length && list[who.pressed].t <= t; who.pressed++) { const s = list[who.pressed]; if (!SOFT[ground.kind]) continue; press(s.x, s.z, s.turn, size[0], size[1], four); if (s.t >= 0) kick(s, who.leg, s.power); } };
    who.update = (t) => { (four ? poseFour : poseTwo)(who, r, m, t); pressAll(t); for (const h of held) if (h.who === who) h.move(t); };
    // A thing with a thin stem where it is held (a flower, a stick, a balloon's string): the hand closes round it
    const stem = (thing) => {
      if (thing.userData.stem !== undefined) return thing.userData.stem;
      thing.updateMatrixWorld(true); const back = thing.matrixWorld.clone().invert(), all = new THREE.Box3(), box = new THREE.Box3(), thin = []; let any = false;
      thing.traverse((o) => { if (!o.isMesh) return; any = true; if (!o.geometry.boundingBox) o.geometry.computeBoundingBox(); box.copy(o.geometry.boundingBox).applyMatrix4(o.matrixWorld).applyMatrix4(back); all.union(box); const k = thing.scale.x, wide = Math.max(box.max.x - box.min.x, box.max.z - box.min.z) * k, tall = (box.max.y - box.min.y) * k; if (wide < 0.045 && tall > 0.09 && tall > wide * 3) thin.push(box.clone()); });
      if (!any) return null;                                 // nothing in it yet: asked again on the next frame
      const b2 = thin.sort((p, q) => (q.max.y - q.min.y) - (p.max.y - p.min.y))[0]; if (!b2) return (thing.userData.stem = null);
      const long = b2.max.y - b2.min.y, c = b2.getCenter(new THREE.Vector3()); c.y = clamp(0, b2.min.y + Math.min(0.09 / thing.scale.x, long * 0.4), b2.min.y + long * 0.6);
      return (thing.userData.stem = c);
    };
    const mine = (i) => held.filter((h) => h.who === who && !h.both && h.side === i && stem(h.thing));
    if (!four) {
      who.fist = [0, 1].map(() => ({ at: new THREE.Vector3(), up: new THREE.Vector3(0, 1, 0) }));
      who.grasp = (i, t) => mine(i).reduce((g, h) => Math.max(g, ramp(t, h.from - 0.25, h.from + 0.1) * (1 - ramp(t, h.to, h.to + 0.3))), 0);
      // Given, or taken: the arm comes back, it does not stay stretched out
      who.passed = (i, t, a) => held.reduce((k, h) => { if (h.who !== who || h.side !== i) return k; for (const at of [h.from, h.to]) if (at > a.t && at < 1e8) k = Math.min(k, 1 - ramp(t, at + 0.35, at + 1.0)); return k; }, 1);
    }
    // Taking it from someone's hand: his hand goes to that hand, a little above it on the stem
    if (!four) who.source = (i, t, a) => { const h = mine(i).find((q) => q.from > a.t - 0.3 && t < q.from + 0.5), g = h && held.find((q) => q.thing === h.thing && q.who !== who && q.who.fist && Math.abs(q.to - h.from) < 0.6); return g ? g.who.fist[g.side].at.clone().addScaledVector(g.who.fist[g.side].up, 0.045) : null; };
    const lean = new THREE.Quaternion(), turned = new THREE.Quaternion(), spot = new THREE.Vector3();
    who.hold = (thing, h = {}) => {
      const loose = !thing.parent || !thing.position.lengthSq(), from2 = h.t ?? -1, to = h.until ?? 1e9, side = h.hand === "left" ? 0 : 1;
      if (!thing.parent) scene.add(thing); if (loose && !thing.userData.held) thing.userData.loose = true; thing.userData.held = true; thing.userData.pose ??= [thing.rotation.x, thing.rotation.z];
      held.push({ who, thing, from: from2, to, side, both: h.both, move: (t) => {
        if (thing.userData.loose) thing.visible = held.some((q) => q.thing === thing && t >= q.from) && !(t > to && held.some((q) => q.thing !== thing && q.who !== who && Math.abs(q.from - to) < 0.8 && t >= q.from));
        if (t < from2) return;
        if (t > to) {
          if (held.some((q) => q.thing === thing && q.from >= to - 0.6 && q.from <= t)) return;
          const u = t - to; thing.position.y = Math.max(ground.y(thing.position.x, thing.position.z) + 0.03, (thing.userData.last ?? thing.position.y) - 4.9 * u * u); return;
        }
        const yaw = hero.rotation.y + (h.turn || 0), at = who.fist && !h.both ? stem(thing) : null, [rx, rz] = thing.userData.pose;
        if (at) {
          const f = who.fist[side]; thing.rotation.set(rx, yaw, rz); thing.quaternion.premultiply(lean.setFromUnitVectors(UP, f.up));
          thing.position.copy(f.at).sub(spot.copy(at).multiply(thing.scale).applyQuaternion(thing.quaternion));
          const giver = held.find((q) => q.thing === thing && q.who !== who && q.who.fist && Math.abs(q.to - from2) < 0.6), k = ramp(t, from2, from2 + 0.35);      // from hand to hand, not in one jump
          if (giver && k < 1) { const g = giver.who.fist[giver.side]; turned.copy(thing.quaternion); thing.rotation.set(rx, giver.who.hero.rotation.y, rz); thing.quaternion.premultiply(lean.setFromUnitVectors(UP, g.up)); const there = g.at.clone().sub(spot.copy(at).multiply(thing.scale).applyQuaternion(thing.quaternion)); thing.position.lerpVectors(there, thing.position, k); thing.quaternion.slerp(turned, k); }
        } else {
          if (h.both) thing.position.copy(who.grip[0]).add(who.grip[1]).multiplyScalar(0.5); else thing.position.copy(who.grip[side]);
          if (h.offset) thing.position.add(V(h.offset).applyAxisAngle(UP, hero.rotation.y)); thing.rotation.y = yaw;
        }
        thing.userData.last = thing.position.y;
      } }); return who;
    };
    who.cast = true; cast.push(who); travellers.push(who);
    return who;
  }
  const held = [];
  return { actor, cast, held, settle: () => { for (const c of cast) c.d.renew(); } };
}
