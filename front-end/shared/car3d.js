/**
 * Rodi Vision · visor 3D del coche (estilo escáner holográfico).
 *
 * Lo usan la app (React), el informe del cliente y la web del taller.
 * Modelos: Kenney Car Kit (CC0) en shared/models/.
 *
 *   const car = createCarViewer(div, { modelBase: "/shared/models/", body: "sedan" });
 *   car.setWheels({ front_left: { status: "ok", label: "4,8 mm" } });
 *   car.setScanning(true);          // haz de luz recorriendo el coche
 *   car.setSizeLabel("205/55 R16"); // etiqueta flotante
 *   car.setDamages([{ zone: "front_right", label: "Rayada" }]);
 *   car.dispose();
 */
import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { CSS2DObject, CSS2DRenderer } from "three/addons/renderers/CSS2DRenderer.js";

export const BODY_TYPES = ["hatchback-sports", "sedan", "sedan-sports", "suv", "suv-luxury", "van"];

export const STATUS_COLORS = {
  ok: "#2ee6a0",
  plan: "#ffd23f",
  change: "#ff8a3d",
  illegal: "#ff4d5e",
  done: "#7fe7ff", // foto hecha, sin estado todavía
  pending: "#2b5f7a", // sin foto
};

const HOLO = new THREE.Color("#5ad1ff");
const WHEELS = {
  front_left: "wheel-front-left",
  front_right: "wheel-front-right",
  rear_left: "wheel-back-left",
  rear_right: "wheel-back-right",
};

// ------------------------------------------------------------------ estilos de las etiquetas

let cssInjected = false;
function injectCss() {
  if (cssInjected) return;
  cssInjected = true;
  const css = document.createElement("style");
  css.textContent = `
  .car3d { position: relative; width: 100%; height: 100%; overflow: hidden; touch-action: pan-y;
    background: radial-gradient(120% 90% at 50% 70%, #0d2a3a 0%, #071521 55%, #040b12 100%); }
  .car3d canvas { display: block; }
  .car3d-labels { position: absolute; inset: 0; pointer-events: none; }
  .car3d-tag { font: 600 11px/1.2 ui-monospace, Menlo, monospace; color: #dff7ff; padding: 3px 7px;
    border: 1px solid currentColor; border-radius: 6px; background: rgba(4, 16, 26, .72);
    white-space: nowrap; letter-spacing: .03em; transform: translateY(-14px); backdrop-filter: blur(2px); }
  .car3d-tag b { font-weight: 800; }
  .car3d-size { font: 800 13px/1 ui-monospace, Menlo, monospace; color: #7fe7ff; letter-spacing: .08em;
    padding: 6px 10px; border: 1px solid #7fe7ff; border-radius: 8px; background: rgba(4,16,26,.78);
    box-shadow: 0 0 18px rgba(90,209,255,.35); }
  .car3d-pin { width: 14px; height: 14px; border-radius: 50%; background: #ff4d5e; border: 2px solid #fff;
    box-shadow: 0 0 0 4px rgba(255,77,94,.35), 0 0 16px #ff4d5e; animation: car3dPulse 1.6s infinite; }
  .car3d-pin span { position: absolute; left: 18px; top: -4px; font: 600 11px/1.2 system-ui, sans-serif; color: #fff;
    background: rgba(4,16,26,.8); padding: 2px 6px; border-radius: 5px; white-space: nowrap; }
  .car3d-hud { position: absolute; left: 12px; top: 10px; font: 700 10px/1.3 ui-monospace, Menlo, monospace;
    color: #5ad1ff; letter-spacing: .14em; text-transform: uppercase; opacity: .85; pointer-events: none; }
  .car3d-hud i { display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: #5ad1ff;
    margin-right: 6px; box-shadow: 0 0 8px #5ad1ff; animation: car3dBlink 1s infinite; }
  @keyframes car3dPulse { 50% { box-shadow: 0 0 0 9px rgba(255,77,94,0), 0 0 22px #ff4d5e; } }
  @keyframes car3dBlink { 50% { opacity: .2; } }
  @media (prefers-reduced-motion: reduce) { .car3d-pin, .car3d-hud i { animation: none; } }`;
  document.head.appendChild(css);
}

// ------------------------------------------------------------------ material holográfico

