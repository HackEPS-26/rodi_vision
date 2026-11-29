"""API de Rodi Vision.

- La app móvil crea una inspección, sube fotos de las 4 ruedas y el vídeo de 360°.
- La web admin (/admin) lista las inspecciones y muestra el detalle.

Arrancar:  uvicorn main:app --host 0.0.0.0 --port 8000 --reload
"""
import io
import json
import os
import re
import shutil
import sqlite3
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

import qrcode
import qrcode.image.svg
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import ai_vision
from n1_parser import parse_tyre_code, tread_status
from n4_report import build_report
from vehicle_lookup import PlateNotFound, available_provider, lookup_plate
from vehicle_style import body_type, color_hex
import damage_video
import model_match
import sketchfab
import terminal_queue

BASE = Path(__file__).parent
DATA = BASE / "data"
UPLOADS = DATA / "uploads"
UPLOADS.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA / "rodi.db"

POSITIONS = ["front_left", "front_right", "rear_left", "rear_right"]

app = FastAPI(title="Rodi Vision API")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def no_stale_pages(request, call_next):
    """La web del taller, el informe y el visor 3D se revalidan siempre: si no, el navegador puede
    seguir mostrando una versión antigua tras un cambio (si no han cambiado, responde 304 y no pesa)."""
    response = await call_next(request)
    if request.url.path.startswith(("/admin", "/report", "/shared")) and not request.url.path.endswith(".glb"):
        response.headers["Cache-Control"] = "no-cache"
    return response


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def norm_plate(plate: str) -> str:
    """'1234 abc' / '1234-ABC' -> '1234ABC'. Es la clave del vehículo."""
    return re.sub(r"[\s\-]", "", (plate or "").upper())


with db() as c:
    c.execute(
        "CREATE TABLE IF NOT EXISTS inspections ("
        " id TEXT PRIMARY KEY, plate TEXT, created_at TEXT, status TEXT, data TEXT)"
    )
    c.execute(
        "CREATE TABLE IF NOT EXISTS vehicles ("
        " plate TEXT PRIMARY KEY, brand TEXT, model TEXT, customer TEXT, phone TEXT,"
        " notes TEXT, created_at TEXT)"
    )
    existing = {r["name"] for r in c.execute("PRAGMA table_info(vehicles)")}
    for col in ("year", "fuel", "color", "vin", "engine", "env_label", "model3d"):
        if col not in existing:
            c.execute(f"ALTER TABLE vehicles ADD COLUMN {col} TEXT")
    c.execute("CREATE TABLE IF NOT EXISTS plate_lookups (plate TEXT PRIMARY KEY, data TEXT, created_at TEXT)")
    c.execute("CREATE TABLE IF NOT EXISTS model3d_searches (query TEXT PRIMARY KEY, data TEXT, created_at TEXT)")
    # Inspecciones antiguas: normalizar matrícula y crear su vehículo si no existe
    for row in c.execute("SELECT id, plate, created_at FROM inspections").fetchall():
        p = norm_plate(row["plate"])
        c.execute("UPDATE inspections SET plate = ? WHERE id = ?", (p, row["id"]))
        c.execute("INSERT OR IGNORE INTO vehicles (plate, created_at) VALUES (?, ?)", (p, row["created_at"]))
    # Análisis de vídeo cortados por un reinicio del servidor: que se puedan relanzar
    for row in c.execute("SELECT id, data FROM inspections WHERE data LIKE '%\"analyzing\"%'").fetchall():
        d = json.loads(row["data"])
        cortado = "Se interrumpió (reinicio del servidor). Repite la foto o vuelve a lanzarlo."
        va = d.get("video_analysis") or {}
        if va.get("status") == "analyzing":
            va.update(status="error", error="El análisis se interrumpió (reinicio del servidor). Vuelve a lanzarlo.")
        # Ruedas y medidas: si no, se quedan «analizando» para siempre y el informe nunca se genera
        for t in (d.get("tyres") or {}).values():
            for k in ("sidewall", "tread"):
                if t.get(f"{k}_status") == "analyzing":
                    t[f"{k}_status"], t[f"{k}_error"] = "error", cortado
        for e in (d.get("sizes") or {}).values():
            if isinstance(e, dict) and e.get("status") == "analyzing":
                e.update(status="error", error=cortado)
        c.execute("UPDATE inspections SET data = ? WHERE id = ?", (json.dumps(d, ensure_ascii=False), row["id"]))


