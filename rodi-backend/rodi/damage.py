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
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from .diagrama import generar_svg
from .posicion import calcular_posicion
from .schemas import Dano, FichaEntrada, ZONAS

# Ajustes de velocidad (se pueden cambiar en el .env)
WORKERS = int(os.getenv("RODI_WORKERS", "8"))          # llamadas simultáneas al LLM
VENTANA_S = float(os.getenv("RODI_VENTANA_S", "1.5"))  # como mínimo X segundos entre fotogramas
# Tope por vídeo (cuota de la API): en vídeos largos se amplía la ventana.
MAX_FRAMES = int(os.getenv("RODI_MAX_FRAMES", "30"))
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


AMARILLO_RODI = (0, 204, 255)  # BGR


def _marcar(img: np.ndarray, caja, numero: int) -> np.ndarray:
    """Fotograma completo con el daño rodeado por una elipse y su número,
    para que se vea en qué parte del coche está aunque sea muy pequeño."""
    out = img.copy()
    if not caja:
        return out
    h, w = img.shape[:2]
    grosor = max(3, round(max(h, w) / 250))
    x1, y1, x2, y2 = caja
    cx, cy = int((x1 + x2) / 2 * w), int((y1 + y2) / 2 * h)
    # elipse algo más grande que la caja y con un mínimo, para que no tape el daño
    minimo = max(h, w) * 0.04
    ax = int(max((x2 - x1) * w * 0.75, minimo))
    ay = int(max((y2 - y1) * h * 0.75, minimo))
    cv2.ellipse(out, (cx, cy), (ax, ay), 0, 0, 360, (0, 0, 0), grosor + 4, cv2.LINE_AA)  # borde
    cv2.ellipse(out, (cx, cy), (ax, ay), 0, 0, 360, AMARILLO_RODI, grosor, cv2.LINE_AA)
    # número del daño en una pastilla junto a la elipse
    escala = max(h, w) / 900
    txt = str(numero)
    (tw, th), _ = cv2.getTextSize(txt, cv2.FONT_HERSHEY_SIMPLEX, escala, grosor)
    r = int(max(tw, th) * 0.9)
    px = min(w - r - 2, max(r + 2, cx + int(ax * 0.75)))
    py = min(h - r - 2, max(r + 2, cy - int(ay * 0.75)))
    cv2.circle(out, (px, py), r, AMARILLO_RODI, -1, cv2.LINE_AA)
    cv2.circle(out, (px, py), r, (0, 0, 0), 2, cv2.LINE_AA)
    cv2.putText(out, txt, (px - tw // 2, py + th // 2), cv2.FONT_HERSHEY_SIMPLEX,
                escala, (0, 0, 0), grosor, cv2.LINE_AA)
    return out


def _ampliar(img: np.ndarray, lado_min: int = 400) -> np.ndarray:
    """Los recortes de daños pequeños salen de pocos píxeles: se escalan para verse."""
    h, w = img.shape[:2]
    s = lado_min / max(1, min(h, w))
    return cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_CUBIC) if s > 1 else img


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
                   fps_muestreo: float = 6.0, matricula: str | None = None) -> FichaEntrada:
    frames, duracion = extraer_frames(ruta, fps_muestreo)
    return _analizar(Path(ruta).name, frames, duracion, detector, salida_dir,
                     confianza_min, min_apariciones, matricula=matricula)


def analizar_imagenes(rutas: list[str], detector, salida_dir: str = "salida",
                      confianza_min: float = 0.5, matricula: str | None = None) -> FichaEntrada:
    """Mismo pipeline para fotos sueltas (fotos clave o foto de detalle)."""
    frames = []
    for i, r in enumerate(rutas):
        img = cv2.imread(r)
        if img is not None:
            frames.append(Frame(i, float(i), img, nitidez(img)))
    return _analizar("imagenes", frames, float(len(frames)), detector, salida_dir,
                     confianza_min, 1, seleccionar=False, matricula=matricula)


