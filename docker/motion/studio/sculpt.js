// Bodies in one skin (2026-12-28). Characters put together from balls and capsules looked like toys ("judayam suniy"):
// a person or a fox needs one surface that runs over the shoulder into the arm and bends with it. A body is described
// as soft parts (round cones and ellipsoids, each tied to a bone); they are melted together here into one mesh with
// skin weights and colours. Pure arithmetic, no three.js: backend/tests/test_motion_studio.py runs it with node.

/**
 * Parts: { a: [x,y,z], b: [x,y,z], ra, rb } a round cone, or { at: [x,y,z], r: [rx,ry,rz], turn: [x,y,z] } an ellipsoid;
 * with bone (index), color: [r,g,b], k: how far it melts into the others, cut: true to carve it out, fur: length.
 * Returns { position, normal, color, skinIndex, skinWeight, fur, index }.
 */
export function sculpt(parts, cell = 0.01, blend = 0.02) {
  const P = parts.map((p) => {
    const o = { bone: p.bone || 0, color: p.color || [1, 1, 1], k: p.k ?? blend, cut: !!p.cut, fur: p.fur ?? 1, paint: p.paint || 0 };
    if (p.a) {
      const d = [p.b[0] - p.a[0], p.b[1] - p.a[1], p.b[2] - p.a[2]], l = d[0] * d[0] + d[1] * d[1] + d[2] * d[2] || 1e-9, m = Math.max(p.ra, p.rb) + o.k;
      return { ...o, cone: true, a: p.a, d, l, ra: p.ra, rb: p.rb, lo: [0, 1, 2].map((i) => Math.min(p.a[i], p.b[i]) - m), hi: [0, 1, 2].map((i) => Math.max(p.a[i], p.b[i]) + m) };
    }
    const [x, y, z] = p.turn || [0, 0, 0], cx = Math.cos(x), sx = Math.sin(x), cy = Math.cos(y), sy = Math.sin(y), cz = Math.cos(z), sz = Math.sin(z), m = Math.max(...p.r) + o.k;
    // the inverse of the rotation Rx Ry Rz
    const R = [cy * cz, cx * sz + sx * sy * cz, sx * sz - cx * sy * cz, -cy * sz, cx * cz - sx * sy * sz, sx * cz + cx * sy * sz, sy, -sx * cy, cx * cy];
    return { ...o, at: p.at, r: p.r, R, lo: p.at.map((v) => v - m), hi: p.at.map((v) => v + m) };
  });
  const dist = (p, x, y, z) => {
    if (p.cone) {
      const X = x - p.a[0], Y = y - p.a[1], Z = z - p.a[2], h = Math.min(1, Math.max(0, (X * p.d[0] + Y * p.d[1] + Z * p.d[2]) / p.l));
      const u = X - p.d[0] * h, v = Y - p.d[1] * h, w = Z - p.d[2] * h;
      return Math.sqrt(u * u + v * v + w * w) - p.ra - (p.rb - p.ra) * h;
    }
    const X = x - p.at[0], Y = y - p.at[1], Z = z - p.at[2], R = p.R, r = p.r;
    const u = (R[0] * X + R[1] * Y + R[2] * Z) / r[0], v = (R[3] * X + R[4] * Y + R[5] * Z) / r[1], w = (R[6] * X + R[7] * Y + R[8] * Z) / r[2];
    const k0 = Math.sqrt(u * u + v * v + w * w), a = u / r[0], b = v / r[1], c = w / r[2], k1 = Math.sqrt(a * a + b * b + c * c);
    return k1 < 1e-9 ? -Math.min(...r) : k0 * (k0 - 1) / k1;
  };
  const field = (list, x, y, z) => {
    let d = 1e3;
    for (const p of list) {
      if (p.paint) continue;                               // only colours what is there
      const e = dist(p, x, y, z), k = p.k;
      if (p.cut) { const h = Math.max(k - Math.abs(-e - d), 0) / (k || 1); d = Math.max(d, -e) + h * h * k * 0.25; }
      else { const h = Math.max(k - Math.abs(e - d), 0) / (k || 1); d = Math.min(d, e) - h * h * k * 0.25; }
    }
    return d;
  };

  const solid = P.filter((p) => !p.cut && !p.paint), lo = [0, 1, 2].map((i) => Math.min(...solid.map((p) => p.lo[i])) - cell * 2), hi = [0, 1, 2].map((i) => Math.max(...solid.map((p) => p.hi[i])) + cell * 2);
  const n = [0, 1, 2].map((i) => Math.ceil((hi[i] - lo[i]) / cell) + 1), [nx, ny, nz] = n;
  // The field in blocks: a block far from the surface is not looked into
  const B = 8, F = new Float32Array(nx * ny * nz).fill(1), at = (i, j, k) => i + nx * (j + ny * k);
  for (let kb = 0; kb < nz; kb += B) for (let jb = 0; jb < ny; jb += B) for (let ib = 0; ib < nx; ib += B) {
    const x0 = lo[0] + ib * cell, y0 = lo[1] + jb * cell, z0 = lo[2] + kb * cell, s = B * cell;
    const near = P.filter((p) => p.lo[0] <= x0 + s && p.hi[0] >= x0 && p.lo[1] <= y0 + s && p.hi[1] >= y0 && p.lo[2] <= z0 + s && p.hi[2] >= z0);
    if (!near.some((p) => !p.cut && !p.paint)) continue;
    for (let k = kb; k < Math.min(nz, kb + B); k++) for (let j = jb; j < Math.min(ny, jb + B); j++) for (let i = ib; i < Math.min(nx, ib + B); i++) F[at(i, j, k)] = field(near, lo[0] + i * cell, lo[1] + j * cell, lo[2] + k * cell);
  }

  // Surface nets: a point in every cell the surface goes through, four of them make a face
  const id = new Int32Array(nx * ny * nz).fill(-1), pos = [], index = [];
  const corners = [0, 1, nx, nx + 1, nx * ny, nx * ny + 1, nx * ny + nx, nx * ny + nx + 1], edges = [[0, 1], [2, 3], [4, 5], [6, 7], [0, 2], [1, 3], [4, 6], [5, 7], [0, 4], [1, 5], [2, 6], [3, 7]];
  const f = new Float32Array(8);
  for (let k = 0; k < nz - 1; k++) for (let j = 0; j < ny - 1; j++) for (let i = 0; i < nx - 1; i++) {
    const o = at(i, j, k); let inside = 0;
    for (let c = 0; c < 8; c++) { f[c] = F[o + corners[c]]; if (f[c] < 0) inside++; }
    if (inside === 0 || inside === 8) continue;
    let x = 0, y = 0, z = 0, m = 0;
    for (const [p, q] of edges) {
      if (f[p] < 0 === f[q] < 0) continue;
      const u = f[p] / (f[p] - f[q]); m++;
      x += (p & 1) + ((q & 1) - (p & 1)) * u; y += (p >> 1 & 1) + ((q >> 1 & 1) - (p >> 1 & 1)) * u; z += (p >> 2) + ((q >> 2) - (p >> 2)) * u;
    }
    id[o] = pos.length / 3; pos.push(lo[0] + (i + x / m) * cell, lo[1] + (j + y / m) * cell, lo[2] + (k + z / m) * cell);
  }
  const quad = (a, b, c, d, flip) => { if (a < 0 || b < 0 || c < 0 || d < 0) return; flip ? index.push(a, c, b, a, d, c) : index.push(a, b, c, a, c, d); };
  for (let k = 1; k < nz - 1; k++) for (let j = 1; j < ny - 1; j++) for (let i = 1; i < nx - 1; i++) {
    const o = at(i, j, k), here = F[o] < 0;
    if (here !== F[o + 1] < 0) quad(id[o - nx - nx * ny], id[o - nx * ny], id[o], id[o - nx], !here);
    if (here !== F[o + nx] < 0) quad(id[o - 1 - nx * ny], id[o - 1], id[o], id[o - nx * ny], !here);
    if (here !== F[o + nx * ny] < 0) quad(id[o - 1 - nx], id[o - nx], id[o], id[o - 1], !here);
  }

  const count = pos.length / 3, position = new Float32Array(pos), normal = new Float32Array(count * 3), color = new Float32Array(count * 3);
  const skinIndex = new Uint16Array(count * 4), skinWeight = new Float32Array(count * 4), fur = new Float32Array(count), e = cell * 0.6;
  for (let v = 0; v < count; v++) {
    let x = position[v * 3], y = position[v * 3 + 1], z = position[v * 3 + 2];
    const near = P.filter((p) => x >= p.lo[0] && x <= p.hi[0] && y >= p.lo[1] && y <= p.hi[1] && z >= p.lo[2] && z <= p.hi[2]);
    const g = [field(near, x + e, y, z) - field(near, x - e, y, z), field(near, x, y + e, z) - field(near, x, y - e, z), field(near, x, y, z + e) - field(near, x, y, z - e)];
    const l = Math.hypot(...g) || 1, d = field(near, x, y, z);
    for (let i = 0; i < 3; i++) { normal[v * 3 + i] = g[i] / l; position[v * 3 + i] -= g[i] / l * Math.max(-cell, Math.min(cell, d)) * 0.9; }      // onto the surface itself: no steps of the grid
    // Whose skin it is: the nearest parts, by how near they are
    const bones = new Map(); let r = 0, gr = 0, b = 0, w = 0, long = 0;
    const own = near.map((p) => dist(p, x, y, z)), least = Math.min(...near.map((p, i) => (p.cut || p.paint ? 1e3 : own[i])));
    near.forEach((p, i) => {
      if (p.cut) { if (p.color !== undefined && parts[P.indexOf(p)].color && Math.abs(own[i]) < cell * 1.2) { const s = 60; r += p.color[0] * s; gr += p.color[1] * s; b += p.color[2] * s; w += s; } return; }
      if (p.paint) { const s = Math.max(0, Math.min(1, 0.5 - own[i] / (p.k || cell))) * 40 * p.paint; r += p.color[0] * s; gr += p.color[1] * s; b += p.color[2] * s; w += s; long += p.fur * s; return; }
      const s = Math.exp(-(own[i] - least) / Math.max(p.k, cell) * 3.2);
      if (s < 0.004) return;
      bones.set(p.bone, (bones.get(p.bone) || 0) + s); r += p.color[0] * s; gr += p.color[1] * s; b += p.color[2] * s; w += s; long += p.fur * s;
    });
    color.set([r / w, gr / w, b / w], v * 3); fur[v] = long / w;
    const top = [...bones].sort((p, q) => q[1] - p[1]).slice(0, 4), sum = top.reduce((s, p) => s + p[1], 0) || 1;
    top.forEach(([bone, s], i) => { skinIndex[v * 4 + i] = bone; skinWeight[v * 4 + i] = s / sum; });
    if (!top.length) skinWeight[v * 4] = 1;
  }
  return { position, normal, color, skinIndex, skinWeight, fur, index: count > 65535 ? new Uint32Array(index) : new Uint16Array(index) };
}
