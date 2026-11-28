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
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Optional

from PIL import Image, ImageOps

import vehicle_lookup  # noqa: F401  (carga backend/.env)
from n1_parser import parse_tyre_code

API = "https://generativelanguage.googleapis.com/v1beta"
TIMEOUT = 60
# Orden de preferencia. Si uno está saturado o retirado, se pasa al siguiente.
# Primero los "lite" (más rápidos; leer texto no necesita más), después los grandes.
MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-flash-lite-latest",
          "gemini-3.8-flash", "gemini-flash-latest", "gemini-3.6-flash", "gemini-3.5-flash"]
_working_model: Optional[str] = None  # último modelo que respondió bien


class VisionError(Exception):
    pass


def configured() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY"))


def _image_b64(path: Path, max_side: int = 1600) -> str:
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return base64.b64encode(buf.getvalue()).decode()


class _Retryable(VisionError):
    """Modelo saturado, retirado o inexistente: probar con otro."""


def _post(url: str, body: dict) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
            return json.loads(res.read())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read())["error"]["message"]
        except Exception:
            msg = f"HTTP {e.code}"
        if e.code in (404, 429, 500, 503) or "no longer available" in msg or "high demand" in msg:
            raise _Retryable(f"Gemini: {msg}") from None
        raise VisionError(f"Gemini: {msg}") from None
    except urllib.error.URLError as e:
        raise VisionError(f"Sin conexión con Gemini: {e.reason}") from None


def _models() -> list:
    if os.environ.get("GEMINI_MODEL"):
        return [os.environ["GEMINI_MODEL"]]
    first = [_working_model] if _working_model else []
    return first + [m for m in MODELS if m != _working_model]


def _generate(body: dict) -> dict:
    """Prueba los modelos en orden (2 vueltas con espera) hasta que uno responda."""
    global _working_model
    key = os.environ["GEMINI_API_KEY"]
    last = None
    for round_ in range(2):
        for model in _models():
            try:
                data = _post(f"{API}/models/{model}:generateContent?key={key}", body)
                _working_model = model
                return data
            except _Retryable as e:
                last = e
        time.sleep(2 * (round_ + 1))
    raise VisionError(f"{last} (probados: {', '.join(_models())})")


def ask_json(prompt: str, images: list, schema: dict, temperature: float = 0.1) -> dict:
    """Pregunta a Gemini con 0..n imágenes (bytes JPEG/PNG o rutas) y respuesta JSON con esquema."""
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
    data = _generate(body)
    try:
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(text)
    except (KeyError, IndexError, json.JSONDecodeError):
        raise VisionError("Gemini no ha devuelto una respuesta válida") from None


def _ask(prompt: str, image: Path, schema: dict, temperature: float = 0.1) -> dict:
    return ask_json(prompt, [image], schema, temperature)


# ---------------- N2: leer el flanco ----------------

SIDEWALL_PROMPT = """Eres un experto en neumáticos. La foto muestra el flanco de un neumático.
Transcribe EXACTAMENTE lo que está grabado en relieve (texto negro sobre negro, puede estar curvado).

Necesito:
- size_code: la medida completa tal cual aparece, p. ej. "205/55 R16 91V" o "225/45 ZR17 94Y XL".
- dot_code: el código DOT completo, p. ej. "DOT 4B2X 3423" (los 4 últimos dígitos son semana y año).
- raw_text: todo el texto legible que veas, separado por espacios.
- readable: false si la foto no permite leer la medida.

No inventes caracteres. Si un carácter no se lee, déjalo fuera. Si no aparece el DOT, deja dot_code vacío."""

SIDEWALL_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "size_code": {"type": "STRING"},
        "dot_code": {"type": "STRING"},
        "raw_text": {"type": "STRING"},
        "readable": {"type": "BOOLEAN"},
    },
    "required": ["size_code", "dot_code", "raw_text", "readable"],
}

FIELDS_VOTE = ("width_mm", "aspect_pct", "rim_in", "load_index", "speed_symbol", "dot_week", "dot_year")


def read_sidewall(image: Path, attempts: int = 3) -> dict:
    """Lee el flanco varias veces, descarta lecturas inválidas y vota campo a campo."""
    readings = []
    for i in range(attempts):
        r = _ask(SIDEWALL_PROMPT, image, SIDEWALL_SCHEMA, temperature=0.1 + 0.3 * i)
        if not r.get("readable") and not r.get("size_code"):
            continue
        text = " ".join(x for x in (r.get("size_code"), r.get("dot_code")) if x)
        parsed = parse_tyre_code(text)
        parsed["ai_raw"] = r.get("raw_text")
        readings.append(parsed)
        if i == 0 and parsed["valid"] and parsed.get("dot_year"):
            break  # primera lectura completa y válida: no gastamos más llamadas

    if not readings:
        return {"valid": False, "errors": ["No se lee el código en la foto. Repite la foto más cerca y con flash."],
                "source": "ia", "readings": 0}

    valid = [r for r in readings if r["valid"]] or readings
    best = Counter(r["raw"] for r in valid).most_common(1)[0][0]
    result = dict(next(r for r in valid if r["raw"] == best))
    agreement = {}
    for f in FIELDS_VOTE:
        values = [r.get(f) for r in valid if r.get(f) is not None]
        if values:
            value, n = Counter(values).most_common(1)[0]
            agreement[f] = round(n / len(values), 2)
    result["confidence"] = round(sum(agreement.values()) / len(agreement), 2) if agreement else 0
    result["source"] = "ia"
    result["readings"] = len(readings)
    return result


# ---------------- N3: estimar la profundidad ----------------

TREAD_PROMPT = """Eres un técnico de taller experto en neumáticos. La foto muestra la banda de rodadura.
Estima la profundidad del dibujo (mm) en tres zonas: interior, centro y exterior.

Referencias:
- Un neumático nuevo de turismo tiene unos 8 mm.
- Los testigos de desgaste (pequeños resaltes dentro de los surcos) están a 1,6 mm: si la banda está a ras de ellos, quedan ~1,6 mm.
- Si aparece una moneda de 1 € metida en el surco, su corona dorada mide ~3,5 mm.
- Si aparece una regla o plantilla con escala milimétrica, úsala.

"Interior" es el lado izquierdo de la foto y "exterior" el derecho, salvo que la foto indique lo contrario.
Devuelve números con un decimal. Si la foto no muestra la banda de rodadura, pon visible=false."""

TREAD_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "inner": {"type": "NUMBER"},
        "center": {"type": "NUMBER"},
        "outer": {"type": "NUMBER"},
        "visible": {"type": "BOOLEAN"},
        "reference": {"type": "STRING", "description": "referencia usada: testigos, moneda, regla o ninguna"},
        "notes": {"type": "STRING"},
    },
    "required": ["inner", "center", "outer", "visible"],
}


def estimate_tread(image: Path) -> dict:
    r = _ask(TREAD_PROMPT, image, TREAD_SCHEMA)
    if not r.get("visible"):
        raise VisionError("No se ve la banda de rodadura. Repite la foto de frente al dibujo.")
    clamp = lambda v: round(min(max(float(v), 0.0), 10.0), 1)
    return {
        "mm": {z: clamp(r[z]) for z in ("inner", "center", "outer")},
        "reference": r.get("reference"),
        "notes": r.get("notes"),
        "source": "ia_estimate",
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
             image, PLATE_SCHEMA)
    plate = _re.sub(r"[^A-Z0-9]", "", (r.get("plate") or "").upper())
    if not r.get("visible") or not plate:
        return None
    return plate
