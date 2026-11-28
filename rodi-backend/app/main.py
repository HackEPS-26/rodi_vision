"""API del backend. Arrancar con:  uvicorn app.main:app --reload --host 0.0.0.0

Endpoints:
  GET  /health                 comprobar que está vivo
  POST /api/damage/video       vídeo 360° (+ campo "matricula") -> ficha de daños (JSON)
  POST /api/damage/images      fotos (+ campo "matricula") -> ficha
  GET  /api/vehiculos/<matr>   historial de fichas de un coche (entrada vs salida)
  GET  /salida/<MATR>/<MATR>_<fecha>/dano_N.jpg   recortes de los daños
"""
import re
import shutil
import tempfile
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from rodi.damage import analizar_imagenes, analizar_video, normalizar_matricula
from rodi.detectors import crear_detector
from rodi.schemas import FichaEntrada

load_dotenv()
SALIDA = Path("salida")
SALIDA.mkdir(exist_ok=True)

app = FastAPI(title="Rodi Vision API")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
app.mount("/salida", StaticFiles(directory=SALIDA), name="salida")
detector = crear_detector()


def _guardar(upload: UploadFile, carpeta: Path) -> Path:
    # nombre seguro para URL: sin espacios ni caracteres raros (p. ej. "WhatsApp Video ... .mp4")
    nombre = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(upload.filename or "fichero").name)
    destino = carpeta / nombre
    with destino.open("wb") as f:
        shutil.copyfileobj(upload.file, f)
    return destino


def _urls(ficha: FichaEntrada) -> FichaEntrada:
    for d in ficha.danos:
        if d.foto and not d.foto.startswith("/salida/"):
            d.foto = "/salida/" + Path(d.foto).relative_to(SALIDA).as_posix()
        if d.foto_detalle and not d.foto_detalle.startswith("/salida/"):
            d.foto_detalle = "/salida/" + Path(d.foto_detalle).relative_to(SALIDA).as_posix()
    if ficha.diagrama and not ficha.diagrama.startswith("/salida/"):
        ficha.diagrama = "/salida/" + Path(ficha.diagrama).relative_to(SALIDA).as_posix()
    return ficha


@app.get("/health")
def health():
    return {"ok": True, "detector": type(detector).__name__}


@app.post("/api/damage/video", response_model=FichaEntrada)
def damage_video(video: UploadFile = File(...), matricula: str = Form("")):
    with tempfile.TemporaryDirectory() as tmp:
        ruta = _guardar(video, Path(tmp))
        try:
            ficha = analizar_video(str(ruta), detector, salida_dir=str(SALIDA), matricula=matricula)
        except ValueError as e:
            raise HTTPException(400, str(e))
        except RuntimeError as e:  # todos los modelos del LLM saturados
            raise HTTPException(503, str(e))
    return _urls(ficha)


@app.post("/api/damage/images", response_model=FichaEntrada)
def damage_images(imagenes: list[UploadFile] = File(...), matricula: str = Form("")):
    with tempfile.TemporaryDirectory() as tmp:
        rutas = [str(_guardar(f, Path(tmp))) for f in imagenes]
        ficha = analizar_imagenes(rutas, detector, salida_dir=str(SALIDA), matricula=matricula)
    return _urls(ficha)


@app.get("/api/vehiculos/{matricula}", response_model=list[FichaEntrada])
def historial(matricula: str):
    """Todas las fichas de un coche, de la más reciente a la más antigua
    (sirve para comparar la entrada con la salida)."""
    carpeta = SALIDA / normalizar_matricula(matricula)
    fichas = [FichaEntrada.model_validate_json(f.read_text(encoding="utf-8"))
              for f in sorted(carpeta.glob("*/ficha.json"), reverse=True)]
    return [_urls(f) for f in fichas]
