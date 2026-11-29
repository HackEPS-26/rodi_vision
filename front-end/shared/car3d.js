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
 *   car.setDamages([{ viewer: { x: 0.5, y: 0.25, z: 0.96 }, number: 1, label: "Rayada", status: "review" }]);
 *   car.dispose();
 */
import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { CSS2DObject, CSS2DRenderer } from "three/addons/renderers/CSS2DRenderer.js";

export const BODY_TYPES = ["hatchback-sports", "sedan", "sedan-sports", "suv", "suv-luxury", "van"];

// Colores de Rodi Motor Services: amarillo sobre gris antracita
export const RODI_YELLOW = "#ffc800";
export const STATUS_COLORS = {
  ok: "#2ee6a0",
  plan: "#ffe14d",
  change: "#ff8a3d",
  illegal: "#ff4d5e",
  done: "#ffffff", // foto hecha, sin estado todavía
  pending: "#6b6d73", // sin foto
};

const HOLO = new THREE.Color(RODI_YELLOW);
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
    background: radial-gradient(120% 90% at 50% 72%, #3a3c42 0%, #26282d 52%, #17181b 100%); }
  .car3d canvas { display: block; }
  .car3d-labels { position: absolute; inset: 0; pointer-events: none; }
  .car3d-tag { font: 600 11px/1.2 ui-monospace, Menlo, monospace; color: #fff; padding: 3px 7px;
    border: 1px solid currentColor; border-radius: 6px; background: rgba(22, 23, 26, .8);
    white-space: nowrap; letter-spacing: .03em; transform: translateY(-14px); backdrop-filter: blur(2px); }
  .car3d-tag b { font-weight: 800; }
  .car3d-size { font: 800 13px/1 ui-monospace, Menlo, monospace; color: #1d1f24; letter-spacing: .08em;
    padding: 6px 10px; border-radius: 8px; background: #ffc800;
    box-shadow: 0 0 22px rgba(255,200,0,.45); }
  .car3d-pin { width: 14px; height: 14px; border-radius: 50%; background: #ff4d5e; border: 2px solid #fff;
    box-shadow: 0 0 0 4px rgba(255,77,94,.35), 0 0 16px #ff4d5e; animation: car3dPulse 1.6s infinite; }
  .car3d-pin.num { width: 20px; height: 20px; background: #ffc800; border-color: #1d1f24;
    box-shadow: 0 0 0 4px rgba(255,200,0,.35), 0 0 16px #ffc800; animation-name: car3dPulseY; }
  .car3d-pin.num.review { background: #fff; border-style: dashed; }
  .car3d-pin i { display: block; font: 800 11px/16px system-ui, sans-serif; font-style: normal; color: #1d1f24; text-align: center; }
  .car3d-pin span { position: absolute; left: 18px; top: -4px; font: 600 11px/1.2 system-ui, sans-serif; color: #fff;
    background: rgba(22,23,26,.85); padding: 2px 6px; border-radius: 5px; white-space: nowrap; }
  .car3d-credit { position: absolute; right: 8px; bottom: 6px; left: 8px; text-align: right; font: 500 9px/1.25 system-ui, sans-serif;
    color: rgba(255, 255, 255, .45); pointer-events: none; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .car3d-hud { position: absolute; left: 12px; top: 10px; font: 700 10px/1.3 ui-monospace, Menlo, monospace;
    color: #ffc800; letter-spacing: .14em; text-transform: uppercase; opacity: .85; pointer-events: none; }
  .car3d-hud i { display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: #ffc800;
    margin-right: 6px; box-shadow: 0 0 8px #ffc800; animation: car3dBlink 1s infinite; }
  @keyframes car3dPulse { 50% { box-shadow: 0 0 0 9px rgba(255,77,94,0), 0 0 22px #ff4d5e; } }
  @keyframes car3dPulseY { 50% { box-shadow: 0 0 0 9px rgba(255,200,0,0), 0 0 22px #ffc800; } }
  @keyframes car3dBlink { 50% { opacity: .2; } }
  @media (prefers-reduced-motion: reduce) { .car3d-pin, .car3d-hud i { animation: none; } }`;
  document.head.appendChild(css);
}

// ------------------------------------------------------------------ material holográfico

function holoMaterial(color) {
  return new THREE.ShaderMaterial({
    transparent: true,
    depthWrite: true, // sólido: no se ve el interior a través de la carrocería
    side: THREE.DoubleSide,
    blending: THREE.NormalBlending,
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
        vec3 n = normalize(vNormal);
        if (!gl_FrontFacing) n = -n;
        vec3 v = normalize(vView);
        float fres = pow(1.0 - abs(dot(v, n)), 2.4);
        // Luz suave desde arriba-delante (en espacio de cámara) + luz de relleno
        float diff = max(dot(n, normalize(vec3(0.35, 0.75, 0.55))), 0.0);
        float shade = 0.32 + 0.68 * diff;
        float lines = smoothstep(0.9, 1.0, fract(vWorld.y * 38.0 - uTime * 0.6)) * 0.12;
        float revealed = smoothstep(uReveal - 0.02, uReveal + 0.02, vWorld.z);
        float band = (1.0 - smoothstep(0.0, 0.07, abs(vWorld.z - uReveal))) * uBand;
        vec3 base = mix(uColor, uTint, uTintAmount);
        vec3 col = base * shade + base * fres * 0.9 + vec3(1.0) * fres * 0.35 + base * lines + vec3(1.0, 0.95, 0.7) * band * 1.4;
        float alpha = mix(0.14, 0.94, revealed) + fres * 0.06 + band * 0.6;
        gl_FragColor = vec4(col, clamp(alpha, 0.0, 1.0) * uOpacity);
      }`,
  });
}

function edgeMaterial(color) {
  return new THREE.LineBasicMaterial({ color, transparent: true, opacity: 0.35, blending: THREE.AdditiveBlending, depthWrite: false });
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
  v.addColorStop(0, "rgba(255,200,0,0)");
  v.addColorStop(0.75, "rgba(255,205,40,.5)");
  v.addColorStop(1, "rgba(255,240,170,.95)");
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
  const grid = new THREE.PolarGridHelper(2.6, 24, 7, 96, 0x6a5a1e, 0x45474d);
  grid.material.transparent = true;
  grid.material.opacity = 0.55;
  scene.add(grid);
  const halo = new THREE.Mesh(
    new THREE.CircleGeometry(2.4, 64),
    new THREE.MeshBasicMaterial({ map: GLOW, color: 0xffb400, transparent: true, opacity: 0.35, depthWrite: false, blending: THREE.AdditiveBlending }),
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

  function setHud(text, overrideText) {
    if (overrideText === undefined) state.hudText = text;
    const t = overrideText || text;
    hud.innerHTML = t ? `<i></i>${String(t).replace(/</g, "&lt;")}` : "";
  }
  setHud(opts.hud);
  const credit = document.createElement("div");
  credit.className = "car3d-credit";
  root.appendChild(credit);
  function setCredit(text) {
    state.creditText = text || null;
    credit.textContent = text || "";
    credit.hidden = !text;
  }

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
    if (state.sizeTag) {
      state.sizeTag.element.remove();
      scene.remove(state.sizeTag);
      state.sizeTag = null;
    }
  }

  // edgeAngle: ángulo mínimo para dibujar una arista (más alto = menos líneas). null = sin aristas.
  function holoify(object, color, list, { skip = null, edgeAngle = 28 } = {}) {
    const meshes = [];
    object.traverse((o) => o.isMesh && !(skip && skip.has(o)) && meshes.push(o));
    for (const mesh of meshes) {
      const mat = holoMaterial(color);
      mesh.material = mat;
      list.push(mat);
      if (edgeAngle == null) continue;
      const edges = new THREE.LineSegments(new THREE.EdgesGeometry(mesh.geometry, edgeAngle), edgeMaterial(color));
      edges.raycast = () => {};
      mesh.add(edges);
      list.push(edges.material);
    }
  }

  function countFaces(object) {
    let n = 0;
    object.traverse((o) => {
      if (o.isMesh && o.geometry) n += (o.geometry.index ? o.geometry.index.count : o.geometry.attributes.position.count) / 3;
    });
    return n;
  }

  // Carga el modelo: el real del coche (url de Sketchfab) o el genérico por carrocería.
  // Mientras llega el real se ve el genérico; si el real falla, se queda el genérico.
  async function setModel({ body, url = null, credit = null } = {}) {
    const name = BODY_TYPES.includes(body) ? body : "hatchback-sports";
    state.wantBody = name;
    state.wantUrl = url || null;
    setCredit(url ? credit : null);
    if (url && state.modelKey !== url && state.modelKey !== `body:${name}`) await showModel(`body:${name}`, `${opts.modelBase}${name}.glb`, false);
    if (url) {
      setHud(state.hudText ? state.hudText : "", "Cargando modelo real…");
      const ok = await showModel(url, url, true);
      setHud(state.hudText || "");
      if (ok) return;
      setCredit(null);
    }
    await showModel(`body:${name}`, `${opts.modelBase}${name}.glb`, false);
  }

  async function showModel(key, url, custom) {
    if (state.modelKey === key && state.car) return true;
    let car;
    try {
      car = await loadModel(url);
    } catch (e) {
      console.warn("car3d: no se ha podido cargar el modelo", url, e);
      return false;
    }
    // ¿Sigue siendo el que se quiere? (puede haber cambiado mientras cargaba)
    const wanted = key === state.wantUrl || key === `body:${state.wantBody}`;
    if (state.disposed || !wanted || (state.modelKey === state.wantUrl && key !== state.wantUrl)) return false;
    clearCar();
    state.modelKey = key;

    // Normalizar: largo del coche en el eje Z, centrado, apoyado en el suelo, largo ~2,6
    const wrap = new THREE.Group();
    wrap.add(car);
    if (custom) dropStrays(car);
    let size = new THREE.Box3().setFromObject(wrap).getSize(new THREE.Vector3());
    if (custom && size.x > size.z * 1.15) car.rotation.y = Math.PI / 2; // modelos que miran hacia X
    wrap.updateMatrixWorld(true);
    const placedWheels = custom ? prepareWheels(wrap, car) : null;
    size = new THREE.Box3().setFromObject(wrap).getSize(new THREE.Vector3());
    wrap.scale.setScalar(2.6 / Math.max(size.z, size.x));
    const box2 = new THREE.Box3().setFromObject(wrap);
    const center = box2.getCenter(new THREE.Vector3());
    wrap.position.set(-center.x, -box2.min.y, -center.z);
    wrap.updateMatrixWorld(true);
    state.zMin = box2.min.z - center.z;
    state.zMax = box2.max.z - center.z;
    state.width = box2.max.x - box2.min.x;
    state.height = box2.max.y - box2.min.y;
    controls.target.set(0, state.height * 0.45, 0);

    const faces = countFaces(car);
    // Aristas solo en modelos sencillos: en los reales (densos) salen como manchas
    const edgeAngle = custom ? (faces > 20_000 ? null : 40) : 28;
    const wheelGroups = custom ? placedWheels : kenneyWheels(car);
    const wheelMeshes = new Set(Object.values(wheelGroups).flat().flatMap((o) => meshesOf(o)));

    // Carrocería holográfica (todo lo que no es rueda)
    holoify(car, HOLO, state.holo, { skip: wheelMeshes, edgeAngle });

    // Ruedas: las reales si se han encontrado; si no, una posición estimada
    for (const pos of Object.keys(WHEELS)) {
      const objs = wheelGroups[pos] || [];
      const mats = [];
      for (const o of objs) holoify(o, STATUS_COLORS.pending, mats, { edgeAngle: edgeAngle == null ? null : Math.max(edgeAngle, 35) });
      const node = new THREE.Object3D();
      if (objs.length) {
        const b = new THREE.Box3();
        objs.forEach((o) => b.expandByObject(o));
        node.position.copy(b.getCenter(new THREE.Vector3()));
      } else {
        const sx = pos.endsWith("left") ? 1 : -1, sz = pos.startsWith("front") ? 1 : -1;
        node.position.set(sx * state.width * 0.42, state.height * 0.2, sz * (state.zMax - state.zMin) * 0.32);
      }
      // Zona invisible para poder tocar la rueda aunque el modelo no la tenga separada
      const hit = new THREE.Mesh(new THREE.SphereGeometry(0.24, 12, 8), new THREE.MeshBasicMaterial({ transparent: true, opacity: 0, depthWrite: false, colorWrite: false }));
      node.add(hit);
      scene.add(node);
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
    // Lo que vive en la escena (no dentro del coche) se guarda para limpiarlo junto con el coche
    wrap.userData.extras = Object.values(state.wheels).flatMap((w) => [w.node, w.ring, w.tag, w.glow]);

    scene.add(wrap);
    state.car = wrap;
    applyColor();
    applyWheels();
    applySizeLabel(state.sizeText);
    applyDamages();
    placeWheelExtras();
    return true;
  }

  // Algunos modelos traen piezas diminutas perdidas lejos del coche: estiran la caja, el coche sale
  // pequeño y descentrado, e incluso girado 90° (parece más ancho que largo). Se quitan antes de medir.
  function dropStrays(car) {
    car.updateMatrixWorld(true);
    const all = new THREE.Box3().setFromObject(car);
    const diag = all.getSize(new THREE.Vector3()).length();
    const parts = [];
    car.traverse((o) => o.isMesh && parts.push({ o, b: new THREE.Box3().setFromObject(o) }));
    const isBig = (q) => q.b.getSize(new THREE.Vector3()).length() >= diag * 0.02;
    const main = new THREE.Box3();
    parts.filter(isBig).forEach((q) => main.union(q.b));
    if (main.isEmpty()) return;
    main.expandByScalar(main.getSize(new THREE.Vector3()).length() * 0.05);
    for (const q of parts) if (!isBig(q) && !main.intersectsBox(q.b)) q.o.parent.remove(q.o);
  }

  function meshesOf(o) {
    const out = [];
    o.traverse((m) => m.isMesh && out.push(m));
    return out;
  }

  // Modelos Kenney: las ruedas tienen nombre fijo
  function kenneyWheels(car) {
    const out = {};
    for (const [pos, nodeName] of Object.entries(WHEELS)) {
      const n = car.getObjectByName(nodeName);
      if (n) out[pos] = [n];
    }
    return out;
  }

  // Modelos reales: buscar piezas cuyo nombre (o el de su material) parezca una rueda.
  // «rim» solo como palabra suelta: si no, «trim» (embellecedores) también contaría como rueda.
  const WHEEL_RE = /wheel|tire|tyre|(^|[^a-z])rims?([^a-z]|$)|rueda|llanta|neum|reifen|felge|roue|pneu|ruota/i;
  const NOT_WHEEL_RE = /steer|volante|lenkrad|spare|repuesto|arch|well|cover|logo|badge/i;
  const TIRE_RE = /tire|tyre|neum|reifen|pneu/i;
  const isWheelName = (n) => !!n && WHEEL_RE.test(n) && !NOT_WHEEL_RE.test(n);
  const matNames = (o) => (o.isMesh ? [].concat(o.material || []).map((m) => m?.name || "") : []);
  const isTire = (o) => TIRE_RE.test(o.name || "") || matNames(o).some((n) => TIRE_RE.test(n));

  function pickWheelObjects(car) {
    const picked = [];
    car.traverse((o) => {
      if (!isWheelName(o.name) && !matNames(o).some(isWheelName)) return;
      // Quedarse con el nodo más alto de cada rueda (no sus subpiezas)
      for (let p = o.parent; p && p !== car; p = p.parent) if (picked.includes(p)) return;
      if (meshesOf(o).length) picked.push(o);
    });
    return picked;
  }

  const boxOf = (o) => new THREE.Box3().setFromObject(o);

  // Una malla con las 4 ruedas juntas (p. ej. un solo «tire» para todo el coche): partirla en 4 por cuadrante
  function splitByQuadrant(mesh, bc) {
    const g = mesh.geometry, pos = g.attributes.position, idx = g.index;
    const triCount = (idx ? idx.count : pos.count) / 3;
    const v = new THREE.Vector3(), buckets = {};
    for (let t = 0; t < triCount; t++) {
      let cx = 0, cz = 0;
      for (let k = 0; k < 3; k++) {
        v.fromBufferAttribute(pos, idx ? idx.getX(t * 3 + k) : t * 3 + k).applyMatrix4(mesh.matrixWorld);
        cx += v.x; cz += v.z;
      }
      const key = `${cz / 3 >= bc.z ? "front" : "rear"}_${cx / 3 >= bc.x ? "left" : "right"}`;
      (buckets[key] = buckets[key] || []).push(t);
    }
    const parts = [];
    for (const [key, tris] of Object.entries(buckets)) {
      // Cada trozo con solo sus vértices (si no, su caja seguiría midiendo el coche entero)
      const remap = new Map(), order = [], index = [];
      for (const t of tris) {
        for (let k = 0; k < 3; k++) {
          const i = idx ? idx.getX(t * 3 + k) : t * 3 + k;
          let j = remap.get(i);
          if (j === undefined) { j = order.length; remap.set(i, j); order.push(i); }
          index.push(j);
        }
      }
      const sub = new THREE.BufferGeometry();
      for (const [name, attr] of Object.entries(g.attributes)) {
        const Arr = (attr.isInterleavedBufferAttribute ? attr.data.array : attr.array).constructor;
        const arr = new Arr(order.length * attr.itemSize);
        order.forEach((i, n) => { for (let c = 0; c < attr.itemSize; c++) arr[n * attr.itemSize + c] = attr.getComponent(i, c); });
        sub.setAttribute(name, new THREE.BufferAttribute(arr, attr.itemSize, attr.normalized));
      }
      sub.setIndex(index);
      const part = new THREE.Mesh(sub, mesh.material);
      part.name = `${mesh.name}_${key}`;
      part.position.copy(mesh.position); part.quaternion.copy(mesh.quaternion); part.scale.copy(mesh.scale);
      mesh.parent.add(part);
      part.updateMatrixWorld(true);
      parts.push(part);
    }
    mesh.parent.remove(mesh);
    return parts;
  }

  /**
   * Ruedas de un modelo real, ya repartidas por posición: { front_left: [obj, …], … }.
   * Los modelos de Sketchfab vienen de muchas fuentes y hay que corregir varios casos:
   *  - varias llantas alternativas en el mismo sitio (catálogos de llantas de juegos): se deja una;
   *  - una sola rueda (en el centro o en una esquina) que el juego copia: se hacen las 4;
   *  - las 4 ruedas en una sola malla: se parte por cuadrantes.
   */
  function prepareWheels(wrap, car) {
    wrap.updateMatrixWorld(true);
    const picked = pickWheelObjects(car);
    if (!picked.length) return {};
    const wheelSet = new Set(picked.flatMap((o) => meshesOf(o)));
    const bodyBox = new THREE.Box3();
    car.traverse((o) => o.isMesh && !wheelSet.has(o) && bodyBox.expandByObject(o));
    if (bodyBox.isEmpty()) bodyBox.setFromObject(car);
    const bs = bodyBox.getSize(new THREE.Vector3()), bc = bodyBox.getCenter(new THREE.Vector3());

    // 1) Piezas demasiado grandes para ser una rueda: mirar dentro o partirlas
    const fits = (o) => { const z = boxOf(o).getSize(new THREE.Vector3()); return z.z <= bs.z * 0.45 && z.x <= bs.x * 0.6; };
    const expand = (o) => {
      if (fits(o)) return [o];
      if (o.isMesh) return Array.isArray(o.material) ? [] : splitByQuadrant(o, bc).filter(fits);
      return o.children.filter((c) => meshesOf(c).length).flatMap(expand);
    };
    const c = new THREE.Vector3();
    const items = picked.flatMap(expand).filter((o) => boxOf(o).getCenter(c).y <= bodyBox.min.y + bs.y * 0.6);
    if (!items.length) return {};

    // 2) Agrupar las piezas que están en el mismo sitio (una rueda = neumático + llanta + …)
    const clusters = [];
    for (const o of items) {
      const b = boxOf(o), oc = b.getCenter(new THREE.Vector3());
      const near = clusters.find((k) => Math.abs(k.c.z - oc.z) < bs.z * 0.12 && Math.abs(k.c.x - oc.x) < bs.x * 0.2 && Math.abs(k.c.y - oc.y) < bs.y * 0.2);
      if (near) { near.objs.push(o); near.box.union(b); } else clusters.push({ c: oc, objs: [o], box: b.clone() });
    }

    // 3) Llantas alternativas superpuestas (mismo tamaño en el mismo sitio): se queda la primera
    const similar = (a, b) => ["x", "y", "z"].every((k) => Math.abs(a[k] - b[k]) <= Math.max(a[k], b[k]) * 0.25);
    for (const k of clusters) {
      const kept = [];
      for (const o of k.objs) {
        const sz = boxOf(o).getSize(new THREE.Vector3()), tire = isTire(o);
        // Se quita (no basta con ocultarla: contaría al medir el coche y lo dejaría flotando)
        if (kept.some((q) => q.tire === tire && similar(q.sz, sz))) o.parent.remove(o);
        else kept.push({ o, sz, tire });
      }
      k.objs = kept.map((q) => q.o);
      k.box = new THREE.Box3();
      k.objs.forEach((o) => k.box.expandByObject(o));
      k.box.getCenter(k.c);
    }

    // 4a) Ruedas en su sitio: repartir por cuadrante
    if (clusters.length > 1) {
      const out = {};
      for (const k of clusters) {
        const pos = `${k.c.z >= bc.z ? "front" : "rear"}_${k.c.x >= bc.x ? "left" : "right"}`;
        (out[pos] = out[pos] || []).push(...k.objs);
      }
      return out;
    }

    // 4b) Una sola rueda: copiarla a las 4 posiciones
    const [k] = clusters;
    const ws = k.box.getSize(new THREE.Vector3()), wc = k.c;
    const radius = Math.max(ws.y, ws.z) / 2;
    const width = Math.min(ws.x, bs.x * 0.35);
    const L = bs.z;
    const dz = Math.abs(wc.z - bc.z), dx = Math.abs(wc.x - bc.x);
    // Si la rueda ya está en un eje se respeta su distancia; si está en el centro, la típica de un turismo
    const zFront = dz > L * 0.15 ? bc.z + dz : bodyBox.max.z - L * 0.19;
    const zRear = dz > L * 0.15 ? bc.z - dz : bodyBox.min.z + L * 0.2;
    const xOff = dx > bs.x * 0.2 ? dx : bs.x / 2 - width / 2 - bs.x * 0.02;
    // Rueda en el centro del coche: suele estar a ras de suelo; el eje queda ~0,6 radios sobre los bajos
    const axleY = dz > L * 0.15 ? wc.y : bodyBox.min.y + radius * 0.62;
    const spots = {
      front_left: new THREE.Vector3(bc.x + xOff, axleY, zFront),
      front_right: new THREE.Vector3(bc.x - xOff, axleY, zFront),
      rear_left: new THREE.Vector3(bc.x + xOff, axleY, zRear),
      rear_right: new THREE.Vector3(bc.x - xOff, axleY, zRear),
    };

    // Pivote en el centro de la rueda con todas sus piezas colgando (mantienen su posición en el mundo)
    const pivot = new THREE.Group();
    wrap.add(pivot);
    pivot.position.copy(wrap.worldToLocal(wc.clone()));
    wrap.updateMatrixWorld(true);
    k.objs.forEach((o) => pivot.attach(o));

    const out = {};
    const originallyLeft = wc.x >= bc.x;
    for (const [pos, spot] of Object.entries(spots)) {
      const w = pos === "front_left" ? pivot : pivot.clone(true);
      if (w !== pivot) wrap.add(w);
      w.position.copy(wrap.worldToLocal(spot.clone()));
      // Si la rueda original mira hacia la izquierda, girar las del lado derecho (y al revés)
      w.rotation.y = pos.endsWith("left") === originallyLeft ? 0 : Math.PI;
      out[pos] = [w];
    }
    wrap.updateMatrixWorld(true);
    return out;
  }

  function setBody(body) {
    return setModel({ body, url: state.wantUrl, credit: state.creditText });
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
      m.uniforms.uTintAmount.value = 0; // estilo Rodi: el coche siempre en amarillo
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
      // viewer: coordenadas del análisis de vídeo (N5); zone: zona con nombre; o x/y/z sueltos
      const p = dmg.viewer;
      const v = p ? [p.x || 0, p.y ?? 0.5, p.z || 0] : dmg.zone && ZONES[dmg.zone] ? ZONES[dmg.zone] : dmg.zone ? null : [dmg.x || 0, dmg.y || 0.5, dmg.z || 0];
      if (!v) continue;
      const esc = (t) => String(t).replace(/</g, "&lt;");
      const num = dmg.number != null ? `<i>${esc(dmg.number)}</i>` : "";
      const pin = makeTag(`car3d-pin${dmg.number != null ? " num" : ""}${dmg.status === "review" ? " review" : ""}`,
        num + (dmg.label ? `<span>${esc(dmg.label)}</span>` : ""));
      const zc = (state.zMax + state.zMin) / 2;
      pin.position.set(v[0] * halfX, v[1] * h, zc + v[2] * halfZ);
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
    halo.material.opacity = 0.18 + (reduceMotion ? 0 : Math.sin(t * 1.3) * 0.04);
    if (state.car) placeWheelExtras();

    controls.update();
    renderer.render(scene, camera);
    labels.render(scene, camera);
  }
  frame();

  setModel({ body: opts.body, url: opts.modelUrl, credit: opts.credit });

  return {
    setBody,
    /** Modelo real del coche: { body, url, credit }. Sin url -> genérico por carrocería. */
    setModel,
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

/** Daños del vídeo de 360° (N5) -> marcadores numerados del visor. Sin texto: el número enlaza con la lista. */
export function damagesFromReport(report, withLabels = false) {
  return ((report && report.damages) || [])
    .filter((d) => d.status !== "dismissed" && (d.viewer || d.zone))
    .map((d) => ({ viewer: d.viewer, zone: d.viewer ? undefined : d.zone, number: d.id, status: d.status, label: withLabels ? d.type_label : undefined }));
}