def _analizar(nombre, frames, duracion, detector, salida_dir, confianza_min,
              min_apariciones, seleccionar=True, matricula=None) -> FichaEntrada:
    ventana = max(VENTANA_S, duracion / max(1, MAX_FRAMES))
    elegidos = elegir_nitidos(frames, ventana_s=ventana) if seleccionar else frames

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

    # Matrícula: la escrita a mano manda (sirve para corregir); si no, la leída en el vídeo.
    leida, lecturas = votar_matricula([r.matricula for r in resultados])
    if normalizar_matricula(matricula) != SIN_MATRICULA:
        matricula, origen = normalizar_matricula(matricula), "manual"
        lecturas = sum(1 for r in resultados if r.matricula == matricula)
    elif leida:
        matricula, origen = leida, "video"
    else:
        matricula, origen = SIN_MATRICULA, "ninguna"
    out, fecha = nueva_carpeta(salida_dir, matricula)
    danos = []
    for g in agrupar(detecciones):
        if len(g["items"]) < min_apariciones:
            continue
        # mejor aparición: confirmada antes que dudosa, luego confianza y nitidez.
        # Si algún fotograma lo ve claro, el daño queda confirmado.
        frame, d = max(g["items"], key=lambda x: (x[1].estado == "confirmado", x[1].confianza,
                                                   x[0].nitidez))
        n = len(danos) + 1
        foto = out / f"dano_{n}.jpg"                # fotograma completo con el daño marcado
        cv2.imwrite(str(foto), _marcar(frame.img, d.caja, n), [cv2.IMWRITE_JPEG_QUALITY, 88])
        detalle = None
        if d.caja:                                   # zoom ampliado, como apoyo
            detalle = out / f"dano_{n}_detalle.jpg"
            cv2.imwrite(str(detalle), _ampliar(_recortar(frame.img, d.caja, margen=0.6)))
        danos.append(Dano(
            id=n, zona=g["zona"], tipo=g["tipo"], pieza=d.pieza,
            instante_s=round(frame.t, 2),
            confianza=round(max(x[1].confianza for x in g["items"]), 2),
            apariciones=len(g["items"]), foto=str(foto),
            foto_detalle=str(detalle) if detalle else None,
            posicion=calcular_posicion(g["zona"], d.pieza),
            estado=d.estado, motivo=d.motivo,
        ))

    principales = [z for z in ZONAS if z != "desconocida"]
    cubiertas = [z for z in principales if z in vistas]
    ficha = FichaEntrada(
        matricula=matricula, matricula_origen=origen, matricula_lecturas=lecturas,
        fecha=fecha, video=nombre, duracion_s=round(duracion, 2), frames_analizados=len(elegidos),
        zonas_cubiertas=cubiertas,
        zonas_sin_cobertura=[z for z in principales if z not in vistas],
        danos=danos,
    )
    diagrama = out / "diagrama.svg"
    diagrama.write_text(generar_svg(ficha), encoding="utf-8")
    ficha.diagrama = str(diagrama)
    (out / "ficha.json").write_text(ficha.model_dump_json(indent=2), encoding="utf-8")
    return ficha


SIN_MATRICULA = "SIN_MATRICULA"


def normalizar_matricula(matricula: str | None) -> str:
    """'1234 abc' / '1234-ABC' -> '1234ABC'. Vacía -> SIN_MATRICULA."""
    m = re.sub(r"[^A-Za-z0-9]", "", matricula or "").upper()
    return m or SIN_MATRICULA


# Formatos españoles (sin guiones ni espacios, ya normalizados):
_MATRICULA_ES = re.compile(
    r"^\d{4}[BCDFGHJKLMNPRSTVWXYZ]{3}$"   # actual (desde 2000): 1234BCD
    r"|^[A-Z]{1,2}\d{4}[A-Z]{1,2}$"        # provincial (1971-2000): L1234AB, GI1234BC
    r"|^[A-Z]{1,2}\d{1,6}$"                # antigua (antes de 1971): M123456
)


def votar_matricula(lecturas: list[str | None]) -> tuple[str | None, int]:
    """La matrícula más repetida entre fotogramas (un fotograma suelto puede leer
    mal un carácter). Se prefieren las que tienen formato español válido."""
    validas = [normalizar_matricula(m) for m in lecturas if m]
    validas = [m for m in validas if m != SIN_MATRICULA and len(m) >= 4]
    if not validas:
        return None, 0
    candidatas = [m for m in validas if _MATRICULA_ES.match(m)] or validas
    mejor, n = Counter(candidatas).most_common(1)[0]
    return mejor, n


def nueva_carpeta(base: str, matricula: str) -> tuple[Path, str]:
    """Una carpeta por análisis, agrupadas por vehículo:

        <base>/<MATRICULA>/<MATRICULA>_<AAAAMMDD-HHMMSS>[_n]/
    """
    fecha = datetime.now().strftime("%Y%m%d-%H%M%S")
    padre = Path(base) / matricula
    carpeta, n = padre / f"{matricula}_{fecha}", 2
    while carpeta.exists():  # dos análisis del mismo coche en el mismo segundo
        carpeta, n = padre / f"{matricula}_{fecha}_{n}", n + 1
    carpeta.mkdir(parents=True)
    return carpeta, fecha