import { useEffect, useState } from "react";
import { api, getApiUrl, setApiUrl } from "./api";
import Car3D from "./components/Car3D";
import { sizeFromReport, wheelsFromReport } from "@shared/car3d.js";

const POSITIONS = [
  { id: "front_left", label: "Delantera izquierda", short: "DI" },
  { id: "front_right", label: "Delantera derecha", short: "DD" },
  { id: "rear_left", label: "Trasera izquierda", short: "TI" },
  { id: "rear_right", label: "Trasera derecha", short: "TD" },
];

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

// Junta la respuesta del servidor con lo que ya tenemos sin perder cambios más recientes
// (p. ej. una consulta periódica que salió antes de subir una foto y llega después).
function mergeInspection(prev, fresh) {
  if (!prev || prev.id !== fresh.id) return fresh;
  const tyres = { ...fresh.tyres };
  for (const [pos, old] of Object.entries(prev.tyres || {})) {
    const t = { ...(tyres[pos] || {}) };
    if (!t.tread_photo && old.tread_photo) t.tread_photo = old.tread_photo;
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
  const wheels = {};
  for (const p of POSITIONS) {
    const t = insp.tyres[p.id] || {};
    const axleSize = p.id.startsWith("rear") && sizes.rear ? sizes.rear : sizes.all;
    if (screen === "sizes") {
      wheels[p.id] = axleSize && axleSize.status === "done" ? { status: "done" } : { status: "pending" };
    } else if (t.tread_mm && t.status) {
      wheels[p.id] = { status: t.status, label: `<b>${mm(Math.min(...Object.values(t.tread_mm)))}</b> mm` };
    } else if (t.tread_photo) {
      wheels[p.id] = { status: "done", label: "foto ✓" };
    } else {
      wheels[p.id] = { status: "pending", label: screen === "wear" ? p.short : null };
    }
  }
  const hud = {
    sizes: scanning ? "Leyendo medida…" : "Paso 1 · Medidas",
    wear: "Paso 2 · Toca una rueda",
    video: "Paso 3 · Vuelta 360°",
  }[screen];
  return { scanning, sizeLabel: labels.join(" · ") || null, wheels, hud };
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

function Steps({ current }) {
  const steps = ["Medidas", "Desgaste", "Vuelta 360°"];
  return (
    <ol className="steps-bar">
      {steps.map((label, i) => (
        <li key={label} className={i + 1 === current ? "now" : i + 1 < current ? "past" : ""}>
          <span>{i + 1}</span> {label}
        </li>
      ))}
    </ol>
  );
}

// ---------------------------------------------------------------- App

export default function App() {
  // home | settings | new | vehicles | vehicle | inspection | sizes | wear | video
  // Enlaces directos (útiles para la demo): #vehicle=0343KFV o #inspection=<id>
  const link = Object.fromEntries(new URLSearchParams(window.location.hash.slice(1)));
  const [screen, setScreen] = useState(link.vehicle ? "vehicle" : link.inspection ? "inspection" : "home");
  const [inspection, setInspection] = useState(null);
  const [plate, setPlate] = useState(link.vehicle || null); // vehículo seleccionado en el historial
  const [viewId, setViewId] = useState(link.inspection || null); // inspección que se está consultando
  const [vehicle, setVehicle] = useState(null); // carrocería y color para el 3D

  // Mientras la IA lee alguna medida, refrescar la inspección cada 1,5 s
  const analyzing =
    !!inspection &&
    (Object.values(inspection.sizes || {}).some((e) => e.status === "analyzing") ||
      Object.values(inspection.tyres).some((t) => t.sidewall_status === "analyzing"));
  useEffect(() => {
    if (!analyzing || !inspection) return;
    const id = inspection.id;
    const t = setInterval(() => {
      api.inspection(id).then((fresh) => setInspection((prev) => mergeInspection(prev, fresh)), () => {});
    }, 1500);
    return () => clearInterval(t);
  }, [analyzing, inspection?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  const openInspection = (id) => {
    setViewId(id);
    setScreen("inspection");
  };
  const startWith = (insp) => {
    setInspection(insp);
    setVehicle(null);
    api.lookup(insp.plate, false).then((r) => setVehicle(r.known), () => {});
    setScreen(sizeOf(insp, "all") ? "wear" : "sizes");
  };
  const inFlow = inspection && ["sizes", "wear", "video"].includes(screen);
  const car = inFlow ? inspectionCar(inspection, screen) : null;

  // El modelo 3D real se busca en segundo plano al dar de alta el coche: esperar a que llegue
  const m3 = vehicle?.model3d?.status;
  const waiting3d = !!(inFlow && vehicle && (!vehicle.model3d || m3 === "searching" || m3 === "downloading"));
  useEffect(() => {
    if (!waiting3d || !inspection) return;
    const plate = inspection.plate;
    let tries = 0;
    const t = setInterval(() => {
      if (++tries > 20) return clearInterval(t); // ~50 s como máximo
      api.lookup(plate, false).then((r) => r.known && setVehicle(r.known), () => {});
    }, 2500);
    return () => clearInterval(t);
  }, [waiting3d, inspection?.plate]); // eslint-disable-line react-hooks/exhaustive-deps
  if (car && (m3 === "searching" || m3 === "downloading")) car.hud = `${car.hud} · cargando modelo 3D`;

  return (
    <div className="app">
      <header className="topbar">
        <button className="brand" onClick={() => setScreen("home")}>
          <b>Rodi</b> Vision
        </button>
        {inspection && ["sizes", "wear", "video"].includes(screen) && <span className="plate">{inspection.plate}</span>}
      </header>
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
            height={230}
            onWheelClick={screen === "wear" ? (pos) => document.getElementById(`tread-${pos}`)?.click() : null}
          />
        )}
        {car && <VehicleLine vehicle={vehicle} />}
        {screen === "home" && <Home go={setScreen} onOpen={openInspection} />}
        {screen === "settings" && <Settings onBack={() => setScreen("home")} />}
        {screen === "new" && <NewInspection onStart={startWith} onBack={() => setScreen("home")} />}
        {screen === "vehicles" && (
          <Vehicles
            onPick={(p) => {
              setPlate(p);
              setScreen("vehicle");
            }}
            onBack={() => setScreen("home")}
          />
        )}
        {screen === "vehicle" && (
          <Vehicle plate={plate} onOpen={openInspection} onStart={startWith} onBack={() => setScreen("vehicles")} />
        )}
        {screen === "inspection" && (
          <InspectionView
            id={viewId}
            onContinue={startWith}
            onBack={() => setScreen(plate ? "vehicle" : "home")}
            onHome={() => setScreen("home")}
          />
        )}
        {screen === "sizes" && <SizesStep inspection={inspection} onUpdate={setInspection} onNext={() => setScreen("wear")} />}
        {screen === "wear" && (
          <WearStep inspection={inspection} onUpdate={setInspection} onNext={() => setScreen("video")} onBack={() => setScreen("sizes")} />
        )}
        {screen === "video" && (
          <Video
            inspection={inspection}
            onDone={(insp) => {
              setInspection(null);
              setPlate(insp.plate);
              openInspection(insp.id);
            }}
            onBack={() => setScreen("wear")}
          />
        )}
      </main>
    </div>
  );
}

// ---------------------------------------------------------------- Inicio

function Home({ go, onOpen }) {
  const [status, setStatus] = useState(null);
  const [pending, setPending] = useState([]);
  const [error, setError] = useState("");

  useEffect(() => {
    api.status().then(setStatus, () => setError(`Sin conexión con el servidor (${getApiUrl()})`));
    api
      .vehicles()
      .then((vs) => setPending(vs.filter((v) => v.last_inspection && v.last_inspection.status !== "completed")))
      .catch(() => {});
  }, []);

  return (
    <div className="stack">
      <h1>Hola 👋</h1>
      <p className="muted">¿Qué quieres hacer?</p>

      <button className="tile primary-tile" onClick={() => go("new")}>
        <span className="tile-icon">📷</span>
        <span>
          <b>Nueva inspección</b>
          <small>Fotos de las 4 ruedas y vuelta de 360°</small>
        </span>
      </button>
      <button className="tile" onClick={() => go("vehicles")}>
        <span className="tile-icon">🚗</span>
        <span>
          <b>Vehículos e historial</b>
          <small>Consultar inspecciones e informes anteriores</small>
        </span>
      </button>

      {pending.length > 0 && (
        <>
          <h2>Inspecciones sin terminar</h2>
          {pending.map((v) => (
            <button key={v.plate} className="row-item" onClick={() => onOpen(v.last_inspection.id)}>
              <span className="plate">{v.plate}</span>
              <span className="muted">{vehicleName(v) || fdate(v.last_inspection.created_at)}</span>
              <span className="chev">›</span>
            </button>
          ))}
        </>
      )}

      {error && <p className="error">{error}. Revisa la URL en Ajustes.</p>}
      {status && !status.vision && (
        <p className="warn">La IA no está configurada en el servidor: las fotos se guardan pero no se analizan.</p>
      )}
      <button className="btn ghost" onClick={() => go("settings")}>
        Ajustes del servidor
      </button>
    </div>
  );
}

function Settings({ onBack }) {
  const [url, setUrl] = useState(getApiUrl());
  const [state, setState] = useState("");

  async function test() {
    setApiUrl(url);
    setState("Probando…");
    try {
      const s = await api.ping();
      setState(`✅ Conectado · IA ${s.vision ? "activa" : "no configurada"} · Matrículas ${s.plate_lookup || "no configurado"}`);
    } catch (e) {
      setState("❌ " + e.message);
    }
  }

  return (
    <div className="stack">
      <h1>Ajustes</h1>
      <label className="field">
        URL del servidor
        <input id="api-url" className="input" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://xxxx.trycloudflare.com" autoCapitalize="off" />
      </label>
      <p className="muted">Usa la URL del túnel de Cloudflare (HTTPS) o la IP del portátil en la misma Wi-Fi, por ejemplo http://192.168.1.20:8000.</p>
      <button className="btn primary" onClick={test}>
        Guardar y probar
      </button>
      {state && <p>{state}</p>}
      <button className="btn ghost" onClick={onBack}>
        Volver
      </button>
    </div>
  );
}

// ---------------------------------------------------------------- Nueva inspección

function NewInspection({ onStart, onBack }) {
  const [plate, setPlate] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [info, setInfo] = useState(null); // respuesta de /api/lookup
  const clean = plate.replace(/[\s-]/g, "");
  // Matrícula completa: actual (1234 BCD) o provincial antigua (L 1234 AB)
  const complete = /^\d{4}[A-Z]{3}$/.test(clean) || /^[A-Z]{1,2}\d{4}[A-Z]{1,2}$/.test(clean);

  useEffect(() => {
    if (clean.length < 4) return;
    const t = setTimeout(() => {
      api.lookup(clean, complete).then(setInfo, () => setInfo(null));
    }, 900); // esperar a que termine de escribir antes de consultar
    return () => clearTimeout(t);
  }, [clean, complete]);

  const fresh = info && info.plate === clean ? info : null; // respuesta para la matrícula escrita
  const known = fresh ? fresh.known : null;
  const external = fresh ? fresh.external : null;
  const searching = complete && !fresh; // aún no ha llegado la respuesta

  async function start(e) {
    e.preventDefault();
    if (!clean) return setError("Escribe la matrícula del vehículo");
    setBusy(true);
    setError("");
    try {
      onStart(await api.createInspection(clean));
    } catch (err) {
      setError(`No se puede conectar con el servidor (${getApiUrl()}). ${err.message}`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="stack" onSubmit={start}>
      <h1>Nueva inspección</h1>
      <label className="field">
        Matrícula
        <input
          id="plate"
          className="input plate-input"
          value={plate}
          onChange={(e) => setPlate(e.target.value.toUpperCase())}
          placeholder="1234 BCD"
          autoCapitalize="characters"
          autoComplete="off"
          autoFocus
        />
      </label>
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
              {external.fuel && ` · ${external.fuel}`} · Vehículo nuevo, datos de {external.provider}
            </>
          ) : searching ? (
            <span className="searching">
              <span className="spinner inline" /> Buscando datos del vehículo…
            </span>
          ) : complete ? (
            <>
              Vehículo nuevo: se dará de alta automáticamente
              {fresh?.error && <small className="block">Sin datos de la matrícula ({fresh.error})</small>}
            </>
          ) : (
            "Escribe la matrícula completa"
          )}
        </p>
      )}
      {error && <p className="error">{error}</p>}
      <button className="btn primary" disabled={busy}>
        {busy ? "Creando…" : "Empezar inspección"}
      </button>
      <button type="button" className="btn ghost" onClick={onBack}>
        Volver
      </button>
    </form>
  );
}

