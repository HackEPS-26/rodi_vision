"""Análisis de fotos de neumáticos con un modelo de visión (Gemini).

- N2 · read_sidewall(foto)  -> código del flanco (medida + DOT), validado con el parser del N1.
- N3 · estimate_tread(foto) -> estimación de profundidad. DESACTIVADO en el flujo: la IA solo
  se usa para leer las medidas. La profundidad se medirá con la plantilla de referencia (N3).

Configuración en backend/.env:
    GEMINI_API_KEY=...   (https://aistudio.google.com/apikey)
    GEMINI_MODEL=...     (opcional; si no, se prueba la cadena MODELS en orden)
"""
import base64
import io
import json
import os
import random
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from PIL import Image, ImageOps

import claude_cli
import terminal_queue
import vehicle_lookup  # noqa: F401  (carga backend/.env)
from n1_parser import parse_tyre_code

API = "https://generativelanguage.googleapis.com/v1beta"
TIMEOUT = float(os.environ.get("RODI_IA_TIMEOUT_S", "20"))  # si un modelo no responde en 20 s, se prueba el siguiente
# Un modelo que no contesta (colgado, no error) se aparta 5 min: si no, cada lectura volvía a perder
# 25 s con él (el script del N2 tardaba 3 min por foto con dos modelos así)
HANG_COOLDOWN = 300
# Orden de preferencia. Si uno está saturado o retirado, se pasa al siguiente.
# Primero los "lite" (más rápidos; leer texto no necesita más), después los grandes.
MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-flash-lite-latest",
          "gemini-3.8-flash", "gemini-flash-latest", "gemini-3.6-flash", "gemini-3.5-flash"]
# Leer el DOT (relieve pequeño, negro sobre negro) necesita el modelo grande: los "lite" lo pierden
MODELS_ACCURATE = ["gemini-3.5-flash", "gemini-3.6-flash", "gemini-3.8-flash", "gemini-flash-latest"]
last_provider = None  # quién respondió la última consulta (para mostrarlo)
_working_accurate: Optional[str] = None
_working_model: Optional[str] = None  # último modelo que respondió bien


class VisionError(Exception):
    pass


def configured() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY")) or terminal_queue.enabled()


def _image_b64(path: Path, max_side: int = 1600) -> str:
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return base64.b64encode(buf.getvalue()).decode()


class _Retryable(VisionError):
    """Modelo saturado, sin cuota, retirado o lento: probar con otro (y no volver a él durante `cooldown` s)."""

    def __init__(self, msg, cooldown: float = 60):
        super().__init__(msg)
        self.cooldown = cooldown


_cooldown_until: dict = {}  # modelo -> momento hasta el que no se usa (saturado o sin cuota)
DEADLINE = float(os.environ.get("RODI_IA_DEADLINE_S", "45"))  # segundos máximos por consulta, sumando todos los modelos probados


def _post(url: str, body: dict, timeout: float = TIMEOUT) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as res:
            return json.loads(res.read())
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read())["error"]
            msg = err["message"]
        except Exception:
            err, msg = {}, f"HTTP {e.code}"
        if e.code == 429:
            # Cuota agotada: Google dice cuándo se renueva (p. ej. "53517s" para la cuota diaria)
            delay = next((x.get("retryDelay") for x in err.get("details", []) if x.get("retryDelay")), "60s")
            raise _Retryable("Gemini: cuota agotada", cooldown=float(str(delay).rstrip("s") or 60)) from None
        if e.code == 404 or "no longer available" in msg:
            raise _Retryable(f"Gemini: {msg}", cooldown=24 * 3600) from None
        if e.code in (500, 503) or "high demand" in msg:
            raise _Retryable("Gemini: modelo saturado", cooldown=60) from None
        raise VisionError(f"Gemini: {msg}") from None
    except urllib.error.URLError as e:
        if isinstance(e.reason, (TimeoutError, OSError)):
            raise _Retryable(f"Gemini no responde ({e.reason})", cooldown=HANG_COOLDOWN) from None
        raise VisionError(f"Sin conexión con Gemini: {e.reason}") from None
    except (TimeoutError, OSError) as e:  # el modelo tarda demasiado: probar con el siguiente
        raise _Retryable(f"Gemini no responde a tiempo ({e})", cooldown=HANG_COOLDOWN) from None


