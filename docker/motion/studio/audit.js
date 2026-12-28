// Is the scene physically right? (2026-12-28, owner: "kadrma-kadr tekshirsin va fizik jihatdan ham to'g'ri yasalganini
// tekshirsin".) Plays the whole clip once without drawing, every frame of it, and measures bodies instead of looking at
// pictures: people in each other, a body inside a bench or a wall, sitting on air, feet off the ground, a sliding step, a
// thing that flies from hand to hand, a jump from one place to another, somebody outside his own shot.
// Every fault is a sentence for the page's author: who, when, how much, and what to change.

/** o: { THREE, scene, camera, ground, cast, travellers, held, solids, film, shotSees, step(t), seconds, fps } */
export function audit(o) {
  const { THREE, scene, camera, ground, cast, travellers, held, step, seconds } = o, fps = o.fps || 30, dt = 1 / fps, frames = Math.max(1, Math.round(seconds * fps));
  const V3 = THREE.Vector3, faults = new Map();
  const say = (x) => (Math.round(x * 10) / 10).toFixed(1);
  // One fault is a stretch of frames. `least`: seconds it must last to count; `text` gets when it began, how long, the worst value
  const see = (key, k, value, least, weight, text) => {
    let f = faults.get(key); if (!f) faults.set(key, f = { runs: [], least, weight, text });
    const run = f.runs[f.runs.length - 1]; if (run && k - run.b <= 2) { run.b = k; run.n++; run.worst = Math.max(run.worst, value); } else f.runs.push({ a: k, b: k, n: 1, worst: value });
  };

  // --- is a point inside a thing: a line out of a closed thing meets its skin an odd number of times, whichever way it goes
  const ray = new THREE.Raycaster(), both = new THREE.MeshBasicMaterial({ side: THREE.DoubleSide }), box = new THREE.Box3(), size = new V3();
  const WAYS = [new V3(0.13, 1, 0.07), new V3(1, 0.11, 0.05), new V3(-0.06, 0.09, -1)].map((v) => v.normalize());
  const crossings = (p, way, mesh, far) => {
    const was = mesh.material, hits = []; mesh.material = both; ray.set(p, way); ray.near = 0; ray.far = far; mesh.raycast(ray, hits); mesh.material = was;
    hits.sort((a, b) => a.distance - b.distance); return hits.filter((h, i) => !i || h.distance - hits[i - 1].distance > 1e-5);
  };
  const inside = (p, mesh) => WAYS.every((way) => crossings(p, way, mesh, 60).length % 2 === 1);
  const boxOf = (mesh) => { if (!mesh.geometry.boundingBox) mesh.geometry.computeBoundingBox(); return box.copy(mesh.geometry.boundingBox).applyMatrix4(mesh.matrixWorld); };
  const nameOf = (mesh) => { for (let q = mesh; q && q !== scene; q = q.parent) if (q.name) return `"${q.name}"`; boxOf(mesh).getSize(size); const c = box.getCenter(new V3()); return `the thing at [${say(c.x)}, ${say(c.z)}] (${say(size.x)} x ${say(size.y)} x ${say(size.z)} m)`; };

  // --- a body as a few balls on its bones
  const at = (w, n) => new V3().setFromMatrixPosition(w.bones.world(n));
  const has = (w, n) => w.bones && n in w.bones.id;
  const feetOf = new Map(cast.map((w) => [w, Object.keys(w.bones.id).filter((n) => /^(foot|paw)/.test(n))]));
  const body = (w) => {
    if (!w.cast) { const p = w.hero.getWorldPosition(new V3()); return { trunk: [{ p: p.setY(p.y + w.leg * 1.4), r: w.leg * 0.3 }], legs: [] }; }
    const H = w.height, m = w.size, trunk = [], legs = [];
    if (w.four) { for (const n of ["hips", "belly", "chest"]) if (has(w, n)) trunk.push({ p: at(w, n), r: w.radius * 0.32 }); trunk.push({ p: w.headPos.clone(), r: (m.hs || H * 0.2) * 0.4, head: true }); }
    else {
      for (const n of ["pelvis", "chest"]) if (has(w, n)) trunk.push({ p: at(w, n), r: H * 0.075, hip: n === "pelvis" });
      trunk.push({ p: w.headPos.clone(), r: (m.hh || H * 0.14) * 0.42, head: true });
      for (const n of ["L", "R"]) if (has(w, "shin" + n) && has(w, "foot" + n)) { const a = at(w, "shin" + n), b = at(w, "foot" + n); legs.push({ p: b.clone().lerp(a, 0.5) }, { p: b }, { p: a.clone().lerp(at(w, "thigh" + n), 0.35) }); }
    }
    return { trunk, legs };
  };
  const doing = (w, t) => (w.cast ? w.d.now(t).filter((a) => a.w > 0.5) : []);
  const isAt = (acts, ...verbs) => acts.find((a) => verbs.includes(a.do));

  // --- frame by frame
  const things = scene.children.filter((c) => !c.isLight && !c.isCamera && !c.userData.someone && !c.userData.held && !c.isInstancedMesh && !c.isPoints), before = new Map(), feetWere = new Map(), p = new V3(), q = new V3();
  const inPicture = (v) => { q.copy(v).project(camera); return q.z < 1 && Math.abs(q.x) < 1 && Math.abs(q.y) < 1; };
  const swaps = [];
  for (const h of held) for (const g of held) if (g.thing === h.thing && g.who !== h.who && Math.abs(g.to - h.from) < 0.6) swaps.push({ g, h, k0: Math.round(h.from * fps), k1: Math.round((h.from + 0.35) * fps) });
  const handOf = (h) => (h.both || !h.who.fist ? h.who.grip[h.side] : h.who.fist[h.side].at).clone();
  let shotWas = -1;
  for (let k = 0; k < frames; k++) {
    const t = k * dt; step(t); scene.updateMatrixWorld(true); camera.updateMatrixWorld();
    const shot = o.film ? o.film.findIndex((s) => t >= s.t && t < s.end) : 0, cut = shot !== shotWas; shotWas = shot;
    const solid = o.solids().map((mesh) => { boxOf(mesh).getSize(size); return { mesh, box: box.clone(), room: Math.min(size.x, size.z) > 2.2 && size.y > 1.8 }; }).filter((s) => !s.room);
    const people = travellers.map((w) => ({ w, acts: doing(w, t), ...body(w) }));
    const stuck = (v, low) => solid.find((s) => s.box.containsPoint(v) && s.box.max.y > ground.y(v.x, v.z) + low && inside(v, s.mesh));

    for (const { w, acts, trunk, legs } of people) {
      const name = w.name, sits = isAt(acts, "sit"), low = w.cast && w.d.now(t).some((a) => a.group === "posture" && a.do !== "stand");
      for (const b of trunk) {                             // a body inside a thing
        if (b.hip && low) continue; const s = stuck(b.p, 0.12);
        if (s) see(`in ${name} ${s.mesh.id}`, k, 1, 0.1, 9, (a, long) => `"${name}" goes through ${nameOf(s.mesh)} at ${a} s: lead the path round it, or move it away`);
      }
      if (!low) for (const b of legs) { const s = stuck(b.p, 0.12); if (s) { see(`legs ${name} ${s.mesh.id}`, k, 1, 0.25, 8, (a, long) => `the legs of "${name}" are inside ${nameOf(s.mesh)} at ${a} s for ${long} s: let him stand or walk beside it, 0.4 m away or more`); break; } }
      if (sits && !w.four && sits.w > 0.98 && Number(sits.seat ?? sits.on) > 0.2) {       // sitting on air
        const hip = at(w, "pelvis"), under = o.solids(true).some((mesh) => { ray.set(p.copy(hip).setY(hip.y + 0.05), WAYS[0].set(0, -1, 0)); ray.near = 0; ray.far = 0.05 + w.height * 0.17; const hits = []; const was = mesh.material; mesh.material = both; mesh.raycast(ray, hits); mesh.material = was; return hits.length > 0; });
        WAYS[0].set(0.13, 1, 0.07).normalize();
        if (!under && hip.y - ground.y(hip.x, hip.z) > w.height * 0.17) see(`air ${name}`, k, 1, 0.3, 9, (a) => `"${name}" sits on nothing at ${a} s: put the seat where he sits (his place is [${say(hip.x)}, ${say(hip.z)}]), or give his \`at\` the place of the seat`);
      }
      const feet = w.cast ? feetOf.get(w).map((n) => at(w, n)) : [], rest = (w.size && w.size.ankle) || w.leg * 0.08;
      if (feet.length && !low) {                           // on the ground, neither above nor in it
        const high = Math.min(...feet.map((f) => f.y - ground.y(f.x, f.z))) - rest;
        if (high > 0.10 && !solid.some((s) => feet.some((f) => f.x > s.box.min.x && f.x < s.box.max.x && f.z > s.box.min.z && f.z < s.box.max.z && Math.abs(f.y - rest - s.box.max.y) < 0.12))) see(`up ${name}`, k, high, 0.9, 8, (a, long, worst) => `"${name}" hangs ${say(worst)} m above the ground at ${a} s for ${long} s: do not move him up by hand, use his actions`);
        if (high < -0.12) see(`down ${name}`, k, -high, 0.3, 8, (a, long, worst) => `the feet of "${name}" are ${say(worst)} m under the ground at ${a} s`);
        const were = feetWere.get(w);
        if (were && !cut && w.d.foot) feet.forEach((f, i) => { const now = w.d.foot(i, t), old = w.d.foot(i, t - dt); if (now.down && old.down && were[i]) { const v = Math.hypot(f.x - were[i].x, f.z - were[i].z) / dt; if (v > 0.5 && Math.hypot(now.x - old.x, now.z - old.z) / dt < 0.3) see(`slide ${name}`, k, v, 0.25, 6, (a, long, worst) => `"${name}" slides over the ground at ${a} s: do not move or turn his group by hand, use walk, run or travel`); } });
        feetWere.set(w, feet);
      } else feetWere.delete(w);
      if (!w.cast && !w.jumps) {                           // legs of the kit under a body the page made
        w.hero.getWorldPosition(p); const high = p.y - ground.y(p.x, p.z);
        if (Math.abs(high) > Math.max(0.12, w.leg * 0.5)) see(`up ${name}`, k, Math.abs(high), 0.9, 8, (a, long, worst) => `"${name}" is ${say(worst)} m ${high > 0 ? "above" : "under"} the ground at ${a} s for ${long} s: do not set his height by hand, travel() does it`);
      }
      const here = trunk[0].p, was = before.get(w); before.set(w, here.clone());      // from one place to another in one frame
      if (was && !cut && was.distanceTo(here) > 0.45 && inPicture(here) && inPicture(was)) see(`leap ${name}`, k, was.distanceTo(here), 0, 9, (a, long, worst) => `"${name}" is suddenly ${say(worst)} m away at ${a} s: let him walk or run there`);
    }

    for (let i = 0; i < people.length; i++) for (let j = i + 1; j < people.length; j++) {      // two in one place
      const A = people[i], B = people[j]; let deep = 0;
      for (const a of A.trunk) for (const b of B.trunk) deep = Math.max(deep, 1 - a.p.distanceTo(b.p) / (a.r + b.r));
      if (deep > 0.32) see(`two ${A.w.name} ${B.w.name}`, k, deep, 0.25, 9, (a, long) => `"${A.w.name}" and "${B.w.name}" are inside each other at ${a} s for ${long} s: end their paths 0.8 m apart, or let one pass beside the other`);
    }

    const seen = new Set();
    for (const h of held) {                                // a held thing in somebody's head
      if (t < h.from || t > h.to || seen.has(h.thing) || !h.thing.visible) continue; seen.add(h.thing); const pts = pointsOf(h.thing);
      for (const { w, trunk, acts } of people) {
        const head = trunk.find((b) => b.head); if (!head || isAt(acts, "eat", "drink")) continue;
        const n = pts.filter((v) => v.distanceTo(head.p) < head.r * 0.85).length / pts.length;
        if (n > (w === h.who ? 0.25 : 0.06)) see(`thing ${w.name} ${h.thing.id}`, k, n, 0.2, 7, (a) => `what "${h.who.name}" holds goes into the head of "${w.name}" at ${a} s: give it away or let go of it before (\`until\`), or stand farther apart`);
      }
    }
    for (const s of swaps) {
      if (k === s.k0) s.there = handOf(s.g);
      if (k === s.k1 && s.there) { const far = s.there.distanceTo(handOf(s.h)); if (far > 0.4) see(`swap ${s.h.thing.id} ${s.k0}`, k, far, 0, 8, () => `the thing "${s.g.who.name}" gives to "${s.h.who.name}" at ${say(s.h.from)} s flies ${say(far)} m between their hands: they must stand 0.6 to 0.9 m apart, one with { do: "give" }, the other with { do: "take" }, at the same second`); }
    }

    for (const c of things) {                              // what the page moves by itself
      if (!c.visible) { before.delete(c); continue; } c.getWorldPosition(p); const was = before.get(c); before.set(c, p.clone());
      if (was && !cut && was.distanceTo(p) > 0.6 && inPicture(p) && inPicture(was)) { const big = new THREE.Box3().setFromObject(c).getSize(size).length(); if (big > 0.2 && big < 12) see(`jump ${c.id}`, k, was.distanceTo(p), 0, 7, (a, long, worst) => `${c.name ? `"${c.name}"` : "a thing"} jumps ${say(worst)} m from one frame to the next at ${a} s: move it along a path that depends on time`); }
    }

    if (o.film && shot >= 0) {                             // who the shot is about must be in it, on every frame
      const s = o.film[shot], on = (Array.isArray(s.on) ? s.on : [s.on]).map((x) => (typeof x === "string" ? travellers.find((w) => w.name === x) : x)).filter((w) => w && w.hero);
      s.count = (s.count || 0) + 1;
      for (const w of on) { const b = people.find((x) => x.w === w); if (!b) continue; const c = b.trunk.find((x) => x.head) || b.trunk[0]; if (!inPicture(c.p) && !b.trunk.some((x) => inPicture(x.p))) { s.gone ??= new Map(); s.gone.set(w, (s.gone.get(w) || 0) + 1); } }
    }
    const lens = camera.position, into = people.find(({ trunk }) => trunk.some((b) => b.p.distanceTo(lens) < b.r * 1.15)), wall = into ? null : stuck(lens, 0.12);
    if (into) see(`lens ${into.w.name}`, k, 1, 0.15, 9, (a) => `the camera is inside "${into.w.name}" at ${a} s: give that shot another \`side\` or a larger \`size\``);
    if (wall) see(`lens ${wall.mesh.id}`, k, 1, 0.15, 9, (a) => `the camera is inside ${nameOf(wall.mesh)} at ${a} s: give that shot another \`side\``);
  }

  const list = [];
  for (const f of faults.values()) {
    const runs = f.runs.filter((r) => r.n * dt >= f.least - 1e-6); if (!runs.length) continue;
    const r = runs.reduce((m, x) => (x.n > m.n ? x : m));
    list.push({ weight: f.weight, t: r.a * dt, text: f.text(say(r.a * dt), say(r.n * dt), r.worst) });
  }
  for (const s of o.film || []) for (const [w, n] of s.gone || []) if (n > s.count * 0.35) list.push({ weight: 8, t: s.t, text: `"${w.name}" is outside the picture for ${Math.round(100 * n / s.count)}% of the shot at ${say(s.t)} s: he moves away from its camera; use a wider \`size\`, or cut later` });
  if (o.film) for (const s of o.film) { const lost = o.shotSees(s); if (lost > 0.5) list.push({ weight: 7, t: s.t, text: `in the shot at ${say(s.t)} s something stands before the camera and hides ${Math.round(lost * 100)}% of the people: give it another \`side\`, or move that thing` }); }
  return { frames, faults: list.sort((a, b) => b.weight - a.weight || a.t - b.t).map(({ t, text }) => ({ t: Math.round(t * 100) / 100, text })) };

  /** Up to 60 points of a thing's skin, where it is now. */
  function pointsOf(thing) {
    let list = thing.userData.points;
    if (!list || !list.length) { list = []; thing.traverse((m) => { const a = m.isMesh && m.geometry.attributes.position; if (a) for (let i = 0, each = Math.max(1, Math.floor(a.count / 20)); i < a.count; i += each) list.push([m, new V3().fromBufferAttribute(a, i)]); }); thing.userData.points = list; }
    return list.map(([m, v]) => v.clone().applyMatrix4(m.matrixWorld));
  }
}