function holoMaterial(color) {
  return new THREE.ShaderMaterial({
    transparent: true,
    depthWrite: false,
    side: THREE.DoubleSide,
    blending: THREE.AdditiveBlending,
    uniforms: {
      uColor: { value: new THREE.Color(color) },
      uTint: { value: new THREE.Color(color) },
      uTintAmount: { value: 0 },
      uTime: { value: 0 },
      uReveal: { value: -10 }, // lo que está por delante de esta z ya se ha escaneado
      uBand: { value: 0 }, // intensidad del brillo en la línea de escaneo
      uOpacity: { value: 1 },
    },
    vertexShader: `
      varying vec3 vNormal; varying vec3 vView; varying vec3 vWorld;
      void main() {
        vec4 world = modelMatrix * vec4(position, 1.0);
        vWorld = world.xyz;
        vec4 mv = viewMatrix * world;
        vView = -mv.xyz;
        vNormal = normalize(normalMatrix * normal);
        gl_Position = projectionMatrix * mv;
      }`,
    fragmentShader: `
      uniform vec3 uColor; uniform vec3 uTint; uniform float uTintAmount;
      uniform float uTime; uniform float uReveal; uniform float uBand; uniform float uOpacity;
      varying vec3 vNormal; varying vec3 vView; varying vec3 vWorld;
      void main() {
        float fres = pow(1.0 - abs(dot(normalize(vView), normalize(vNormal))), 2.2);
        float lines = smoothstep(0.88, 1.0, fract(vWorld.y * 38.0 - uTime * 0.6)) * 0.22;
        float revealed = smoothstep(uReveal - 0.02, uReveal + 0.02, vWorld.z);
        float band = (1.0 - smoothstep(0.0, 0.07, abs(vWorld.z - uReveal))) * uBand;
        vec3 base = mix(uColor, uTint, uTintAmount);
        vec3 col = base * (0.35 + fres * 1.4) + vec3(1.0) * fres * 0.25 + base * lines + vec3(0.7, 0.95, 1.0) * band * 1.6;
        float alpha = (0.07 + fres * 0.85 + lines) * mix(0.18, 1.0, revealed) + band * 0.9;
        gl_FragColor = vec4(col, clamp(alpha, 0.0, 1.0) * uOpacity);
      }`,
  });
}

function edgeMaterial(color) {
  return new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.55, blending: THREE.AdditiveBlending, depthWrite: false });
}

function glowTexture() {
  const c = document.createElement("canvas");
  c.width = c.height = 128;
  const g = c.getContext("2d");
  const grad = g.createRadialGradient(64, 64, 0, 64, 64, 64);
  grad.addColorStop(0, "rgba(255,255,255,1)");
  grad.addColorStop(0.35, "rgba(255,255,255,.35)");
  grad.addColorStop(1, "rgba(255,255,255,0)");
  g.fillStyle = grad;
  g.fillRect(0, 0, 128, 128);
  return new THREE.CanvasTexture(c);
}

function beamTexture() {
  // Lámina de luz: brillante abajo (donde toca el coche), se desvanece hacia arriba y a los lados
  const c = document.createElement("canvas");
  c.width = c.height = 128;
  const g = c.getContext("2d");
  const v = g.createLinearGradient(0, 0, 0, 128);
  v.addColorStop(0, "rgba(120,225,255,0)");
  v.addColorStop(0.75, "rgba(140,230,255,.55)");
  v.addColorStop(1, "rgba(200,245,255,.95)");
  g.fillStyle = v;
  g.fillRect(0, 0, 128, 128);
  g.globalCompositeOperation = "destination-in";
  const h = g.createLinearGradient(0, 0, 128, 0);
  h.addColorStop(0, "rgba(0,0,0,0)");
  h.addColorStop(0.2, "rgba(0,0,0,1)");
  h.addColorStop(0.8, "rgba(0,0,0,1)");
  h.addColorStop(1, "rgba(0,0,0,0)");
  g.fillStyle = h;
  g.fillRect(0, 0, 128, 128);
  return new THREE.CanvasTexture(c);
}

// ------------------------------------------------------------------ visor

const loader = new GLTFLoader();
let GLOW = null; // textura de halo compartida (se crea al primer visor)
const modelCache = new Map();