def _models(accurate: bool = False) -> list:
    if os.environ.get("GEMINI_MODEL"):
        return [os.environ["GEMINI_MODEL"]]
    chain, last_ok = (MODELS_ACCURATE, _working_accurate) if accurate else (MODELS, _working_model)
    first = [last_ok] if last_ok else []
    return first + [m for m in chain if m != last_ok]


def _generate(body: dict, accurate: bool = False, patience: float = 0) -> dict:
    """Prueba los modelos en orden, una sola vuelta y como mucho DEADLINE segundos.

    Los modelos saturados o sin cuota se saltan durante un tiempo, así una lectura nunca se queda
    esperando minutos (antes podía tardar 14 min con todos los modelos saturados).

    patience > 0 (trabajos en segundo plano, como el vídeo): si todos los modelos están en pausa
    por la cuota POR MINUTO, se espera a que el primero vuelva (hasta `patience` segundos en total)
    en vez de fallar. La cuota diaria (pausas de horas) no se espera.
    """
    global _working_model, _working_accurate
    key = os.environ["GEMINI_API_KEY"]
    give_up_at = time.time() + patience
    while True:
        start, last, tried = time.time(), None, []
        for model in _models(accurate):
            if _cooldown_until.get(model, 0) > time.time():
                continue
            if time.time() - start > (DEADLINE * 3 if patience else DEADLINE):
                break
            tried.append(model)
            try:
                # En segundo plano (vídeo, varias imágenes por consulta) se da más margen a cada modelo
                data = _post(f"{API}/models/{model}:generateContent?key={key}", body, timeout=70 if patience else TIMEOUT)
                if accurate:
                    _working_accurate = model
                else:
                    _working_model = model
                return data
            except _Retryable as e:
                last = e
                _cooldown_until[model] = time.time() + e.cooldown
        next_ready = min((_cooldown_until.get(m, 0) for m in _models(accurate)), default=0)
        if patience and next_ready <= give_up_at:
            time.sleep(max(1.0, next_ready - time.time()) + random.uniform(0, 2))  # con jitter entre hilos
            continue
        if not tried:
            raise VisionError("La IA de Google está saturada o sin cuota en este momento. Reintenta en un minuto.")
        raise VisionError(f"La IA no ha respondido ({last}). Reintenta en un minuto.")


def ask_json(prompt: str, images: list, schema: dict, temperature: float = 0.1, accurate: bool = False,
             patience: float = 0, kind: str = None) -> dict:
    """Pregunta a la IA. Si Gemini no responde y RODI_IA_TERMINAL=1, la consulta va a la cola de
    Claude en la terminal del Mac (terminal_queue)."""
    global last_provider
    # Con la cola de la terminal activa, una lectura precisa (el DOT del flanco) que los modelos buenos
    # de Gemini no pueden hacer (sin cuota) va a Claude, que lee el DOT; el «lite» no lo ve.
    to_terminal = bool(kind) and terminal_queue.enabled()
    try:
        return _ask_json(prompt, images, schema, temperature, accurate, patience, lite_fallback=not to_terminal)
    except VisionError:
        if not to_terminal:  # solo las consultas marcadas van a la terminal
            raise
    try:
        result = terminal_queue.ask(prompt, images, schema, kind=kind)
        last_provider = "claude-terminal"
        return result
    except terminal_queue.TerminalTimeout as e:
        raise VisionError(str(e)) from None


def _ask_json(prompt: str, images: list, schema: dict, temperature: float = 0.1, accurate: bool = False,
              patience: float = 0, lite_fallback: bool = True) -> dict:
    """Pregunta a la IA con 0..n imágenes (bytes JPEG/PNG o rutas) y respuesta JSON con esquema.

    Orden: Gemini -> si falla, Claude Code en el ordenador (suscripción) -> si es una lectura que
    exige precisión y Claude tampoco responde, los Gemini "lite" como último recurso.
    """
    global last_provider
    if not configured() and claude_cli.available():
        last_provider = "claude"
        try:
            return claude_cli.ask_json(prompt, images, schema)
        except claude_cli.ClaudeError as e:
            raise VisionError(str(e)) from None
    try:
        result = _ask_gemini(prompt, images, schema, temperature, accurate, patience)
        last_provider = "gemini"
        return result
    except VisionError as gemini_error:
        if claude_cli.available():
            try:
                result = claude_cli.ask_json(prompt, images, schema)
                last_provider = "claude"
                return result
            except claude_cli.ClaudeError:
                pass
        if accurate and lite_fallback:  # último recurso: un modelo lite (lee peor el DOT, pero algo devuelve)
            result = _ask_gemini(prompt, images, schema, temperature, accurate=False, patience=patience)
            last_provider = "gemini-lite"
            return result
        raise gemini_error


