"""Nivel 5: vídeo 360° -> ficha de entrada con daños localizados.

Pipeline:
  1. extraer_frames      muestrea el vídeo a `fps_muestreo`
  2. elegir_nitidos      descarta borrosos y se queda con el más nítido por tramo
  3. detector.analizar   vista del coche + daños por fotograma (LLM)
  4. agrupar             junta el mismo daño visto en varios fotogramas
  5. ficha               JSON final + recortes de cada daño
"""
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from .schemas import Dano, FichaEntrada, ZONAS

# Ajustes de velocidad (se pueden cambiar en el .env)
WORKERS = int(os.getenv("RODI_WORKERS", "8"))          # llamadas simultáneas al LLM
VENTANA_S = float(os.getenv("RODI_VENTANA_S", "1.5"))  # 1 fotograma por cada X segundos
MAX_LADO = int(os.getenv("RODI_MAX_LADO", "1280"))     # px del lado mayor enviado al LLM


@dataclass
class Frame:
    idx: int
    t: float              # instante en segundos
    img: np.ndarray       # BGR
    nitidez: float


def nitidez(img: np.ndarray) -> float:
    """Varianza del Laplaciano: valores bajos = imagen movida o desenfocada."""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    g = cv2.resize(g, (640, int(640 * g.shape[0] / g.shape[1])))  # comparable entre resoluciones
    return float(cv2.Laplacian(g, cv2.CV_64F).var())


def extraer_frames(ruta: str, fps_muestreo: float = 6.0) -> tuple[list[Frame], float]:
    if not Path(ruta).is_file():
        raise ValueError(f"No existe el archivo: {Path(ruta).resolve()}")
    cap = cv2.VideoCapture(ruta)
    if not cap.isOpened():
        raise ValueError(f"OpenCV no puede leer el vídeo (¿códec HEVC/.mov?). "
                         f"Prueba: ffmpeg -i \"{ruta}\" -c:v libx264 salida.mp4")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    paso = max(1, round(fps / fps_muestreo))
    frames, i = [], 0
    while True:
        ok = cap.grab()
        if not ok:
            break
        if i % paso == 0:
            ok, img = cap.retrieve()
            if ok:
                frames.append(Frame(i, i / fps, img, nitidez(img)))
        i += 1
    cap.release()
    return frames, (total or i) / fps


