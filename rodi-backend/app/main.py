"""API del backend. Arrancar con:  uvicorn app.main:app --reload --host 0.0.0.0

Endpoints:
  GET  /health                 comprobar que está vivo
  POST /api/damage/video       sube un vídeo 360° -> ficha de daños (JSON)
  POST /api/damage/images      sube fotos (clave o de detalle) -> ficha
  GET  /salida/<fichero>       recortes de los daños
"""
import shutil
import tempfile
import uuid
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from rodi.damage import analizar_imagenes, analizar_video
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
    destino = carpeta / Path(upload.filename or "fichero").name
    with destino.open("wb") as f:
        shutil.copyfileobj(upload.file, f)
    return destino


def _urls(ficha: FichaEntrada) -> FichaEntrada:
    for d in ficha.danos:
        if d.foto:
            d.foto = "/salida/" + Path(d.foto).relative_to(SALIDA).as_posix()
    return ficha


@app.get("/health")
def health():
    return {"ok": True, "detector": type(detector).__name__}


@app.post("/api/damage/video", response_model=FichaEntrada)
def damage_video(video: UploadFile = File(...)):
    with tempfile.TemporaryDirectory() as tmp:
        ruta = _guardar(video, Path(tmp))
        try:
            ficha = analizar_video(str(ruta), detector, salida_dir=str(SALIDA / uuid.uuid4().hex[:8]))
        except ValueError as e:
            raise HTTPException(400, str(e))
        except RuntimeError as e:  # todos los modelos del LLM saturados
            raise HTTPException(503, str(e))
    return _urls(ficha)


@app.post("/api/damage/images", response_model=FichaEntrada)
def damage_images(imagenes: list[UploadFile] = File(...)):
    with tempfile.TemporaryDirectory() as tmp:
        rutas = [str(_guardar(f, Path(tmp))) for f in imagenes]
        ficha = analizar_imagenes(rutas, detector, salida_dir=str(SALIDA / uuid.uuid4().hex[:8]))
    return _urls(ficha)