def _ask_gemini(prompt: str, images: list, schema: dict, temperature: float = 0.1, accurate: bool = False,
                patience: float = 0) -> dict:
    if not configured():
        raise VisionError("Falta GEMINI_API_KEY en backend/.env")
    parts = []
    for img in images:
        if isinstance(img, (str, Path)):
            data = _image_b64(Path(img))
        else:
            data = base64.b64encode(img).decode()
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": data}})
    parts.append({"text": prompt})
    body = {
        "contents": [{"parts": parts}],
        "generationConfig": {
            "temperature": temperature,
            "responseMimeType": "application/json",
            "responseSchema": schema,
        },
    }
    data = _generate(body, accurate=accurate, patience=patience)
    try:
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(text)
    except (KeyError, IndexError, json.JSONDecodeError):
        raise VisionError("Gemini no ha devuelto una respuesta válida") from None


def _ask(prompt: str, image: Path, schema: dict, temperature: float = 0.1, accurate: bool = False,
         kind: str = None) -> dict:
    return ask_json(prompt, [image], schema, temperature, accurate=accurate, kind=kind)


# ---------------- N2: leer el flanco ----------------

SIDEWALL_PROMPT = """Eres un experto en neumáticos. La foto muestra el flanco de un neumático.
El texto está en relieve (negro sobre negro) y puede estar curvado. Transcribe EXACTAMENTE:

- size_code: la medida, p. ej. "205/55 R16 91V" o "225/45 ZR17 94Y XL".
- dot_code: el código DOT. Empieza por las letras DOT seguidas de códigos de fábrica, y TERMINA con
  4 cifras dentro de un óvalo o recuadro: semana (2 cifras) + año (2 cifras), p. ej. "DOT 4B2X 3423"
  = semana 34 de 2023. Esas 4 cifras son lo más importante: búscalas aunque estén separadas del resto.
  Si no ves las 4 cifras de la fecha, devuelve lo que se lea y pon dot_date vacío.
- dot_date: SOLO las 4 cifras de la fecha (p. ej. "3423"), o vacío si no se leen con seguridad.
- brand: el fabricante del neumático (Michelin, Bridgestone, Continental, Goodyear, Pirelli...), por el texto
  o por el logotipo. Vacío si no se ve.
- tyre_model: el nombre del modelo del neumático tal como aparece (p. ej. "Turanza T005", "Primacy 4",
  "EfficientGrip Performance", "PremiumContact 6"). Vacío si no se ve. No es el modelo del coche.
- raw_text: todo el texto legible, separado por espacios.
- readable: false si no se lee la medida.

No inventes caracteres: si un carácter no se lee con seguridad, déjalo fuera."""

SIDEWALL_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "size_code": {"type": "STRING"},
        "dot_code": {"type": "STRING"},
        "dot_date": {"type": "STRING", "description": "4 cifras semana+año o vacío"},
        "brand": {"type": "STRING", "description": "fabricante del neumático o vacío"},
        "tyre_model": {"type": "STRING", "description": "modelo del neumático o vacío"},
        "raw_text": {"type": "STRING"},
        "readable": {"type": "BOOLEAN"},
    },
    "required": ["size_code", "dot_code", "dot_date", "raw_text", "readable"],
}

SIZE_FIELDS = ("width_mm", "aspect_pct", "rim_in", "load_index", "speed_symbol")


def _dot_date(*texts) -> Optional[str]:
    """Busca la fecha DOT (semana + año, 4 cifras) aunque no aparezca la palabra 'DOT'."""
    import datetime
    import re as _re
    this_year = datetime.date.today().year % 100
    for text in texts:
        for m in reversed(_re.findall(r"(?<!\d)(\d{4})(?!\d)", text or "")):
            week, yy = int(m[:2]), int(m[2:])
            if 1 <= week <= 53 and yy <= this_year and yy >= this_year - 25:
                return m
    return None


