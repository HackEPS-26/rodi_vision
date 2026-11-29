import { useEffect, useRef, useState } from "react";
import { api, getApiUrl, setApiUrl } from "./api";
import Car3D from "./components/Car3D";
import { buzz, keepAwake, rememberInspection, rememberedInspection } from "./feedback";
import { lidarAvailable, scanTread } from "./lidar";
import { damagesFromReport, sizeFromReport, wheelsFromReport } from "@shared/car3d.js";

const POSITIONS = [
  { id: "front_left", label: "Delantera izquierda", short: "DI" },
  { id: "front_right", label: "Delantera derecha", short: "DD" },
  { id: "rear_right", label: "Trasera derecha", short: "TD" },
  { id: "rear_left", label: "Trasera izquierda", short: "TI" },
]; // orden de la vuelta al coche: así el mecánico no cruza de un lado a otro

const STATUS = {
  ok: { label: "Correcto", cls: "s-ok" },
  plan: { label: "Planificar", cls: "s-plan" },
  change: { label: "Cambiar", cls: "s-change" },
  illegal: { label: "Ilegal", cls: "s-illegal" },
};

const mm = (v) => (v == null ? "—" : String(Number(v).toFixed(1)).replace(".", ","));
const fdate = (d) => new Date(d).toLocaleDateString("es-ES", { day: "numeric", month: "short", year: "numeric" });
const vehicleName = (v) => (v ? [v.brand, v.model, v.year].filter(Boolean).join(" ") : "");
const tyreDone = (t) => !!(t && t.tread_photo);
const sizeOf = (insp, axle) => (insp && insp.sizes ? insp.sizes[axle] : null);
const nextWheel = (insp) => POSITIONS.find((p) => !tyreDone(insp.tyres[p.id]));

// Junta la respuesta del servidor con lo que ya tenemos sin perder cambios más recientes
// (p. ej. una consulta periódica que salió antes de subir una foto y llega después).
function mergeInspection(prev, fresh) {
  if (!prev || prev.id !== fresh.id) return fresh;
  const tyres = { ...fresh.tyres };
  for (const [pos, old] of Object.entries(prev.tyres || {})) {
    const t = { ...(tyres[pos] || {}) };
    if (!t.tread_photo && old.tread_photo) {
      t.tread_photo = old.tread_photo;
      t.tread_status = old.tread_status;
    } else if (t.tread_photo === old.tread_photo && t.tread_status === "analyzing" && old.tread_status && old.tread_status !== "analyzing") {
      // una consulta antigua no debe devolver a "midiendo" una rueda ya medida
      t.tread_status = old.tread_status;
      t.tread_mm = old.tread_mm;
      t.status = old.status;
    }
    tyres[pos] = t;
  }
  const sizes = { ...(fresh.sizes || {}) };
  for (const [axle, old] of Object.entries(prev.sizes || {})) {
    const cur = sizes[axle];
    if (!cur) continue;
    if (cur.photo !== old.photo && old.status === "analyzing") sizes[axle] = old; // foto nueva aún no reflejada
    else if (cur.photo === old.photo && cur.status === "analyzing" && old.status !== "analyzing") sizes[axle] = old;
  }
  return { ...fresh, tyres, sizes };
}

const fmtSize = (sw) => (sw && sw.width_mm ? `${sw.width_mm}/${sw.aspect_pct} R${sw.rim_in} ${sw.load_index ?? ""}${sw.speed_symbol ?? ""}`.trim() : null);

// Estado del coche 3D durante la inspección (lo comparten los 3 pasos)
function inspectionCar(insp, screen) {
  const sizes = insp.sizes || {};
  const scanning = Object.values(sizes).some((e) => e.status === "analyzing");
  const labels = [...new Set(Object.values(sizes).filter((e) => e.status === "done").map((e) => fmtSize(e.sidewall)).filter(Boolean))];
  const next = screen === "wear" ? nextWheel(insp) : null;
  const wheels = {};
  for (const p of POSITIONS) {
    const t = insp.tyres[p.id] || {};
    const axleSize = p.id.startsWith("rear") && sizes.rear ? sizes.rear : sizes.all;
    if (screen === "sizes") {
      wheels[p.id] = axleSize && axleSize.status === "done" ? { status: "done" } : { status: "pending" };
    } else if (t.tread_mm && t.status) {
      wheels[p.id] = { status: t.status, label: `<b>${mm(Math.min(...Object.values(t.tread_mm)))}</b> mm` };
    } else if (t.tread_photo) {
      wheels[p.id] = { status: "done", label: "✓" };
    } else {
      wheels[p.id] = { status: "pending", label: next && next.id === p.id ? "<b>SIGUIENTE</b>" : null };
    }
  }
  const hud = {
    sizes: scanning ? "Leyendo medida…" : "Paso 1 · Medidas",
    wear: "Paso 2 · Toca una rueda",
    video: "Paso 3 · Vuelta 360°",
  }[screen];
  return { scanning, sizeLabel: labels.join(" · ") || null, wheels, hud };
}

// ---------------------------------------------------------------- piezas comunes

function TopBar({ title, onBack, right }) {
  return (
    <header className="topbar">
      {onBack ? (
        <button className="icon-btn" onClick={onBack} aria-label="Atrás">
          ‹
        </button>
      ) : (
        <span className="brand">
          <b>RODI</b> Vision
        </span>
      )}
      {title && <span className="top-title">{title}</span>}
      <span className="top-right">{right}</span>
    </header>
  );
}

function ActionBar({ children }) {
  return <div className="actionbar">{children}</div>;
}

function Steps({ current }) {
  const steps = ["Medidas", "Desgaste", "Vuelta 360°"];
  return (
    <ol className="steps-bar">
      {steps.map((label, i) => (
        <li key={label} className={i + 1 === current ? "now" : i + 1 < current ? "past" : ""}>
          <span>{i + 1 < current ? "✓" : i + 1}</span> {label}
        </li>
      ))}
    </ol>
  );
}

function VehicleLine({ vehicle }) {
  if (!vehicle) return null;
  const extra = [vehicle.fuel, vehicle.engine].filter(Boolean).join(" · ");
  return (
    <p className="vehicle-line">
      <b>{vehicleName(vehicle) || "Vehículo"}</b>
      {extra && <span> · {extra}</span>}
    </p>
  );
}

// ---------------------------------------------------------------- App

// Medida con el LiDAR del iPhone: desactivada en la app (el código y el plugin siguen ahí).
// Para volver a mostrar «📐 Medir con LiDAR», poner true.
const LIDAR_ENABLED = false;
if (LIDAR_ENABLED) lidarAvailable(); // comprobar al arrancar (sale en el registro de la app)

