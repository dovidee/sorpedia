// The demo vehicles as small 3D models on the Transport map (feature 043), shown when the map is zoomed in.
//
// One transparent WebGL canvas lies exactly over the SVG map, under the vehicle layer. Its orthographic camera shows the
// same view box, so a model stands on the same point as the vehicle's SVG node above it, which keeps the click target,
// the focus ring, the label and the accessible name. Models are built in screen pixels and scaled to the zoom on every frame, so they keep their size.
// Each model leans towards the viewer, so the roof and one side show, and turns with the road. Colours come from the
// tower tokens, so the models follow the light and dark theme.
import * as THREE from 'three';

const TILT = -0.85; // radians the models lean towards the viewer

// A CSS colour (the tokens are oklch) as a THREE colour, read through a canvas pixel
const PX = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
function cssColor(v, fallback) {
  PX.clearRect(0, 0, 1, 1);
  PX.fillStyle = fallback;
  PX.fillStyle = v || fallback;
  PX.fillRect(0, 0, 1, 1);
  const [r, g, b] = PX.getImageData(0, 0, 1, 1).data;
  return new THREE.Color(r / 255, g / 255, b / 255).convertSRGBToLinear();
}

// Body measures in screen pixels: [cab length, cargo length, width, cab height, cargo height, gap, trailer]
const SHAPES = {
  varebil: [14, 30, 18, 15, 19, 0, false],
  lastebil: [15, 36, 20, 21, 25, 1.5, false],
  trekkvogn: [16, 44, 20, 22, 25, 3, true],
  tilhenger: [16, 44, 20, 22, 25, 3, true],
};

// The models are drawn this much larger than their pixel sizes above, so they read as vehicles on the road when zoomed in
const BIG = 1.6;

