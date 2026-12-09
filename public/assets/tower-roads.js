// Vehicle motion on the Transport map (feature 043), as pure functions so every frame can place every vehicle.
//
// The server plans each demo trip (DemoSim.php) and answers a tick once a second. Between ticks this module runs the
// same plan on an estimate of the simulation clock, so a vehicle moves every frame at the plan's speed instead of
// jumping from one tick to the next. A road leg follows the drawn road network (norway.json roads), a ferry leg goes
// straight over the water. Nothing here changes the plan, the ETA or what the server stores.

// ---------- Road network ----------
// The roads are polylines. Points that lie within a few hundred metres of each other are one node, and the open end
// of a road is joined to the nearest node of another road, so junctions the source draws a little apart still connect.
const MERGE = 200; // 1/200 degree: nodes closer than this are one
const BRIDGE = 1.5; // svg units (about 3 km): the longest gap an open road end may jump to another road
const CELL = 2; // svg units per cell of the spatial index

export function roadNet(roads, prj) {
  const xy = [], adj = [], ids = new Map(), cells = new Map();
  const cellKey = (x, y) => `${Math.floor(x / CELL)},${Math.floor(y / CELL)}`;
  const node = (lng, lat) => {
    const k = `${Math.round(lng * MERGE)},${Math.round(lat * MERGE)}`;
    let i = ids.get(k);
    if (i === undefined) {
      i = xy.length;
      ids.set(k, i);
      const p = prj(lat, lng);
      xy.push(p);
      adj.push([]);
      const c = cellKey(p[0], p[1]);
      (cells.get(c) ?? cells.set(c, []).get(c)).push(i);
    }
    return i;
  };
  const dist = (a, b) => Math.hypot(xy[a][0] - xy[b][0], xy[a][1] - xy[b][1]);
  const link = (a, b) => {
    if (a === b || adj[a].some(([n]) => n === b)) return;
    const d = dist(a, b);
    adj[a].push([b, d]);
    adj[b].push([a, d]);
  };
  const lineOf = [];
  for (const r of roads) {
    let prev = null;
    const line = [];
    for (const [lng, lat] of r.p) {
      const i = node(lng, lat);
      if (prev !== null) link(prev, i);
      prev = i;
      line.push(i);
    }
    if (line.length) lineOf.push(line);
  }
  // Nearest node to a point, searching the cells outwards up to a radius
  const nearest = (x, y, max, skip = null) => {
    let best = -1, bd = max;
    const cx = Math.floor(x / CELL), cy = Math.floor(y / CELL), reach = Math.ceil(max / CELL);
    for (let dx = -reach; dx <= reach; dx++) {
      for (let dy = -reach; dy <= reach; dy++) {
        for (const i of cells.get(`${cx + dx},${cy + dy}`) ?? []) {
          if (skip?.has(i)) continue;
          const d = Math.hypot(xy[i][0] - x, xy[i][1] - y);
          if (d < bd) { bd = d; best = i; }
        }
      }
    }
    return best;
  };
  // A road often ends on the middle of another road's long straight stretch, far from its points: the end is joined
  // to the nearest point on a segment of another road, which becomes a node of that road
  const segs = [], segCells = new Map();
  lineOf.forEach((line, li) => {
    for (let k = 1; k < line.length; k++) {
      const s = segs.length, [a, b] = [xy[line[k - 1]], xy[line[k]]];
      segs.push([line[k - 1], line[k], li]);
      for (let cx = Math.floor(Math.min(a[0], b[0]) / CELL); cx <= Math.floor(Math.max(a[0], b[0]) / CELL); cx++) {
        for (let cy = Math.floor(Math.min(a[1], b[1]) / CELL); cy <= Math.floor(Math.max(a[1], b[1]) / CELL); cy++) {
          (segCells.get(`${cx},${cy}`) ?? segCells.set(`${cx},${cy}`, []).get(`${cx},${cy}`)).push(s);
        }
      }
    }
  });
  lineOf.forEach((line, li) => {
    for (const end of [line[0], line[line.length - 1]]) {
      const [x, y] = xy[end];
      let best = null, bd = BRIDGE;
      const cx = Math.floor(x / CELL), cy = Math.floor(y / CELL), reach = Math.ceil(BRIDGE / CELL);
      for (let dx = -reach; dx <= reach; dx++) {
        for (let dy = -reach; dy <= reach; dy++) {
          for (const s of segCells.get(`${cx + dx},${cy + dy}`) ?? []) {
            const [i, j, owner] = segs[s];
            if (owner === li) continue;
            const [ax, ay] = xy[i], [bx, by] = xy[j], vx = bx - ax, vy = by - ay, l2 = vx * vx + vy * vy;
            const t = l2 ? Math.max(0, Math.min(1, ((x - ax) * vx + (y - ay) * vy) / l2)) : 0;
            const px = ax + vx * t, py = ay + vy * t, d = Math.hypot(x - px, y - py);
            if (d < bd) { bd = d; best = { i, j, t, px, py }; }
          }
        }
      }
      if (!best) continue;
      if (best.t <= 0.001 || best.t >= 0.999) { link(end, best.t < 0.5 ? best.i : best.j); continue; }
      const n = xy.length;
      xy.push([best.px, best.py]);
      adj.push([]);
      link(best.i, n);
      link(n, best.j);
      link(end, n);
    }
  });

  // Shortest path between two nodes (Dijkstra on a binary heap)
  const path = (from, to) => {
    const n = xy.length, d = new Float64Array(n).fill(Infinity), back = new Int32Array(n).fill(-1), heap = [[0, from]];
    d[from] = 0;
    const push = (e) => { heap.push(e); let i = heap.length - 1; while (i > 0) { const p = (i - 1) >> 1; if (heap[p][0] <= heap[i][0]) break; [heap[p], heap[i]] = [heap[i], heap[p]]; i = p; } };
    const pop = () => {
      const top = heap[0], last = heap.pop();
      if (heap.length) {
        heap[0] = last;
        let i = 0;
        for (;;) {
          const l = 2 * i + 1, r = l + 1;
          let m = i;
          if (l < heap.length && heap[l][0] < heap[m][0]) m = l;
          if (r < heap.length && heap[r][0] < heap[m][0]) m = r;
          if (m === i) break;
          [heap[m], heap[i]] = [heap[i], heap[m]];
          i = m;
        }
      }
      return top;
    };
    while (heap.length) {
      const [du, u] = pop();
      if (u === to) break;
      if (du > d[u]) continue;
      for (const [v, w] of adj[u]) if (du + w < d[v]) { d[v] = du + w; back[v] = u; push([d[v], v]); }
    }
    if (d[to] === Infinity) return null;
    const out = [];
    for (let i = to; i !== -1; i = back[i]) out.push(xy[i]);
    return out.reverse();
  };

  // A leg from a to b (svg points) along the roads, or the straight line when the network does not reach both ends
  // or the road would be far longer than the leg itself (a gap in the drawn network)
  const legs = new Map();
  const SNAP = 6; // svg units (about 11 km): how far a town may lie from the drawn road
  function leg(a, b) {
    const key = `${a[0].toFixed(3)},${a[1].toFixed(3)}|${b[0].toFixed(3)},${b[1].toFixed(3)}`;
    let out = legs.get(key);
    if (out) return out;
    const straight = Math.hypot(b[0] - a[0], b[1] - a[1]);
    const ia = nearest(a[0], a[1], SNAP), ib = nearest(b[0], b[1], SNAP);
    let pts = null;
    if (ia >= 0 && ib >= 0 && ia !== ib) {
      const p = path(ia, ib);
      if (p) {
        const cand = [a, ...p, b];
        if (lengthOf(cand) <= Math.max(straight * 2.2, straight + 4)) pts = cand;
      }
    }
    out = measured(pts ?? [a, b]);
    legs.set(key, out);
    return out;
  }
  return { leg, size: xy.length };
}