function loadModel(url) {
  if (!modelCache.has(url)) modelCache.set(url, loader.loadAsync(url));
  return modelCache.get(url).then((gltf) => gltf.scene.clone(true));
}

export function createCarViewer(container, options = {}) {
  injectCss();
  GLOW = GLOW || glowTexture();
  const opts = {
    modelBase: "/shared/models/",
    body: "hatchback-sports",
    color: null,
    interactive: true,
    autoRotate: true,
    hud: null, // texto de la esquina, p. ej. "ESCÁNER"
    onWheelClick: null,
    ...options,
  };

  const root = document.createElement("div");
  root.className = "car3d";
  container.appendChild(root);
  const hud = document.createElement("div");
  hud.className = "car3d-hud";
  root.appendChild(hud);

  // Renderizadores
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, powerPreference: "low-power" });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  root.appendChild(renderer.domElement);
  const labels = new CSS2DRenderer();
  labels.domElement.className = "car3d-labels";
  root.appendChild(labels.domElement);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(32, 1, 0.05, 50);
  camera.position.set(3.6, 2.1, 4.2);

  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.enablePan = false;
  controls.minDistance = 3;
  controls.maxDistance = 9;
  controls.minPolarAngle = 0.35;
  controls.maxPolarAngle = 1.45;
  controls.autoRotate = opts.autoRotate;
  controls.autoRotateSpeed = 1.1;
  controls.enabled = opts.interactive;
  controls.target.set(0, 0.45, 0);

  // Suelo: rejilla polar + halo
  const grid = new THREE.PolarGridHelper(2.6, 24, 7, 96, 0x1d6d8f, 0x123f55);
  grid.material.transparent = true;
  grid.material.opacity = 0.55;
  scene.add(grid);
  const halo = new THREE.Mesh(
    new THREE.CircleGeometry(2.4, 64),
    new THREE.MeshBasicMaterial({ map: GLOW, color: 0x1fa6d8, transparent: true, opacity: 0.35, depthWrite: false, blending: THREE.AdditiveBlending }),
  );
  halo.rotation.x = -Math.PI / 2;
  halo.position.y = 0.002;
  scene.add(halo);

  // Haz de escaneo
  const beam = new THREE.Mesh(
    new THREE.PlaneGeometry(1.7, 1),
    new THREE.MeshBasicMaterial({ map: beamTexture(), transparent: true, opacity: 0, depthWrite: false, blending: THREE.AdditiveBlending, side: THREE.DoubleSide }),
  );
  beam.position.y = 0.7;
  scene.add(beam);

  // Estado
  const state = {
    car: null,
    body: null,
    holo: [], // materiales holográficos de la carrocería
    wheels: {}, // pos -> { group, mats, ring, tag, status }
    wheelData: {},
    damages: [],
    scanning: false,
    scanT: 0,
    reveal: 10,
    zMin: -1.2,
    zMax: 1.2,
    sizeTag: null,
    color: opts.color,
    disposed: false,
    visible: true,
  };

  function setHud(text) {
    hud.innerHTML = text ? `<i></i>${text}` : "";
  }
  setHud(opts.hud);

  function makeTag(className, html) {
    const el = document.createElement("div");
    el.className = className;
    el.innerHTML = html;
    return new CSS2DObject(el);
  }

  function clearCar() {
    if (!state.car) return;
    for (const o of state.car.userData.extras || []) {
      if (o.isCSS2DObject) o.element.remove();
      if (o.geometry) o.geometry.dispose();
      if (o.material) o.material.dispose();
      scene.remove(o);
    }
    state.car.traverse((o) => {
      if (o.isCSS2DObject) o.element.remove();
      if (o.geometry) o.geometry.dispose();
      if (o.material) (Array.isArray(o.material) ? o.material : [o.material]).forEach((m) => m.dispose());
    });
    scene.remove(state.car);
    state.car = null;
    state.holo = [];
    state.wheels = {};
    state.sizeTag = null;
  }

  function holoify(object, color, list) {
    const meshes = [];
    object.traverse((o) => o.isMesh && meshes.push(o));
    for (const mesh of meshes) {
      const mat = holoMaterial(color);
      mesh.material = mat;
      list.push(mat);
      const edges = new THREE.LineSegments(new THREE.EdgesGeometry(mesh.geometry, 28), edgeMaterial(color));
      mesh.add(edges);
      list.push(edges.material);
    }
  }

  async function setBody(body) {
    const name = BODY_TYPES.includes(body) ? body : "hatchback-sports";
    if (name === state.body && state.car) return;
    state.body = name;
    let car;
    try {
      car = await loadModel(`${opts.modelBase}${name}.glb`);
    } catch (e) {
      console.warn("car3d: no se ha podido cargar el modelo", e);
      return;
    }
    if (state.disposed || state.body !== name) return;
    clearCar();

    // Normalizar: centrado en el origen, apoyado en el suelo, largo ~2,6
    const box = new THREE.Box3().setFromObject(car);
    const size = box.getSize(new THREE.Vector3());
    const scale = 2.6 / Math.max(size.z, size.x);
    car.scale.setScalar(scale);
    const box2 = new THREE.Box3().setFromObject(car);
    const center = box2.getCenter(new THREE.Vector3());
    car.position.set(-center.x, -box2.min.y, -center.z);
    state.zMin = box2.min.z - center.z;
    state.zMax = box2.max.z - center.z;
    state.height = box2.max.y - box2.min.y;
    controls.target.set(0, state.height * 0.45, 0);

    // Carrocería holográfica
    const bodyNode = car.getObjectByName("body") || car;
    holoify(bodyNode, HOLO, state.holo);
    // Rueda de repuesto del SUV: también holográfica
    const spare = car.getObjectByName("wheel-back");
    if (spare) holoify(spare, HOLO, state.holo);

    // Ruedas
    for (const [pos, nodeName] of Object.entries(WHEELS)) {
      const node = car.getObjectByName(nodeName);
      if (!node) continue;
      const mats = [];
      holoify(node, STATUS_COLORS.pending, mats);
      const ring = new THREE.Mesh(
        new THREE.RingGeometry(0.16, 0.2, 48),
        new THREE.MeshBasicMaterial({ color: STATUS_COLORS.pending, transparent: true, opacity: 0, depthWrite: false, blending: THREE.AdditiveBlending, side: THREE.DoubleSide }),
      );
      ring.rotation.x = -Math.PI / 2;
      scene.add(ring);
      const tag = makeTag("car3d-tag", "");
      tag.visible = false;
      scene.add(tag);
      const glow = new THREE.Sprite(new THREE.SpriteMaterial({ map: GLOW, color: STATUS_COLORS.pending, transparent: true, opacity: 0, depthWrite: false, depthTest: false, blending: THREE.AdditiveBlending }));
      glow.scale.setScalar(0.75);
      scene.add(glow);
      state.wheels[pos] = { node, mats, ring, tag, glow, status: "pending" };
    }
    // Las anillas, halos y etiquetas viven en la escena: guardarlas en el coche para limpiarlas juntas
    car.userData.extras = Object.values(state.wheels).flatMap((w) => [w.ring, w.tag, w.glow]);

    scene.add(car);
    state.car = car;
    applyColor();
    applyWheels();
    applySizeLabel(state.sizeText);
    applyDamages();
    placeWheelExtras();
  }

  function placeWheelExtras() {
    const p = new THREE.Vector3();
    for (const w of Object.values(state.wheels)) {
      w.node.getWorldPosition(p);
      w.ring.position.set(p.x * 1.06, 0.004, p.z);
      w.glow.position.copy(p);
      w.tag.position.set(p.x * 1.35, p.y + 0.25, p.z);
    }
  }

  function applyColor() {
    const tint = state.color ? new THREE.Color(state.color) : null;
    for (const m of state.holo) {
      if (!m.uniforms) continue;
      if (tint) m.uniforms.uTint.value.copy(tint);
      // Colores muy oscuros o muy claros apenas tiñen: el holograma manda
      m.uniforms.uTintAmount.value = tint ? 0.35 : 0;
    }
  }

  function applyWheels() {
    for (const [pos, w] of Object.entries(state.wheels)) {
      const d = state.wheelData[pos] || {};
      const status = d.status || "pending";
      const color = new THREE.Color(STATUS_COLORS[status] || STATUS_COLORS.done);
      w.status = status;
      for (const m of w.mats) {
        if (m.uniforms) {
          m.uniforms.uColor.value.copy(color);
          m.uniforms.uOpacity.value = status === "pending" ? 0.55 : 1;
        } else if (m.color) {
          m.color.copy(color);
          m.opacity = status === "pending" ? 0.3 : 0.8;
        }
      }
      w.ring.material.color.copy(color);
      w.glow.material.color.copy(color);
      w.ring.userData.on = status !== "pending";
      w.tag.visible = !!d.label;
      if (d.label) {
        w.tag.element.innerHTML = d.label;
        w.tag.element.style.color = STATUS_COLORS[status] || "#dff7ff";
      }
    }
  }

  function applySizeLabel(text) {
    state.sizeText = text;
    if (state.sizeTag) {
      state.sizeTag.element.remove();
      scene.remove(state.sizeTag);
      state.sizeTag = null;
    }
    if (!text || !state.car) return;
    state.sizeTag = makeTag("car3d-size", text);
    state.sizeTag.position.set(0, (state.height || 1) + 0.35, 0);
    scene.add(state.sizeTag);
  }

  // Daños: por zona (front, rear, left, right, front_left...) o por coordenadas {x, y, z} normalizadas -1..1
  const ZONES = {
    front: [0, 0.45, 1], rear: [0, 0.45, -1], left: [1, 0.5, 0], right: [-1, 0.5, 0],
    front_left: [0.8, 0.45, 0.75], front_right: [-0.8, 0.45, 0.75], rear_left: [0.8, 0.45, -0.75], rear_right: [-0.8, 0.45, -0.75],
    roof: [0, 1, 0], hood: [0, 0.75, 0.7], trunk: [0, 0.7, -0.85],
  };
  function applyDamages() {
    for (const d of state.damagePins || []) {
      d.element.remove();
      scene.remove(d);
    }
    state.damagePins = [];
    if (!state.car) return;
    const halfX = 0.62, halfZ = (state.zMax - state.zMin) / 2, h = state.height || 1;
    for (const dmg of state.damages) {
      const v = dmg.zone ? ZONES[dmg.zone] : [dmg.x || 0, dmg.y || 0.5, dmg.z || 0];
      if (!v) continue;
      const pin = makeTag("car3d-pin", dmg.label ? `<span>${String(dmg.label).replace(/</g, "&lt;")}</span>` : "");
      pin.position.set(v[0] * halfX, v[1] * h, v[2] * halfZ);
      scene.add(pin);
      state.damagePins.push(pin);
    }
  }

  // Interacción: tocar una rueda
  const raycaster = new THREE.Raycaster();
  const pointer = new THREE.Vector2();
  let downAt = null;
  renderer.domElement.addEventListener("pointerdown", (e) => (downAt = [e.clientX, e.clientY]));
  renderer.domElement.addEventListener("pointerup", (e) => {
    if (!opts.onWheelClick || !downAt || Math.hypot(e.clientX - downAt[0], e.clientY - downAt[1]) > 6) return;
    const r = renderer.domElement.getBoundingClientRect();
    pointer.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    raycaster.setFromCamera(pointer, camera);
    let best = null;
    for (const [pos, w] of Object.entries(state.wheels)) {
      const hit = raycaster.intersectObject(w.node, true)[0];
      if (hit && (!best || hit.distance < best.d)) best = { pos, d: hit.distance };
    }
    if (best) opts.onWheelClick(best.pos);
  });

  // Tamaño
  function resize() {
    const w = root.clientWidth || 300, h = root.clientHeight || 200;
    renderer.setSize(w, h, false);
    renderer.domElement.style.width = w + "px";
    renderer.domElement.style.height = h + "px";
    labels.setSize(w, h);
    camera.aspect = w / h;
    // En pantallas estrechas, alejar la cámara para que quepa el coche
    camera.zoom = Math.min(1, w / h / 1.2 + 0.25);
    camera.updateProjectionMatrix();
  }
  const ro = new ResizeObserver(resize);
  ro.observe(root);
  resize();

  // No renderizar si no se ve (ahorra batería)
  const io = new IntersectionObserver(([entry]) => (state.visible = entry.isIntersecting));
  io.observe(root);

  // Bucle
  const clock = new THREE.Clock();
  const reduceMotion = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  function frame() {
    if (state.disposed) return;
    requestAnimationFrame(frame);
    if (!state.visible) return;
    const dt = Math.min(clock.getDelta(), 0.05);
    const t = clock.elapsedTime;

    // Escaneo: el haz recorre el coche de delante a atrás en bucle
    const span = state.zMax - state.zMin + 0.6;
    if (state.scanning) {
      state.scanT = (state.scanT + dt / 2.2) % 1;
      state.reveal = state.zMax + 0.3 - state.scanT * span;
      beam.material.opacity = Math.min(0.6, beam.material.opacity + dt * 3);
    } else {
      beam.material.opacity = Math.max(0, beam.material.opacity - dt * 2);
    }
    if (state.scanning) beam.position.z = state.reveal;
    beam.position.y = (state.height || 1) * 0.6;
    beam.scale.y = (state.height || 1) * 1.2;

    // Mientras escanea, solo se ve nítido lo que el haz ya ha recorrido
    const revealZ = state.scanning ? state.reveal : -10;
    const band = beam.material.opacity;
    for (const m of state.holo) if (m.uniforms) {
      m.uniforms.uTime.value = t;
      m.uniforms.uReveal.value = revealZ;
      m.uniforms.uBand.value = band;
    }

    for (const w of Object.values(state.wheels)) {
      for (const m of w.mats) if (m.uniforms) {
        m.uniforms.uTime.value = t;
        m.uniforms.uReveal.value = -10;
      }
      const pulse = reduceMotion ? 1 : 0.75 + Math.sin(t * 3) * 0.25;
      w.ring.material.opacity = w.ring.userData.on ? 0.85 * pulse : 0;
      w.glow.material.opacity = w.ring.userData.on ? 0.55 * pulse : 0.08;
      w.ring.scale.setScalar(w.ring.userData.on ? 1 + (reduceMotion ? 0 : Math.sin(t * 3) * 0.08) : 1);
    }
    halo.material.opacity = 0.28 + (reduceMotion ? 0 : Math.sin(t * 1.3) * 0.06);
    if (state.car) placeWheelExtras();

    controls.update();
    renderer.render(scene, camera);
    labels.render(scene, camera);
  }
  frame();

  if (opts.body) setBody(opts.body);

  return {
    setBody,
    setColor(hex) {
      state.color = hex || null;
      applyColor();
    },
    /** wheels: { front_left: { status: "ok"|"plan"|"change"|"illegal"|"done"|"pending", label: "4,8 mm" }, ... } */
    setWheels(wheels) {
      state.wheelData = wheels || {};
      applyWheels();
    },
    setScanning(on) {
      if (on && !state.scanning) state.scanT = 0;
      state.scanning = !!on;
    },
    setSizeLabel(text) {
      applySizeLabel(text || null);
    },
    setDamages(list) {
      state.damages = list || [];
      applyDamages();
    },
    setAutoRotate(on, speed) {
      controls.autoRotate = !!on;
      if (speed) controls.autoRotateSpeed = speed;
    },
    setHud,
    dispose() {
      state.disposed = true;
      ro.disconnect();
      io.disconnect();
      clearCar();
      controls.dispose();
      renderer.dispose();
      root.remove();
    },
  };
}


// ------------------------------------------------------------------ ayudas para informes

const fmtMm = (v) => (v == null ? "—" : Number(v).toFixed(1).replace(".", ","));

/** Ruedas a partir del informe: con mm -> color de estado; con foto -> "done"; si no -> "pending". */
export function wheelsFromReport(report) {
  const out = {};
  for (const [pos, t] of Object.entries((report && report.tyres) || {})) {
    if (t.measured) out[pos] = { status: t.status || "done", label: `<b>${fmtMm(t.min_mm)}</b> mm` };
    else if (t.photo) out[pos] = { status: "done", label: "foto ✓" };
    else out[pos] = { status: "pending" };
  }
  return out;
}

/** Etiqueta de medida del informe ("205/55 R16 94W" o las dos si delante y detrás difieren). */
export function sizeFromReport(report) {
  const sizes = [...new Set(Object.values((report && report.tyres) || {}).map((t) => t.size_full).filter(Boolean))];
  return sizes.length ? sizes.join(" · ") : null;
}
