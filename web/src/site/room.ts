/** The room: a small three.js scene that starts empty and gets furnished. */
import * as THREE from "three";
import { RoundedBoxGeometry } from "three/examples/jsm/geometries/RoundedBoxGeometry.js";
import type { Paint } from "./config";

const LEFT = -5.2;
const BACK = -3.5;
const DROP = 7;
const FRAME = { fov: 36, x: 0.5, y: 2.35, z: 9.2, lookY: 2.05 };

type Piece = { group: THREE.Group; at: number; height: number; speed: number; squash: number; hung: boolean };
export type Room = {
  setProgress: (p: number) => void;
  setPaint: (paint: Paint) => void;
  snapshots: () => { empty: string; full: string };
};

function planks(): THREE.CanvasTexture {
  const c = document.createElement("canvas");
  c.width = c.height = 1024;
  const g = c.getContext("2d")!;
  const rows = 8;
  for (let r = 0; r < rows; r++) {
    let x = -((r * 379) % 500);
    while (x < 1024) {
      const w = 420 + ((r * 97 + x * 13 + 5000) % 220);
      const tone = 56 + ((r * 31 + Math.round(x) * 7 + 5000) % 9);
      g.fillStyle = `hsl(29 38% ${tone}%)`;
      g.fillRect(x, r * 128, w, 128);
      g.strokeStyle = "hsl(27 40% 44% / .22)";
      for (let k = 0; k < 9; k++) {
        const y = r * 128 + 8 + k * 13;
        g.beginPath(); g.moveTo(x, y);
        g.bezierCurveTo(x + w * 0.3, y + ((k * 7) % 11) - 5, x + w * 0.6, y - ((k * 5) % 9) + 4, x + w, y);
        g.stroke();
      }
      g.fillStyle = "hsl(26 36% 34%)";
      g.fillRect(x, r * 128, 2, 128);
      x += w;
    }
    g.fillRect(0, r * 128, 1024, 2);
  }
  const t = new THREE.CanvasTexture(c);
  t.wrapS = t.wrapT = THREE.RepeatWrapping;
  t.repeat.set(4, 3.4);
  t.anisotropy = 8;
  t.colorSpace = THREE.SRGBColorSpace;
  return t;
}