export function fleet3d(host, svg, above) {
  let renderer;
  try {
    renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  } catch {
    return null; // no WebGL: the flat icons stay at every zoom
  }
  const canvas = renderer.domElement;
  canvas.className = 'tw-cars3d';
  canvas.setAttribute('aria-hidden', 'true');
  above.before(canvas); // between the map and the vehicle layer, which keeps the labels and click targets on top
  renderer.setClearColor(0x000000, 0);

  const scene = new THREE.Scene();
  const camera = new THREE.OrthographicCamera(0, 1, 0, -1, -500, 500);
  scene.add(new THREE.HemisphereLight(0xffffff, 0x8a8a80, 1.6));
  const sun = new THREE.DirectionalLight(0xffffff, 1.6);
  sun.position.set(-0.6, 0.9, 1.4);
  scene.add(sun);

  let pal = null;
  function palette() {
    const cs = getComputedStyle(document.documentElement);
    const v = (n, f) => cssColor(cs.getPropertyValue(n).trim(), f);
    // The cab carries the state in the same colours as the flat icon's frame: birch on the way, accent selected, red
    // late, faint free
    pal = { body: v('--plate', '#f4f2ee'), cab: v('--birch', '#8a6a3a'), on: v('--accent', '#2a7f8f'), late: v('--red', '#c0392b'),
      free: v('--faint', '#8a948d'), glass: new THREE.Color(0x1d2a33), tyre: new THREE.Color(0x151515), chassis: new THREE.Color(0x2b2b2b) };
    shared.tyre?.dispose();
    shared.tyre = mat(pal.tyre);
  }
  const shared = { tyre: null };

  const box = new THREE.BoxGeometry(1, 1, 1);
  const wheelGeo = new THREE.CylinderGeometry(1, 1, 1, 14);
  const shadowGeo = new THREE.CircleGeometry(1, 24);
  const shadowMat = new THREE.MeshBasicMaterial({ color: 0x000000, transparent: true, opacity: 0.22, depthWrite: false });
  const mat = (c) => new THREE.MeshLambertMaterial({ color: c });

  // One model: forward is +x, its width along y, up is +z. Returns the parts that change with the vehicle's state.
  function build(type) {
    const [cabL, cargoL, w, cabH, cargoH, gap, trailer] = SHAPES[type] ?? SHAPES.lastebil;
    const len = cabL + gap + cargoL, back = -len / 2, front = len / 2, lift = 4;
    const tilt = new THREE.Group(), yaw = new THREE.Group();
    tilt.rotation.x = TILT;
    tilt.add(yaw);
    const add = (m, sx, sy, sz, x, y, z) => { const o = new THREE.Mesh(box, m); o.scale.set(sx, sy, sz); o.position.set(x, y, z); yaw.add(o); return o; };
    const cabMat = mat(pal.cab), bodyMat = mat(pal.body), glassMat = mat(pal.glass), darkMat = mat(pal.chassis);
    const shadow = new THREE.Mesh(shadowGeo, shadowMat);
    shadow.scale.set(len * 0.62, w * 0.75, 1);
    shadow.position.z = 0.2;
    yaw.add(shadow);
    add(darkMat, len - 4, w - 6, 3, 0, 0, lift);
    // Cargo body (a trailer has its own frame behind a short tractor)
    add(bodyMat, cargoL, w, cargoH, back + cargoL / 2, 0, lift + 1.5 + cargoH / 2);
    // Cab with a windscreen and side windows
    const cabX = front - cabL / 2;
    add(cabMat, cabL, w - 1, cabH, cabX, 0, lift + 1.5 + cabH / 2);
    add(glassMat, 1, w - 3, cabH * 0.38, front + 0.1, 0, lift + 1.5 + cabH * 0.68);
    add(glassMat, cabL * 0.45, w - 0.6, cabH * 0.3, cabX + cabL * 0.18, 0, lift + 1.5 + cabH * 0.7);
    // Wheels: one axle under the cab, one or two under the cargo
    const r = trailer ? 3.6 : 3.3;
    const axles = [front - cabL * 0.45, back + cargoL * 0.22];
    if (trailer) axles.push(back + cargoL * 0.38);
    for (const ax of axles) {
      for (const side of [-1, 1]) {
        const wh = new THREE.Mesh(wheelGeo, shared.tyre);
        wh.scale.set(r, 2.6, r);
        wh.position.set(ax, side * (w / 2 - 0.6), r);
        yaw.add(wh);
      }
    }
    return { root: tilt, yaw, cabMat, mats: [cabMat, bodyMat, glassMat, darkMat], type };
  }

  const cars = new Map();
  let size = [0, 0];

  // Places the canvas over the map (box: its place in the map panel, measured by the caller) at the same pixel ratio
  function fitCanvas(box) {
    canvas.style.left = `${box.x}px`;
    canvas.style.top = `${box.y}px`;
    if (box.w !== size[0] || box.h !== size[1]) {
      size = [box.w, box.h];
      renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
      renderer.setSize(box.w, box.h);
    }
  }

  /**
   * Draws the frame. vb is the SVG view box, s svg units per screen pixel, list the visible vehicles:
   * {id, type, x, y, ang, state ('on' | 'late' | 'free' | '')}; box the map's place and size in the map panel.
   */
  function draw(vb, s, list, box) {
    hide(); // the warm-up models are never drawn, even before their compile has finished
    if (!pal) palette();
    fitCanvas(box);
    // The SVG fits its view box into its box keeping the aspect (xMidYMid meet); the camera shows the same area
    const [vx, vy, vw, vh] = vb, k = Math.min(size[0] / vw, size[1] / vh) || 1, w = size[0] / k, h = size[1] / k;
    const x = vx - (w - vw) / 2, y = vy - (h - vh) / 2;
    Object.assign(camera, { left: x, right: x + w, top: -y, bottom: -(y + h) });
    camera.updateProjectionMatrix();
    const seen = new Set();
    for (const v of list) {
      let c = cars.get(v.id);
      if (!c || c.type !== v.type) {
        if (c) scene.remove(c.root);
        c = build(v.type);
        cars.set(v.id, c);
        scene.add(c.root);
      }
      seen.add(v.id);
      c.root.visible = true;
      c.root.position.set(v.x, -v.y, 0);
      c.root.scale.setScalar(s * BIG);
      c.yaw.rotation.z = -(v.ang ?? 0);
      c.cabMat.color.copy(v.state === 'on' ? pal.on : v.state === 'late' ? pal.late : v.state === 'free' ? pal.free : pal.cab);
    }
    for (const [id, c] of cars) if (!seen.has(id)) c.root.visible = false;
    renderer.render(scene, camera);
    drawn = true;
  }

  // Empties the canvas once when the map zooms out; later frames cost nothing
  let drawn = false;
  function clear() {
    if (!drawn) return;
    drawn = false;
    for (const c of cars.values()) c.root.visible = false;
    renderer.render(scene, camera);
  }

  // A theme change rebuilds the models in the new colours
  function retheme() {
    pal = null;
    for (const c of cars.values()) { scene.remove(c.root); c.mats.forEach((m) => m.dispose()); }
    cars.clear();
  }

  // The shaders are compiled now, while the page is idle and in parallel where the browser can, not in the frame where
  // the map is first zoomed in. One hidden model of each type stays in the scene, so the compiled programs are kept.
  palette();
  const warm = Object.keys(SHAPES).map((type) => build(type));
  warm.forEach((c) => scene.add(c.root));
  const hide = () => warm.forEach((c) => { c.root.visible = false; });
  renderer.compileAsync(scene, camera).then(hide, hide);

  return { draw, clear, retheme, canvas };
}