def normalize_brand(name):
    """'BRIDGESTONE' -> 'Bridgestone'; marcas conocidas con su grafía (BFGoodrich, GT Radial...)."""
    from n1_parser import BRANDS
    n = " ".join((name or "").split())
    if not n:
        return None
    low = n.lower().replace("-", " ")
    for b in BRANDS:
        if b.lower() == low or b.lower().replace(" ", "") == low.replace(" ", ""):
            return b
    return n.title() if n.isupper() or n.islower() else n


def clean_tyre_model(name):
    """Nombre del modelo de neumático con mayúsculas razonables: 'TURANZA T005' -> 'Turanza T005'."""
    n = " ".join((name or "").split()).strip(" .,-")
    if not n or len(n) > 40:
        return None
    if n.isupper():  # en el flanco suele ir todo en mayúsculas: dejar códigos (T005, 4, RFT) tal cual
        n = " ".join(w if any(ch.isdigit() for ch in w) or len(w) <= 2 else w.title() for w in n.split())
    return n


def _vote(values):
    vals = [v for v in values if v]
    if not vals:
        return None
    counts = Counter(v.lower() for v in vals)
    top = counts.most_common(1)[0][0]
    return next(v for v in vals if v.lower() == top)


def read_sidewall(image: Path, attempts: int = 3) -> dict:
    """Lee el flanco varias veces y vota la medida y la fecha DOT por separado.

    La medida se acepta con la lectura más repetida. La fecha DOT solo si dos lecturas coinciden
    (o si solo una la ve y las demás no ven nada); si cada lectura dice una fecha distinta, se marca
    como dudosa y no se usa para calcular la antigüedad.
    """
    sizes, dots, raws, dot_texts, brands, models = [], [], [], [], [], []
    for i in range(attempts):
        r = _ask(SIDEWALL_PROMPT, image, SIDEWALL_SCHEMA, temperature=0.1 + 0.3 * i, accurate=True, kind="flanco")
        if r.get("size_code"):
            p = parse_tyre_code(r["size_code"])
            if p.get("width_mm"):
                sizes.append(p)
        # Fecha DOT: del campo dedicado; si no, del texto leído (a veces la ve pero no la separa).
        # Una fecha suelta no basta: tiene que coincidir en dos lecturas (ver la votación más abajo).
        d = _dot_date(r.get("dot_date"), r.get("dot_code")) or _dot_date(r.get("raw_text"))
        dots.append(d)
        raws.append(r.get("raw_text") or "")
        dot_texts.append(r.get("dot_code") or "")
        brands.append(normalize_brand(r.get("brand")))
        models.append(clean_tyre_model(r.get("tyre_model")))
        # Parar cuando dos lecturas seguidas coinciden en medida y fecha (no fiarse de una sola)
        if i >= 1 and d and dots[-2] == d and len(sizes) >= 2 and \
                all(sizes[-1].get(f) == sizes[-2].get(f) for f in SIZE_FIELDS):
            break

    if not sizes:
        return {"valid": False, "errors": ["No se lee la medida en la foto. Repite la foto más cerca y con flash."],
                "source": "ia", "readings": len(dots)}

    # Medida: la lectura válida más repetida
    valid = [p for p in sizes if p["valid"]] or sizes
    key = lambda p: tuple(p.get(f) for f in SIZE_FIELDS)
    best_key = Counter(key(p) for p in valid).most_common(1)[0][0]
    best = next(p for p in valid if key(p) == best_key)
    size_conf = sum(1 for p in valid if key(p) == best_key) / len(valid)

    # Fecha DOT: votación aparte
    seen = [d for d in dots if d]
    dot, dot_status = None, "not_found"
    if seen:
        value, n = Counter(seen).most_common(1)[0]
        if n >= 2:
            dot, dot_status = value, "ok"
        elif len(seen) == 1:
            dot, dot_status = value, "single"  # solo una lectura la vio: se usa, pero menos fiable
        else:
            dot_status = "doubtful"  # cada lectura dice una cosa

    text = best["raw"] + (f" DOT {dot}" if dot else "")
    result = parse_tyre_code(text)
    # Marca y modelo del neumático: lo que la IA dice expresamente (votado) y, si no, lo que aparece en el texto
    brand = _vote(brands) or next((b for b in (parse_tyre_code(t).get("brand") for t in raws) if b), None)
    tyre_model = _vote(models)
    dot_full = None
    if dot:
        with_date = [t for t in dot_texts if dot in t.replace(" ", "")]
        if with_date:
            full = parse_tyre_code(Counter(with_date).most_common(1)[0][0] if with_date[0].upper().startswith("DOT")
                                   else "DOT " + Counter(with_date).most_common(1)[0][0])
            dot_full, result["dot_plant"] = full.get("dot_full"), full.get("dot_plant")
    result.update({
        "brand": brand,
        "tyre_model": tyre_model,
        "dot_full": dot_full,
        "model": _working_accurate if last_provider == "gemini" else last_provider,
        "source": "ia",
        "readings": len(dots),
        "confidence": round(size_conf, 2),
        "dot_status": dot_status,
        "dot_candidates": seen,
        "ai_raw": max(raws, key=len),
    })
    if dot_status == "doubtful":
        result["errors"] = result.get("errors", []) + ["La fecha DOT no se lee con claridad: haz una foto más cerca del óvalo del DOT."]
    return result


