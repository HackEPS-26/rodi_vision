"""Nivel 5: vídeo 360° -> ficha de entrada con daños localizados.

Pipeline:
  1. extraer_frames      muestrea el vídeo a `fps_muestreo`
  2. elegir_nitidos      descarta borrosos y se queda con el más nítido por tramo
  3. detector.analizar   vista del coche + daños por fotograma (LLM)
  4. agrupar             junta el mismo daño visto en varios fotogramas
  5. ficha               JSON final + recortes de cada daño
"""
from __future__ import annotations

import inspect
import json
import os
from concurrent.futures import ThreadPoolExecutor
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from .diagrama import generar_svg
from .posicion import calcular_posicion
from .detectors import NO_DANOS
from .schemas import Dano, FichaEntrada, ZONAS

# Ajustes de velocidad (se pueden cambiar en el .env)
WORKERS = int(os.getenv("RODI_WORKERS", "8"))          # llamadas simultáneas al LLM
VENTANA_S = float(os.getenv("RODI_VENTANA_S", "1.5"))  # 1 fotograma por cada X segundos
MAX_LADO = int(os.getenv("RODI_MAX_LADO", "1280"))     # px del lado mayor enviado al LLM
# Tope por vídeo (cuota de la API): en vídeos largos se amplía la ventana (xji).
MAX_FRAMES = int(os.getenv("RODI_MAX_FRAMES", "30"))
CONTEXTO_S = float(os.getenv("RODI_CONTEXTO_S", "0.5"))  # segundos hasta el fotograma de contexto
CONTEXTO_LADO = int(os.getenv("RODI_CONTEXTO_LADO", "768"))  # el contexto va más pequeño (menos tokens)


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


