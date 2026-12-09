// 3D "digital twin" of the Bigfoot car. Driven by the live command the server is sending.
// The real car sends no feedback, so position is simulated (dead reckoning) from the command.
import * as THREE from "./vendor/three.module.min.js";

export function createCar3D(container) {
  const W = () => container.clientWidth, H = () => container.clientHeight;
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.setSize(W(), H());
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = THREE.PCFSoftShadowMap;
  renderer.toneMapping = THREE.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.05;
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  container.appendChild(renderer.domElement);

  const scene = new THREE.Scene();
  scene.background = skyTexture();
  scene.fog = new THREE.Fog(0xb9c6d3, 18, 60);
  const camera = new THREE.PerspectiveCamera(45, W() / H(), 0.05, 200);

  // ---------- lighting
  scene.add(new THREE.HemisphereLight(0xdfe9ff, 0x4a3b2a, 0.9));
  const sun = new THREE.DirectionalLight(0xfff2dd, 2.4);
  sun.position.set(6, 10, 4);
  sun.castShadow = true;
  sun.shadow.mapSize.set(2048, 2048);
  Object.assign(sun.shadow.camera, { left: -8, right: 8, top: 8, bottom: -8, near: 1, far: 30 });
  sun.shadow.bias = -0.0005;
  scene.add(sun, sun.target);

  // ---------- ground
  const groundTex = groundTexture();
  groundTex.wrapS = groundTex.wrapT = THREE.RepeatWrapping;
  groundTex.repeat.set(40, 40);
  groundTex.anisotropy = 8;
  const ground = new THREE.Mesh(new THREE.PlaneGeometry(200, 200),
    new THREE.MeshStandardMaterial({ map: groundTex, roughness: 0.95 }));
  ground.rotation.x = -Math.PI / 2;
  ground.receiveShadow = true;
  scene.add(ground);
  const grid = new THREE.GridHelper(200, 200, 0x000000, 0x000000);
  grid.material.opacity = 0.06; grid.material.transparent = true; grid.position.y = 0.002;
  scene.add(grid);
  for (let i = 0; i < 14; i++) {           // traffic cones as reference points
    const a = i / 14 * Math.PI * 2, r = 4 + (i % 3) * 2.5;
    scene.add(cone(Math.cos(a) * r, Math.sin(a) * r));
  }

  // ---------- truck
  const truck = buildTruck();
  scene.add(truck.root);

  // ---------- tire tracks + dust
  const TRACK_N = 600;
  const trackGeo = new THREE.BufferGeometry();
  const trackPos = new Float32Array(TRACK_N * 2 * 3);
  trackGeo.setAttribute("position", new THREE.BufferAttribute(trackPos, 3));
  const trackL = new THREE.Points(trackGeo, new THREE.PointsMaterial({ color: 0x3a2f25, size: 0.06, transparent: true, opacity: 0.55, depthWrite: false }));
  scene.add(trackL);
  let trackIdx = 0, lastTrack = new THREE.Vector3(1e9, 0, 0);

  const DUST_N = 160;
  const dustGeo = new THREE.BufferGeometry();
  const dustPos = new Float32Array(DUST_N * 3), dustVel = new Float32Array(DUST_N * 3), dustLife = new Float32Array(DUST_N);
  dustGeo.setAttribute("position", new THREE.BufferAttribute(dustPos, 3));
  const dust = new THREE.Points(dustGeo, new THREE.PointsMaterial({ color: 0xc9b79c, size: 0.12, transparent: true, opacity: 0.45, depthWrite: false }));
  scene.add(dust);
  let dustNext = 0;

  // ---------- simple vehicle model
  const P = { MAXV: 3.2, ACC: 4.0, BRAKE: 7.0, WHEELBASE: 0.62, MAXSTEER: 0.6, R: 0.2 };
  const sim = { x: 0, z: 0, yaw: 0, v: 0, steer: 0, pitch: 0, roll: 0, spin: 0, a: 0 };
  let cmd = { forward: 0, turn: 0, speed: 0, steer: 0 };

  // ---------- orbit-ish chase camera (drag to rotate, wheel to zoom)
  let camYaw = 0.6, camPitch = 0.38, camDist = 4.2, dragging = false, px = 0, py = 0;
  const el = renderer.domElement;
  el.addEventListener("pointerdown", e => { dragging = true; px = e.clientX; py = e.clientY; el.setPointerCapture(e.pointerId); });
  el.addEventListener("pointerup", () => dragging = false);
  el.addEventListener("pointermove", e => {
    if (!dragging) return;
    camYaw -= (e.clientX - px) * 0.008; camPitch = Math.min(1.3, Math.max(0.08, camPitch + (e.clientY - py) * 0.006));
    px = e.clientX; py = e.clientY;
  });
  el.addEventListener("wheel", e => { camDist = Math.min(14, Math.max(1.6, camDist * (1 + Math.sign(e.deltaY) * 0.1))); e.preventDefault(); }, { passive: false });
  const camPos = new THREE.Vector3(3, 2, 3), camLook = new THREE.Vector3();

  addEventListener("resize", resize);
  new ResizeObserver(resize).observe(container);
  function resize() { renderer.setSize(W(), H()); camera.aspect = W() / H(); camera.updateProjectionMatrix(); }

  const clock = new THREE.Clock();
  function frame() {
    requestAnimationFrame(frame);
    const dt = Math.min(clock.getDelta(), 0.05);
    step(dt);
    renderer.render(scene, camera);
  }
  frame();

  function step(dt) {
    // target speed / steering from the live command
    const vT = cmd.forward * (cmd.speed / 100) * P.MAXV;
    const sT = cmd.turn * (cmd.steer / 100) * P.MAXSTEER;
    const prevV = sim.v;
    const rate = Math.sign(vT) !== Math.sign(sim.v) || Math.abs(vT) < Math.abs(sim.v) ? P.BRAKE : P.ACC;
    sim.v += clamp(vT - sim.v, -rate * dt, rate * dt);
    sim.steer += clamp(sT - sim.steer, -3 * dt, 3 * dt);
    sim.a = (sim.v - prevV) / Math.max(dt, 1e-4);

    // bicycle model
    sim.yaw += sim.v / P.WHEELBASE * Math.tan(sim.steer) * dt;
    sim.x += Math.sin(sim.yaw) * sim.v * dt;
    sim.z += Math.cos(sim.yaw) * sim.v * dt;
    sim.spin += sim.v / P.R * dt;

    // body dynamics (spring-damper feel)
    const latAcc = sim.v * sim.v / P.WHEELBASE * Math.tan(sim.steer);
    sim.pitch += (clamp(-sim.a * 0.025, -0.12, 0.12) - sim.pitch) * Math.min(1, dt * 6);
    sim.roll += (clamp(latAcc * 0.02, -0.14, 0.14) - sim.roll) * Math.min(1, dt * 5);
    const bob = Math.sin(performance.now() * 0.025) * 0.004 * Math.min(1, Math.abs(sim.v));

    const t = truck;
    t.root.position.set(sim.x, 0, sim.z);
    t.root.rotation.y = sim.yaw;
    t.body.rotation.set(sim.pitch, 0, sim.roll);
    t.body.position.y = t.bodyY + bob;
    for (const w of t.wheels) {
      w.tire.rotation.x = sim.spin;
      if (w.front) w.pivot.rotation.y = sim.steer;
    }
    // lights: reverse = white tail glow, braking = bright red
    const braking = Math.abs(vT) < Math.abs(sim.v) - 0.05;
    t.tailMat.emissiveIntensity = braking ? 3 : 0.6;
    t.revMat.emissiveIntensity = sim.v < -0.05 ? 2.5 : 0;

    // tracks
    const here = new THREE.Vector3(sim.x, 0, sim.z);
    if (Math.abs(sim.v) > 0.05 && here.distanceTo(lastTrack) > 0.08) {
      lastTrack.copy(here);
      for (const s of [-1, 1]) {
        const ox = Math.cos(sim.yaw) * 0.27 * s, oz = -Math.sin(sim.yaw) * 0.27 * s;
        const bx = -Math.sin(sim.yaw) * 0.31, bz = -Math.cos(sim.yaw) * 0.31;
        trackPos.set([sim.x + ox + bx, 0.004, sim.z + oz + bz], (trackIdx % (TRACK_N * 2)) * 3);
        trackIdx++;
      }
      trackGeo.attributes.position.needsUpdate = true;
      trackGeo.setDrawRange(0, Math.min(trackIdx, TRACK_N * 2));
    }
    // dust
    const speedAbs = Math.abs(sim.v);
    if (speedAbs > 0.8 && Math.random() < speedAbs * 0.5) {
      const i = dustNext++ % DUST_N, s = Math.random() < 0.5 ? -1 : 1;
      const back = -Math.sign(sim.v) * 0.32;
      dustPos.set([sim.x + Math.sin(sim.yaw) * back + Math.cos(sim.yaw) * 0.27 * s, 0.05,
                   sim.z + Math.cos(sim.yaw) * back - Math.sin(sim.yaw) * 0.27 * s], i * 3);
      dustVel.set([(Math.random() - 0.5) * 0.4 - Math.sin(sim.yaw) * sim.v * 0.15, 0.3 + Math.random() * 0.3,
                   (Math.random() - 0.5) * 0.4 - Math.cos(sim.yaw) * sim.v * 0.15], i * 3);
      dustLife[i] = 1;
    }
    for (let i = 0; i < DUST_N; i++) {
      if (dustLife[i] <= 0) { dustPos[i * 3 + 1] = -10; continue; }
      dustLife[i] -= dt * 0.9;
      for (let k = 0; k < 3; k++) dustPos[i * 3 + k] += dustVel[i * 3 + k] * dt;
      dustVel[i * 3 + 1] -= 0.25 * dt;
    }
    dustGeo.attributes.position.needsUpdate = true;

    // camera follows behind the truck, user can orbit
    const yaw = sim.yaw + Math.PI + camYaw;
    const target = new THREE.Vector3(
      sim.x + Math.sin(yaw) * Math.cos(camPitch) * camDist,
      0.25 + Math.sin(camPitch) * camDist,
      sim.z + Math.cos(yaw) * Math.cos(camPitch) * camDist);
    camPos.lerp(target, Math.min(1, dt * 3));
    camLook.lerp(new THREE.Vector3(sim.x, 0.3, sim.z), Math.min(1, dt * 6));
    camera.position.copy(camPos);
    camera.lookAt(camLook);
    sun.position.set(sim.x + 6, 10, sim.z + 4);
    sun.target.position.set(sim.x, 0, sim.z);
  }

  return {
    setCommand(c) { if (c) cmd = c; },
    reset() { Object.assign(sim, { x: 0, z: 0, yaw: 0, v: 0, steer: 0 }); trackIdx = 0; trackGeo.setDrawRange(0, 0); },
    state: sim,
  };
}