def elegir_nitidos(frames: list[Frame], ventana_s: float = 1.0,
                   umbral_relativo: float = 0.35) -> list[Frame]:
    """El más nítido de cada ventana de tiempo, descartando los muy borrosos.

    El umbral es relativo a la mediana del vídeo, así funciona con vídeos
    oscuros o claros sin retocar números. Ajustar mirando los descartados.
    """
    if not frames:
        return []
    mediana = float(np.median([f.nitidez for f in frames]))
    validos = [f for f in frames if f.nitidez >= umbral_relativo * mediana]
    mejores: dict[int, Frame] = {}
    for f in validos:
        k = int(f.t // ventana_s)
        if k not in mejores or f.nitidez > mejores[k].nitidez:
            mejores[k] = f
    return [mejores[k] for k in sorted(mejores)]


def _jpeg(img: np.ndarray, max_lado: int = MAX_LADO) -> bytes:
    h, w = img.shape[:2]
    s = min(1.0, max_lado / max(h, w))
    if s < 1:
        img = cv2.resize(img, (int(w * s), int(h * s)))
    return cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes()


def _recortar(img: np.ndarray, caja, margen: float = 0.15) -> np.ndarray:
    if not caja:
        return img
    h, w = img.shape[:2]
    x1, y1, x2, y2 = caja
    dx, dy = (x2 - x1) * margen, (y2 - y1) * margen
    x1, x2 = max(0, int((x1 - dx) * w)), min(w, int((x2 + dx) * w))
    y1, y2 = max(0, int((y1 - dy) * h)), min(h, int((y2 + dy) * h))
    return img[y1:y2, x1:x2] if x2 > x1 and y2 > y1 else img


def agrupar(detecciones, ventana_s: float = 3.0) -> list[dict]:
    """Junta detecciones de la misma zona y tipo cercanas en el tiempo.

    detecciones: lista de (frame, vista, DanoFrame).
    Devuelve un grupo por daño real con su mejor aparición.
    """
    grupos: list[dict] = []
    for frame, vista, d in sorted(detecciones, key=lambda x: x[0].t):
        g = next((g for g in grupos
                  if g["zona"] == vista and g["tipo"] == d.tipo
                  and frame.t - g["ultimo_t"] <= ventana_s), None)
        if g is None:
            g = {"zona": vista, "tipo": d.tipo, "items": [], "ultimo_t": frame.t}
            grupos.append(g)
        g["items"].append((frame, d))
        g["ultimo_t"] = frame.t
    return grupos


def analizar_video(ruta: str, detector, salida_dir: str = "salida",
                   confianza_min: float = 0.5, min_apariciones: int = 1,
                   fps_muestreo: float = 6.0) -> FichaEntrada:
    frames, duracion = extraer_frames(ruta, fps_muestreo)
    return _analizar(Path(ruta).name, frames, duracion, detector, salida_dir,
                     confianza_min, min_apariciones)


def analizar_imagenes(rutas: list[str], detector, salida_dir: str = "salida",
                      confianza_min: float = 0.5) -> FichaEntrada:
    """Mismo pipeline para fotos sueltas (fotos clave o foto de detalle)."""
    frames = []
    for i, r in enumerate(rutas):
        img = cv2.imread(r)
        if img is not None:
            frames.append(Frame(i, float(i), img, nitidez(img)))
    return _analizar("imagenes", frames, float(len(frames)), detector, salida_dir,
                     confianza_min, 1, seleccionar=False)


def _analizar(nombre, frames, duracion, detector, salida_dir, confianza_min,
              min_apariciones, seleccionar=True) -> FichaEntrada:
    elegidos = elegir_nitidos(frames, ventana_s=VENTANA_S) if seleccionar else frames

    # Llamadas al detector en paralelo: el tiempo total pasa de
    # (n_frames × t_llamada) a unas (n_frames / WORKERS) × t_llamada.
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        resultados = list(pool.map(lambda f: detector.analizar(_jpeg(f.img)), elegidos))

    detecciones, vistas = [], set()
    for f, r in zip(elegidos, resultados):
        vistas.add(r.vista)
        for d in r.danos:
            if d.confianza >= confianza_min:
                detecciones.append((f, r.vista, d))

    out = Path(salida_dir)
    out.mkdir(parents=True, exist_ok=True)
    danos = []
    for g in agrupar(detecciones):
        if len(g["items"]) < min_apariciones:
            continue
        # mejor aparición: confianza alta y fotograma nítido
        frame, d = max(g["items"], key=lambda x: (x[1].confianza, x[0].nitidez))
        n = len(danos) + 1
        foto = out / f"{Path(nombre).stem}_dano_{n}.jpg"
        cv2.imwrite(str(foto), _recortar(frame.img, d.caja))
        danos.append(Dano(
            id=n, zona=g["zona"], tipo=g["tipo"], pieza=d.pieza,
            instante_s=round(frame.t, 2),
            confianza=round(max(x[1].confianza for x in g["items"]), 2),
            apariciones=len(g["items"]), foto=str(foto),
        ))

    principales = [z for z in ZONAS if z != "desconocida"]
    cubiertas = [z for z in principales if z in vistas]
    return FichaEntrada(
        video=nombre, duracion_s=round(duracion, 2), frames_analizados=len(elegidos),
        zonas_cubiertas=cubiertas,
        zonas_sin_cobertura=[z for z in principales if z not in vistas],
        danos=danos,
    )