const lengthOf = (pts) => pts.reduce((s, p, i) => (i ? s + Math.hypot(p[0] - pts[i - 1][0], p[1] - pts[i - 1][1]) : 0), 0);

// A polyline with the running length at each point, for placing a vehicle at a share of the leg
export function measured(pts) {
  const cum = [0];
  for (let i = 1; i < pts.length; i++) cum.push(cum[i - 1] + Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]));
  return { pts, cum, len: cum[cum.length - 1] };
}

// The point at share f (0 to 1) of a measured polyline, and the direction of travel there (radians, svg axes)
export function along(m, f) {
  const { pts, cum, len } = m;
  if (pts.length < 2 || len === 0) return { x: pts[0][0], y: pts[0][1], ang: null };
  const at = Math.max(0, Math.min(1, f)) * len;
  let lo = 0, hi = cum.length - 1;
  while (hi - lo > 1) { const mid = (lo + hi) >> 1; if (cum[mid] <= at) lo = mid; else hi = mid; }
  const a = pts[lo], b = pts[hi], seg = cum[hi] - cum[lo], t = seg > 0 ? (at - cum[lo]) / seg : 0;
  return { x: a[0] + (b[0] - a[0]) * t, y: a[1] + (b[1] - a[1]) * t, ang: Math.atan2(b[1] - a[1], b[0] - a[0]) };
}