export function createRoom(canvas: HTMLCanvasElement, first: Paint, still: boolean): Room {
  const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFShadowMap;
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(FRAME.fov, 1, 0.1, 60);

  // Materials that change with the paint.
  const flat = (color: string, roughness = 0.9) => new THREE.MeshStandardMaterial({ color, roughness });
  const wall = flat(first.wall, 1);
  const sofaCloth = flat(first.sofa);
  const accentCloth = flat(first.accent);
  const wood = flat("#8a5a34", 0.65);
  const darkWood = flat("#4b2f20", 0.6);
  const brass = new THREE.MeshStandardMaterial({ color: "#c79a44", roughness: 0.35, metalness: 0.7 });
  const linen = flat("#f3ead9");
  const leaf = flat("#3f7046", 0.7);
  const white = flat("#fbf8f1", 0.7);
  const goal = { wall: new THREE.Color(first.wall), sofa: new THREE.Color(first.sofa), accent: new THREE.Color(first.accent) };

  const solid = (geometry: THREE.BufferGeometry, material: THREE.Material, x = 0, y = 0, z = 0) => {
    const mesh = new THREE.Mesh(geometry, material);
    mesh.position.set(x, y, z);
    mesh.castShadow = mesh.receiveShadow = true;
    return mesh;
  };
  const box = (w: number, h: number, d: number, m: THREE.Material, x: number, y: number, z: number, r = 0.05) =>
    solid(new RoundedBoxGeometry(w, h, d, 4, Math.min(r, w / 2.01, h / 2.01, d / 2.01)), m, x, y, z);
  const tube = (top: number, bottom: number, h: number, m: THREE.Material, x: number, y: number, z: number) =>
    solid(new THREE.CylinderGeometry(top, bottom, h, 36), m, x, y, z);

  // Shell: floor, back wall, and a left wall built around a window.
  const floor = new THREE.Mesh(new THREE.PlaneGeometry(26, 22), new THREE.MeshStandardMaterial({ map: planks(), roughness: 0.62 }));
  floor.rotation.x = -Math.PI / 2;
  floor.position.set(5, 0, 5);
  floor.receiveShadow = true;
  scene.add(floor);
  const slab = (w: number, h: number, d: number, x: number, y: number, z: number, m: THREE.Material = wall) => {
    const mesh = solid(new THREE.BoxGeometry(w, h, d), m, x, y, z);
    scene.add(mesh);
  };
  slab(26, 10, 0.2, 7, 5, BACK - 0.1);
  slab(26, 0.24, 0.05, 7, 0.12, BACK + 0.025, white);
  const [z0, z1, y0, y1] = [-1.9, 1.5, 0.9, 3.7];
  slab(0.24, 10, z0 - BACK, LEFT, 5, (z0 + BACK) / 2);
  slab(0.24, 10, 14 - z1, LEFT, 5, (14 + z1) / 2);
  slab(0.24, y0, z1 - z0, LEFT, y0 / 2, (z0 + z1) / 2);
  slab(0.24, 10 - y1, z1 - z0, LEFT, (10 + y1) / 2, (z0 + z1) / 2);
  slab(0.06, 0.24, 18, LEFT + 0.14, 0.12, 5.5, white);
  for (const z of [z0, (z0 + z1) / 2, z1]) slab(0.32, y1 - y0 + 0.16, 0.1, LEFT, (y0 + y1) / 2, z, white);
  for (const y of [y0, (y0 + y1) / 2, y1]) slab(0.32, 0.1, z1 - z0 + 0.1, LEFT, y, (z0 + z1) / 2, white);
  const sky = new THREE.Mesh(new THREE.PlaneGeometry(9, 9), new THREE.MeshBasicMaterial({ color: "#dff1fb" }));
  sky.position.set(LEFT - 1.5, 3, 0);
  sky.rotation.y = Math.PI / 2;
  scene.add(sky);

  // Light: sun through the window plus soft bounce.
  const bounce = new THREE.HemisphereLight("#ffffff", "#efe3d6", 2.95);
  const sun = new THREE.DirectionalLight("#ffedcc", 2.7);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  Object.assign(sun.shadow.camera, { left: -9, right: 9, top: 8, bottom: -8, near: 1, far: 40 });
  sun.shadow.bias = -0.0004;
  sun.shadow.normalBias = 0.03;
  sun.shadow.radius = 5;
  sun.target.position.set(0, 0.6, -1);
  sky.castShadow = false;
  const glow = new THREE.PointLight("#ffd08a", 0, 5, 1.7);
  scene.add(bounce, sun, sun.target, glow);

  // Headline, painted on the back wall.
  const sign = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.MeshStandardMaterial({ transparent: true, roughness: 1 }));
  sign.receiveShadow = true;
  scene.add(sign);
  let signKey = "";
  let ink = first.ink;
  const letter = (text: string[], width: number, left: number, top: number) => {
    const key = [text, width.toFixed(2), left.toFixed(2), ink].join("|");
    if (key === signKey) return;
    signKey = key;
    const c = document.createElement("canvas");
    c.width = 2048;
    const g = c.getContext("2d")!;
    const font = (size: number) => `900 expanded ${size}px "Anybody Variable", sans-serif`;
    // Every line is set as wide as the wall allows.
    const lines = text.map((line) => {
      g.font = font(200);
      const m = g.measureText(line);
      const size = Math.min(620, (200 * 2030) / (m.actualBoundingBoxLeft + m.actualBoundingBoxRight));
      return { line, size };
    });
    c.height = Math.ceil(lines.reduce((sum, l) => sum + l.size * 0.92, 0) + lines[0].size * 0.16);
    g.fillStyle = ink;
    let y = 0;
    for (const l of lines) {
      g.font = font(l.size);
      y += l.size * 0.8;
      g.fillText(l.line, 4, y);
      y += l.size * 0.12;
    }
    const map = new THREE.CanvasTexture(c);
    map.colorSpace = THREE.SRGBColorSpace;
    map.anisotropy = 8;
    sign.material.map?.dispose();
    sign.material.map = map;
    sign.material.needsUpdate = true;
    const height = (width * c.height) / c.width;
    sign.scale.set(width, height, 1);
    sign.position.set(left + width / 2, top - height / 2, BACK + 0.012);
  };

  // Furniture.
  const pieces: Piece[] = [];
  const add = (at: number, x: number, z: number, turn: number, parts: THREE.Object3D[], hung = false) => {
    const group = new THREE.Group();
    group.add(...parts);
    group.position.set(x, 0, z);
    group.rotation.y = turn;
    group.visible = false;
    scene.add(group);
    pieces.push({ group, at, height: DROP, speed: 0, squash: 0, hung });
    return group;
  };
  const legs = (w: number, d: number, h: number, m: THREE.Material) =>
    [[-1, -1], [1, -1], [-1, 1], [1, 1]].map(([a, b]) => tube(0.035, 0.022, h, m, (a * w) / 2, h / 2, (b * d) / 2));

  add(0.06, 0.5, 0.1, 0, [box(5, 0.05, 3.3, linen, 0, 0.025, 0, 0.02), box(4.6, 0.052, 0.1, accentCloth, 0, 0.027, 1.35, 0.02), box(4.6, 0.052, 0.1, accentCloth, 0, 0.027, -1.35, 0.02)]);
  add(0.14, 0.5, -1.75, 0, [
    box(3.1, 0.34, 1.1, sofaCloth, 0, 0.36, 0, 0.1), box(3.1, 0.66, 0.3, sofaCloth, 0, 0.75, -0.42, 0.13),
    box(0.32, 0.52, 1.1, sofaCloth, -1.5, 0.5, 0, 0.14), box(0.32, 0.52, 1.1, sofaCloth, 1.5, 0.5, 0, 0.14),
    box(1.32, 0.22, 0.86, sofaCloth, -0.67, 0.6, 0.1, 0.09), box(1.32, 0.22, 0.86, sofaCloth, 0.67, 0.6, 0.1, 0.09),
    ...legs(2.9, 0.9, 0.2, darkWood),
  ]);
  const cushion = (m: THREE.Material, x: number, tilt: number) => {
    const c = box(0.52, 0.5, 0.2, m, x, 0.92, -0.14, 0.1);
    c.rotation.set(-0.22, 0, tilt);
    return c;
  };
  add(0.24, 0.5, -1.75, 0, [cushion(accentCloth, -1.05, 0.12), cushion(linen, -0.62, -0.1), cushion(accentCloth, 1.05, -0.14)]);
  add(0.32, 0.6, 0.25, 0.05, [box(1.6, 0.08, 0.78, wood, 0, 0.44, 0, 0.03), box(1.4, 0.05, 0.6, wood, 0, 0.17, 0, 0.02), ...legs(1.36, 0.56, 0.42, wood)]);
  add(0.4, 0.42, 0.22, 0.2, [box(0.44, 0.05, 0.32, accentCloth, 0, 0.505, 0, 0.01), box(0.38, 0.05, 0.28, white, 0.02, 0.556, 0, 0.01), tube(0.1, 0.07, 0.2, white, 0.66, 0.58, -0.02)]);
  const seat = box(0.84, 0.18, 0.8, accentCloth, 0, 0.46, 0, 0.08);
  const back = box(0.84, 0.78, 0.17, accentCloth, 0, 0.84, -0.38, 0.08);
  back.rotation.x = -0.24;
  add(0.46, -2.15, -0.95, 0.75, [seat, back, box(0.07, 0.07, 0.9, wood, -0.48, 0.68, 0, 0.03), box(0.07, 0.07, 0.9, wood, 0.48, 0.68, 0, 0.03), ...legs(0.94, 0.78, 0.68, wood)]);
  const shade = solid(new THREE.CylinderGeometry(0.2, 0.36, 0.42, 40, 1, true), new THREE.MeshStandardMaterial({ color: "#fff1cf", side: THREE.DoubleSide, emissive: "#ffb545", emissiveIntensity: 0.5 }), 0, 1.78, 0);
  shade.castShadow = false;
  const lamp = add(0.54, 2.75, -2.35, 0, [tube(0.22, 0.24, 0.05, brass, 0, 0.025, 0), tube(0.018, 0.018, 1.75, brass, 0, 0.9, 0), shade]);
  const fronds = Array.from({ length: 26 }, (_, i) => {
    const blade = solid(new THREE.SphereGeometry(0.2, 14, 10), leaf);
    const ring = i * 2.4;
    const up = i / 26;
    blade.scale.set(0.42, 1.25, 0.12);
    blade.position.set(Math.cos(ring) * (0.36 - up * 0.2), 0.95 + up * 0.85, Math.sin(ring) * (0.36 - up * 0.2));
    blade.rotation.set(Math.sin(ring) * 0.95, -ring, -Math.cos(ring) * 0.95);
    return blade;
  });
  add(0.6, -3.7, -2.55, 0, [tube(0.31, 0.23, 0.5, white, 0, 0.25, 0), tube(0.025, 0.035, 0.7, darkWood, 0, 0.8, 0), ...fronds]);
  add(0.66, 4.35, -2.95, 0, [
    box(1.9, 0.62, 0.52, wood, 0, 0.55, 0, 0.03), box(0.9, 0.52, 0.03, darkWood, -0.46, 0.55, 0.26, 0.01), box(0.9, 0.52, 0.03, darkWood, 0.46, 0.55, 0.26, 0.01),
    ...legs(1.7, 0.4, 0.26, darkWood), tube(0.13, 0.09, 0.32, accentCloth, -0.6, 1.02, 0), box(0.5, 0.07, 0.3, sofaCloth, 0.5, 0.9, 0, 0.01), box(0.42, 0.07, 0.26, linen, 0.5, 0.97, 0, 0.01),
  ]);
  const moon = solid(new THREE.CircleGeometry(0.24, 48), sofaCloth, 0.12, 2.22, 0.046);
  add(0.72, 4.35, BACK + 0.03, 0, [box(1.02, 1.28, 0.06, darkWood, 0, 2.05, 0, 0.01), box(0.92, 1.18, 0.065, linen, 0, 2.05, 0.002, 0.01), box(0.92, 0.42, 0.07, accentCloth, 0, 1.67, 0.004, 0.005), moon], true);

  // Cushions ride on the sofa, and the books on the table.
  const [, sofa, cushions, table, books] = pieces;
  const carrier = new Map([[cushions, sofa], [books, table]]);

  // Camera framing and headline layout for the current size.
  let progress = 0;
  let shift = 0;
  let glide = 0;
  let sized = "";
  const layout = () => {
    const w = canvas.clientWidth;
    const h = canvas.clientHeight;
    if (!w || !h) return;
    const key = `${w}x${h}`;
    if (key !== sized) {
      sized = key;
      renderer.setPixelRatio(Math.min(devicePixelRatio, w < 700 ? 1.5 : 2));
      renderer.setSize(w, h, false);
      camera.aspect = w / h;
    }
    const narrow = camera.aspect < 0.9;
    camera.fov = narrow ? 46 : FRAME.fov;
    camera.updateProjectionMatrix();
    const span = 2 * (FRAME.z - BACK) * Math.tan((camera.fov * Math.PI) / 360) * camera.aspect;
    const width = Math.min(span * 0.88, 8.4);
    const left = narrow ? FRAME.x - width / 2 : Math.max(LEFT + 0.6, FRAME.x - span / 2 + 0.7);
    const done = progress > 0.62;
    const text = narrow ? (done ? ["Now", "they can."] : ["Nobody", "can picture", "it."]) : done ? ["Now they can."] : ["Nobody can", "picture it."];
    letter(narrow && !done ? ["Nobody can", "picture it."] : text, width, left, narrow ? 5.2 : done ? 3.75 : 4.75);
  };

  const settle = (piece: Piece, dt: number) => {
    const wanted = progress >= piece.at;
    if (still) piece.height = wanted ? 0 : DROP;
    else if (wanted) {
      if (piece.height > 0 || piece.speed !== 0) {
        piece.speed -= 24 * dt;
        piece.height += piece.speed * dt;
        if (piece.height <= 0) {
          piece.height = 0;
          piece.squash = Math.min(0.16, Math.abs(piece.speed) * 0.013);
          piece.speed = Math.abs(piece.speed) > 1.6 ? -piece.speed * 0.26 : 0;
        }
      }
    } else {
      piece.speed = 0;
      piece.height += (DROP + 0.5 - piece.height) * Math.min(1, dt * 3.2);
    }
    piece.squash *= Math.exp(-dt * 11);
    piece.group.visible = piece.height < DROP;
    piece.group.position.y = piece.height;
    piece.group.scale.set(1 + piece.squash * 0.5, 1 - piece.squash, 1 + piece.squash * 0.5);
    return piece.height > 0.001 || piece.squash > 0.001;
  };

  const pose = () => {
    camera.position.set(FRAME.x + glide * 0.5, FRAME.y, FRAME.z - progress * 0.5);
    camera.lookAt(FRAME.x * 0.9 + glide * 0.12, FRAME.lookY, -1);
    const hour = Math.min(progress, 1) * 0.7 + glide * 0.12;
    sun.position.set(-11, 5.4 - hour * 1.5, 4.4 - hour * 3.2);
    const lit = lamp.position.y < 0.05 && lamp.visible ? 1 : 0;
    glow.position.set(lamp.position.x, 1.75, lamp.position.z + 0.1);
    glow.intensity += (lit * 4 - glow.intensity) * 0.08;
    (shade.material as THREE.MeshStandardMaterial).emissiveIntensity = 0.25 + glow.intensity * 0.12;
  };

  // Drag furniture along the floor with a mouse or pen. Touch keeps scrolling.
  const ray = new THREE.Raycaster();
  const ground = new THREE.Plane(new THREE.Vector3(0, 1, 0), 0);
  const hit = new THREE.Vector3();
  const grip = new THREE.Vector3();
  let held: Piece | null = null;
  const aim = (event: PointerEvent) => {
    const r = canvas.getBoundingClientRect();
    ray.setFromCamera(new THREE.Vector2(((event.clientX - r.left) / r.width) * 2 - 1, 1 - ((event.clientY - r.top) / r.height) * 2), camera);
  };
  const under = (event: PointerEvent) => {
    aim(event);
    const found = ray.intersectObjects(pieces.filter((p) => p.height === 0 && !p.hung && p.group.visible).map((p) => p.group), true)[0];
    const piece = found && pieces.find((p) => p.group.getObjectById(found.object.id));
    return piece ? carrier.get(piece) ?? piece : null;
  };
  canvas.addEventListener("pointerdown", (event) => {
    if (event.pointerType === "touch") return;
    held = under(event);
    if (held && ray.ray.intersectPlane(ground, hit)) {
      grip.copy(held.group.position).sub(hit);
      canvas.setPointerCapture(event.pointerId);
      canvas.style.cursor = "grabbing";
    }
  });
  canvas.addEventListener("pointermove", (event) => {
    if (event.pointerType === "touch") return;
    if (!still) shift = (event.clientX / innerWidth) * 2 - 1;
    if (!held) {
      canvas.style.cursor = under(event) ? "grab" : "";
    } else {
      aim(event);
      if (ray.ray.intersectPlane(ground, hit)) {
        const x = THREE.MathUtils.clamp(hit.x + grip.x, -4.2, 5.6);
        const z = THREE.MathUtils.clamp(hit.z + grip.z, -2.9, 3);
        for (const [rider, on] of carrier) {
          if (on !== held) continue;
          rider.group.position.x += x - held.group.position.x;
          rider.group.position.z += z - held.group.position.z;
        }
        held.group.position.x = x;
        held.group.position.z = z;
      }
    }
    wake();
  });
  const release = () => { held = null; canvas.style.cursor = ""; };
  canvas.addEventListener("pointerup", release);
  canvas.addEventListener("pointercancel", release);

  // Draw only while something moves and the room is on screen.
  let frame = 0;
  let last = 0;
  let awake = 0;
  let seen = true;
  const tick = (now: number) => {
    frame = 0;
    const dt = Math.min(0.033, (now - last) / 1000 || 0.016);
    last = now;
    layout();
    let busy = false;
    for (const piece of pieces) busy = settle(piece, dt) || busy;
    glide += (shift - glide) * Math.min(1, dt * 3);
    const mix = still ? 1 : Math.min(1, dt * 5);
    wall.color.lerp(goal.wall, mix);
    sofaCloth.color.lerp(goal.sofa, mix);
    accentCloth.color.lerp(goal.accent, mix);
    pose();
    renderer.render(scene, camera);
    if (seen && (busy || now < awake)) frame = requestAnimationFrame(tick);
  };
  const wake = (ms = 1600) => {
    awake = performance.now() + ms;
    if (!frame && seen) {
      last = performance.now();
      frame = requestAnimationFrame(tick);
    }
  };
  new IntersectionObserver(([entry]) => { seen = entry.isIntersecting; if (seen) wake(); }).observe(canvas);
  new ResizeObserver(() => wake()).observe(canvas);
  void document.fonts.load('900 expanded 80px "Anybody Variable"').then(() => { signKey = ""; wake(); });
  wake();

  return {
    setProgress(p) { progress = p; wake(); },
    setPaint(paint) {
      goal.wall.set(paint.wall); goal.sofa.set(paint.sofa); goal.accent.set(paint.accent);
      ink = paint.ink;
      wake(2200);
    },
    snapshots() {
      // The same corner photographed twice, before and after.
      const kept = pieces.map((p) => ({ y: p.group.position.y, x: p.group.position.x, z: p.group.position.z, on: p.group.visible, scale: p.group.scale.clone() }));
      const colors = [wall, sofaCloth, accentCloth].map((m) => m.color.clone());
      wall.color.copy(goal.wall); sofaCloth.color.copy(goal.sofa); accentCloth.color.copy(goal.accent);
      const ratio = renderer.getPixelRatio();
      const target = new THREE.PerspectiveCamera(40, 3 / 2, 0.1, 60);
      target.position.set(4.9, 1.75, 5.2);
      target.lookAt(-0.9, 1.05, -2);
      sun.position.set(-11, 4.9, 2.6);
      sign.visible = false;
      renderer.setPixelRatio(1);
      renderer.setSize(1500, 1000, false);
      const power = glow.intensity;
      const shoot = (on: boolean) => {
        for (const p of pieces) { p.group.visible = on; p.group.position.y = 0; p.group.scale.setScalar(1); }
        glow.intensity = on ? 4 : 0;
        renderer.render(scene, target);
        return canvas.toDataURL("image/jpeg", 0.9);
      };
      const result = { empty: shoot(false), full: shoot(true) };
      glow.intensity = power;
      sign.visible = true;
      pieces.forEach((p, i) => {
        p.group.visible = kept[i].on;
        p.group.position.set(kept[i].x, kept[i].y, kept[i].z);
        p.group.scale.copy(kept[i].scale);
      });
      [wall, sofaCloth, accentCloth].forEach((m, i) => m.color.copy(colors[i]));
      renderer.setPixelRatio(ratio);
      sized = "";
      layout();
      pose();
      renderer.render(scene, camera);
      return result;
    },
  };
}