# ---------------- N3: estimar la profundidad ----------------
# Enfoque de Gerard (rama desgaste): moneda de 1 € como escala + ejemplos medidos con
# profundímetro (few-shot, backend/references/manifest.json) + varias lecturas promediadas.
# Si la app manda una medida del LiDAR del iPhone (perfil de relieve de la banda), se añade
# como pista: la IA la contrasta con lo que ve en la foto.

REFERENCES_DIR = Path(__file__).parent / "references"

TREAD_PROMPT = """Eres un técnico de taller experto en neumáticos de Rodi Motor Services. La última imagen muestra la banda de rodadura a medir.
Estima la profundidad TOTAL del dibujo (en mm, con un decimal) en tres zonas: interior (inner), centro (center) y exterior (outer).

Reglas de medida (OBLIGATORIAS):
1. PROFUNDIDAD COMPLETA HASTA EL FONDO DEL SURCO:
   - Mide SIEMPRE la profundidad completa desde la parte superior del bloque de goma hasta el FONDO REAL del surco (la base del canal), NUNCA solo hasta el testigo de desgaste (TWI).
   - El testigo de desgaste (pequeño resalte transversal dentro del surco) está a 1,6 mm sobre el fondo real del canal. Si la moneda de 1 € se apoya encima del testigo en lugar del fondo limpio del surco, suma +1,6 mm.
2. MONEDA DE 1 € (referencia principal si aparece):
   - La corona dorada exterior de una moneda de 1 € mide ~3,5 mm de ancho (la moneda completa, 23,25 mm de diámetro).
   - Con la moneda apoyada en el fondo del surco: si la goma cubre toda la corona dorada hasta el borde plateado -> >= 3,5 mm; si se ve parte de la corona por encima de la goma -> profundidad = 3,5 mm menos los mm visibles de corona.
3. TESTIGOS (si no hay moneda): si el bloque de goma está a ras del testigo, la profundidad total es ~1,6 mm; si sobresale claramente, suma esa altura a 1,6 mm.
4. NEUMÁTICO NUEVO / REGLA: un neumático nuevo de turismo tiene ~8,0 mm. Si hay regla o plantilla, léela desde el fondo del surco.

"Interior" (inner) es el lado izquierdo de la foto y "exterior" (outer) el derecho, salvo que la foto indique lo contrario.
Si la moneda está en un solo surco, úsala como escala para estimar también los otros dos surcos visibles.
Si la foto no muestra la banda de rodadura, pon visible=false.

MÉTODO PRINCIPAL · TESTIGO DE DESGASTE (regla de 1,6 mm que lleva el propio neumático):
Si en la foto se ve DE PERFIL (de lado o en diagonal) un testigo de desgaste dentro de un surco principal,
marca en "twi" tres puntos sobre la MISMA pared/vertical del surco, en coordenadas [x, y] de 0 a 1000 de la última imagen
(0,0 = esquina superior izquierda):
  - "top": la parte alta del taco de goma, justo encima del testigo
  - "twi_top": la parte alta del testigo (el resalte dentro del surco)
  - "bottom": el fondo del surco, al pie del testigo
El servidor calcula la profundidad = 1,6 mm × distancia(bottom→top) / distancia(bottom→twi_top).
Marca solo testigos que veas claramente de perfil; si la foto está hecha desde arriba y no se ve la altura, deja "twi" vacío.
Indica la zona (inner/center/outer) del surco donde está cada testigo."""