// ---------------------------------------------------------------- Historial

function Vehicles({ onPick, onBack }) {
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
      <h1>Vehículos</h1>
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
      <button className="btn ghost" onClick={onBack}>
        Volver
      </button>
    </div>
  );
}

function Vehicle({ plate, onOpen, onStart, onBack }) {
  const [v, setV] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const [lastReport, setLastReport] = useState(null);

  useEffect(() => {
    api.vehicle(plate).then((vehicle) => {
      setV(vehicle);
      if (vehicle.last_inspection) api.report(vehicle.last_inspection.id).then(setLastReport, () => {});
    }, (e) => setError(e.message));
  }, [plate]);

  async function newInspection() {
    setBusy(true);
    try {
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
        height={220}
      />
      <div className="vehicle-card">
        <span className="plate big-plate">{v.plate}</span>
        <h1>{vehicleName(v) || "Vehículo"}</h1>
        {details && <p className="muted">{details}</p>}
        {(v.customer || v.phone) && <p className="muted">{[v.customer, v.phone].filter(Boolean).join(" · ")}</p>}
      </div>
      <button className="btn primary" onClick={newInspection} disabled={busy}>
        {busy ? "Creando…" : "Nueva inspección de este vehículo"}
      </button>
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
      <button className="btn ghost" onClick={onBack}>
        Volver a vehículos
      </button>
    </div>
  );
}

function InspectionView({ id, onContinue, onBack, onHome }) {
  const [insp, setInsp] = useState(null);
  const [report, setReport] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    Promise.all([api.inspection(id), api.report(id)]).then(
      ([i, r]) => {
        setInsp(i);
        setReport(r);
      },
      (e) => setError(e.message),
    );
  }, [id]);

  if (error) return <p className="error">{error}</p>;
  if (!insp || !report) return <p className="muted">Cargando…</p>;
  const finished = insp.status === "completed";

  return (
    <div className="stack">
      <p className="muted">
        <span className="plate">{insp.plate}</span> · {fdate(insp.created_at)}
      </p>
      {finished ? <h1>Inspección terminada</h1> : <h1>Inspección sin terminar</h1>}
      {!finished && (
        <button className="btn primary" onClick={() => onContinue(insp)}>
          Continuar inspección
        </button>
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
        hud={`Inspección · ${insp.plate}`}
        height={240}
      />
      <div className="qr-box">
        <img src={api.qrUrl(insp.id)} alt="Código QR del informe" />
        <p className="muted">El cliente escanea este código para ver su informe.</p>
        <a className="btn ghost" href={report.url} target="_blank" rel="noreferrer">
          Abrir informe
        </a>
      </div>
      <button className="btn ghost" onClick={onBack}>
        Volver
      </button>
      <button className="btn ghost" onClick={onHome}>
        Ir al inicio
      </button>
    </div>
  );
}

// ---------------------------------------------------------------- Paso 1: medidas

function PhotoSlot({ id, label, hint, url, busy, busyText = "Leyendo con IA…", onFile }) {
  return (
    <label className={`photo ${url ? "has" : ""} ${busy ? "busy" : ""}`} htmlFor={id}>
      {url ? <img src={getApiUrl() + url} alt={label} /> : <span className="photo-icon">📷</span>}
      <span className="photo-text">
        <b>{label}</b>
        <small>{busy ? busyText : url ? "Toca para repetir la foto" : hint}</small>
      </span>
      {busy && <span className="spinner" />}
      <input
        id={id}
        type="file"
        accept="image/*"
        capture="environment"
        hidden
        disabled={busy}
        onChange={(e) => {
          const f = e.target.files[0];
          e.target.value = "";
          if (f) onFile(f);
        }}
      />
    </label>
  );
}

function SizeResult({ entry, onRetry }) {
  if (!entry || entry.status === "analyzing") return null;
  const sw = entry.sidewall;
  if (entry.status === "done" && sw && sw.valid) {
    return (
      <div className="result">
        <b>
          {sw.width_mm}/{sw.aspect_pct} R{sw.rim_in} {sw.load_index}
          {sw.speed_symbol}
        </b>
        <span>
          {sw.load_kg} kg · {sw.speed_kmh} km/h
          {sw.dot_year ? ` · fabricado ${sw.dot_week}/${sw.dot_year} (${sw.age_years} años)` : " · DOT no leído"}
        </span>
      </div>
    );
  }
  return (
    <div className="result bad">
      <span>⚠ {entry.error || "No se ha podido leer la medida"}</span>
      <button className="btn ghost small-btn" onClick={onRetry}>
        Volver a leer
      </button>
    </div>
  );
}

function SizesStep({ inspection, onUpdate, onNext }) {
  const all = sizeOf(inspection, "all");
  const rear = sizeOf(inspection, "rear");
  const [separate, setSeparate] = useState(!!rear);
  const [uploading, setUploading] = useState({});
  const [error, setError] = useState("");

  async function upload(axle, file) {
    setUploading((u) => ({ ...u, [axle]: true }));
    setError("");
    try {
      const fresh = await api.uploadSize(inspection.id, axle, file);
      onUpdate((prev) => mergeInspection(prev, fresh));
    } catch (e) {
      setError(`No se ha podido subir la foto (${e.message}). Comprueba la conexión y repítela.`);
    } finally {
      setUploading((u) => ({ ...u, [axle]: false }));
    }
  }

  async function retry(axle) {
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
        hint="Foto del flanco donde pone la medida y el DOT"
        url={entry?.photo}
        busy={uploading[axle] || entry?.status === "analyzing"}
        busyText={uploading[axle] ? "Subiendo…" : "Leyendo con IA…"}
        onFile={(f) => upload(axle, f)}
      />
      <SizeResult entry={entry} onRetry={() => retry(axle)} />
    </>
  );

  return (
    <div className="stack">
      <Steps current={1} />
      <h1>Medidas</h1>
      <p className="muted">Una foto del flanco de cualquier rueda. La medida se aplica a las 4 ruedas.</p>
      {slot("all", all, separate ? "Medida delanteras" : "Medida de los neumáticos")}
      <label className="check">
        <input id="separate" type="checkbox" checked={separate} onChange={(e) => toggleSeparate(e.target.checked)} />
        Las traseras llevan otra medida
      </label>
      {separate && slot("rear", rear, "Medida traseras")}
      {error && <p className="error">{error}</p>}
      {(all?.status === "analyzing" || rear?.status === "analyzing") && (
        <p className="muted small">Puedes seguir con el desgaste mientras se lee la medida.</p>
      )}
      <button className="btn primary" onClick={onNext} disabled={uploading.all || uploading.rear}>
        {all ? "Siguiente: desgaste" : "Saltar al desgaste"}
      </button>
    </div>
  );
}

// ---------------------------------------------------------------- Paso 2: desgaste

function WearStep({ inspection, onUpdate, onNext, onBack }) {
  const [uploading, setUploading] = useState({});
  const [error, setError] = useState("");
  const done = POSITIONS.filter((p) => tyreDone(inspection.tyres[p.id])).length;
  const sizes = Object.values(inspection.sizes || {});
  const reading = sizes.some((e) => e.status === "analyzing");
  const sizeError = sizes.some((e) => e.status === "error");

  async function upload(position, file) {
    setUploading((u) => ({ ...u, [position]: true }));
    setError("");
    try {
      const fresh = await api.uploadTyrePhoto(inspection.id, position, "tread", file);
      onUpdate((prev) => mergeInspection(prev, fresh));
    } catch (e) {
      setError(`No se ha podido subir la foto (${e.message}). Comprueba la conexión y repítela.`);
    } finally {
      setUploading((u) => ({ ...u, [position]: false }));
    }
  }

  return (
    <div className="stack">
      <Steps current={2} />
      <h1>Desgaste</h1>
      <p className="muted">
        Una foto de la banda de rodadura de cada rueda. {done} de 4 hechas.
      </p>
      {reading && <p className="info">⏳ Leyendo la medida en segundo plano…</p>}
      {sizeError && (
        <p className="warn">
          ⚠ No se ha podido leer la medida.{" "}
          <button className="link" onClick={onBack}>
            Revisar
          </button>
        </p>
      )}
      {POSITIONS.map((p) => (
        <PhotoSlot
          key={p.id}
          id={`tread-${p.id}`}
          label={`${p.short} · ${p.label}`}
          hint="De frente al dibujo, con buena luz"
          url={inspection.tyres[p.id]?.tread_photo}
          busy={!!uploading[p.id]}
          busyText="Subiendo…"
          onFile={(f) => upload(p.id, f)}
        />
      ))}
      {error && <p className="error">{error}</p>}
      <button className="btn primary" onClick={onNext} disabled={Object.values(uploading).some(Boolean)}>
        {done === 4 ? "Siguiente: vuelta de 360°" : "Saltar a la vuelta de 360°"}
      </button>
      <button className="btn ghost" onClick={onBack}>
        Volver a medidas
      </button>
    </div>
  );
}

// ---------------------------------------------------------------- Vídeo

function Video({ inspection, onDone, onBack }) {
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
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stack">
      <Steps current={3} />
      <h1>Vuelta de 360°</h1>
      <ol className="steps">
        <li>Ponte delante del coche, a 1-1,5 m.</li>
        <li>Graba mientras das la vuelta en sentido horario, despacio.</li>
        <li>Termina otra vez delante. Unos 40-60 segundos.</li>
      </ol>
      <label className={`photo ${video ? "has" : ""}`} htmlFor="video">
        <span className="photo-icon">🎥</span>
        <span className="photo-text">
          <b>Grabar vuelta</b>
          <small>{video ? video.name : "Pulsa para abrir la cámara de vídeo"}</small>
        </span>
        <input id="video" type="file" accept="video/*" capture="environment" hidden onChange={(e) => setVideo(e.target.files[0] || null)} />
      </label>
      {error && <p className="error">{error}</p>}
      <button className="btn primary" onClick={send} disabled={busy}>
        {busy ? "Subiendo vídeo…" : video ? "Enviar y terminar" : "Terminar sin vídeo"}
      </button>
      <button className="btn ghost" onClick={onBack} disabled={busy}>
        Volver al desgaste
      </button>
    </div>
  );
}