def load(inspection_id: str) -> dict:
    with db() as c:
        row = c.execute("SELECT * FROM inspections WHERE id = ?", (inspection_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Inspección no encontrada")
    return {
        "id": row["id"], "plate": row["plate"], "created_at": row["created_at"],
        "status": row["status"], **json.loads(row["data"]),
    }


def save(insp: dict) -> None:
    data = {k: v for k, v in insp.items() if k not in ("id", "plate", "created_at", "status", "processing")}
    with db() as c:
        c.execute(
            "UPDATE inspections SET plate = ?, status = ?, data = ? WHERE id = ?",
            (insp["plate"], insp["status"], json.dumps(data, ensure_ascii=False), insp["id"]),
        )


def store_file(inspection_id: str, upload: UploadFile, name: str) -> str:
    # Los nombres llevan un sufijo aleatorio: al repetir una foto o un vídeo, la URL cambia, así el
    # análisis antiguo ve que ya no es la suya y no pisa al nuevo, y la app no muestra la foto vieja en caché.
    folder = UPLOADS / inspection_id
    folder.mkdir(exist_ok=True)
    ext = Path(upload.filename or "").suffix.lower() or ".bin"
    dest = folder / f"{name}{ext}"
    with dest.open("wb") as f:
        shutil.copyfileobj(upload.file, f)
    return f"/files/{inspection_id}/{dest.name}"


class NewInspection(BaseModel):
    plate: str
    customer: Optional[str] = None


@app.post("/api/inspections")
def create_inspection(body: NewInspection, background: BackgroundTasks):
    plate = norm_plate(body.plate)
    if not plate:
        raise HTTPException(400, "Falta la matrícula")
    insp_id = uuid.uuid4().hex[:8]
    now = datetime.now().isoformat(timespec="seconds")
    data = {"tyres": {}, "video": None, "damages": []}
    with db() as c:
        is_new = not c.execute("SELECT 1 FROM vehicles WHERE plate = ?", (plate,)).fetchone()
    if is_new:
        # Vehículo nuevo: se rellena con la API de matrículas si hay datos (o caché)
        ext = cached_lookup(plate, allow_remote=True)[0] or {}
        insert_vehicle({"plate": plate, "customer": body.customer,
                        **{k: ext.get(k) for k in ("brand", "model", "year", "fuel", "engine", "env_label", "color", "vin")}})
        background.add_task(model3d_auto_job, plate)
    with db() as c:
        c.execute("INSERT INTO inspections VALUES (?, ?, ?, ?, ?)",
                  (insp_id, plate, now, "in_progress", json.dumps(data)))
    return load(insp_id)


@app.delete("/api/inspections/{inspection_id}")
def delete_inspection(inspection_id: str):
    load(inspection_id)
    with db() as c:
        c.execute("DELETE FROM inspections WHERE id = ?", (inspection_id,))
    shutil.rmtree(UPLOADS / inspection_id, ignore_errors=True)
    return {"deleted": inspection_id}


# ---------- Vehículos ----------

VEHICLE_FIELDS = ("brand", "model", "year", "fuel", "engine", "env_label", "color", "vin", "customer", "phone", "notes")


def insert_vehicle(v: dict) -> None:
    cols = ["plate", *VEHICLE_FIELDS, "created_at"]
    vals = [v.get("plate"), *(v.get(k) for k in VEHICLE_FIELDS), datetime.now().isoformat(timespec="seconds")]
    with db() as c:
        c.execute(f"INSERT INTO vehicles ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", vals)


LOOKUP_LOCK = threading.Lock()  # una consulta externa a la vez (evita pagar dos veces la misma)


def _cache_lookup(plate: str, data: dict) -> None:
    with db() as c:
        c.execute("INSERT OR REPLACE INTO plate_lookups VALUES (?, ?, ?)",
                  (plate, json.dumps(data, ensure_ascii=False), datetime.now().isoformat(timespec="seconds")))


def cached_lookup(plate: str, allow_remote: bool):
    """(datos, error) de la API de matrículas.

    Cada matrícula se consulta UNA sola vez: se guarda tanto el resultado como el
    "no encontrada / formato inválido". Solo se reintenta si falló la red o la cuota.
    """
    with db() as c:
        row = c.execute("SELECT data FROM plate_lookups WHERE plate = ?", (plate,)).fetchone()
    if row:
        data = json.loads(row["data"])
        return (None, data["error"]) if data.get("not_found") else (data, None)
    if not allow_remote or not available_provider():
        return None, None
    with LOOKUP_LOCK:
        # Otra petición puede haberla consultado mientras esperábamos: no gastar otro crédito
        with db() as c:
            row = c.execute("SELECT data FROM plate_lookups WHERE plate = ?", (plate,)).fetchone()
        if row:
            data = json.loads(row["data"])
            return (None, data["error"]) if data.get("not_found") else (data, None)
        return _remote_lookup(plate)


def _remote_lookup(plate: str):
    try:
        data = lookup_plate(plate)
    except PlateNotFound as e:
        _cache_lookup(plate, {"not_found": True, "error": str(e)})
        return None, str(e)
    except LookupError as e:
        return None, str(e)
    _cache_lookup(plate, data)
    return data, None


class VehicleIn(BaseModel):
    plate: Optional[str] = None
    brand: Optional[str] = None
    model: Optional[str] = None
    year: Optional[str] = None
    fuel: Optional[str] = None
    color: Optional[str] = None
    vin: Optional[str] = None
    engine: Optional[str] = None
    env_label: Optional[str] = None
    customer: Optional[str] = None
    phone: Optional[str] = None
    notes: Optional[str] = None


POS_LABELS = {"front_left": "Delantera izquierda", "front_right": "Delantera derecha",
              "rear_left": "Trasera izquierda", "rear_right": "Trasera derecha"}


def processing_tasks(insp: dict) -> list:
    """Análisis de IA de la inspección y su estado (para la barra de progreso antes del informe).
    status: pending (en marcha) | done | error."""
    tasks = []
    st = lambda v: "pending" if v == "analyzing" else ("error" if v == "error" else "done")  # noqa: E731
    for axle, e in (insp.get("sizes") or {}).items():
        if e.get("status"):
            tasks.append({"key": f"size_{axle}", "label": "Medida de las traseras" if axle == "rear" else "Medida del neumático",
                          "status": st(e["status"])})
    for pos in POSITIONS:
        t = insp["tyres"].get(pos) or {}
        if t.get("tread_status"):
            tasks.append({"key": f"tread_{pos}", "label": f"Desgaste · {POS_LABELS[pos]}", "status": st(t["tread_status"])})
        if t.get("sidewall_status") == "analyzing":
            tasks.append({"key": f"sidewall_{pos}", "label": f"Flanco · {POS_LABELS[pos]}", "status": "pending"})
    va = insp.get("video_analysis") or {}
    if va.get("status") in ("analyzing", "done", "error"):
        tasks.append({"key": "video", "label": "Vuelta 360° · daños de carrocería", "status": st(va["status"])})
    return tasks


def processing_state(insp: dict) -> dict:
    tasks = processing_tasks(insp)
    done = sum(1 for t in tasks if t["status"] != "pending")
    return {"tasks": tasks, "done": done, "total": len(tasks), "ready": done == len(tasks)}


def inspection_summary(insp: dict) -> dict:
    r = build_report(insp)
    return {
        "id": insp["id"], "created_at": insp["created_at"], "status": insp["status"],
        "report_status": r["status"], "report_status_label": r["status_label"],
        "headline": r["headline"], "measured": r["measured"],
        "has_video": bool(insp.get("video")),
        "processing": processing_state(insp),
        "damages": len([d for d in insp.get("damages") or [] if d.get("status") != "dismissed"]),
        "video_status": (insp.get("video_analysis") or {}).get("status"),
    }


def vehicle_dict(row, with_inspections: bool = False) -> dict:
    v = {k: row[k] for k in ("plate", "created_at", *VEHICLE_FIELDS)}
    v["body_type"] = body_type(v.get("brand"), v.get("model"))  # para el modelo 3D
    v["color_hex"] = color_hex(v.get("color"))
    v["model3d"] = model3d_public(row["model3d"])
    with db() as c:
        ids = [r["id"] for r in c.execute(
            "SELECT id FROM inspections WHERE plate = ? ORDER BY created_at DESC", (v["plate"],))]
    v["inspections_count"] = len(ids)
    v["last_inspection"] = inspection_summary(load(ids[0])) if ids else None
    if with_inspections:
        v["inspections"] = [inspection_summary(load(i)) for i in ids]
    return v


def get_vehicle_row(plate: str):
    with db() as c:
        row = c.execute("SELECT * FROM vehicles WHERE plate = ?", (norm_plate(plate),)).fetchone()
    if not row:
        raise HTTPException(404, "Vehículo no encontrado")
    return row


@app.get("/api/lookup/{plate}")
def lookup(plate: str, remote: bool = True, force: bool = False):
    """Lo que sabemos de una matrícula.

    - Si el vehículo ya está en nuestra base de datos, NO se llama a la API externa.
    - force=true (botón «Rellenar por matrícula» de la web) permite consultar un vehículo
      ya registrado; aun así se usa la caché si esa matrícula ya se consultó antes.
    """
    p = norm_plate(plate)
    with db() as c:
        row = c.execute("SELECT * FROM vehicles WHERE plate = ?", (p,)).fetchone()
    known = vehicle_dict(row) if row else None
    external, error = None, None
    if not known or force:
        external, error = cached_lookup(p, allow_remote=remote)
    return {"plate": p, "known": known, "external": external, "error": error, "provider": available_provider()}


@app.get("/api/dashboard")
def dashboard():
    """Resumen para el panel del taller: cifras, últimas inspecciones y coches que requieren atención."""
    today = datetime.now().date().isoformat()
    with db() as c:
        vehicles = {r["plate"]: dict(r) for r in c.execute("SELECT * FROM vehicles")}
        rows = c.execute("SELECT id FROM inspections ORDER BY created_at DESC").fetchall()
    inspections = [inspection_summary(load(r["id"])) | {"plate": load(r["id"])["plate"]} for r in rows]
    latest = {}
    for i in inspections:  # la más reciente de cada vehículo
        latest.setdefault(i["plate"], i)
    def with_vehicle(i):
        v = vehicles.get(i["plate"], {})
        return {**i, "brand": v.get("brand"), "model": v.get("model"), "year": v.get("year")}
    attention = [with_vehicle(i) for i in latest.values() if i["report_status"] in ("change", "illegal")]
    return {
        "counts": {
            "vehicles": len(vehicles),
            "inspections": len(inspections),
            "today": sum(1 for i in inspections if i["created_at"].startswith(today)),
            "in_progress": sum(1 for i in latest.values() if i["status"] != "completed"),
            "attention": len(attention),
        },
        "recent": [with_vehicle(i) for i in inspections[:10]],
        "attention": attention,
        "in_progress": [with_vehicle(i) for i in latest.values() if i["status"] != "completed"],
    }


@app.get("/api/vehicles")
def list_vehicles(q: str = ""):
    like = f"%{q.strip()}%"
    with db() as c:
        rows = c.execute(
            "SELECT * FROM vehicles WHERE plate LIKE ? OR brand LIKE ? OR model LIKE ? OR customer LIKE ?",
            (f"%{norm_plate(q)}%", like, like, like),
        ).fetchall()
    vehicles = [vehicle_dict(r) for r in rows]
    vehicles.sort(key=lambda v: (v["last_inspection"] or {}).get("created_at") or v["created_at"] or "", reverse=True)
    return vehicles


@app.get("/api/vehicles/{plate}")
def get_vehicle(plate: str):
    return vehicle_dict(get_vehicle_row(plate), with_inspections=True)


@app.post("/api/vehicles")
def create_vehicle(body: VehicleIn, background: BackgroundTasks):
    plate = norm_plate(body.plate or "")
    if not plate:
        raise HTTPException(400, "Falta la matrícula")
    with db() as c:
        if c.execute("SELECT 1 FROM vehicles WHERE plate = ?", (plate,)).fetchone():
            raise HTTPException(409, f"Ya existe un vehículo con la matrícula {plate}")
    insert_vehicle({"plate": plate, **{k: getattr(body, k) for k in VEHICLE_FIELDS}})
    background.add_task(model3d_auto_job, plate)
    return get_vehicle(plate)


@app.put("/api/vehicles/{plate}")
def update_vehicle(plate: str, body: VehicleIn, background: BackgroundTasks):
    row = get_vehicle_row(plate)
    values = [getattr(body, k) for k in VEHICLE_FIELDS]
    with db() as c:
        c.execute(f"UPDATE vehicles SET {', '.join(k + ' = ?' for k in VEHICLE_FIELDS)} WHERE plate = ?",
                  (*values, row["plate"]))
    # Si cambia el coche (marca/modelo) y el modelo 3D se eligió solo, buscar otro
    if (row["brand"], row["model"]) != (body.brand, body.model):
        old = json.loads(row["model3d"]) if row["model3d"] else {}
        if not old or old.get("auto") or old.get("status") in ("none", "error"):
            _set_model3d(row["plate"], None)
            background.add_task(model3d_auto_job, row["plate"])
    return get_vehicle(row["plate"])


@app.delete("/api/vehicles/{plate}")
def delete_vehicle(plate: str):
    row = get_vehicle_row(plate)
    with db() as c:
        ids = [r["id"] for r in c.execute("SELECT id FROM inspections WHERE plate = ?", (row["plate"],))]
        c.execute("DELETE FROM inspections WHERE plate = ?", (row["plate"],))
        c.execute("DELETE FROM vehicles WHERE plate = ?", (row["plate"],))
    for i in ids:
        shutil.rmtree(UPLOADS / i, ignore_errors=True)
    return {"deleted": row["plate"], "inspections_deleted": len(ids)}


@app.get("/api/inspections")
def list_inspections():
    with db() as c:
        rows = c.execute("SELECT id FROM inspections ORDER BY created_at DESC").fetchall()
    return [load(r["id"]) for r in rows]


@app.get("/api/inspections/{inspection_id}")
def get_inspection(inspection_id: str):
    insp = load(inspection_id)
    insp["processing"] = processing_state(insp)
    return insp


# Las inspecciones se guardan como un JSON por fila: cualquier cambio se hace con este
# cerrojo (cargar -> modificar -> guardar) para que dos peticiones simultáneas
# (p. ej. foto del flanco y de la banda a la vez) no se pisen.
LOCK = threading.Lock()


@app.post("/api/inspections/{inspection_id}/tyres/{position}")
def upload_tyre(
    inspection_id: str,
    position: str,
    background: BackgroundTasks,
    sidewall: Optional[UploadFile] = File(None),
    tread: Optional[UploadFile] = File(None),
    code: Optional[str] = Form(None),
    inner: Optional[float] = Form(None),
    center: Optional[float] = Form(None),
    outer: Optional[float] = Form(None),
    lidar: Optional[str] = Form(None),
):
    """Guarda las fotos y responde al momento. La lectura del flanco (N2) se hace en segundo
    plano: la app ve sidewall_status = "analyzing" y consulta hasta que pasa a "done"/"error"."""
    if position not in POSITIONS:
        raise HTTPException(400, f"Posición no válida. Usa una de: {', '.join(POSITIONS)}")
    with LOCK:
        insp = load(inspection_id)
        tyre = insp["tyres"].get(position, {})

        if sidewall:
            tyre["sidewall_photo"] = store_file(inspection_id, sidewall, f"{position}_sidewall_{uuid.uuid4().hex[:4]}")
            tyre["sidewall_status"] = "analyzing"
            tyre.pop("sidewall", None)
            tyre.pop("sidewall_error", None)
            background.add_task(sidewall_job, inspection_id, position, tyre["sidewall_photo"])
        if tread:
            tyre["tread_photo"] = store_file(inspection_id, tread, f"{position}_tread_{uuid.uuid4().hex[:4]}")
            tyre["tread_status"] = "analyzing"
            tyre.pop("tread_mm", None)
            tyre.pop("tread_error", None)
            tyre.pop("tread_reference", None)
            tyre.pop("tread_notes", None)
            tyre.pop("lidar", None)
            if lidar:  # medida del LiDAR del iPhone hecha en la misma toma (JSON)
                try:
                    tyre["lidar"] = json.loads(lidar)
                except json.JSONDecodeError:
                    pass
            background.add_task(tread_job, inspection_id, position, tyre["tread_photo"])

        # Entrada manual: solo para pruebas y para el script de corrección (la app no la usa)
        if code:
            tyre["sidewall"] = {**parse_tyre_code(code), "source": "manual"}
            tyre["sidewall_status"] = "done"
            tyre.pop("sidewall_error", None)
        zones = {k: v for k, v in {"inner": inner, "center": center, "outer": outer}.items() if v is not None}
        if zones:
            tyre["tread_mm"] = {**tyre.get("tread_mm", {}), **zones}
            tyre["tread_source"] = "manual"
            tyre["tread_status"] = "done"
            tyre.pop("tread_error", None)

        update_status(tyre)
        insp["tyres"][position] = tyre
        save(insp)
    return insp


def photo_path(url: str) -> Path:
    return UPLOADS / url.replace("/files/", "", 1)


def sidewall_job(inspection_id: str, position: str, photo_url: str) -> None:
    """Lee el flanco con IA (lento) fuera del cerrojo y guarda el resultado al terminar."""
    try:
        result, error = ai_vision.read_sidewall(photo_path(photo_url)), None
        if not result.get("valid"):
            error = ". ".join(result.get("errors") or []) or "Lectura dudosa"
    except ai_vision.VisionError as e:
        result, error = None, str(e)
    except Exception as e:  # nunca dejar la rueda en "analyzing" para siempre
        result, error = None, f"Error inesperado al leer la foto: {e}"
    with LOCK:
        try:
            insp = load(inspection_id)
        except HTTPException:
            return  # la inspección se borró mientras se analizaba
        tyre = insp["tyres"].get(position) or {}
        if tyre.get("sidewall_photo") != photo_url:
            return  # se ha hecho otra foto mientras tanto: este resultado ya no vale
        if result is not None:
            tyre["sidewall"] = result
        if error:
            tyre["sidewall_error"] = error
        else:
            tyre.pop("sidewall_error", None)
        tyre["sidewall_status"] = "error" if error else "done"
        insp["tyres"][position] = tyre
        save(insp)


def update_status(tyre: dict) -> None:
    mm = [v for v in (tyre.get("tread_mm") or {}).values() if v is not None]
    tyre["status"] = tread_status(min(mm)) if mm else None


def tread_job(inspection_id: str, position: str, photo_url: str) -> None:
    """Estima la profundidad del dibujo (N3) con IA fuera del cerrojo y actualiza el semáforo."""
    lidar = None
    try:
        tyre0 = load(inspection_id)["tyres"].get(position) or {}
        lidar = tyre0.get("lidar")
        # La medida del neumático (205/55 R16) da escala real y el máximo posible de profundidad
        result, error = ai_vision.estimate_tread(photo_path(photo_url), lidar=lidar, size=tyre0.get("sidewall")), None
    except ai_vision.VisionError as e:
        result, error = None, str(e)
    except Exception as e:
        result, error = None, f"Error inesperado al medir la banda: {e}"
    # Plan B: sin IA (cuota agotada, saturada...), vale la medida del LiDAR si es fiable
    if result is None and lidar and lidar.get("confidence") in ("alta", "media"):
        z = lidar.get("zones_mm") or {}
        if all(isinstance(z.get(k), (int, float)) for k in ("inner", "center", "outer")):
            result = {"mm": {k: round(float(z[k]), 1) for k in ("inner", "center", "outer")},
                      "source": "lidar", "reference": f"LiDAR del iPhone (confianza {lidar['confidence']})",
                      "notes": f"Sin IA ({error}); medida solo con el relieve del LiDAR"}
            error = None
    with LOCK:
        try:
            insp = load(inspection_id)
        except HTTPException:
            return
        tyre = insp["tyres"].get(position) or {}
        if tyre.get("tread_photo") != photo_url:
            return
        if result is not None:
            tyre["tread_mm"] = result["mm"]
            tyre.pop("tread_twi_photo", None)
            if result.get("twi"):  # foto con los puntos del testigo marcados, para comprobarlo
                dest = photo_path(photo_url).with_name(f"{position}_tread_twi.jpg")
                if ai_vision.draw_twi(photo_path(photo_url), result["twi"], dest):
                    tyre["tread_twi_photo"] = f"/files/{inspection_id}/{dest.name}"
                tyre["tread_twi"] = result["twi"]
            if result.get("scale_mm_per_px"):
                tyre["tread_scale_mm_per_px"] = result["scale_mm_per_px"]
            tyre["tread_source"] = result.get("source", "ia_estimate")
            if result.get("reference"):
                tyre["tread_reference"] = result["reference"]
            if result.get("notes"):
                tyre["tread_notes"] = result["notes"]
        if error:
            tyre["tread_error"] = error
        else:
            tyre.pop("tread_error", None)
        tyre["tread_status"] = "error" if error else "done"
        update_status(tyre)
        insp["tyres"][position] = tyre
        save(insp)


@app.post("/api/inspections/{inspection_id}/tyres/{position}/analyze-tread")
def reanalyze_tread(inspection_id: str, position: str, background: BackgroundTasks):
    """Vuelve a medir la profundidad de una foto de banda ya subida (en segundo plano)."""
    if position not in POSITIONS:
        raise HTTPException(400, f"Posición no válida. Usa una de: {', '.join(POSITIONS)}")
    with LOCK:
        insp = load(inspection_id)
        tyre = insp["tyres"].get(position)
        if not tyre or not tyre.get("tread_photo"):
            raise HTTPException(404, "Esta rueda no tiene foto de la banda")
        tyre["tread_status"] = "analyzing"
        tyre.pop("tread_error", None)
        save(insp)
    terminal_queue.bypass_cache(90)  # que repita la consulta de verdad
    background.add_task(tread_job, inspection_id, position, tyre["tread_photo"])
    return insp


@app.post("/api/inspections/{inspection_id}/tyres/{position}/analyze")
def reanalyze_tyre(inspection_id: str, position: str, background: BackgroundTasks):
    """Vuelve a leer el flanco de una foto ya subida (en segundo plano)."""
    with LOCK:
        insp = load(inspection_id)
        tyre = insp["tyres"].get(position)
        if not tyre or not tyre.get("sidewall_photo"):
            raise HTTPException(404, "Esta rueda no tiene foto del flanco")
        tyre["sidewall_status"] = "analyzing"
        tyre.pop("sidewall_error", None)
        save(insp)
    terminal_queue.bypass_cache(90)  # que repita la consulta de verdad
    background.add_task(sidewall_job, inspection_id, position, tyre["sidewall_photo"])
    return insp


# ---------- Medidas por eje (una foto sirve para varias ruedas) ----------
# insp["sizes"] = {"all": {...}} o {"all": {...}, "rear": {...}}
#   cada entrada: {"photo": url, "status": "analyzing"|"done"|"error", "sidewall": {...}, "error": "..."}
# "all" se aplica a las 4 ruedas; si existe "rear", las traseras usan esa.

SIZE_AXLES = ("all", "rear")


def apply_sizes(insp: dict) -> None:
    """Copia la medida leída a cada rueda (lo usan el informe y la web)."""
    sizes = insp.get("sizes") or {}
    for pos in POSITIONS:
        entry = sizes.get("rear") if pos.startswith("rear") and "rear" in sizes else sizes.get("all")
        tyre = insp["tyres"].setdefault(pos, {})
        if tyre.get("sidewall", {}).get("source") == "manual":
            continue
        if entry and entry.get("status") == "done" and entry.get("sidewall"):
            tyre["sidewall"] = {**entry["sidewall"], "from_size": "rear" if entry is sizes.get("rear") else "all"}
        else:
            tyre.pop("sidewall", None)


def size_job(inspection_id: str, axle: str, photo_url: str) -> None:
    try:
        result, error = ai_vision.read_sidewall(photo_path(photo_url)), None
        if not result.get("valid"):
            error = ". ".join(result.get("errors") or []) or "Lectura dudosa"
    except ai_vision.VisionError as e:
        result, error = None, str(e)
    except Exception as e:
        result, error = None, f"Error inesperado al leer la foto: {e}"
    with LOCK:
        try:
            insp = load(inspection_id)
        except HTTPException:
            return
        entry = (insp.get("sizes") or {}).get(axle)
        if not entry or entry.get("photo") != photo_url:
            return  # foto repetida o eje eliminado mientras se leía
        entry.update({"status": "error" if error else "done", "sidewall": result, "error": error})
        apply_sizes(insp)
        save(insp)


@app.post("/api/inspections/{inspection_id}/size/{axle}")
def upload_size(inspection_id: str, axle: str, background: BackgroundTasks, photo: UploadFile = File(...)):
    """Foto del flanco con la medida. axle = all (las 4 ruedas) o rear (solo traseras)."""
    if axle not in SIZE_AXLES:
        raise HTTPException(400, "Eje no válido. Usa all o rear")
    with LOCK:
        insp = load(inspection_id)
        url = store_file(inspection_id, photo, f"size_{axle}_{uuid.uuid4().hex[:4]}")
        insp.setdefault("sizes", {})[axle] = {"photo": url, "status": "analyzing", "sidewall": None, "error": None}
        apply_sizes(insp)
        save(insp)
    background.add_task(size_job, inspection_id, axle, url)
    return insp


@app.post("/api/inspections/{inspection_id}/size/{axle}/analyze")
def reanalyze_size(inspection_id: str, axle: str, background: BackgroundTasks):
    with LOCK:
        insp = load(inspection_id)
        entry = (insp.get("sizes") or {}).get(axle)
        if not entry:
            raise HTTPException(404, "No hay foto de la medida para este eje")
        entry.update({"status": "analyzing", "error": None})
        save(insp)
    terminal_queue.bypass_cache(90)  # que repita la consulta de verdad
    background.add_task(size_job, inspection_id, axle, entry["photo"])
    return insp


class DotIn(BaseModel):
    dot: str  # 4 cifras: semana + año, p. ej. "4921"


@app.post("/api/inspections/{inspection_id}/size/{axle}/dot")
def set_size_dot(inspection_id: str, axle: str, body: DotIn):
    """El mecánico escribe la fecha DOT cuando la IA no la ha podido leer."""
    dot = re.sub(r"\D", "", body.dot)
    if len(dot) != 4 or not 1 <= int(dot[:2]) <= 53:
        raise HTTPException(400, "Escribe las 4 cifras del DOT: semana (01-53) y año, p. ej. 4921")
    with LOCK:
        insp = load(inspection_id)
        entry = (insp.get("sizes") or {}).get(axle)
        if not entry or not (entry.get("sidewall") or {}).get("width_mm"):
            raise HTTPException(400, "Primero tiene que leerse la medida")
        sw = entry["sidewall"]
        size_txt = f"{sw['width_mm']}/{sw['aspect_pct']} R{sw['rim_in']} {sw.get('load_index') or ''}{sw.get('speed_symbol') or ''}"
        parsed = parse_tyre_code(f"{size_txt} DOT {dot}")
        if not parsed.get("dot_year"):
            raise HTTPException(400, "; ".join(parsed.get("errors") or ["Fecha DOT no válida"]))
        entry["sidewall"] = {**sw, **{k: parsed.get(k) for k in ("dot_week", "dot_year", "age_years")},
                             "raw": parsed["raw"], "dot_status": "manual"}
        entry["status"], entry["error"] = "done", None
        apply_sizes(insp)
        save(insp)
    return insp


@app.delete("/api/inspections/{inspection_id}/size/{axle}")
def delete_size(inspection_id: str, axle: str):
    """Quitar la medida distinta de las traseras (vuelven a usar la de "all")."""
    with LOCK:
        insp = load(inspection_id)
        (insp.get("sizes") or {}).pop(axle, None)
        apply_sizes(insp)
        save(insp)
    return insp


# ---------- Modelo 3D real del coche (Sketchfab) ----------
# vehicles.model3d = JSON {"uid", "name", "author", "license", "viewer_url", "status": "downloading"|"ready"|"error", "auto": bool}
MODELS3D = DATA / "models3d"
MODELS3D.mkdir(parents=True, exist_ok=True)


def model3d_public(raw) -> Optional[dict]:
    """Lo que necesitan la app y la web: URL del GLB y créditos (solo si ya está descargado)."""
    if not raw:
        return None
    m = json.loads(raw)
    if m.get("status") != "ready":
        return {"status": m.get("status"), "name": m.get("name"), "error": m.get("error")}
    credit = f"Modelo 3D: «{m.get('name')}» por {m.get('author')} · {m.get('license')} (Sketchfab)"
    out = {**{k: m.get(k) for k in ("uid", "name", "author", "license", "viewer_url", "auto", "match_score", "match_reason")},
           "status": "ready", "url": f"/models3d/{m['uid']}.glb", "credit": credit}
    out["approximate"] = m.get("match_score") is not None and m["match_score"] < EXACT_MATCH
    return out


def _set_model3d(plate: str, data: Optional[dict]) -> None:
    with db() as c:
        c.execute("UPDATE vehicles SET model3d = ? WHERE plate = ?",
                  (json.dumps(data, ensure_ascii=False) if data else None, plate))


def model3d_search(row) -> dict:
    """Busca el modelo 3D que más se parece al coche. En caché: se hace una vez por marca/modelo/año.

    1. Ficha del coche con IA (generación, carrocería, búsquedas en inglés)
    2. Búsqueda en Sketchfab con esas búsquedas + las de siempre, filtro y puntuación por nombre
    3. La IA compara las miniaturas de los mejores con el coche y los reordena
    Devuelve {"profile": {...} | None, "candidates": [...]}
    """
    brand, model, year = row["brand"], row["model"], row["year"]
    year_i = int(year) if str(year or "").isdigit() else None
    key = f"v2|{(brand or '').lower()}|{(model or '').lower()}|{year_i or ''}"
    with db() as c:
        cached = c.execute("SELECT data FROM model3d_searches WHERE query = ?", (key,)).fetchone()
    if cached:
        return json.loads(cached["data"])
    # Datos extra de la matrícula (puertas, versiones) si los hay
    with db() as c:
        lk = c.execute("SELECT data FROM plate_lookups WHERE plate = ?", (row["plate"],)).fetchone()
    extra = json.loads(lk["data"]) if lk else {}
    info = {"brand": brand, "model": model, "year": year_i, "fuel": row["fuel"], "engine": row["engine"],
            "doors": extra.get("doors"), "versions": extra.get("versions")}
    profile = model_match.vehicle_profile(info)
    found = sketchfab.search_candidates(brand, model, year_i, extra_queries=(profile or {}).get("queries"), limit=12)
    found = model_match.rerank(profile, info, found)[: sketchfab.SHOW_MAX]
    result = {"profile": profile, "candidates": found}
    with db() as c:
        c.execute("INSERT OR REPLACE INTO model3d_searches VALUES (?, ?, ?)",
                  (key, json.dumps(result, ensure_ascii=False), datetime.now().isoformat(timespec="seconds")))
    return result


def model3d_candidates(row) -> list:
    return model3d_search(row)["candidates"]


def model3d_download_job(plate: str, cand: dict, auto: bool) -> None:
    try:
        sketchfab.download(cand["uid"], MODELS3D)
        _set_model3d(plate, {**cand, "status": "ready", "auto": auto})
    except Exception as e:
        _set_model3d(plate, {**cand, "status": "error", "error": str(e), "auto": auto})


AUTO_MIN_SCORE = 8  # sin IA: marca y modelo en el nombre (7) + algo de calidad/popularidad
AUTO_MIN_MATCH = 5   # con IA: el mismo modelo aunque no sea exacto (mejor que el genérico)
EXACT_MATCH = 7      # a partir de aquí se considera el coche correcto; por debajo, "aproximado"


def model3d_auto_job(plate: str) -> None:
    """Al dar de alta un vehículo: buscar su modelo real y, si hay uno claro, descargarlo."""
    if not sketchfab.configured():
        return
    with db() as c:
        row = c.execute("SELECT * FROM vehicles WHERE plate = ?", (plate,)).fetchone()
    if not row or row["model3d"] or not row["brand"] or not row["model"]:
        return
    _set_model3d(plate, {"status": "searching", "auto": True})
    try:
        cands = model3d_candidates(row)
    except Exception as e:  # cualquier fallo (Sketchfab, IA, red): nunca dejarlo «buscando» para siempre
        _set_model3d(plate, {"status": "error", "error": str(e) or type(e).__name__, "auto": True})
        return
    good = False
    if cands:
        top = cands[0]
        # Con la IA: nota visual >= 7 y mismo modelo. Sin la IA: puntuación por nombre.
        good = top["match_score"] >= AUTO_MIN_MATCH and top.get("match_same_model") if "match_score" in top else top["score"] >= AUTO_MIN_SCORE
    if good:
        _set_model3d(plate, {**cands[0], "status": "downloading", "auto": True})
        model3d_download_job(plate, cands[0], auto=True)
    else:
        _set_model3d(plate, {"status": "none", "auto": True})  # sin coincidencia clara: genérico


@app.get("/api/vehicles/{plate}/model3d/candidates")
def get_model3d_candidates(plate: str):
    """{"profile": ficha deducida por la IA, "candidates": [... con match_score y match_reason]}"""
    row = get_vehicle_row(plate)
    if not row["brand"] or not row["model"]:
        raise HTTPException(400, "Rellena primero la marca y el modelo del vehículo")
    try:
        return model3d_search(row)
    except sketchfab.SketchfabError as e:
        raise HTTPException(502, str(e))


@app.post("/api/vehicles/{plate}/model3d/auto")
def auto_model3d(plate: str, background: BackgroundTasks):
    row = get_vehicle_row(plate)
    _set_model3d(row["plate"], None)
    background.add_task(model3d_auto_job, row["plate"])
    return get_vehicle(row["plate"])


class Model3DChoice(BaseModel):
    uid: Optional[str] = None  # None = volver al modelo genérico


@app.post("/api/vehicles/{plate}/model3d")
def choose_model3d(plate: str, body: Model3DChoice, background: BackgroundTasks):
    row = get_vehicle_row(plate)
    if not body.uid:
        _set_model3d(row["plate"], {"status": "generic"})  # elegido a mano: no volver a buscar solo
        return get_vehicle(row["plate"])
    cands = model3d_candidates(row) if row["brand"] else []
    cand = next((c for c in cands if c["uid"] == body.uid), None)
    if not cand:
        raise HTTPException(404, "Ese modelo no está entre los candidatos de este vehículo")
    _set_model3d(row["plate"], {**cand, "status": "downloading", "auto": False})
    background.add_task(model3d_download_job, row["plate"], cand, False)
    return get_vehicle(row["plate"])


@app.post("/api/read-plate")
def read_plate_photo(photo: UploadFile = File(...)):
    """Lee la matrícula de una foto (para no tener que escribirla con guantes)."""
    tmp = DATA / f"plate_{uuid.uuid4().hex[:8]}.jpg"
    with tmp.open("wb") as f:
        shutil.copyfileobj(photo.file, f)
    try:
        plate = ai_vision.read_plate(tmp)
    except ai_vision.VisionError as e:
        raise HTTPException(502, str(e))
    finally:
        tmp.unlink(missing_ok=True)
    if not plate:
        raise HTTPException(422, "No se ve la matrícula en la foto. Acércate y que salga recta.")
    return {"plate": plate}


@app.get("/api/status")
def status():
    """Qué servicios externos están configurados."""
    import claude_cli
    return {"vision": ai_vision.configured() or claude_cli.available(), "plate_lookup": available_provider(),
            "claude_fallback": claude_cli.status(),
            "video_ai": damage_video.make_detector().provider if damage_video.available() else None}


def video_job(inspection_id: str, video_url: str) -> None:
    """N5: analiza el vídeo de 360° (motor de rodi-backend) y guarda los daños en la inspección."""
    try:
        insp = load(inspection_id)
        out = UPLOADS / inspection_id / "n5"
        damages, analysis = damage_video.analyze(photo_path(video_url), out, UPLOADS, plate=insp["plate"])
        error = None
    except Exception as e:  # nunca dejarlo en "analyzing"
        damages, analysis, error = None, None, str(e) or type(e).__name__
    with LOCK:
        try:
            insp = load(inspection_id)
        except HTTPException:
            return
        if insp.get("video") != video_url:
            return  # se ha subido otro vídeo mientras tanto
        prev = insp.get("video_analysis") or {}
        if error:
            insp["video_analysis"] = {**prev, "status": "error", "error": error}
        else:
            insp["damages"] = damages
            insp["video_analysis"] = {**analysis, "started_at": prev.get("started_at"),
                                      "finished_at": datetime.now().isoformat(timespec="seconds")}
        save(insp)


def start_video_analysis(insp: dict, background: BackgroundTasks) -> None:
    insp["damages"] = []
    if not damage_video.available():
        insp["video_analysis"] = {"status": "unavailable", "error": damage_video.IMPORT_ERROR or "IA no configurada"}
        return
    insp["video_analysis"] = {"status": "analyzing", "started_at": datetime.now().isoformat(timespec="seconds"),
                              "provider": damage_video.make_detector().provider}
    background.add_task(video_job, insp["id"], insp["video"])


@app.post("/api/inspections/{inspection_id}/video")
def upload_video(inspection_id: str, background: BackgroundTasks, video: UploadFile = File(...)):
    with LOCK:
        insp = load(inspection_id)
        insp["video"] = store_file(inspection_id, video, f"walkaround_{uuid.uuid4().hex[:4]}")
        start_video_analysis(insp, background)
        save(insp)
    return insp


@app.post("/api/inspections/{inspection_id}/video/analyze")
def reanalyze_video(inspection_id: str, background: BackgroundTasks):
    with LOCK:
        insp = load(inspection_id)
        if not insp.get("video"):
            raise HTTPException(400, "Esta inspección no tiene vídeo")
        if (insp.get("video_analysis") or {}).get("status") == "analyzing":
            return insp
        terminal_queue.bypass_cache(15 * 60)  # el vídeo tarda: que ningún lote salga de la caché
        start_video_analysis(insp, background)
        save(insp)
    return insp


class DamageReview(BaseModel):
    status: str  # confirmed | dismissed | review


@app.post("/api/inspections/{inspection_id}/damages/{damage_id}")
def review_damage(inspection_id: str, damage_id: int, body: DamageReview):
    """El mecánico confirma o descarta un daño (sobre todo los que la IA deja «a revisar»)."""
    if body.status not in ("confirmed", "dismissed", "review"):
        raise HTTPException(400, "Estado no válido")
    with LOCK:
        insp = load(inspection_id)
        d = next((d for d in insp.get("damages") or [] if d.get("id") == damage_id), None)
        if not d:
            raise HTTPException(404, "Daño no encontrado")
        d["status"] = body.status
        d["reviewed"] = body.status != d.get("ai_status")
        save(insp)
    return insp


@app.post("/api/inspections/{inspection_id}/complete")
def complete_inspection(inspection_id: str):
    with LOCK:
        insp = load(inspection_id)
        insp["status"] = "completed"
        save(insp)
    return insp


def public_url(request: Request) -> str:
    """URL pública del servidor (la del túnel si se usa). Se puede forzar con la variable PUBLIC_URL."""
    if os.environ.get("PUBLIC_URL"):
        return os.environ["PUBLIC_URL"].rstrip("/")
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host", request.headers.get("host", request.url.netloc))
    return f"{proto}://{host}"


@app.get("/api/inspections/{inspection_id}/report")
def get_report(inspection_id: str, request: Request):
    insp = load(inspection_id)
    report = build_report(insp)
    report["url"] = f"{public_url(request)}/report/?id={inspection_id}"
    with db() as c:
        row = c.execute("SELECT * FROM vehicles WHERE plate = ?", (insp["plate"],)).fetchone()
    v = dict(row) if row else {}
    report["vehicle"] = {
        "brand": v.get("brand"), "model": v.get("model"), "year": v.get("year"),
        "fuel": v.get("fuel"), "engine": v.get("engine"), "env_label": v.get("env_label"), "color": v.get("color"),
        "body_type": body_type(v.get("brand"), v.get("model")), "color_hex": color_hex(v.get("color")),
        "model3d": model3d_public(v.get("model3d")),
    }
    # Evidencias: fotos de la medida y de cada banda de rodadura
    report["photos"] = {
        "sizes": [{"axle": k, "url": e.get("photo"), "text": (e.get("sidewall") or {}).get("raw")}
                  for k, e in (insp.get("sizes") or {}).items() if e.get("photo")],
        "tread": {pos: t.get("tread_photo") for pos, t in insp["tyres"].items() if t.get("tread_photo")},
        "video": insp.get("video"),
    }
    report["damages"] = [d for d in insp.get("damages") or [] if d.get("status") != "dismissed"]
    report["video_analysis"] = insp.get("video_analysis")
    report["completed"] = insp.get("status") == "completed"
    report["processing"] = processing_state(insp)  # el informe no se muestra hasta que la IA termina
    return report


@app.get("/api/inspections/{inspection_id}/ficha.txt")
def get_ficha_txt(inspection_id: str):
    """Genera la ficha de entrada en formato .txt (estilo Rodi) con neumáticos y desperfectos."""
    insp = load(inspection_id)
    report = build_report(insp)
    with db() as c:
        row = c.execute("SELECT * FROM vehicles WHERE plate = ?", (insp["plate"],)).fetchone()
    v = dict(row) if row else {}
    veh_name = " ".join(x for x in (v.get("brand"), v.get("model"), v.get("year")) if x) or "No especificado"
    if v.get("color"):
        veh_name += f" ({v['color']})"
    damages = [d for d in (insp.get("damages") or []) if d.get("status") != "dismissed"]
    va = insp.get("video_analysis") or {}
    video_name = Path(insp["video"]).name if insp.get("video") else "inspección móvil"

    lines = [
        "FICHA DE ENTRADA - DESPERFECTOS DETECTADOS",
        f"Vehículo: {veh_name}",
        f"Matrícula: {insp['plate']}",
        f"Fecha: {insp['created_at']}",
        f"Fuente: {'vídeo 360° (' + video_name + ')' if insp.get('video') else 'fotos en taller'}",
        "",
        "NEUMÁTICOS:",
    ]
    for pos, t in report.get("tyres", {}).items():
        if t.get("measured"):
            mm = t["tread_mm"]
            lines.append(
                f"- {t['label']}: Int {mm.get('inner', '—')} / Cen {mm.get('center', '—')} / "
                f"Ext {mm.get('outer', '—')} mm -> {t['status_label']}"
                + (f" ({t['size_full']})" if t.get("size_full") else "")
            )
        else:
            lines.append(f"- {t['label']}: Pendiente de medir")

    lines += [
        "",
        "#  | Zona | Desperfecto | Seguridad | Dónde se ve",
        "---|------|-------------|-----------|------------",
    ]
    if damages:
        for d in damages:
            zone = d.get("part") or d.get("zone_label") or "General"
            desc = d.get("type_label") or "Desperfecto"
            if d.get("note"):
                desc += f": {d['note']}"
            conf = d.get("confidence") or ("Media" if d.get("status") == "review" else "Alta")
            where = d.get("timestamp") or d.get("time_range") or "-"
            lines.append(f"{d.get('id', '-')}  | {zone} | {desc} | {conf} | {where}")
    else:
        lines.append("-  | Sin desperfectos detectados | - | - | -")

    lines += ["", "Notas:"]
    if report.get("headline"):
        lines.append(f"- Resumen neumáticos: {report['headline']}")
    for rec in report.get("extra") or []:
        lines.append(f"- {rec}")
    if va.get("clean_zones"):
        lines.append(f"- Sin daños apreciables en: {', '.join(va['clean_zones']).lower()}.")
    if va.get("notes"):
        lines.append(f"- {va['notes']}")

    content = "\n".join(lines) + "\n"
    fname = f"ficha_{insp['plate']}_{inspection_id}.txt"
    return Response(
        content,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.get("/api/inspections/{inspection_id}/qr.svg")
def report_qr(inspection_id: str, request: Request):
    load(inspection_id)  # 404 si no existe
    url = f"{public_url(request)}/report/?id={inspection_id}"
    img = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return Response(buf.getvalue(), media_type="image/svg+xml")


@app.get("/api/parse")
def parse(code: str):
    """Prueba rápida del N1: /api/parse?code=205/55 R16 91V DOT 4B2X 3423"""
    return parse_tyre_code(code)


app.mount("/files", StaticFiles(directory=UPLOADS), name="files")
app.mount("/admin", StaticFiles(directory=BASE.parent / "admin", html=True), name="admin")
app.mount("/report", StaticFiles(directory=BASE.parent / "report", html=True), name="report")
# Visor 3D compartido (shared/car3d.js + modelos) y three.js para la web y el informe
app.mount("/shared", StaticFiles(directory=BASE.parent / "shared"), name="shared")
app.mount("/models3d", StaticFiles(directory=MODELS3D), name="models3d")
THREE_DIR = BASE.parent / "mobile" / "node_modules" / "three"
if THREE_DIR.exists():
    app.mount("/vendor/three", StaticFiles(directory=THREE_DIR), name="three")


@app.get("/")
def root():
    return RedirectResponse("/admin/")