TREAD_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "inner": {"type": "NUMBER"},
        "center": {"type": "NUMBER"},
        "outer": {"type": "NUMBER"},
        "visible": {"type": "BOOLEAN"},
        "reference": {"type": "STRING", "description": "referencia usada: testigo, moneda 1€, regla, lidar o ninguna"},
        "notes": {"type": "STRING"},
        "tread_edges": {
            "type": "OBJECT",
            "description": "bordes izquierdo y derecho de la banda que pisa, [x, y] 0-1000",
            "properties": {"left": {"type": "ARRAY", "items": {"type": "NUMBER"}},
                           "right": {"type": "ARRAY", "items": {"type": "NUMBER"}}},
        },
        "twi": {
            "type": "ARRAY",
            "description": "testigos de desgaste vistos de perfil, con 3 puntos [x, y] (0-1000) cada uno",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "zone": {"type": "STRING", "enum": ["inner", "center", "outer"]},
                    "top": {"type": "ARRAY", "items": {"type": "NUMBER"}},
                    "twi_top": {"type": "ARRAY", "items": {"type": "NUMBER"}},
                    "bottom": {"type": "ARRAY", "items": {"type": "NUMBER"}},
                },
                "required": ["zone", "top", "twi_top", "bottom"],
            },
        },
    },
    "required": ["inner", "center", "outer", "visible"],
}

TWI_MM = 1.6  # altura del testigo de desgaste sobre el fondo del surco (Reglamento CEPE R30)


