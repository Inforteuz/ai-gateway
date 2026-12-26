// How a character walks, runs, trots or hops (2026-12-26). Models swung the legs with sin(t) while the body slid
// along by itself, and the owner saw a robot that seemed to walk backwards. Here the distance covered drives the legs:
// a foot stays where it landed until it is lifted, and every landing is known in advance (prints, dust, sounds).
// Pure arithmetic, no three.js: backend/tests/test_motion_studio.py runs it with node.

const clamp = (x, a = 0, b = 1) => Math.min(b, Math.max(a, x));
const ease = (x) => { x = clamp(x); return x * x * (3 - 2 * x); };
const TAU = Math.PI * 2, G = 9.8;

// stance: share of a cycle a foot is on the ground; reach: longest cycle in leg lengths; pace: cycles a second for
// a one metre leg; two / four: when each foot lands (left, right / front left, front right, hind left, hind right)
export const GAITS = {
  walk: { stance: 0.62, reach: 1.25, pace: 0.95, lift: 0.17, two: [0, 0.5], four: [0.25, 0.75, 0, 0.5] },
  trot: { stance: 0.48, reach: 1.7, pace: 1.35, lift: 0.26, two: [0, 0.5], four: [0, 0.5, 0.5, 0] },
  run: { stance: 0.36, reach: 2.3, pace: 1.45, lift: 0.36, two: [0, 0.5], four: [0.1, 0, 0.55, 0.45] },
  hop: { stance: 0.32, reach: 2.4, pace: 0, lift: 0.34, two: [0, 0], four: [0, 0, 0.07, 0.07] },
};
const FIRST = 0.06;                                       // the phase at rest: every foot is down

/** The whole journey: `length` metres between seconds `from` and `to`, on legs `leg` metres long. */
export function journey({ length, from = 0, to = 6, leg = 0.5, gait = "walk", feet = 2, height }) {
  const g = GAITS[gait] || GAITS.walk, offsets = feet === 4 ? g.four : g.two, late = Math.max(...offsets.filter((o) => o < 0.2), 0);
  length = Math.max(length, 0.01); leg = Math.max(leg, 0.05);
  const jump = g === GAITS.hop ? clamp(height || leg * 0.9, 0.04, 1.2) : 0, air = 1 - late - g.stance;
  const natural = jump ? air / Math.sqrt(8 * jump / G) : g.pace / Math.sqrt(leg);
  // Too far for the time: it arrives later, it does not slide
  let time = Math.max(to - from, 0.5);
  time = Math.max(time, length / (1.7 * natural * g.reach * leg));
  let cycle = clamp(length / time / natural, g.reach * leg * 0.4, g.reach * leg);
  const whole = jump ? 1 : 0.5;
  cycle = length / Math.max(whole, Math.ceil(length / cycle / whole - 1e-6) * whole);
  const a = from > 0 ? Math.min(0.5, time / 4) : 0, b = Math.min(0.6, time / 3), top = length / (time - (a + b) / 2);
  const dist = (t) => {
    const u = t - from, r = time - u;
    if (u <= 0) return a ? 0 : Math.max(0, u * top);
    if (r <= 0) return length;
    return u < a ? top * u * u / (2 * a) : r < b ? length - top * r * r / (2 * b) : top * (u - a / 2);
  };
  const speed = (t) => { const u = t - from, r = time - u; return u < 0 || r <= 0 ? 0 : u < a ? u / a : r < b ? r / b : 1; };
  const when = (d) => { let lo = from, hi = from + time; for (let i = 0; i < 40; i++) { const m = (lo + hi) / 2; if (dist(m) < d) lo = m; else hi = m; } return hi; };
  const phase = (t) => FIRST + dist(t) / cycle;
  const spot = (n, i) => (n + g.stance / 2 - offsets[i] - FIRST) * cycle;       // along the path, under the body at mid stance

  /** Foot i at second t: how far along the path it is, how high, and its pitch (toes down > 0). */
  const foot = (i, t) => {
    const x = phase(t) + offsets[i], n = Math.floor(x), p = x - n;
    if (p < g.stance) return { d: spot(n, i), up: 0, pitch: 0, down: true };
    const q = (p - g.stance) / (1 - g.stance), s = spot(n, i), k = clamp(speed(t) * 3);    // put down where it is when he stops
    return { d: s + cycle * ease(q), up: Math.sin(Math.PI * Math.pow(q, 0.8)) * g.lift * leg * k, down: k === 0,
      pitch: (q < 0.6 ? 0.6 * Math.sin(Math.PI * q / 0.6) : -0.28 * Math.sin(Math.PI * (q - 0.6) / 0.4)) * k };
  };

  /** The body at second t: height above standing, pitch (nose down > 0), sway to the left, squash, and the cycle. */
  const body = (t) => {
    const f = phase(t), w = speed(t), k = Math.sqrt(w), v = (speed(t + 0.04) - speed(t - 0.04)) / 0.08 * top;
    const push = clamp(v * 0.05, -0.12, 0.12);
    const base = { cycle: f, moving: w, pitch: push, sway: 0, up: 0, squash: 0 };
    if (jump) {
      const p = f - Math.floor(f), ground = 1 - air;
      if (p >= g.stance && p < 1 - late) {
        const q = (p - g.stance) / air;
        return { ...base, up: 4 * jump * q * (1 - q) * k, pitch: push - 0.24 * Math.cos(Math.PI * q) * k, squash: 0.05 * Math.sin(Math.PI * q) * k };
      }
      const u = ((p < g.stance ? p + 1 : p) - (1 - late)) / ground;
      const crouch = Math.min(leg * 0.3, 4 * jump * ground / (Math.PI * air));
      return { ...base, up: -crouch * Math.sin(Math.PI * u) * k, pitch: push + 0.24 * Math.cos(Math.PI * u) * k, squash: -0.10 * Math.sin(Math.PI * u) * k };
    }
    const flying = g.stance < 0.5, middle = flying ? (g.stance + 0.5) / 2 : FIRST;
    const rise = (flying ? 0.07 : -0.028) * leg * Math.cos(2 * TAU * (f - middle)) * w;
    return { ...base, up: rise - (flying ? 0.05 : 0.03) * leg * w, pitch: push + (flying ? 0.13 : 0.03) * w,
      sway: feet === 2 ? Math.cos(TAU * (f - g.stance / 2)) * 0.05 * leg * w : 0 };
  };

  /** Every landing, in order: { t, foot, d }; those with t < 0 were made before the clip began. */
  const landings = [];
  offsets.forEach((o, i) => {
    const last = Math.floor(phase(from + time) + o + 1e-6);
    for (let n = Math.floor(FIRST + o) - (a ? 0 : Math.ceil(4 / cycle)); n <= last; n++) {
      const d = (n - o - FIRST) * cycle;
      landings.push({ t: d <= 0 ? -1 : when(d), foot: i, d: spot(n, i) });
    }
  });
  landings.sort((x, y) => x.t - y.t);
  return { length, cycle, from, to: from + time, stance: g.stance, jump, dist, speed, phase, foot, body, landings, feet: offsets.length };
}
