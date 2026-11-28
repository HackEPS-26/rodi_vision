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

BASE = Path(__file__).parent
DATA = BASE / "data"
UPLOADS = DATA / "uploads"
UPLOADS.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA / "rodi.db"

POSITIONS = ["front_left", "front_right", "rear_left", "rear_right"]

app = FastAPI(title="Rodi Vision API")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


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
    for col in ("year", "fuel", "color", "vin", "engine", "env_label"):
        if col not in existing:
            c.execute(f"ALTER TABLE vehicles ADD COLUMN {col} TEXT")
    c.execute("CREATE TABLE IF NOT EXISTS plate_lookups (plate TEXT PRIMARY KEY, data TEXT, created_at TEXT)")
    # Inspecciones antiguas: normalizar matrícula y crear su vehículo si no existe
    for row in c.execute("SELECT id, plate, created_at FROM inspections").fetchall():
        p = norm_plate(row["plate"])
        c.execute("UPDATE inspections SET plate = ? WHERE id = ?", (p, row["id"]))
        c.execute("INSERT OR IGNORE INTO vehicles (plate, created_at) VALUES (?, ?)", (p, row["created_at"]))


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
    data = {k: v for k, v in insp.items() if k not in ("id", "plate", "created_at", "status")}
    with db() as c:
        c.execute(
            "UPDATE inspections SET plate = ?, status = ?, data = ? WHERE id = ?",
            (insp["plate"], insp["status"], json.dumps(data, ensure_ascii=False), insp["id"]),
        )


def store_file(inspection_id: str, upload: UploadFile, name: str) -> str:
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
def create_inspection(body: NewInspection):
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


def inspection_summary(insp: dict) -> dict:
    r = build_report(insp)
    return {
        "id": insp["id"], "created_at": insp["created_at"], "status": insp["status"],
        "report_status": r["status"], "report_status_label": r["status_label"],
        "headline": r["headline"], "measured": r["measured"],
        "has_video": bool(insp.get("video")),
    }


def vehicle_dict(row, with_inspections: bool = False) -> dict:
    v = {k: row[k] for k in ("plate", "created_at", *VEHICLE_FIELDS)}
    v["body_type"] = body_type(v.get("brand"), v.get("model"))  # para el modelo 3D
    v["color_hex"] = color_hex(v.get("color"))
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
def create_vehicle(body: VehicleIn):
    plate = norm_plate(body.plate or "")
    if not plate:
        raise HTTPException(400, "Falta la matrícula")
    with db() as c:
        if c.execute("SELECT 1 FROM vehicles WHERE plate = ?", (plate,)).fetchone():
            raise HTTPException(409, f"Ya existe un vehículo con la matrícula {plate}")
    insert_vehicle({"plate": plate, **{k: getattr(body, k) for k in VEHICLE_FIELDS}})
    return get_vehicle(plate)


@app.put("/api/vehicles/{plate}")
def update_vehicle(plate: str, body: VehicleIn):
    row = get_vehicle_row(plate)
    values = [getattr(body, k) for k in VEHICLE_FIELDS]
    with db() as c:
        c.execute(f"UPDATE vehicles SET {', '.join(k + ' = ?' for k in VEHICLE_FIELDS)} WHERE plate = ?",
                  (*values, row["plate"]))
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
    return load(inspection_id)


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
):
    """Guarda las fotos y responde al momento. La lectura del flanco (N2) se hace en segundo
    plano: la app ve sidewall_status = "analyzing" y consulta hasta que pasa a "done"/"error"."""
    if position not in POSITIONS:
        raise HTTPException(400, f"Posición no válida. Usa una de: {', '.join(POSITIONS)}")
    with LOCK:
        insp = load(inspection_id)
        tyre = insp["tyres"].get(position, {})

        if sidewall:
            tyre["sidewall_photo"] = store_file(inspection_id, sidewall, f"{position}_sidewall")
            tyre["sidewall_status"] = "analyzing"
            tyre.pop("sidewall", None)
            tyre.pop("sidewall_error", None)
            background.add_task(sidewall_job, inspection_id, position, tyre["sidewall_photo"])
        if tread:
            tyre["tread_photo"] = store_file(inspection_id, tread, f"{position}_tread")
            tyre["tread_status"] = "analyzing"
            tyre.pop("tread_mm", None)
            tyre.pop("tread_error", None)
            tyre.pop("tread_reference", None)
            tyre.pop("tread_notes", None)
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
    try:
        result, error = ai_vision.estimate_tread(photo_path(photo_url)), None
    except ai_vision.VisionError as e:
        result, error = None, str(e)
    except Exception as e:
        result, error = None, f"Error inesperado al medir la banda: {e}"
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
    background.add_task(size_job, inspection_id, axle, entry["photo"])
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


@app.get("/api/status")
def status():
    """Qué servicios externos están configurados."""
    return {"vision": ai_vision.configured(), "plate_lookup": available_provider()}


@app.post("/api/inspections/{inspection_id}/video")
def upload_video(inspection_id: str, video: UploadFile = File(...)):
    with LOCK:
        insp = load(inspection_id)
        insp["video"] = store_file(inspection_id, video, "walkaround")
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
        "body_type": body_type(v.get("brand"), v.get("model")), "color_hex": color_hex(v.get("color")),
    }
    return report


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
THREE_DIR = BASE.parent / "mobile" / "node_modules" / "three"
if THREE_DIR.exists():
    app.mount("/vendor/three", StaticFiles(directory=THREE_DIR), name="three")


@app.get("/")
def root():
    return RedirectResponse("/admin/")