// ======================================================================= models
function buildTruck() {
  const root = new THREE.Group();
  const body = new THREE.Group();
  root.add(body);
  const bodyY = 0.36;
  body.position.y = bodyY;

  const paint = new THREE.MeshPhysicalMaterial({ color: 0xd81f26, metalness: 0.4, roughness: 0.28, clearcoat: 1, clearcoatRoughness: 0.08 });
  const black = new THREE.MeshStandardMaterial({ color: 0x141414, roughness: 0.6, metalness: 0.3 });
  const chrome = new THREE.MeshStandardMaterial({ color: 0xdddddd, metalness: 1, roughness: 0.18 });
  const glass = new THREE.MeshPhysicalMaterial({ color: 0x0d1620, metalness: 0.1, roughness: 0.05, transmission: 0, clearcoat: 1 });
  const decal = new THREE.MeshStandardMaterial({ color: 0xf5a623, roughness: 0.5 });
  const shadow = m => { m.castShadow = true; m.receiveShadow = true; return m; };

  // chassis rails
  for (const s of [-1, 1]) {
    const rail = shadow(new THREE.Mesh(new THREE.BoxGeometry(0.06, 0.06, 0.9), black));
    rail.position.set(0.16 * s, -0.04, 0);
    body.add(rail);
  }
  // lower body / bed
  const lower = shadow(new THREE.Mesh(roundedBox(0.5, 0.16, 0.86, 0.04), paint));
  lower.position.y = 0.06;
  body.add(lower);
  // hood
  const hood = shadow(new THREE.Mesh(roundedBox(0.48, 0.08, 0.3, 0.03), paint));
  hood.position.set(0, 0.16, 0.26); hood.rotation.x = 0.08;
  body.add(hood);
  // cab
  const cab = shadow(new THREE.Mesh(roundedBox(0.44, 0.2, 0.3, 0.05), paint));
  cab.position.set(0, 0.24, -0.02);
  body.add(cab);
  // windows
  const ws = new THREE.Mesh(new THREE.PlaneGeometry(0.38, 0.15), glass);
  ws.position.set(0, 0.26, 0.131); ws.rotation.x = -0.25; body.add(ws);
  const rw = new THREE.Mesh(new THREE.PlaneGeometry(0.36, 0.12), glass);
  rw.position.set(0, 0.26, -0.172); rw.rotation.y = Math.PI; body.add(rw);
  for (const s of [-1, 1]) {
    const sw = new THREE.Mesh(new THREE.PlaneGeometry(0.22, 0.12), glass);
    sw.position.set(0.222 * s, 0.27, -0.02); sw.rotation.y = s * Math.PI / 2; body.add(sw);
    const stripe = new THREE.Mesh(new THREE.PlaneGeometry(0.7, 0.035), decal);   // side stripe
    stripe.position.set(0.252 * s, 0.08, 0); stripe.rotation.y = s * Math.PI / 2; body.add(stripe);
  }
  // roll bar + light bar
  const bar = shadow(new THREE.Mesh(new THREE.TorusGeometry(0.2, 0.014, 8, 24, Math.PI), chrome));
  bar.position.set(0, 0.14, -0.3); body.add(bar);
  const lightBar = new THREE.Mesh(new THREE.BoxGeometry(0.3, 0.03, 0.03), black);
  lightBar.position.set(0, 0.355, 0.05); body.add(lightBar);
  const headMat = new THREE.MeshStandardMaterial({ color: 0xffffff, emissive: 0xfff4d6, emissiveIntensity: 2 });
  for (let i = -2; i <= 2; i++) {
    const l = new THREE.Mesh(new THREE.SphereGeometry(0.012, 8, 8), headMat);
    l.position.set(i * 0.055, 0.355, 0.068); body.add(l);
  }
  // front bumper, grille, headlights
  const bumper = shadow(new THREE.Mesh(new THREE.BoxGeometry(0.52, 0.06, 0.05), chrome));
  bumper.position.set(0, 0.02, 0.45); body.add(bumper);
  const grille = new THREE.Mesh(new THREE.PlaneGeometry(0.3, 0.07), black);
  grille.position.set(0, 0.11, 0.432); body.add(grille);
  for (const s of [-1, 1]) {
    const hl = new THREE.Mesh(new THREE.CircleGeometry(0.03, 16), headMat);
    hl.position.set(0.19 * s, 0.11, 0.433); body.add(hl);
  }
  // tail lights
  const tailMat = new THREE.MeshStandardMaterial({ color: 0x550000, emissive: 0xff1010, emissiveIntensity: 0.6 });
  const revMat = new THREE.MeshStandardMaterial({ color: 0x777777, emissive: 0xffffff, emissiveIntensity: 0 });
  for (const s of [-1, 1]) {
    const tl = new THREE.Mesh(new THREE.PlaneGeometry(0.07, 0.04), tailMat);
    tl.position.set(0.19 * s, 0.1, -0.432); tl.rotation.y = Math.PI; body.add(tl);
    const rl = new THREE.Mesh(new THREE.PlaneGeometry(0.03, 0.04), revMat);
    rl.position.set(0.12 * s, 0.1, -0.432); rl.rotation.y = Math.PI; body.add(rl);
  }

  // wheels (on the root so the body can pitch/roll over them)
  const tireMat = new THREE.MeshStandardMaterial({ color: 0x1b1b1b, roughness: 0.92 });
  const rimMat = new THREE.MeshStandardMaterial({ color: 0xb8bcc2, metalness: 0.9, roughness: 0.25 });
  const springMat = new THREE.MeshStandardMaterial({ color: 0xf5a623, metalness: 0.6, roughness: 0.3 });
  const wheels = [];
  for (const [x, z, front] of [[-0.32, 0.31, true], [0.32, 0.31, true], [-0.32, -0.31, false], [0.32, -0.31, false]]) {
    const pivot = new THREE.Group();
    pivot.position.set(x, 0.2, z);
    root.add(pivot);
    const tire = new THREE.Group();
    tire.rotation.order = "ZXY";
    const side = Math.sign(x);
    tire.rotation.z = Math.PI / 2;       // cylinder axis -> x
    pivot.add(tire);
    const t = shadow(new THREE.Mesh(new THREE.CylinderGeometry(0.2, 0.2, 0.17, 40), tireMat));
    tire.add(t);
    for (let i = 0; i < 18; i++) {      // chunky treads
      const a = i / 18 * Math.PI * 2;
      const lug = shadow(new THREE.Mesh(new THREE.BoxGeometry(0.05, 0.16, 0.03), tireMat));
      lug.position.set(Math.cos(a) * 0.2, 0, Math.sin(a) * 0.2);
      lug.rotation.y = -a;
      tire.add(lug);
    }
    const rim = new THREE.Mesh(new THREE.CylinderGeometry(0.11, 0.11, 0.175, 24), rimMat);
    tire.add(rim);
    for (let i = 0; i < 5; i++) {       // spokes, visible when spinning
      const sp = new THREE.Mesh(new THREE.BoxGeometry(0.02, 0.18, 0.2), rimMat);
      sp.position.y = 0.0; sp.rotation.y = i / 5 * Math.PI;
      sp.scale.set(1, 1.0, 0.95); tire.add(sp);
    }
    // spring / shock to the chassis
    const spring = new THREE.Mesh(new THREE.CylinderGeometry(0.025, 0.025, 0.2, 10), springMat);
    spring.position.set(x * 0.55, 0.32, z); spring.rotation.z = side * 0.6;
    root.add(spring);
    wheels.push({ pivot, tire: t.parent, front });
  }
  // the tire Group is rotated to lie on its side; spin it around its own axis
  for (const w of wheels) {
    const g = w.tire; const holder = new THREE.Group();
    w.pivot.remove(g); holder.add(g); w.pivot.add(holder);
    g.rotation.set(0, 0, Math.PI / 2);
    w.tire = holder;                     // holder.rotation.x = wheel spin
  }
  return { root, body, bodyY, wheels, tailMat, revMat };
}