// ---------- Simulation clock ----------
// The server sends the simulated second with each tick. The page runs that clock on at the chosen rate between ticks.
// A small difference to the next tick is eased in over SLEW ms and never makes the clock run backwards; a large one
// (play, pause, a new speed, a replay) is taken at once.
const SLEW = 800;
export function simClock() {
  const c = { sim: null, at: 0, rate: 0, paused: true, corr: 0, corrAt: 0, slew: SLEW };
  const raw = (t) => c.sim + (c.paused ? 0 : ((t - c.at) / 1000) * c.rate);
  const now = (t = performance.now()) => {
    if (c.sim === null) return null;
    const k = c.slew > 0 ? Math.min(1, (t - c.corrAt) / c.slew) : 1;
    return raw(t) + c.corr * k;
  };
  const sync = (clock, t = performance.now()) => {
    const was = now(t);
    const jump = was === null || clock.paused || c.paused !== clock.paused || c.rate !== clock.rate;
    const err = was === null ? 0 : clock.sim - was;
    // Only a real change (play, pause, speed, a replay: more than three real seconds of difference) is taken at once
    if (jump || Math.abs(err) > Math.max(30, clock.rate * 3)) {
      Object.assign(c, { sim: clock.sim, at: t, rate: clock.rate, paused: clock.paused, corr: 0, corrAt: t, slew: SLEW });
      return;
    }
    // Ease the difference in at no more than half the clock's own speed, so the clock never runs backwards or races
    Object.assign(c, { sim: was, at: t, corr: err, corrAt: t, slew: Math.max(SLEW, (Math.abs(err) / (clock.rate * 0.5)) * 1000) });
  };
  return { now, sync, get paused() { return c.paused; } };
}

// ---------- Where a vehicle is ----------
// The same rule as DemoSim::at: loading stands at the stop, waiting stands at the quay, a road leg follows the road and
// a crossing goes straight over the water. Phases are [from, to, kind, a, b] in simulated seconds after departure.
export function tripAt(trip, e, net, prj) {
  const ph = trip.phases;
  if (!ph?.length) return null;
  const sec = Math.max(0, Math.min(e, trip.total));
  let p = ph[ph.length - 1];
  for (const q of ph) if (sec <= q[1]) { p = q; break; }
  const [from, to, kind, a, b] = p;
  const P = (i) => { const s = trip.stops[Math.min(i, trip.stops.length - 1)]; return prj(s.lat, s.lng); };
  if (kind === 'laster' || kind === 'venter') {
    const at = P(kind === 'laster' ? b : a), next = P(kind === 'laster' ? b + 1 : b);
    return { x: at[0], y: at[1], ang: Math.atan2(next[1] - at[1], next[0] - at[0]), kind, moving: false };
  }
  const f = to > from ? (sec - from) / (to - from) : 1;
  const m = kind === 'ferje' || !net ? measured([P(a), P(b)]) : net.leg(P(a), P(b));
  return { ...along(m, f), kind, moving: sec < trip.total };
}

// The whole route of a trip as one polyline in svg units, roads where it drives and straight over the water
export function tripLine(trip, net, prj) {
  const ferry = new Set((trip.phases ?? []).filter((p) => p[2] === 'ferje').map((p) => p[4]));
  const P = (s) => prj(s.lat, s.lng);
  const out = [];
  trip.stops.forEach((s, i) => {
    if (!i) { out.push(P(s)); return; }
    const pts = ferry.has(i) || !net ? [P(trip.stops[i - 1]), P(s)] : net.leg(P(trip.stops[i - 1]), P(s)).pts;
    out.push(...pts.slice(1));
  });
  return out;
}

// ---------- Groups ----------
// Vehicles closer than JOIN screen pixels become one group; a pair that was grouped stays grouped until LEAVE pixels,
// so a group does not flicker while two vehicles drive side by side at the threshold.
export function grouper(JOIN = 38, LEAVE = 48) {
  let was = new Set();
  return (pts) => { // pts: [{id, x, y}] in screen pixels
    const parent = pts.map((_, i) => i);
    const find = (i) => (parent[i] === i ? i : (parent[i] = find(parent[i])));
    const now = new Set();
    for (let i = 0; i < pts.length; i++) {
      for (let j = i + 1; j < pts.length; j++) {
        const d = Math.hypot(pts[i].x - pts[j].x, pts[i].y - pts[j].y);
        const key = pts[i].id < pts[j].id ? `${pts[i].id}|${pts[j].id}` : `${pts[j].id}|${pts[i].id}`;
        if (d < JOIN || (d < LEAVE && was.has(key))) { now.add(key); parent[find(i)] = find(j); }
      }
    }
    was = now;
    const by = new Map();
    pts.forEach((p, i) => { const r = find(i); (by.get(r) ?? by.set(r, []).get(r)).push(p); });
    return [...by.values()];
  };
}

// Turns towards a heading at a steady pace, so a vehicle does not snap round at each bend of the road
export function turn(cur, target, dt, speed = 9) {
  if (cur === null || cur === undefined) return target;
  let d = target - cur;
  while (d > Math.PI) d -= 2 * Math.PI;
  while (d < -Math.PI) d += 2 * Math.PI;
  return cur + d * Math.min(1, dt * speed);
}