def _marcar(img: np.ndarray, caja, numero: int, secundario: bool = False) -> np.ndarray:
    """Fotograma completo con el daño rodeado por una elipse y su número,
    para que se vea en qué parte del coche está aunque sea muy pequeño.
    secundario=True: otro daño del mismo fotograma, en blanco y más fino (la foto
    sigue siendo del daño principal, en amarillo)."""
    out = img.copy()
    if not caja:
        return out
    h, w = img.shape[:2]
    grosor = max(3, round(max(h, w) / 250))
    color = AMARILLO_RODI
    if secundario:
        grosor, color = max(2, grosor // 2), (235, 235, 235)
    x1, y1, x2, y2 = caja
    cx, cy = int((x1 + x2) / 2 * w), int((y1 + y2) / 2 * h)
    # elipse algo más grande que la caja y con un mínimo, para que no tape el daño
    minimo = max(h, w) * 0.04
    ax = int(max((x2 - x1) * w * 0.75, minimo))
    ay = int(max((y2 - y1) * h * 0.75, minimo))
    cv2.ellipse(out, (cx, cy), (ax, ay), 0, 0, 360, (0, 0, 0), grosor + 4, cv2.LINE_AA)  # borde
    cv2.ellipse(out, (cx, cy), (ax, ay), 0, 0, 360, color, grosor, cv2.LINE_AA)
    # número del daño en una pastilla junto a la elipse
    escala = max(h, w) / (1300 if secundario else 900)
    txt = str(numero)
    (tw, th), _ = cv2.getTextSize(txt, cv2.FONT_HERSHEY_SIMPLEX, escala, grosor)
    r = int(max(tw, th) * 0.9)
    px = min(w - r - 2, max(r + 2, cx + int(ax * 0.75)))
    py = min(h - r - 2, max(r + 2, cy - int(ay * 0.75)))
    cv2.circle(out, (px, py), r, color, -1, cv2.LINE_AA)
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


# Recortes ampliados: en vídeos de móvil a baja resolución un picotazo ocupa pocos píxeles.
RECORTES = os.getenv("RODI_RECORTES", "1") != "0"
CONTEXTO = os.getenv("RODI_CONTEXTO", "0") != "0"


def _recortes(img: np.ndarray) -> list:
    """Dos mitades solapadas: superior/inferior en vertical, izquierda/derecha en horizontal."""
    h, w = img.shape[:2]
    if h >= w:
        return [(0.0, 0.0, 1.0, 0.6), (0.0, 0.4, 1.0, 1.0)]
    return [(0.0, 0.0, 0.6, 1.0), (0.4, 0.0, 1.0, 1.0)]


def _trozo(img: np.ndarray, q) -> np.ndarray:
    h, w = img.shape[:2]
    return img[int(q[1] * h):int(q[3] * h), int(q[0] * w):int(q[2] * w)]


def _ampliar_a(img: np.ndarray, lado: int = MAX_LADO) -> np.ndarray:
    h, w = img.shape[:2]
    s = lado / max(h, w)
    return cv2.resize(img, (int(w * s), int(h * s)), interpolation=cv2.INTER_CUBIC) if s > 1 else img


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _misma_marca(a, b) -> bool:
    """Dos cajas del MISMO fotograma que señalan la misma marca: se solapan bastante, o el
    centro de una cae dentro de la otra (la del recorte ampliado suele ser más pequeña o
    más grande que la del fotograma entero, y el solape sale bajo aunque sea lo mismo)."""
    if _iou(a, b) > 0.25:
        return True

    def centro_dentro(c, k):
        cx, cy = (c[0] + c[2]) / 2, (c[1] + c[3]) / 2
        return k[0] <= cx <= k[2] and k[1] <= cy <= k[3]
    if centro_dentro(a, b) or centro_dentro(b, a):
        return True
    return _distancia(a, b) < 0.05  # cajas pequeñas una al lado de la otra


def _distancia(a, b) -> float:
    """Distancia entre los centros de dos cajas (en fracción de la imagen)."""
    dx = (a[0] + a[2] - b[0] - b[2]) / 2
    dy = (a[1] + a[3] - b[1] - b[3]) / 2
    return (dx * dx + dy * dy) ** 0.5


def _a_fotograma(r, rects):
    """Cajas de los recortes -> coordenadas del fotograma completo, y fuera duplicados
    (el mismo daño visto en el fotograma y en un recorte)."""
    danos = []
    # primero los de los recortes; entre iguales se queda el confirmado y luego el más seguro
    for d in sorted(r.danos, key=lambda d: (d.imagen == 1, d.estado != "confirmado", -d.confianza)):
        if d.caja and 2 <= d.imagen <= len(rects) + 1:
            q = rects[d.imagen - 2]
            x1, y1, x2, y2 = d.caja
            d.caja = [q[0] + x1 * (q[2] - q[0]), q[1] + y1 * (q[3] - q[1]),
                      q[0] + x2 * (q[2] - q[0]), q[1] + y2 * (q[3] - q[1])]
        d.imagen = 1
        if d.caja and any(o.tipo == d.tipo and o.caja and (
                _misma_marca(o.caja, d.caja)
                # misma pieza y muy cerca (p. ej. dos rozaduras seguidas en el borde de una llanta)
                or (_pieza_clave(o.pieza) == _pieza_clave(d.pieza) and _distancia(o.caja, d.caja) < 0.12))
                for o in danos):
            continue
        danos.append(d)
    r.danos = danos
    return r


_LATERALES = ("puerta", "aleta", "retrovisor", "espejo", "llanta", "rueda", "neumatico", "tapacubos", "estribo",
              "talonera", "faldon", "umbral", "pilar", "maneta", "deposito", "combustible", "lateral", "paso de rueda")
_CENTRO = ("techo", "capo", "parabrisas", "luna", "luneta", "porton", "maletero", "matricula", "calandra", "parrilla")
_ESQUINAS = ("esquina", "faro", "piloto", "antiniebla", "toma de aire")


def _txt(s: str) -> str:
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()


def _con_lado(pieza: str, lado: str) -> str:
    """Pone el lado correcto en el nombre de la pieza: 'puerta delantera izquierda' -> '... derecha'."""
    def rep(m):
        fem = m.group(2) == "a"
        return ("izquierd" if lado == "izquierdo" else "derech") + ("a" if fem else "o") + (m.group(3) or "")
    nuevo, n = re.subn(r"\b(izquierd|derech)(o|a)(s?)\b", rep, pieza, flags=re.I)
    if n:
        return nuevo
    ultima = (pieza.replace(",", " ").split() or [""])[-1].lower()  # concuerda con la última palabra
    fem = ultima.endswith("a")
    return f"{pieza} {'izquierd' if lado == 'izquierdo' else 'derech'}{'a' if fem else 'o'}"


def _corregir_lados(r):
    """Lado del coche calculado con geometría en vez de preguntarlo (los LLM lo confunden):
    - De lado o en tres cuartos: si el morro apunta a la izquierda de la imagen, se ve el
      lado IZQUIERDO del coche (y a la derecha, el derecho). Siempre.
    - De frente: lo que está a la derecha de la imagen es el lado izquierdo del coche.
    - Por detrás: lo que está a la derecha de la imagen es el lado derecho."""
    v = r.vista
    base = v.replace("_izquierdo", "").replace("_derecho", "")
    lado = {"izquierda": "izquierdo", "derecha": "derecho"}.get(r.morro or "")
    if lado and (base.startswith("lateral") or base.startswith("tres_cuartos")):
        r.vista = f"{base}_{lado}"
        for d in r.danos:
            t = _txt(d.pieza)
            if any(k in t for k in _CENTRO) and not any(k in t for k in _LATERALES):
                continue
            if any(k in t for k in _LATERALES) or re.search(r"izquierd|derech", t):
                d.pieza = _con_lado(d.pieza, lado)
    elif v in ("frontal", "trasera"):
        for d in r.danos:
            t = _txt(d.pieza)
            # Piezas centrales (portón, capó, techo...): «a la izquierda del logo» es una posición
            # relativa, no el lado del coche. Solo se corrigen esquinas y piezas laterales.
            if any(k in t for k in _CENTRO) and not any(k in t for k in _LATERALES + _ESQUINAS):
                continue
            if not d.caja or not (any(k in t for k in _LATERALES + _ESQUINAS) or re.search(r"izquierd|derech", t)):
                continue
            cx = (d.caja[0] + d.caja[2]) / 2
            if 0.42 <= cx <= 0.58:
                continue
            derecha_img = cx > 0.5
            lado_d = ("izquierdo" if derecha_img else "derecho") if v == "frontal" else ("derecho" if derecha_img else "izquierdo")
            d.pieza = _con_lado(d.pieza, lado_d)
    return r


def _suavizar_lados(resultados, ventana: int = 2) -> None:
    """El vídeo es una vuelta continua: un fotograma suelto con el lado contrario al de todos
    sus vecinos (al menos dos) está mal clasificado. Se corrige su vista y las piezas."""
    def lado(v):
        return "izquierdo" if v.endswith("_izquierdo") else "derecho" if v.endswith("_derecho") else None
    lados = [lado(r.vista) for r in resultados]
    for i, r in enumerate(resultados):
        if not lados[i]:
            continue
        vecinos = [lados[j] for j in range(max(0, i - ventana), min(len(lados), i + ventana + 1)) if j != i and lados[j]]
        if len(vecinos) >= 2 and all(v != lados[i] for v in vecinos):
            r.vista = r.vista[: -len(lados[i])] + vecinos[0]
            for d in r.danos:
                if re.search(r"izquierd|derech", _txt(d.pieza)):
                    d.pieza = _con_lado(d.pieza, vecinos[0])


def _pieza_clave(pieza: str) -> str:
    """'Paragolpes_delantero' / 'parachoques delantero derecho' -> misma clave.

    Pieza (dos primeras palabras) + lado + si es la parte central: así «paragolpes trasero,
    centro» y «paragolpes trasero, esquina derecha» son dos daños distintos, pero «paragolpes
    trasero derecho» y «paragolpes trasero, esquina derecha» siguen siendo el mismo."""
    t = unicodedata.normalize("NFKD", pieza or "").encode("ascii", "ignore").decode().lower()
    t = t.replace("_", " ").replace("parachoques", "paragolpes").replace("capot", "capo")
    t = re.sub(r"[^a-z0-9 ]", " ", t)
    base = " ".join(t.split()[:2])
    lado = "izq" if "izquierd" in t else "der" if "derech" in t else ""
    centro = "centro" if re.search(r"\bcentr|\bmatricula\b|\bmedio\b", t) and not lado else ""
    return " ".join(x for x in (base, lado, centro) if x)


def _misma_pieza(a: str, b: str) -> bool:
    """Misma clave, o la misma pieza sin precisar en una de las dos ('paragolpes trasero')."""
    if a == b:
        return True
    ba, bb = " ".join(a.split()[:2]), " ".join(b.split()[:2])
    return ba == bb and (a == ba or b == bb)


PARECIDO_MIN = float(os.getenv("RODI_PARECIDO_MIN", "0.55"))


def _dentro_del_coche(caja, coche, margen: float = 0.04) -> bool:
    """¿El centro del daño cae dentro de la caja del coche principal (con un poco de margen)?
    Sin caja de daño no se puede saber: se deja pasar (luego se filtra por otros motivos)."""
    if not caja or not coche:
        return True
    cx, cy = (caja[0] + caja[2]) / 2, (caja[1] + caja[3]) / 2
    return (coche[0] - margen <= cx <= coche[2] + margen) and (coche[1] - margen <= cy <= coche[3] + margen)


def _cara(pieza: str) -> str | None:
    """Cara del coche a la que pertenece la pieza (None si no se sabe). Sirve para no juntar
    por parecido dos marcas iguales de caras distintas (p. ej. una raya en el portón y otra
    en la puerta): por imagen solo se junta dentro de la misma cara."""
    t = _txt(pieza)
    if re.search(r"puerta|aleta|lateral|estribo|talonera|retrovisor|espejo|llanta|rueda|maneta|pilar|deposito", t):
        return "lateral"
    if re.search(r"techo", t):
        return "techo"
    if re.search(r"porton|maletero|luneta|piloto|trasera|trasero", t):
        return "trasera"
    if re.search(r"capo|parabrisas|calandra|parrilla|faro|delantera|delantero|frontal", t):
        return "frontal"
    return None


def _gris(img: np.ndarray, caja, margen: float):
    """Zona de la caja (ampliada con margen) en gris, y su caja en píxeles."""
    h, w = img.shape[:2]
    x1, y1, x2, y2 = caja
    dx, dy = (x2 - x1) * margen, (y2 - y1) * margen
    px1, py1 = max(0, int((x1 - dx) * w)), max(0, int((y1 - dy) * h))
    px2, py2 = min(w, int((x2 + dx) * w)), min(h, int((y2 + dy) * h))
    if px2 - px1 < 8 or py2 - py1 < 8:
        return None
    return cv2.cvtColor(img[py1:py2, px1:px2], cv2.COLOR_BGR2GRAY)


def _parecido(fa, ca, fb, cb) -> float:
    """¿La marca de la caja ca (fotograma fa) es la misma que la de cb (fotograma fb)?

    Al rodear el coche, el LLM nombra la misma raya de formas distintas en cada fotograma
    ("puerta trasera", "aleta", "lateral"...): por nombre no se junta. Aquí se mira la
    imagen: se busca la zona de una en la otra (correlación normalizada, a varias escalas,
    porque la cámara se acerca o se aleja). 1 = idénticas, < 0.5 = otra cosa."""
    if not ca or not cb:
        return 0.0
    plantilla = _gris(fa.img, ca, 0.3)
    zona = _gris(fb.img, cb, 1.0)  # se busca con holgura alrededor de la otra caja
    if plantilla is None or zona is None:
        return 0.0
    mejor = 0.0
    for s in (0.8, 1.0, 1.25):
        # tamaño de la plantilla según el tamaño relativo de las dos cajas
        rel = ((cb[2] - cb[0]) * fb.img.shape[1]) / max(1e-6, (ca[2] - ca[0]) * fa.img.shape[1])
        tw, th = int(plantilla.shape[1] * rel * s), int(plantilla.shape[0] * rel * s)
        if tw < 8 or th < 8 or tw > zona.shape[1] or th > zona.shape[0]:
            continue
        p = cv2.resize(plantilla, (tw, th))
        if p.std() < 3:  # zona lisa: no hay nada que comparar
            continue
        mejor = max(mejor, float(cv2.matchTemplate(zona, p, cv2.TM_CCOEFF_NORMED).max()))
    return mejor


def agrupar(detecciones, ventana_s: float = 3.0) -> list[dict]:
    """Junta el MISMO daño visto en varios fotogramas seguidos: mismo tipo, cercanos en el
    tiempo y, o bien la misma pieza, o bien la misma marca en la imagen (aunque el LLM la
    llame distinto en cada fotograma). Dos daños del mismo fotograma nunca se juntan
    (si en un fotograma hay dos rayadas en el paragolpes, son dos daños).

    detecciones: lista de (frame, vista, DanoFrame).
    """
    grupos: list[dict] = []
    for frame, vista, d in sorted(detecciones, key=lambda x: x[0].t):
        pieza = _pieza_clave(d.pieza)
        # Mismo tipo y misma pieza, seguidos en el tiempo. La vista no se exige si la pieza
        # se sabe: al rodear el coche, un daño en la esquina pasa de "frontal" a "tres cuartos".
        g = next((g for g in grupos
                  if g["tipo"] == d.tipo and _misma_pieza(g["pieza"], pieza) and (pieza or g["zona"] == vista)
                  # el desgaste y las piezas que faltan son del coche entero: se juntan en todo el vídeo
                  and (frame.t - g["ultimo_t"] <= ventana_s or (pieza and d.tipo in ("deterioro", "falta_pieza")))
                  and all(f.idx != frame.idx for f, _ in g["items"])), None)
        if g is None:
            # Si no, por imagen: la misma marca que la última aparición de un grupo reciente.
            posibles = [(  _parecido(g["items"][-1][0], g["items"][-1][1].caja, frame, d.caja), g)
                        for g in grupos
                        if g["tipo"] == d.tipo and frame.t - g["ultimo_t"] <= ventana_s
                        and all(f.idx != frame.idx for f, _ in g["items"])
                        and (_cara(d.pieza) is None or _cara(g["items"][-1][1].pieza) is None
                             or _cara(d.pieza) == _cara(g["items"][-1][1].pieza))]
            posibles = [x for x in posibles if x[0] >= PARECIDO_MIN]
            if posibles:
                g = max(posibles, key=lambda x: x[0])[1]
        if g is None:
            g = {"zona": vista, "tipo": d.tipo, "pieza": pieza, "items": [], "ultimo_t": frame.t}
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
    ventana = getattr(detector, "ventana_s", VENTANA_S)  # un detector lento puede pedir menos fotogramas
    ventana = max(ventana, duracion / max(1, MAX_FRAMES))
    elegidos = elegir_nitidos(frames, ventana_s=ventana) if seleccionar else frames

    # Llamadas al detector en paralelo: el tiempo total pasa de
    # (n_frames × t_llamada) a unas (n_frames / WORKERS) × t_llamada.
    # Contexto: el fotograma ~0,5 s después (si el detector lo admite). Un daño sigue en la
    # chapa en los dos; un reflejo o una gota se mueve. Ayuda mucho a no confundirlos.
    por_fotograma = hasattr(detector, "analizar")
    con_contexto = por_fotograma and seleccionar and "contexto" in inspect.signature(detector.analizar).parameters

    def vecino(f):
        otros = [x for x in frames if x.idx != f.idx and abs(x.t - (f.t + CONTEXTO_S)) <= CONTEXTO_S]
        return max(otros, key=lambda x: (-(abs(x.t - (f.t + CONTEXTO_S))), x.nitidez)) if otros else None

    con_recortes = por_fotograma and RECORTES and "recortes" in inspect.signature(detector.analizar).parameters

    def analizar_uno(f):
        kw = {}
        if con_contexto and CONTEXTO:
            v = vecino(f)
            kw["contexto"] = _jpeg(v.img, CONTEXTO_LADO) if v else None
        if not con_recortes:
            return _corregir_lados(detector.analizar(_jpeg(f.img), **kw))
        # Recortes en llamadas SEPARADAS (una imagen por llamada). Si van todos en la misma
        # consulta, el modelo mezcla coordenadas del fotograma y del recorte y los círculos
        # acaban en el suelo o en el piloto. Así cada caja es de su imagen, sin ambigüedad.
        rects = _recortes(f.img)
        # el fotograma y sus recortes a la vez (en serie, un vídeo tardaba ~15 min)
        with ThreadPoolExecutor(max_workers=1 + len(rects)) as p2:
            fut = p2.submit(detector.analizar, _jpeg(f.img), **kw)
            futs_q = [(q, p2.submit(detector.analizar, _jpeg(_ampliar_a(_trozo(f.img, q))))) for q in rects]
            r = fut.result()
            res_q = [(q, fq.result()) for q, fq in futs_q]
        extra = []
        for q, rq in res_q:
            for d in rq.danos:
                if not d.caja:
                    continue
                x1, y1, x2, y2 = d.caja
                d.caja = [q[0] + x1 * (q[2] - q[0]), q[1] + y1 * (q[3] - q[1]),
                          q[0] + x2 * (q[2] - q[0]), q[1] + y2 * (q[3] - q[1])]
                d.imagen = 1
                extra.append(d)
        r = r.model_copy(update={"danos": r.danos + extra})
        return _corregir_lados(_a_fotograma(r, []))  # quita el mismo daño visto en fotograma y recorte

    if hasattr(detector, "analizar_lote"):
        # Detector por lotes (p. ej. Claude Code en la terminal: arrancar cada consulta cuesta,
        # así que mira varios fotogramas a la vez). Cada fotograma va con su parte inferior ampliada.
        rects_todos, lote = [], []
        for f in elegidos:
            rects = [_recortes(f.img)[1]]
            rects_todos.append(rects)
            lote.append((_jpeg(f.img), [_jpeg(_ampliar_a(_trozo(f.img, q), 1100)) for q in rects], round(f.t, 1)))
        resultados = [_corregir_lados(_a_fotograma(r, rects)) for r, rects in zip(detector.analizar_lote(lote), rects_todos)]
    else:
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            resultados = list(pool.map(analizar_uno, elegidos))

    _suavizar_lados(resultados)

    # Foto clave de cada vista: el fotograma más nítido clasificado en esa vista
    mejor_vista: dict[str, Frame] = {}
    for f, r in zip(elegidos, resultados):
        if r.vista != "desconocida" and (r.vista not in mejor_vista or f.nitidez > mejor_vista[r.vista].nitidez):
            mejor_vista[r.vista] = f

    # Análisis detallado de las fotos clave (una por vista) con el modelo más preciso disponible.
    # Su resultado sustituye al del barrido rápido en ese fotograma.
    if hasattr(detector, "analizar_detalle") and mejor_vista and RECORTES:
        clave = list(mejor_vista.items())

        def detalle(item):
            z, f = item
            rects = _recortes(f.img)
            try:
                r = detector.analizar_detalle(_jpeg(f.img), recortes=[_jpeg(_ampliar_a(_trozo(f.img, q))) for q in rects])
            except Exception as e:
                print(f"  Detalle {z}: {e}")
                return None
            return _corregir_lados(_a_fotograma(r, rects)) if r else None

        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            detalles = list(pool.map(detalle, clave))
        idx = {f.idx: i for i, f in enumerate(elegidos)}
        for (z, f), r in zip(clave, detalles):
            if r is None:
                continue
            i = idx[f.idx]
            for d in r.danos:  # el lado de la vista ya está decidido: que las piezas concuerden
                lado = "izquierdo" if z.endswith("_izquierdo") else "derecho" if z.endswith("_derecho") else None
                if lado and re.search(r"izquierd|derech", _txt(d.pieza)):
                    d.pieza = _con_lado(d.pieza, lado)
            resultados[i] = resultados[i].model_copy(update={"danos": r.danos})

    # Fuera los daños que caen fuera del coche principal (otro coche aparcado detrás, el suelo…)
    fuera = 0
    for i, r in enumerate(resultados):
        if r.coche and r.danos:
            dentro = [d for d in r.danos if _dentro_del_coche(d.caja, r.coche)]
            fuera += len(r.danos) - len(dentro)
            resultados[i] = r.model_copy(update={"danos": dentro})
    if fuera:
        print(f"  {fuera} detección(es) fuera del coche principal descartada(s)")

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
    colores = [r.color for r in resultados if r.color]
    color = Counter(colores).most_common(1)[0][0] if colores else None

    # Candidatos: un daño por grupo, con su mejor aparición (confianza alta y fotograma nítido).
    candidatos = []
    # ventana para juntar: unas 2,5 separaciones entre fotogramas (vídeos largos = más separados)
    for g in agrupar(detecciones, ventana_s=max(3.0, 2.5 * ventana)):
        if len(g["items"]) < min_apariciones:
            continue
        con_caja = [x for x in g["items"] if x[1].caja]
        if not con_caja:  # el modelo no supo señalar dónde está: no es fiable
            continue
        # Mejor aparición: confirmada antes que dudosa, luego confianza y nitidez (xji)
        candidatos.append((g, *max(con_caja, key=lambda x: (x[1].estado == "confirmado", x[1].confianza,
                                                            x[0].nitidez))))

    # Segunda opinión: confirma, deja "a revisar" o descarta lo que claramente no es un daño.
    candidatos, descartados = _verificar(candidatos, detector, out, color)

    # Fotos clave (una por vista, en el orden de la vuelta) y pasada de estado general con todas
    orden = [z for z in ZONAS if z in mejor_vista]
    fotos_clave = {}
    for z in orden:
        ruta = out / f"vista_{z}.jpg"
        cv2.imwrite(str(ruta), mejor_vista[z].img, [cv2.IMWRITE_JPEG_QUALITY, 88])
        fotos_clave[z] = str(ruta)
    generales = []
    if hasattr(detector, "estado_general") and len(orden) >= 3:
        try:
            hallados = detector.estado_general([(z, _jpeg(mejor_vista[z].img)) for z in orden], color or "")
        except Exception as e:  # la pasada general es un extra: si falla, sigue el resto
            print(f"  Estado general: {e}")
            hallados = []
        ya = {(c[0]["tipo"], c[0]["pieza"]) for c in candidatos}
        for i, d in hallados:
            if not (0 <= i < len(orden)) or (d.tipo, _pieza_clave(d.pieza)) in ya:
                continue
            z = orden[i]
            g = {"zona": z, "tipo": d.tipo, "pieza": _pieza_clave(d.pieza), "items": [(mejor_vista[z], d)],
                 "origen": "estado_general"}
            generales.append((g, mejor_vista[z], d, None))
    candidatos = candidatos + generales
    if descartados:
        (out / "descartados.json").write_text(
            json.dumps(descartados, ensure_ascii=False, indent=2), encoding="utf-8")

    # Todas las marcas de cada fotograma: si en una foto se ven varios daños, salen todos
    # rodeados y numerados (no solo el daño al que pertenece la foto).
    marcas: dict[int, list] = {}
    for n, (g, frame, d, v) in enumerate(candidatos, 1):
        for f_item, d_item in g["items"]:
            if d_item.caja:
                marcas.setdefault(f_item.idx, []).append((n, d_item.caja))

    def con_marcas(img, idx, principal=None):
        """Fotograma con todos sus daños marcados. En la foto de un daño, ese va en amarillo
        (y encima) y los demás del fotograma en blanco, para que cada foto se distinga.
        En las fotos de vista (principal=None) van todos en amarillo."""
        lista = sorted(marcas.get(idx, []), key=lambda m: m[0] == principal)
        for n_m, caja_m in lista:
            img = _marcar(img, caja_m, n_m, secundario=principal is not None and n_m != principal)
        return img

    danos = []
    for g, frame, d, v in candidatos:
        n = len(danos) + 1
        foto = out / f"dano_{n}.jpg"                # fotograma completo con sus daños marcados
        img_foto = con_marcas(frame.img, frame.idx, principal=n)
        if not any(m[0] == n for m in marcas.get(frame.idx, [])):
            img_foto = _marcar(img_foto, d.caja, n)  # (p. ej. daños de la pasada general)
        cv2.imwrite(str(foto), img_foto, [cv2.IMWRITE_JPEG_QUALITY, 88])
        detalle = None
        if d.caja:                                   # zoom ampliado, como apoyo
            detalle = out / f"dano_{n}_detalle.jpg"
            cv2.imwrite(str(detalle), _ampliar(_recortar(frame.img, d.caja, margen=0.6)))
        general = g.get("origen") == "estado_general"
        if general:
            estado = "confirmado" if d.confianza >= UMBRAL_CONFIRMADO else "revision_humana"
        elif v is not None:  # con segunda opinión (RODI_VERIFICAR=1)
            estado = "confirmado" if v.probabilidad >= UMBRAL_CONFIRMADO else "revision_humana"
        else:
            # El perito decide en cada fotograma (xji): si algún fotograma lo ve claro, queda confirmado
            estado = "confirmado" if any(x[1].estado == "confirmado" for x in g["items"]) else "revision_humana"
        danos.append(Dano(
            id=n, zona=g["zona"], tipo=g["tipo"], pieza=d.pieza, origen="estado_general" if general else "fotograma",
            instante_s=round(frame.t, 2),
            confianza=round(max(x[1].confianza for x in g["items"]), 2),
            apariciones=len(g["items"]), foto=str(foto),
            foto_detalle=str(detalle) if detalle else None,
            posicion=calcular_posicion(g["zona"], d.pieza),
            estado=estado,
            probabilidad=round(v.probabilidad, 2) if v else None,
            nota=(v.motivo if v and v.motivo else (d.motivo or d.descripcion)),
            motivo=d.motivo or d.descripcion or None,
        ))

    # Fotos de cada vista, también con todos los daños que se ven en ellas
    for z in orden:
        f = mejor_vista[z]
        if f.idx in marcas:
            cv2.imwrite(fotos_clave[z], con_marcas(f.img, f.idx), [cv2.IMWRITE_JPEG_QUALITY, 88])

    principales = [z for z in ZONAS if z != "desconocida"]
    cubiertas = [z for z in principales if z in vistas]
    ficha = FichaEntrada(
        matricula=matricula, matricula_origen=origen, matricula_lecturas=lecturas, color=color,
        fecha=fecha, video=nombre, duracion_s=round(duracion, 2), frames_analizados=len(elegidos),
        zonas_cubiertas=cubiertas,
        zonas_sin_cobertura=[z for z in principales if z not in vistas],
        danos=danos,
        fotos_clave=fotos_clave,
    )
    diagrama = out / "diagrama.svg"
    diagrama.write_text(generar_svg(ficha), encoding="utf-8")
    ficha.diagrama = str(diagrama)
    (out / "ficha.json").write_text(ficha.model_dump_json(indent=2), encoding="utf-8")
    return ficha


# Segunda opinión: desactivada por defecto (xji). El prompt "perito" ya manda lo dudoso a
# revisión humana y el verificador descartaba daños reales. RODI_VERIFICAR=1 para activarla.
VERIFICAR = os.getenv("RODI_VERIFICAR", "0") != "0"
# probabilidad >= UMBRAL_CONFIRMADO -> "confirmado"; entre ambos -> "revisar"; < UMBRAL_DESCARTE -> fuera
UMBRAL_CONFIRMADO = float(os.getenv("RODI_UMBRAL_CONFIRMADO", "0.65"))
UMBRAL_DESCARTE = float(os.getenv("RODI_UMBRAL_DESCARTE", "0.4"))


def _verificar(candidatos, detector, out: Path, color: str | None = None):
    """Pide al detector una segunda opinión de cada candidato (en paralelo).

    Solo se descarta lo que el verificador ve claramente que NO es un daño
    (matrícula, emblema, reflejo evidente…); lo dudoso se queda como "revisar"
    para que lo confirme el recepcionista. Devuelve (candidatos con su
    veredicto, descartados). Las fotos de los descartados van a <out>/descartados/.
    """
    if not VERIFICAR or not hasattr(detector, "verificar") or not candidatos:
        return [(*c, None) for c in candidatos], []

    def una(c):
        g, frame, d = c
        marcada = _jpeg(_marcar(frame.img, d.caja, 1))
        detalle = _jpeg(_ampliar(_recortar(frame.img, d.caja, margen=0.6)))
        return detector.verificar(marcada, detalle, d.tipo, d.pieza, d.descripcion, color or "")

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        veredictos = list(pool.map(una, candidatos))

    aceptados, descartados = [], []
    for (g, frame, d), v in zip(candidatos, veredictos):
        # Se descarta lo que el verificador identifica como algo que NO es un daño
        # (excremento, resina, reflejo en superficie lisa, línea de carácter, matrícula…).
        # Un bollo con reflejo deformado lo clasifica como "dano". Lo dudoso queda "revisar".
        if not (v.categoria in NO_DANOS and v.probabilidad < UMBRAL_DESCARTE):
            aceptados.append((g, frame, d, v))
        else:
            n = len(descartados) + 1
            carpeta = out / "descartados"
            carpeta.mkdir(exist_ok=True)
            cv2.imwrite(str(carpeta / f"descartado_{n}.jpg"), _marcar(frame.img, d.caja, n),
                        [cv2.IMWRITE_JPEG_QUALITY, 85])
            descartados.append({"id": n, "tipo": d.tipo, "pieza": d.pieza, "zona": g["zona"],
                                "instante_s": round(frame.t, 2), "motivo": v.motivo,
                                "probabilidad": v.probabilidad, "categoria": v.categoria,
                                "foto": f"descartados/descartado_{n}.jpg"})
    confirmados = sum(1 for *_, v in aceptados if v.probabilidad >= UMBRAL_CONFIRMADO)
    print(f"  Verificación: {confirmados} confirmados, {len(aceptados) - confirmados} a revisar, "
          f"{len(descartados)} descartados")
    return aceptados, descartados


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