function roundedBox(w, h, d, r) {
  const s = new THREE.Shape();
  const x = -w / 2, y = -h / 2;
  s.moveTo(x + r, y); s.lineTo(x + w - r, y); s.quadraticCurveTo(x + w, y, x + w, y + r);
  s.lineTo(x + w, y + h - r); s.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
  s.lineTo(x + r, y + h); s.quadraticCurveTo(x, y + h, x, y + h - r);
  s.lineTo(x, y + r); s.quadraticCurveTo(x, y, x + r, y);
  const g = new THREE.ExtrudeGeometry(s, { depth: d - 2 * r, bevelEnabled: true, bevelThickness: r, bevelSize: r * 0.5, bevelSegments: 3, curveSegments: 6 });
  g.translate(0, 0, -(d - 2 * r) / 2);
  return g;
}

function cone(x, z) {
  const g = new THREE.Group();
  const m = new THREE.Mesh(new THREE.ConeGeometry(0.09, 0.28, 20), new THREE.MeshStandardMaterial({ color: 0xff6a00, roughness: 0.6 }));
  m.position.y = 0.16; m.castShadow = true; g.add(m);
  const stripe = new THREE.Mesh(new THREE.CylinderGeometry(0.052, 0.065, 0.05, 20), new THREE.MeshStandardMaterial({ color: 0xffffff }));
  stripe.position.y = 0.17; g.add(stripe);
  const base = new THREE.Mesh(new THREE.BoxGeometry(0.22, 0.02, 0.22), new THREE.MeshStandardMaterial({ color: 0x222222 }));
  base.position.y = 0.01; base.receiveShadow = true; g.add(base);
  g.position.set(x, 0, z);
  return g;
}

function groundTexture() {
  const c = document.createElement("canvas"); c.width = c.height = 256;
  const g = c.getContext("2d");
  g.fillStyle = "#8d8070"; g.fillRect(0, 0, 256, 256);
  for (let i = 0; i < 5000; i++) {      // speckled dirt / concrete
    const v = 110 + Math.random() * 60 | 0;
    g.fillStyle = `rgba(${v},${v - 10},${v - 22},${Math.random() * 0.35})`;
    g.fillRect(Math.random() * 256, Math.random() * 256, 1 + Math.random() * 2, 1 + Math.random() * 2);
  }
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t;
}

function skyTexture() {
  const c = document.createElement("canvas"); c.width = 2; c.height = 256;
  const g = c.getContext("2d"), gr = g.createLinearGradient(0, 0, 0, 256);
  gr.addColorStop(0, "#5f8fc4"); gr.addColorStop(0.6, "#b9c6d3"); gr.addColorStop(1, "#d7d0c2");
  g.fillStyle = gr; g.fillRect(0, 0, 2, 256);
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t;
}

const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