export default function App() {
  // home | settings | new | vehicles | vehicle | inspection | sizes | wear | video
  // Enlaces directos (útiles para la demo): #vehicle=0343KFV o #inspection=<id>
  const link = Object.fromEntries(new URLSearchParams(window.location.hash.slice(1)));
  const [screen, setScreen] = useState(link.vehicle ? "vehicle" : link.inspection ? "inspection" : "new" in link ? "new" : "home");
  const [inspection, setInspection] = useState(null);
  const [plate, setPlate] = useState(link.vehicle || null); // vehículo seleccionado en el historial
  const [viewId, setViewId] = useState(link.inspection || null); // inspección que se está consultando
  const [justFinished, setJustFinished] = useState(false);
  const [vehicle, setVehicle] = useState(null); // carrocería y color para el 3D

  const go = (s) => {
    setScreen(s);
    window.scrollTo(0, 0);
  };

  // Mientras la IA lee alguna medida, refrescar la inspección cada 1,5 s
  const analyzing =
    !!inspection &&
    (Object.values(inspection.sizes || {}).some((e) => e.status === "analyzing") ||
      Object.values(inspection.tyres).some((t) => t.sidewall_status === "analyzing" || t.tread_status === "analyzing"));
  useEffect(() => {
    if (!analyzing || !inspection) return;
    const id = inspection.id;
    const t = setInterval(() => {
      api.inspection(id).then((fresh) => setInspection((prev) => mergeInspection(prev, fresh)), () => {});
    }, 1500);
    return () => clearInterval(t);
  }, [analyzing, inspection?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  const inFlow = !!inspection && ["sizes", "wear", "video"].includes(screen);
  // Pantalla encendida durante la inspección (se rodea el coche con el móvil en la mano)
  useEffect(() => {
    keepAwake(inFlow);
  }, [inFlow]);

  const openInspection = (id, finished = false) => {
    setViewId(id);
    setJustFinished(finished);
    go("inspection");
  };
  // step: "sizes" para corregir una inspección ya terminada (repetir la foto de la medida, etc.)
  const startWith = (insp, step) => {
    setInspection(insp);
    rememberInspection(insp); // si la app se cierra, se puede continuar desde el inicio
    setVehicle(null);
    api.lookup(insp.plate, false).then((r) => setVehicle(r.known), () => {});
    go(step || (sizeOf(insp, "all") ? "wear" : "sizes"));
  };
  const resume = async (id) => {
    try {
      const insp = await api.inspection(id);
      if (insp.status === "completed") {
        rememberInspection(null);
        openInspection(id);
      } else startWith(insp);
    } catch {
      rememberInspection(null);
    }
  };
  const car = inFlow ? inspectionCar(inspection, screen) : null;

  // El modelo 3D real se busca en segundo plano al dar de alta el coche: esperar a que llegue
  const m3 = vehicle?.model3d?.status;
  const waiting3d = !!(inFlow && vehicle && (!vehicle.model3d || m3 === "searching" || m3 === "downloading"));
  useEffect(() => {
    if (!waiting3d || !inspection) return;
    const p = inspection.plate;
    let tries = 0;
    const t = setInterval(() => {
      if (++tries > 20) return clearInterval(t); // ~50 s como máximo
      api.lookup(p, false).then((r) => r.known && setVehicle(r.known), () => {});
    }, 2500);
    return () => clearInterval(t);
  }, [waiting3d, inspection?.plate]); // eslint-disable-line react-hooks/exhaustive-deps
  if (car && (m3 === "searching" || m3 === "downloading")) car.hud = `${car.hud} · cargando modelo 3D`;

  // Barra superior según la pantalla
  const stepNo = { sizes: 1, wear: 2, video: 3 }[screen];
  const platePill = inspection && inFlow ? <span className="plate pill-plate">{inspection.plate}</span> : null;
  const bar = {
    home: { right: <button className="icon-btn" onClick={() => go("settings")} aria-label="Ajustes">⚙︎</button> },
    settings: { title: "Ajustes", onBack: () => go("home") },
    new: { title: "Nueva inspección", onBack: () => go("home") },
    vehicles: { title: "Vehículos", onBack: () => go("home") },
    vehicle: { title: plate, onBack: () => go("vehicles") },
    inspection: { title: justFinished ? "Resultado" : "Inspección", onBack: () => go(justFinished || !plate ? "home" : "vehicle") },
    sizes: { title: `Paso ${stepNo} de 3`, onBack: () => go("home"), right: platePill },
    wear: { title: `Paso ${stepNo} de 3`, onBack: () => go("sizes"), right: platePill },
    video: { title: `Paso ${stepNo} de 3`, onBack: () => go("wear"), right: platePill },
  }[screen];

  return (
    <div className="app">
      <TopBar {...bar} />
      <main className="content">
        {car && (
          <Car3D
            body={vehicle?.body_type}
            model3d={vehicle?.model3d}
            color={vehicle?.color_hex}
            wheels={car.wheels}
            scanning={car.scanning}
            sizeLabel={car.sizeLabel}
            hud={car.hud}
            rotateSpeed={screen === "video" ? 5 : 1.1}
            height={220}
            onWheelClick={screen === "wear" ? (pos) => document.getElementById(`tread-${pos}`)?.click() : null}
          />
        )}
        {car && <VehicleLine vehicle={vehicle} />}
        {screen === "home" && <Home go={go} onOpen={openInspection} onResume={resume} />}
        {screen === "settings" && <Settings />}
        {screen === "new" && <NewInspection onStart={startWith} />}
        {screen === "vehicles" && (
          <Vehicles
            onPick={(p) => {
              setPlate(p);
              go("vehicle");
            }}
          />
        )}
        {screen === "vehicle" && <Vehicle plate={plate} onOpen={openInspection} onStart={startWith} />}
        {screen === "inspection" && (
          <InspectionView id={viewId} finished={justFinished} onContinue={startWith} onNew={() => go("new")} />
        )}
        {screen === "sizes" && <SizesStep inspection={inspection} onUpdate={setInspection} onNext={() => go("wear")} />}
        {screen === "wear" && <WearStep inspection={inspection} onUpdate={setInspection} onNext={() => go("video")} onBack={() => go("sizes")} />}
        {screen === "video" && (
          <Video
            inspection={inspection}
            onDone={(insp) => {
              rememberInspection(null);
              setInspection(null);
              setPlate(insp.plate);
              buzz("ok");
              openInspection(insp.id, true);
            }}
          />
        )}
      </main>
    </div>
  );
}

// ---------------------------------------------------------------- Inicio

function Home({ go, onOpen, onResume }) {
  const [status, setStatus] = useState(null);
  const [pending, setPending] = useState([]);
  const [error, setError] = useState("");
  const current = rememberedInspection();

  useEffect(() => {
    api.status().then(setStatus, () => setError(`Sin conexión con el servidor (${getApiUrl()})`));
    api
      .vehicles()
      .then((vs) => setPending(vs.filter((v) => v.last_inspection && v.last_inspection.status !== "completed" && v.last_inspection.id !== current?.id)))
      .catch(() => {});
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="stack">
      {current && (
        <button className="resume" onClick={() => onResume(current.id)}>
          <span className="resume-icon">▶</span>
          <span>
            <small>Tienes una inspección a medias</small>
            <b>Continuar {current.plate}</b>
          </span>
        </button>
      )}

      <button className="tile primary-tile big" onClick={() => go("new")}>
        <span className="tile-icon">📷</span>
        <span>
          <b>Nueva inspección</b>
          <small>Matrícula, medidas, desgaste y vuelta de 360°</small>
        </span>
      </button>
      <button className="tile" onClick={() => go("vehicles")}>
        <span className="tile-icon">🚗</span>
        <span>
          <b>Vehículos e historial</b>
          <small>Inspecciones e informes anteriores</small>
        </span>
      </button>

      {pending.length > 0 && (
        <>
          <h2>Sin terminar</h2>
          {pending.map((v) => (
            <button key={v.plate} className="row-item" onClick={() => onOpen(v.last_inspection.id)}>
              <span className="plate">{v.plate}</span>
              <span className="row-main muted">{vehicleName(v) || fdate(v.last_inspection.created_at)}</span>
              <span className="chev">›</span>
            </button>
          ))}
        </>
      )}

      {error && (
        <p className="error">
          {error}.{" "}
          <button className="link" onClick={() => go("settings")}>
            Revisar ajustes
          </button>
        </p>
      )}
      {status && !status.vision && <p className="warn">La IA no está configurada en el servidor: las fotos se guardan pero no se leen.</p>}
    </div>
  );
}

function Settings() {
  const [url, setUrl] = useState(getApiUrl());
  const [state, setState] = useState("");

  async function test() {
    setApiUrl(url);
    setState("Probando…");
    try {
      const s = await api.ping();
      setState(`✅ Conectado · IA ${s.vision ? "activa" : "no configurada"} · Matrículas ${s.plate_lookup || "no configurado"}`);
      buzz("ok");
    } catch (e) {
      setState("❌ " + e.message);
      buzz("error");
    }
  }

  return (
    <div className="stack">
      <label className="field">
        Servidor
        <input id="api-url" className="input" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://xxxx.trycloudflare.com" autoCapitalize="off" />
      </label>
      <p className="muted">La URL del túnel de Cloudflare (HTTPS) o la IP del portátil en la misma Wi-Fi, por ejemplo http://192.168.1.20:8000.</p>
      {state && <p>{state}</p>}
      <ActionBar>
        <button className="btn primary" onClick={test}>
          Guardar y probar
        </button>
      </ActionBar>
    </div>
  );
}

// ---------------------------------------------------------------- Nueva inspección

function NewInspection({ onStart }) {
  const [plate, setPlate] = useState("");
  const [busy, setBusy] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [error, setError] = useState("");
  const [info, setInfo] = useState(null); // respuesta de /api/lookup
  const [recent, setRecent] = useState([]);
  const clean = plate.replace(/[\s-]/g, "");
  // Matrícula completa: actual (1234 BCD) o provincial antigua (L 1234 AB)
  const complete = /^\d{4}[A-Z]{3}$/.test(clean) || /^[A-Z]{1,2}\d{4}[A-Z]{1,2}$/.test(clean);

  useEffect(() => {
    api.vehicles().then((vs) => setRecent(vs.slice(0, 6)), () => {});
  }, []);

  useEffect(() => {
    if (clean.length < 4) return;
    const t = setTimeout(() => {
      api.lookup(clean, complete).then(setInfo, () => setInfo(null));
    }, complete ? 300 : 900); // matrícula completa: consultar casi al instante; si no, esperar a que termine de escribir
    return () => clearTimeout(t);
  }, [clean, complete]);

  const fresh = info && info.plate === clean ? info : null; // respuesta para la matrícula escrita
  const known = fresh ? fresh.known : null;
  const external = fresh ? fresh.external : null;
  const searchingData = complete && !fresh; // aún no ha llegado la respuesta

  async function scan(file) {
    setScanning(true);
    setError("");
    try {
      const r = await api.readPlate(file);
      setPlate(r.plate);
      buzz("ok");
    } catch (e) {
      setError(e.message.replace(/^Error \d+: /, ""));
      buzz("error");
    } finally {
      setScanning(false);
    }
  }

  async function start(p = clean) {
    if (!p) return setError("Escribe o escanea la matrícula");
    setBusy(true);
    setError("");
    try {
      buzz("tap");
      onStart(await api.createInspection(p));
    } catch (err) {
      setError(`No se puede conectar con el servidor (${getApiUrl()}). ${err.message}`);
      buzz("error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <label className={`scan-btn ${scanning ? "busy" : ""}`} htmlFor="plate-photo">
        <span className="scan-icon">{scanning ? <span className="spinner" /> : "📷"}</span>
        <span>
          <b>{scanning ? "Leyendo matrícula…" : "Escanear matrícula"}</b>
          <small>Haz una foto a la placa del coche</small>
        </span>
        <FileInput id="plate-photo" disabled={scanning} onFile={scan} />
      </label>
      {!scanning && <GalleryButton id="plate-gallery" onFile={scan}>🖼 Elegir una foto de la matrícula</GalleryButton>}

      <div className="or">o escríbela</div>
      <input
        id="plate"
        className="input plate-input"
        value={plate}
        onChange={(e) => setPlate(e.target.value.toUpperCase())}
        placeholder="1234 BCD"
        autoCapitalize="characters"
        autoComplete="off"
        enterKeyHint="go"
        onKeyDown={(e) => e.key === "Enter" && start()}
      />

      {clean.length >= 4 && (
        <p className="vehicle-hint">
          {known ? (
            <>
              <b>{vehicleName(known) || "Vehículo registrado"}</b>
              {known.customer && ` · ${known.customer}`} · {known.inspections_count} inspecciones anteriores
            </>
          ) : external ? (
            <>
              <b>{vehicleName(external)}</b>
              {external.fuel && ` · ${external.fuel}`} · Vehículo nuevo
            </>
          ) : searchingData ? (
            <span className="searching">
              <span className="spinner inline" /> Buscando datos del vehículo…
            </span>
          ) : complete ? (
            <>
              Vehículo nuevo: se dará de alta al empezar
              {fresh?.error && <small className="block">Sin datos de la matrícula ({fresh.error})</small>}
            </>
          ) : (
            "Escribe la matrícula completa"
          )}
        </p>
      )}
      {error && <p className="error">{error}</p>}

      {!clean && recent.length > 0 && (
        <>
          <h2>Recientes</h2>
          <div className="recent">
            {recent.map((v) => (
              <button key={v.plate} className="recent-item" onClick={() => setPlate(v.plate)}>
                <span className="plate">{v.plate}</span>
                <small>{[v.brand, v.model].filter(Boolean).join(" ") || "—"}</small>
              </button>
            ))}
          </div>
        </>
      )}

      <ActionBar>
        <button className="btn primary" onClick={() => start()} disabled={busy || !clean}>
          {busy ? "Creando…" : "Empezar inspección"}
        </button>
      </ActionBar>
    </div>
  );
}

// ---------------------------------------------------------------- Historial

function Vehicles({ onPick }) {
  const [q, setQ] = useState("");
  const [list, setList] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    const t = setTimeout(() => {
      api.vehicles(q).then(
        (v) => {
          setList(v);
          setError("");
        },
        (e) => setError(e.message),
      );
    }, 250);
    return () => clearTimeout(t);
  }, [q]);

  return (
    <div className="stack">
      <input id="search" className="input" type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Buscar matrícula, marca o cliente" autoComplete="off" />
      {error && <p className="error">{error}</p>}
      {list && list.length === 0 && <p className="muted">{q ? "Ningún vehículo coincide." : "Todavía no hay vehículos."}</p>}
      <div className="list">
        {(list || []).map((v) => {
          const li = v.last_inspection;
          const st = li && STATUS[li.report_status];
          return (
            <button key={v.plate} className="row-item" onClick={() => onPick(v.plate)}>
              <i className={`dot ${st ? st.cls : "s-none"}`} />
              <span className="row-main">
                <span className="plate">{v.plate}</span>
                <small className="muted">
                  {vehicleName(v) || "Sin marca/modelo"}
                  {v.customer && ` · ${v.customer}`}
                </small>
              </span>
              <small className="muted">{li ? fdate(li.created_at) : "—"}</small>
              <span className="chev">›</span>
            </button>
          );
        })}
      </div>
    </div>
  );
}

function Vehicle({ plate, onOpen, onStart }) {
  const [v, setV] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [lastReport, setLastReport] = useState(null);

  useEffect(() => {
    api.vehicle(plate).then(
      (vehicle) => {
        setV(vehicle);
        if (vehicle.last_inspection) api.report(vehicle.last_inspection.id).then(setLastReport, () => {});
      },
      (e) => setError(e.message),
    );
  }, [plate]);

  async function newInspection() {
    setBusy(true);
    try {
      buzz("tap");
      onStart(await api.createInspection(plate));
    } catch (e) {
      setError(e.message);
      setBusy(false);
    }
  }

  if (error) return <p className="error">{error}</p>;
  if (!v) return <p className="muted">Cargando…</p>;
  const details = [v.fuel, v.engine, v.env_label && `Etiqueta ${v.env_label}`, v.color].filter(Boolean).join(" · ");

  return (
    <div className="stack">
      <Car3D
        body={v.body_type}
        model3d={v.model3d}
        color={v.color_hex}
        wheels={wheelsFromReport(lastReport)}
        sizeLabel={sizeFromReport(lastReport)}
        hud={v.last_inspection ? `Último estado · ${fdate(v.last_inspection.created_at)}` : "Sin inspecciones"}
        height={210}
      />
      <div className="vehicle-card">
        <h1>{vehicleName(v) || "Vehículo"}</h1>
        {details && <p className="muted">{details}</p>}
        {(v.customer || v.phone) && <p className="muted">{[v.customer, v.phone].filter(Boolean).join(" · ")}</p>}
        {v.last_inspection && (
          <p className={`last ${STATUS[v.last_inspection.report_status]?.cls || "s-none"}`}>
            <i className="dot" /> {v.last_inspection.headline}
          </p>
        )}
      </div>
      <h2>Historial ({v.inspections_count})</h2>
      {v.inspections.length === 0 && <p className="muted">Todavía no tiene inspecciones.</p>}
      <div className="list">
        {v.inspections.map((i) => {
          const st = STATUS[i.report_status];
          return (
            <button key={i.id} className="row-item" onClick={() => onOpen(i.id)}>
              <i className={`dot ${st ? st.cls : "s-none"}`} />
              <span className="row-main">
                <span>
                  <b>{fdate(i.created_at)}</b>
                  {i.status !== "completed" && <span className="tag">Sin terminar</span>}
                </span>
                <small className="muted">{i.headline}</small>
              </span>
              <span className="chev">›</span>
            </button>
          );
        })}
      </div>
      <ActionBar>
        <button className="btn primary" onClick={newInspection} disabled={busy}>
          {busy ? "Creando…" : "Nueva inspección"}
        </button>
      </ActionBar>
    </div>
  );
}

function InspectionView({ id, finished: justFinished, onContinue, onNew }) {
  const [insp, setInsp] = useState(null);
  const [report, setReport] = useState(null);
  const [error, setError] = useState("");
  const [showQr, setShowQr] = useState(false);

  const reload = () =>
    Promise.all([api.inspection(id), api.report(id)]).then(
      ([i, r]) => {
        setInsp(i);
        setReport(r);
      },
      (e) => setError(e.message),
    );
  useEffect(() => {
    reload();
  }, [id]); // eslint-disable-line react-hooks/exhaustive-deps

  // Mientras la IA termina sus análisis (medida, desgaste, vídeo) refrescar cada 3 s.
  // El informe no se enseña hasta que todo está listo.
  const videoBusy = insp?.video_analysis?.status === "analyzing";
  const proc = insp?.processing;
  const busy = !!proc && !proc.ready;
  useEffect(() => {
    if (!busy) return;
    const t = setInterval(() => {
      Promise.all([api.inspection(id), api.report(id)]).then(([i, r]) => {
        setInsp(i);
        setReport(r);
        if (i.processing?.ready) buzz("ok");
      }, () => {});
    }, 3000);
    return () => clearInterval(t);
  }, [busy, id]);

  if (error) return <p className="error">{error}</p>;
  if (!insp || !report) return <p className="muted">Cargando…</p>;
  const finished = insp.status === "completed";

  if (busy && finished) {
    return (
      <div className="stack">
        <ProcessingPanel proc={proc} plate={insp.plate} />
        <Car3D
          body={report.vehicle?.body_type}
          model3d={report.vehicle?.model3d}
          color={report.vehicle?.color_hex}
          wheels={wheelsFromReport(report)}
          sizeLabel={sizeFromReport(report)}
          scanning
          hud={`${insp.plate} · preparando informe`}
          height={220}
        />
        <ActionBar>
          <div className="two">
            <button className="btn outline" onClick={() => onContinue(insp, "sizes")}>
              ✎ Corregir fotos
            </button>
            <button className="btn primary" onClick={onNew}>
              Otra inspección
            </button>
          </div>
        </ActionBar>
      </div>
    );
  }

  return (
    <div className="stack">
      {justFinished && (
        <div className="done-banner">
          <span className="big-check">✓</span>
          <div>
            <b>Inspección terminada</b>
            <small>
              {insp.plate} · {new Date(insp.created_at).toLocaleTimeString("es-ES", { hour: "2-digit", minute: "2-digit" })}
            </small>
          </div>
        </div>
      )}
      {!justFinished && (
        <p className="muted">
          <span className="plate">{insp.plate}</span> · {fdate(insp.created_at)} {!finished && <span className="tag">Sin terminar</span>}
        </p>
      )}
      <div className={`verdict v-${report.status || "none"}`}>
        <small>{report.status_label}</small>
        <b>{report.headline}</b>
        {report.extra.map((x) => (
          <span key={x}>{x}</span>
        ))}
      </div>
      <Car3D
        body={report.vehicle?.body_type}
        model3d={report.vehicle?.model3d}
        color={report.vehicle?.color_hex}
        wheels={wheelsFromReport(report)}
        sizeLabel={sizeFromReport(report)}
        damages={damagesFromReport(report)}
        scanning={videoBusy}
        hud={videoBusy ? `${insp.plate} · buscando daños` : insp.plate}
        height={220}
      />
      <div className="two">
        <button className="btn dark" onClick={() => setShowQr(true)}>
          📱 Enseñar al cliente
        </button>
        <a className="btn outline" href={report.url} target="_blank" rel="noreferrer">
          Abrir informe
        </a>
      </div>

      <DamagesPanel insp={insp} onChange={(i) => (setInsp(i), api.report(id).then(setReport, () => {}))} />

      {showQr && (
        <button className="qr-full" onClick={() => setShowQr(false)} aria-label="Cerrar">
          <span className="qr-plate plate">{insp.plate}</span>
          <img src={api.qrUrl(insp.id)} alt="Código QR del informe" />
          <b>Escanea con la cámara para ver tu informe</b>
          <small>Toca la pantalla para cerrar</small>
        </button>
      )}

      <ActionBar>
        {finished ? (
          <div className="two">
            <button className="btn outline" onClick={() => onContinue(insp, "sizes")}>
              ✎ Corregir fotos
            </button>
            <button className="btn primary" onClick={onNew}>
              Nueva inspección
            </button>
          </div>
        ) : (
          <button className="btn primary" onClick={() => onContinue(insp)}>
            Continuar inspección
          </button>
        )}
      </ActionBar>
    </div>
  );
}

// Barra de progreso: el informe espera a que terminen todos los análisis de la IA
function ProcessingPanel({ proc, plate }) {
  const pct = proc.total ? Math.round((100 * proc.done) / proc.total) : 0;
  return (
    <section className="card processing">
      <div className="proc-head">
        <span className="spinner" />
        <div>
          <b>Preparando el informe…</b>
          <small>
            {plate} · {proc.done} de {proc.total} análisis listos. El informe aparecerá aquí solo cuando la IA termine.
          </small>
        </div>
      </div>
      <div className="proc-bar" role="progressbar" aria-valuenow={pct} aria-valuemin="0" aria-valuemax="100">
        <span style={{ width: `${Math.max(4, pct)}%` }} />
      </div>
      <ul className="proc-list">
        {proc.tasks.map((t) => (
          <li key={t.key} className={`pt-${t.status}`}>
            <i>{t.status === "pending" ? "" : t.status === "error" ? "!" : "✓"}</i>
            {t.label}
            <small>{t.status === "pending" ? "analizando…" : t.status === "error" ? "con error (se puede repetir)" : "listo"}</small>
          </li>
        ))}
      </ul>
    </section>
  );
}

// ---------------------------------------------------------------- N5: daños del vídeo

const ZONE_SHORT = {
  frontal: "frontal", trasera: "trasera", lateral_izquierdo: "lateral izq.", lateral_derecho: "lateral der.",
  tres_cuartos_delantero_izquierdo: "del. izq.", tres_cuartos_delantero_derecho: "del. der.",
  tres_cuartos_trasero_izquierdo: "tras. izq.", tres_cuartos_trasero_derecho: "tras. der.",
};
const COVER_ORDER = [
  "frontal", "tres_cuartos_delantero_derecho", "lateral_derecho", "tres_cuartos_trasero_derecho",
  "trasera", "tres_cuartos_trasero_izquierdo", "lateral_izquierdo", "tres_cuartos_delantero_izquierdo",
];

function DamagesPanel({ insp, onChange }) {
  const va = insp.video_analysis;
  const [busy, setBusy] = useState(null);
  const [zoom, setZoom] = useState(null);
  const [showDiscarded, setShowDiscarded] = useState(false);
  if (!insp.video) return null;

  const act = async (key, fn) => {
    setBusy(key);
    try {
      onChange(await fn());
      buzz("ok");
    } catch {
      buzz("error");
    } finally {
      setBusy(null);
    }
  };
  const retry = () => act("retry", () => api.reanalyzeVideo(insp.id));
  const damages = insp.damages || [];
  const visible = damages.filter((d) => d.status !== "dismissed");
  const dismissed = damages.filter((d) => d.status === "dismissed");
  const toReview = visible.filter((d) => d.status === "review").length;

  return (
    <section className="card damages">
      <h2>
        Carrocería <small>· vuelta 360°</small>
      </h2>

      {(!va || va.status === "analyzing") && (
        <div className="dmg-busy">
          <span className="spinner" />
          <div>
            <b>{va?.provider === "terminal" ? "Claude está revisando el vídeo en el Mac…" : "Buscando daños en el vídeo…"}</b>
            <small>
              {va?.provider === "terminal"
                ? "Revisa cada fotograma completo y ampliado, como un perito. Tarda unos minutos: puedes seguir trabajando, el resultado aparece aquí solo."
                : "La IA revisa cada fotograma y confirma cada daño con una segunda opinión. Puedes seguir trabajando: el resultado aparece aquí solo."}
            </small>
          </div>
        </div>
      )}

      {va && (va.status === "error" || va.status === "unavailable") && (
        <div className="dmg-error">
          <p className="error">{va.error || "No se ha podido analizar el vídeo"}</p>
          {va.status === "error" && (
            <button className="btn retry" onClick={retry} disabled={busy === "retry"}>
              {busy === "retry" ? "Lanzando…" : "↻ Volver a analizar"}
            </button>
          )}
        </div>
      )}

      {va && va.status === "done" && (
        <>
          <div className={`dmg-summary ${visible.length ? "has" : "none"}`}>
            <b>{visible.length ? `${visible.length} daño${visible.length > 1 ? "s" : ""} a la entrada` : "Sin daños visibles"}</b>
            <small>
              {toReview ? `${toReview} pendiente${toReview > 1 ? "s" : ""} de verificar · ` : ""}
              {va.frames_analyzed} fotogramas · {Math.round(va.duration_s)} s
            </small>
          </div>

          <div className="coverage" aria-label={`Cobertura ${va.coverage_pct}%`}>
            {COVER_ORDER.map((z) => (
              <span key={z} className={va.zones_covered.includes(z) ? "on" : ""} title={ZONE_SHORT[z]} />
            ))}
            <small>
              Cobertura {va.coverage_pct}%
              {va.zones_missing.length ? ` · sin ver: ${va.zones_missing.map((z) => ZONE_SHORT[z]).join(", ")}` : ""}
            </small>
          </div>

          {va.key_frames?.length > 0 && (
            <div className="kf-strip" aria-label="Fotos de la vuelta">
              {va.key_frames.map((k) => (
                <button key={k.zone} onClick={() => setZoom({ photo: k.photo, type_label: k.zone_label, part: k.damages.length ? `daños nº ${k.damages.join(", ")}` : "sin daños" })}>
                  <img src={getApiUrl() + k.photo} alt="" loading="lazy" />
                  <small>
                    {k.zone_label}
                    {k.damages.length > 0 && <b> · {k.damages.length}</b>}
                  </small>
                </button>
              ))}
            </div>
          )}

          {va.plate_read && (
            <p className={`plate-check ${va.plate_match === false ? "bad" : "good"}`}>
              {va.plate_match === false ? "⚠︎" : "✓"} Matrícula en el vídeo: <span className="plate">{va.plate_read}</span>
              {va.plate_match === false && " · no coincide con la inspección"}
            </p>
          )}

          <ul className="dmg-list">
            {visible.map((d) => (
              <li key={d.id} className={`dmg st-${d.status}`}>
                <button className="dmg-photo" onClick={() => setZoom(d)} aria-label={`Ver foto del daño ${d.id}`}>
                  <img src={getApiUrl() + (d.photo_detail || d.photo)} alt="" loading="lazy" />
                  <i>{d.id}</i>
                </button>
                <div className="dmg-info">
                  <b>
                    {d.type_label} · {d.part || d.zone_label}
                  </b>
                  <small>{d.note}</small>
                  <span className={`tag ${d.status === "review" ? "warn" : ""}`}>
                    {d.status === "review" ? "Pendiente de verificar" : d.reviewed ? "Confirmado por el taller" : "Confirmado"}
                    {d.probability != null && ` · ${Math.round(d.probability * 100)}%`}
                  </span>
                  <div className="dmg-actions">
                    {d.status !== "confirmed" && (
                      <button className="btn small ok" disabled={!!busy} onClick={() => act(d.id, () => api.reviewDamage(insp.id, d.id, "confirmed"))}>
                        ✓ Es un daño
                      </button>
                    )}
                    <button className="btn small ghost" disabled={!!busy} onClick={() => act(d.id, () => api.reviewDamage(insp.id, d.id, "dismissed"))}>
                      ✕ No es un daño
                    </button>
                  </div>
                </div>
              </li>
            ))}
          </ul>

          {dismissed.length > 0 && (
            <details className="dmg-dismissed">
              <summary>Descartados por el taller ({dismissed.length})</summary>
              {dismissed.map((d) => (
                <p key={d.id}>
                  {d.id} · {d.type_label} · {d.part}{" "}
                  <button className="link" onClick={() => act(d.id, () => api.reviewDamage(insp.id, d.id, d.ai_status))}>
                    Recuperar
                  </button>
                </p>
              ))}
            </details>
          )}

          {(va.warnings || []).filter((w) => !w.startsWith("Zonas sin ver")).map((w) => (
            <p key={w} className="muted small">
              ⚠︎ {w}
            </p>
          ))}

          {va.discarded?.length > 0 && (
            <button className="link small" onClick={() => setShowDiscarded(!showDiscarded)}>
              {showDiscarded ? "Ocultar" : "Ver"} lo que la IA ha descartado ({va.discarded.length})
            </button>
          )}
          {showDiscarded && (
            <ul className="dmg-discarded">
              {va.discarded.map((x, i) => (
                <li key={i}>
                  {x.photo && <img src={getApiUrl() + x.photo} alt="" loading="lazy" onClick={() => setZoom({ photo: x.photo, type_label: x.type_label, part: x.part, note: x.reason })} />}
                  <small>
                    <b>{x.part}</b> · {x.reason}
                  </small>
                </li>
              ))}
            </ul>
          )}

          <button className="link small" onClick={retry} disabled={busy === "retry"}>
            ↻ Volver a analizar el vídeo
          </button>
        </>
      )}

      {zoom && (
        <button className="qr-full photo-full" onClick={() => setZoom(null)} aria-label="Cerrar">
          <img src={getApiUrl() + zoom.photo} alt="" />
          <b>
            {zoom.id ? `${zoom.id} · ` : ""}
            {zoom.type_label} · {zoom.part}
          </b>
          {zoom.note && <small>{zoom.note}</small>}
        </button>
      )}
    </section>
  );
}

// ---------------------------------------------------------------- fotos

// Selector de archivo oculto. camera=true abre directamente la cámara; false deja elegir de la galería.
function FileInput({ id, accept = "image/*", camera = true, disabled, onFile }) {
  return (
    <input
      id={id}
      type="file"
      accept={accept}
      capture={camera ? "environment" : undefined}
      hidden
      disabled={disabled}
      onChange={(e) => {
        const f = e.target.files[0];
        e.target.value = "";
        if (f) onFile(f);
      }}
    />
  );
}

function GalleryButton({ id, accept = "image/*", disabled, onFile, children = "🖼 Subir de la galería" }) {
  return (
    <label className={`gallery-btn ${disabled ? "disabled" : ""}`} htmlFor={id}>
      {children}
      <FileInput id={id} accept={accept} camera={false} disabled={disabled} onFile={onFile} />
    </label>
  );
}

// uploading: solo mientras se sube la foto se bloquea el botón; mientras la IA analiza se puede repetir
// (si un análisis se queda colgado, el mecánico no se queda atrapado)
function PhotoSlot({ id, label, hint, url, busy, uploading = false, busyText = "Leyendo con IA…", next = false, failed = false, onRetry, onFile }) {
  return (
    <div className="slot" id={`${id}-slot`}>
      <label className={`photo ${url ? "has" : ""} ${busy ? "busy" : ""} ${next ? "next" : ""} ${failed ? "failed" : ""}`} htmlFor={id}>
        {url ? <img src={getApiUrl() + url} alt={label} /> : <span className="photo-icon">📷</span>}
        <span className="photo-text">
          <b>{label}</b>
          <small>{busy ? busyText + (uploading ? "" : " · toca para repetir") : failed ? "No se ha enviado" : url ? "Toca para repetir la foto" : hint}</small>
        </span>
        {next && !busy && !url && <span className="badge">SIGUIENTE</span>}
        {url && !busy && <span className="ok-mark">✓</span>}
        {busy && <span className="spinner" />}
        <FileInput id={id} disabled={uploading} onFile={onFile} />
      </label>
      {!uploading && <GalleryButton id={`${id}-gallery`} onFile={onFile} />}
      {failed && (
        <button className="btn retry" onClick={onRetry}>
          ↻ Reintentar envío
        </button>
      )}
    </div>
  );
}

// Sube fotos guardando la última que falló para poder reintentar sin repetirla
function useUploads(send) {
  const [uploading, setUploading] = useState({});
  const failed = useRef({});
  const [, force] = useState(0);
  async function upload(key, file) {
    setUploading((u) => ({ ...u, [key]: true }));
    try {
      await send(key, file);
      delete failed.current[key];
      buzz("ok");
      return true;
    } catch {
      failed.current[key] = file;
      buzz("error");
      return false;
    } finally {
      setUploading((u) => ({ ...u, [key]: false }));
      force((n) => n + 1);
    }
  }
  return {
    uploading,
    busyAny: Object.values(uploading).some(Boolean),
    isFailed: (key) => !!failed.current[key],
    upload,
    retry: (key) => failed.current[key] && upload(key, failed.current[key]),
  };
}

// ---------------------------------------------------------------- Paso 1: medidas

function DotInput({ onSave }) {
  const [dot, setDot] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function save() {
    setBusy(true);
    setError("");
    try {
      await onSave(dot);
      buzz("ok");
    } catch (e) {
      setError(e.message.replace(/^Error \d+: /, ""));
      buzz("error");
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="dot-input">
      <label htmlFor="dot-manual">Escríbela mirando el neumático (las 4 cifras del óvalo DOT):</label>
      <div className="dot-row">
        <input
          id="dot-manual"
          className="input dot-field"
          inputMode="numeric"
          maxLength={4}
          placeholder="4921"
          value={dot}
          onChange={(e) => setDot(e.target.value.replace(/\D/g, "").slice(0, 4))}
        />
        <button className="btn dark" onClick={save} disabled={busy || dot.length !== 4}>
          {busy ? "…" : "Guardar"}
        </button>
      </div>
      {error && <span className="error">{error}</span>}
    </div>
  );
}

function SizeResult({ entry, onRetry, onDot }) {
  if (!entry || entry.status === "analyzing") return null;
  const sw = entry.sidewall;
  if (entry.status === "done" && sw && sw.valid) {
    return (
      <div className="result">
        {(sw.brand || sw.tyre_model) && (
          <span className="tyre-name">
            {sw.brand && <b>{sw.brand}</b>} {sw.tyre_model}
          </span>
        )}
        <b className="size-big">
          {sw.width_mm}/{sw.aspect_pct} R{sw.rim_in} {sw.load_index}
          {sw.speed_symbol}
        </b>
        <span>
          {sw.load_kg} kg · {sw.speed_kmh} km/h
          {sw.dot_year ? ` · fabricado ${sw.dot_week}/${sw.dot_year} (${sw.age_years} años)` : ""}
        </span>
        {!sw.dot_year && (
          <>
            <span className="dot-warn">
              {sw.dot_status === "doubtful" ? "⚠ La fecha DOT no se lee clara." : "No se ha leído la fecha DOT (suele estar solo en un lado del neumático)."}
            </span>
            <DotInput onSave={onDot} />
          </>
        )}
        {sw.dot_status === "manual" && <span className="dot-warn">Fecha DOT escrita a mano.</span>}
        {sw.dot_status === "single" && <span className="dot-warn">Fecha DOT leída una sola vez: compruébala.</span>}
      </div>
    );
  }
  return (
    <div className="result bad">
      <span>⚠ {entry.error || "No se ha podido leer la medida"}</span>
      <button className="btn retry" onClick={onRetry}>
        ↻ Volver a leer
      </button>
    </div>
  );
}

function SizesStep({ inspection, onUpdate, onNext }) {
  const all = sizeOf(inspection, "all");
  const rear = sizeOf(inspection, "rear");
  const [separate, setSeparate] = useState(!!rear);
  const [error, setError] = useState("");
  const up = useUploads(async (axle, file) => {
    const fresh = await api.uploadSize(inspection.id, axle, file);
    onUpdate((prev) => mergeInspection(prev, fresh));
  });

  async function retryRead(axle) {
    setError("");
    try {
      const fresh = await api.reanalyzeSize(inspection.id, axle);
      onUpdate((prev) => mergeInspection(prev, fresh));
    } catch (e) {
      setError(e.message);
    }
  }

  async function toggleSeparate(checked) {
    setSeparate(checked);
    if (!checked && rear) {
      try {
        onUpdate(await api.deleteSize(inspection.id, "rear"));
      } catch (e) {
        setError(e.message);
      }
    }
  }

  const slot = (axle, entry, label) => (
    <>
      <PhotoSlot
        id={`size-${axle}`}
        label={label}
        hint="Flanco con la medida y el DOT · con flash"
        url={entry?.photo}
        busy={up.uploading[axle] || entry?.status === "analyzing"}
        uploading={!!up.uploading[axle]}
        busyText={up.uploading[axle] ? "Subiendo…" : "Leyendo con IA…"}
        next={!entry}
        failed={up.isFailed(axle)}
        onRetry={() => up.retry(axle)}
        onFile={(f) => up.upload(axle, f)}
      />
      <SizeResult
        entry={entry}
        onRetry={() => retryRead(axle)}
        onDot={async (dot) => {
          const fresh = await api.setDot(inspection.id, axle, dot);
          onUpdate((prev) => mergeInspection(prev, fresh));
        }}
      />
    </>
  );

  return (
    <div className="stack">
      <Steps current={1} />
      <h1>Medida del neumático</h1>
      <p className="muted">Una foto del flanco de cualquier rueda. Vale para las 4.</p>
      {slot("all", all, separate ? "Medida delanteras" : "Foto del flanco")}
      <label className="check">
        <input id="separate" type="checkbox" checked={separate} onChange={(e) => toggleSeparate(e.target.checked)} />
        Las traseras llevan otra medida
      </label>
      {separate && slot("rear", rear, "Medida traseras")}
      {error && <p className="error">{error}</p>}
      {(all?.status === "analyzing" || rear?.status === "analyzing") && <p className="info">Puedes seguir: la medida se lee mientras haces el desgaste.</p>}
      <ActionBar>
        <button className="btn primary" onClick={onNext} disabled={up.busyAny}>
          {all ? "Siguiente: desgaste ›" : "Saltar al desgaste ›"}
        </button>
      </ActionBar>
    </div>
  );
}

// ---------------------------------------------------------------- Paso 2: desgaste

// Resultado del N3 (Gerard) + perfil del LiDAR si se ha medido con él
function TreadResult({ tyre, onRetry }) {
  if (!tyre || !tyre.tread_photo || tyre.tread_status === "analyzing") return null;
  const lid = tyre.lidar;
  if (tyre.tread_mm && tyre.status) {
    const st = STATUS[tyre.status] || { label: tyre.status, cls: "" };
    return (
      <div className="result tread-result">
        <b>
          Int {mm(tyre.tread_mm.inner)} · Cen {mm(tyre.tread_mm.center)} · Ext {mm(tyre.tread_mm.outer)} mm{" "}
          <span className={`pill ${st.cls}`}>{st.label}</span>
        </b>
        {tyre.tread_reference && <span>Referencia: {tyre.tread_reference}</span>}
        {tyre.tread_scale_mm_per_px && tyre.sidewall?.width_mm && (
          <span className="muted small">
            Escala {String(tyre.tread_scale_mm_per_px).replace(".", ",")} mm/píxel (por el ancho de {tyre.sidewall.width_mm} mm)
          </span>
        )}
        {tyre.tread_twi_photo && (
          <a className="twi-photo" href={getApiUrl() + tyre.tread_twi_photo} target="_blank" rel="noreferrer">
            <img src={getApiUrl() + tyre.tread_twi_photo} alt="Medida con el testigo de desgaste" />
            <small>
              <i className="dot-y" /> taco · <i className="dot-g" /> testigo (1,6 mm) · <i className="dot-r" /> fondo del surco
            </small>
          </a>
        )}
        {lid && <LidarProfile lidar={lid} />}
        <button type="button" className="link small" onClick={onRetry}>
          ↻ Volver a medir
        </button>
      </div>
    );
  }
  if (tyre.tread_status === "error" || !tyre.tread_mm) {
    return (
      <div className="result bad">
        <span>⚠ {tyre.tread_error || "Pendiente de medir el desgaste"}</span>
        {lid && <LidarProfile lidar={lid} />}
        <button type="button" className="btn retry" onClick={onRetry}>
          ↻ Volver a medir
        </button>
      </div>
    );
  }
  return null;
}

// Perfil de la banda según el LiDAR: los surcos son los valles
function LidarProfile({ lidar }) {
  const p = (lidar.profile_mm || []).map((v) => (v == null ? null : Number(v)));
  const vals = p.filter((v) => v != null);
  const z = lidar.zones_mm || {};
  if (vals.length < 4) return <span className="muted small">LiDAR: {lidar.error || "sin relieve útil"}</span>;
  const lo = Math.min(...vals), hi = Math.max(...vals), span = Math.max(1, hi - lo);
  const W = 300, H = 56;
  const pts = p.map((v, i) => (v == null ? null : `${((i / (p.length - 1)) * W).toFixed(1)},${(4 + ((v - lo) / span) * (H - 8)).toFixed(1)}`)).filter(Boolean);
  return (
    <div className="lidar-box">
      <small>
        📐 LiDAR · {Math.round(lidar.distance_mm / 10)} cm · confianza {lidar.confidence} · ±{mm(lidar.noise_mm)} mm
      </small>
      <svg viewBox={`0 0 ${W} ${H}`} className="lidar-profile" aria-label="Perfil de la banda según el LiDAR">
        <line x1={W / 3} y1="0" x2={W / 3} y2={H} />
        <line x1={(2 * W) / 3} y1="0" x2={(2 * W) / 3} y2={H} />
        <polyline points={pts.join(" ")} />
      </svg>
      <small>
        Surcos según el relieve: {["inner", "center", "outer"].map((k, i) => `${["Int", "Cen", "Ext"][i]} ${mm(z[k])}`).join(" · ")} mm
      </small>
    </div>
  );
}

function WearStep({ inspection, onUpdate, onNext, onBack }) {
  const done = POSITIONS.filter((p) => tyreDone(inspection.tyres[p.id])).length;
  const next = nextWheel(inspection);
  const sizes = Object.values(inspection.sizes || {});
  const reading = sizes.some((e) => e.status === "analyzing");
  const measuring = POSITIONS.some((p) => inspection.tyres[p.id]?.tread_status === "analyzing");
  const sizeError = sizes.some((e) => e.status === "error");
  const [hasLidar, setHasLidar] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    if (LIDAR_ENABLED) lidarAvailable().then(setHasLidar);
  }, []);
  const up = useUploads(async (position, payload) => {
    const { file, lidar } = payload instanceof File ? { file: payload, lidar: null } : payload;
    const fresh = await api.uploadTyrePhoto(inspection.id, position, "tread", file, lidar);
    onUpdate((prev) => mergeInspection(prev, fresh));
  });

  async function upload(position, payload) {
    const ok = await up.upload(position, payload);
    if (!ok) return;
    // Llevar la vista a la siguiente rueda pendiente
    const pending = POSITIONS.find((p) => p.id !== position && !tyreDone(inspection.tyres[p.id]));
    if (pending) setTimeout(() => document.getElementById(`tread-${pending.id}-slot`)?.scrollIntoView({ behavior: "smooth", block: "center" }), 150);
  }

  async function lidarScan(position) {
    setError("");
    try {
      const r = await scanTread();
      if (r) await upload(position, r);
    } catch (e) {
      setError(`LiDAR: ${e.message || e}`);
      buzz("error");
    }
  }

  async function retryTread(position) {
    setError("");
    try {
      const fresh = await api.reanalyzeTread(inspection.id, position);
      onUpdate(fresh);
    } catch (e) {
      setError(e.message);
    }
  }

  return (
    <div className="stack">
      <Steps current={2} />
      <div className="progress-row">
        <h1>Desgaste</h1>
        <span className="progress">
          {done}/4
        </span>
      </div>
      <p className="muted">
        Foto de cerca y de lado de un surco principal justo donde está el testigo de desgaste (lo indica la marca ▲ o TWI en el hombro): el testigo mide 1,6 mm y sirve de regla.
        {hasLidar ? " Con «Medir con LiDAR» el iPhone mide además el relieve de los surcos." : ""}
      </p>
      {(reading || measuring) && <p className="info">⏳ {measuring ? "Midiendo la profundidad del dibujo…" : "Leyendo la medida en segundo plano…"}</p>}
      {sizeError && (
        <p className="warn">
          ⚠ No se ha podido leer la medida.{" "}
          <button className="link" onClick={onBack}>
            Revisar
          </button>
        </p>
      )}
      {POSITIONS.map((p) => {
        const tyre = inspection.tyres[p.id];
        return (
          <div key={p.id} className="stack-tight">
            <PhotoSlot
              id={`tread-${p.id}`}
              label={p.label}
              hint="De lado al surco, donde está el testigo (marca ▲/TWI en el hombro)"
              url={tyre?.tread_photo}
              busy={!!up.uploading[p.id] || tyre?.tread_status === "analyzing"}
              uploading={!!up.uploading[p.id]}
              busyText={up.uploading[p.id] ? "Subiendo…" : "Midiendo con IA…"}
              next={next && next.id === p.id}
              failed={up.isFailed(p.id)}
              onRetry={() => up.retry(p.id)}
              onFile={(f) => upload(p.id, f)}
            />
            {hasLidar && !up.uploading[p.id] && tyre?.tread_status !== "analyzing" && (
              <button type="button" className="btn lidar-btn" onClick={() => lidarScan(p.id)}>
                📐 Medir con LiDAR
              </button>
            )}
            <TreadResult tyre={tyre} onRetry={() => retryTread(p.id)} />
          </div>
        );
      })}
      {error && <p className="error">{error}</p>}
      <ActionBar>
        <button className="btn primary" onClick={onNext} disabled={up.busyAny}>
          {done === 4 ? "Siguiente: vuelta 360° ›" : `Saltar (${4 - done} sin foto) ›`}
        </button>
      </ActionBar>
    </div>
  );
}

// ---------------------------------------------------------------- Paso 3: vídeo

function Video({ inspection, onDone }) {
  const [video, setVideo] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function send() {
    setBusy(true);
    setError("");
    try {
      if (video) await api.uploadVideo(inspection.id, video);
      onDone(await api.complete(inspection.id));
    } catch (e) {
      setError(`${e.message}. El vídeo sigue aquí: pulsa otra vez para reintentar.`);
      buzz("error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <Steps current={3} />
      <h1>Vuelta de 360°</h1>
      <ul className="howto">
        <li>
          <span>1</span> Ponte delante del coche, a 1–1,5 m
        </li>
        <li>
          <span>2</span> Graba dando la vuelta despacio, en sentido horario
        </li>
        <li>
          <span>3</span> Termina otra vez delante · unos 40–60 s
        </li>
      </ul>
      <label className={`photo ${video ? "has" : "next"}`} htmlFor="video">
        <span className="photo-icon">🎥</span>
        <span className="photo-text">
          <b>{video ? "Vídeo grabado" : "Grabar vuelta"}</b>
          <small>{video ? `${(video.size / 1e6).toFixed(0)} MB · toca para repetir` : "Abre la cámara de vídeo"}</small>
        </span>
        {video && <span className="ok-mark">✓</span>}
        <FileInput
          id="video"
          accept="video/*"
          disabled={busy}
          onFile={(f) => {
            setVideo(f);
            buzz("ok");
          }}
        />
      </label>
      {!busy && (
        <GalleryButton
          id="video-gallery"
          accept="video/*"
          onFile={(f) => {
            setVideo(f);
            buzz("ok");
          }}
        >
          🖼 Subir un vídeo de la galería
        </GalleryButton>
      )}
      {error && <p className="error">{error}</p>}
      <ActionBar>
        <button className="btn primary" onClick={send} disabled={busy}>
          {busy ? (video ? "Subiendo vídeo…" : "Terminando…") : video ? "Terminar inspección ✓" : "Terminar sin vídeo"}
        </button>
      </ActionBar>
    </div>
  );
}