def twi_depth(m: dict, size: tuple, mm_per_px: Optional[float] = None) -> Optional[float]:
    """Profundidad por proporción con el testigo: 1,6 × |bottom→top| / |bottom→twi_top|.
    Las coordenadas vienen en 0-1000 por eje: se pasan a píxeles para que la proporción sea real.
    Se descartan marcas imposibles (la IA a veces se inventa puntos): la pared de un surco mide
    pocos mm, así que no puede ocupar más del 8 % de la altura de la foto ni más de ~12 mm reales."""
    try:
        W, H = size
        pt = lambda k: (float(m[k][0]) * W / 1000, float(m[k][1]) * H / 1000)  # noqa: E731
        b, t, w = pt("bottom"), pt("top"), pt("twi_top")
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    dist = lambda p, q: ((p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2) ** 0.5  # noqa: E731
    total, twi = dist(b, t), dist(b, w)
    if twi < 3 or total < twi:  # testigo invisible o más alto que el taco: lectura no válida
        return None
    if total > 0.08 * H:  # una pared de surco no ocupa tanto: marcas inventadas
        return None
    if mm_per_px and total * mm_per_px > 12:
        return None
    depth = TWI_MM * total / twi
    return round(depth, 1) if depth <= 12 else None


def draw_twi(image: Path, marks: list, dest: Path) -> Optional[Path]:
    """Dibuja los 3 puntos de cada testigo y la profundidad calculada (para que el mecánico lo compruebe)."""
    from PIL import ImageDraw
    try:
        im = ImageOps.exif_transpose(Image.open(image)).convert("RGB")
    except Exception:
        return None
    W, H = im.size
    d = ImageDraw.Draw(im)
    r = max(6, W // 120)
    for m in marks:
        pts = {k: (float(m[k][0]) * W / 1000, float(m[k][1]) * H / 1000) for k in ("top", "twi_top", "bottom")}
        d.line([pts["bottom"], pts["top"]], fill=(255, 200, 0), width=max(3, W // 300))
        for k, col in (("top", (255, 200, 0)), ("twi_top", (46, 230, 160)), ("bottom", (255, 77, 94))):
            x, y = pts[k]
            d.ellipse([x - r, y - r, x + r, y + r], fill=col, outline=(0, 0, 0), width=2)
        label = f"{m['depth_mm']:.1f} mm".replace(".", ",")
        x, y = pts["top"]
        d.rectangle([x + r * 2, y - r * 2, x + r * 2 + len(label) * r * 1.6, y + r * 2], fill=(29, 31, 36))
        d.text((x + r * 2.6, y - r * 1.4), label, fill=(255, 200, 0))
    im.thumbnail((1600, 1600))
    im.save(dest, "JPEG", quality=88)
    return dest


def _tread_references(max_refs: int = 4) -> tuple:
    """Fotos de referencia medidas con profundímetro -> (imágenes, texto que las describe)."""
    manifest = REFERENCES_DIR / "manifest.json"
    if not manifest.exists():
        return [], ""
    try:
        items = json.loads(manifest.read_text(encoding="utf-8"))
    except Exception:
        return [], ""
    imgs, lines = [], []
    for item in items[:max_refs]:
        path = REFERENCES_DIR / item.get("file", "")
        if not path.is_file():
            continue
        imgs.append(path)
        note = f" ({item['note']})" if item.get("note") else ""
        lines.append(f"- Imagen {len(imgs)}: ejemplo de referencia{note}. Medida real con profundímetro: "
                     f"interior {item['inner']} mm, centro {item['center']} mm, exterior {item['outer']} mm.")
    if not imgs:
        return [], ""
    return imgs, ("Las primeras imágenes son EJEMPLOS ya medidos, para calibrar escala e iluminación "
                  "(no copies sus valores: mide la última):\n" + "\n".join(lines) + "\n\n")


def _lidar_hint(lidar: Optional[dict]) -> str:
    """Resumen de la medida del LiDAR del iPhone para añadir al prompt."""
    if not lidar:
        return ""
    z = lidar.get("zones_mm") or {}
    parts = [f"distancia a la banda {lidar['distance_mm']:.0f} mm" if lidar.get("distance_mm") else None,
             f"escala ~{lidar['mm_per_px']:.2f} mm por píxel en el centro de la foto" if lidar.get("mm_per_px") else None,
             f"ruido de la medida ±{lidar['noise_mm']:.1f} mm" if lidar.get("noise_mm") is not None else None]
    zones = ", ".join(f"{k} {v:.1f} mm" for k, v in (("interior", z.get("inner")), ("centro", z.get("center")),
                                                       ("exterior", z.get("outer"))) if v is not None)
    return ("\n\nMEDIDA DEL SENSOR LiDAR del iPhone (misma toma que la foto): "
            + "; ".join(p for p in parts if p)
            + (f". Profundidad de los surcos según el relieve 3D: {zones}" if zones else "")
            + f". Confianza del LiDAR: {lidar.get('confidence', 'desconocida')}."
            " El LiDAR mide el relieve real pero con poca resolución: úsalo para contrastar tu estimación"
            " (si la foto y el LiDAR no cuadran, explica por qué en notes).")


def tyre_dimensions(sw: Optional[dict]) -> Optional[dict]:
    """Dimensiones reales a partir de la medida (205/55 R16): referencias de escala en la foto."""
    if not sw or not sw.get("width_mm"):
        return None
    w = float(sw["width_mm"])
    aspect = float(sw.get("aspect_pct") or 80)
    heavy = bool(sw.get("commercial")) or sw.get("prefix") == "LT" or w >= 245
    return {
        "text": f"{int(w)}/{int(aspect)} R{sw.get('rim_in')}",
        "section_width_mm": w,
        "tread_width_mm": (round(w * 0.78), round(w * 0.85)),   # banda que pisa: ~78-85 % del ancho
        "sidewall_height_mm": round(w * aspect / 100),
        "rim_mm": round(float(sw.get("rim_in") or 0) * 25.4),
        "new_depth_mm": (9, 12) if heavy else (7.5, 8.5),
    }


def _size_hint(dim: Optional[dict]) -> str:
    if not dim:
        return ""
    t0, t1 = dim["tread_width_mm"]
    n0, n1 = dim["new_depth_mm"]
    return (f"\n\nMEDIDAS DE ESTE NEUMÁTICO ({dim['text']}), úsalas como escala: ancho de sección {dim['section_width_mm']:.0f} mm; "
            f"la banda que pisa mide ~{t0}-{t1} mm de lado a lado; el flanco mide ~{dim['sidewall_height_mm']} mm de alto; "
            f"llanta de {dim['rim_mm']} mm. De nuevo, este tipo de neumático tiene ~{n0}-{n1} mm de dibujo: "
            "ninguna zona puede medir más que eso. Si se ve la banda entera de borde a borde, marca sus dos bordes en "
            "\"tread_edges\" (left y right, [x, y] 0-1000) para calcular la escala en mm por píxel.")


def estimate_tread(image: Path, attempts: int = 2, lidar: Optional[dict] = None, size: Optional[dict] = None) -> dict:
    """Varias lecturas en paralelo, promediadas. Si una falla, valen las demás."""
    ref_imgs, ref_text = _tread_references()
    dim = tyre_dimensions(size)
    prompt = ref_text + TREAD_PROMPT + _size_hint(dim) + _lidar_hint(lidar)
    temps = [0.1 + 0.15 * i for i in range(max(1, attempts))]

    def one(t):
        try:
            return ask_json(prompt, ref_imgs + [image], TREAD_SCHEMA, temperature=t, kind="desgaste")
        except VisionError as e:
            return e

    with ThreadPoolExecutor(max_workers=len(temps)) as pool:
        readings = list(pool.map(one, temps))
    ok = [r for r in readings if isinstance(r, dict)]
    if not ok:
        raise readings[0]
    visible = [r for r in ok if r.get("visible")]
    if not visible:
        raise VisionError("No se ve la banda de rodadura. Repite la foto de frente al dibujo.")
    top = dim["new_depth_mm"][1] + 0.5 if dim else 10.0  # nunca más que un neumático nuevo de ese tipo
    clamp = lambda v: min(max(float(v), 0.0), top)  # noqa: E731
    mm = {z: round(sum(clamp(r[z]) for r in visible) / len(visible), 1) for z in ("inner", "center", "outer")}

    # Método del testigo: la IA solo marca puntos; la profundidad sale de la proporción con los 1,6 mm
    try:
        img_size = ImageOps.exif_transpose(Image.open(image)).size
    except Exception:
        img_size = None
    # Escala de la foto por el ancho real de la banda (si la IA ha marcado sus bordes)
    scale = None
    if dim and img_size:
        W, H = img_size
        for r in visible:
            e = r.get("tread_edges") or {}
            try:
                (lx, ly), (rx, ry) = e["left"][:2], e["right"][:2]
                px = (((rx - lx) * W / 1000) ** 2 + ((ry - ly) * H / 1000) ** 2) ** 0.5
                if px > 50:
                    scale = round(sum(dim["tread_width_mm"]) / 2 / px, 3)
                    break
            except (KeyError, TypeError, ValueError):
                continue
    twi_marks, by_zone = [], {}
    for r in visible:
        for m in (r.get("twi") or []) if img_size else []:
            dep = twi_depth(m, img_size, scale)
            if dep is not None and m.get("zone") in ("inner", "center", "outer"):
                twi_marks.append({**m, "depth_mm": dep})
                by_zone.setdefault(m["zone"], []).append(dep)
    twi_zones = {z: round(min(top, sum(v) / len(v)), 1) for z, v in by_zone.items()}
    mm.update(twi_zones)  # donde hay testigo, manda el cálculo
    source = "testigo" if twi_zones else ("ia_estimate+lidar" if lidar else "ia_estimate")
    reference = visible[0].get("reference")
    if twi_zones:
        reference = "testigo de desgaste (1,6 mm) en " + ", ".join(
            {"inner": "interior", "center": "centro", "outer": "exterior"}[z] for z in twi_zones)
    return {
        "mm": mm,
        "reference": reference,
        "notes": visible[0].get("notes"),
        "readings": len(visible),
        "used_few_shot": bool(ref_imgs),
        "used_lidar": bool(lidar),
        "twi": twi_marks,
        "twi_zones": list(twi_zones),
        "dimensions": dim,
        "scale_mm_per_px": scale,
        "source": source,
    }


# ---------------- Matrícula desde una foto ----------------

PLATE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "plate": {"type": "STRING", "description": "matrícula sin espacios ni guiones, p. ej. 1234BCD"},
        "visible": {"type": "BOOLEAN"},
    },
    "required": ["plate", "visible"],
}


def read_plate(image: Path) -> Optional[str]:
    """Lee la matrícula española de la foto del coche. None si no se ve."""
    import re as _re
    r = _ask("La foto muestra un coche o su matrícula. Transcribe la matrícula española EXACTAMENTE (formato actual "
             "'1234 BCD' o antiguo provincial 'L 1234 AB'). Devuélvela sin espacios ni guiones. Si no se ve, visible=false.",
             image, PLATE_SCHEMA, kind="matricula")
    plate = _re.sub(r"[^A-Z0-9]", "", (r.get("plate") or "").upper())
    if not r.get("visible") or not plate:
        return None
    return plate
