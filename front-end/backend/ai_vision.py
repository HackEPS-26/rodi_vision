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
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from PIL import Image, ImageOps

import vehicle_lookup  # noqa: F401  (carga backend/.env)
from n1_parser import parse_tyre_code

API = "https://generativelanguage.googleapis.com/v1beta"
TIMEOUT = 35
# Orden de preferencia. Si uno está saturado o retirado, se pasa al siguiente.
# Primero los "lite" (más rápidos; leer texto no necesita más), después los grandes.
MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-flash-lite-latest",
          "gemini-3.8-flash", "gemini-flash-latest", "gemini-3.6-flash", "gemini-3.5-flash"]
_working_model: Optional[str] = None  # último modelo que respondió bien


class VisionError(Exception):
    pass


def configured() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY"))


def _image_b64(path: Path, max_side: int = 1280) -> str:
    img = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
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
    except TimeoutError:
        raise _Retryable("Gemini: timeout al esperar la respuesta") from None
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


def _ask(prompt: str, image: Path, schema: dict, temperature: float = 0.1, extra_parts: Optional[list] = None) -> dict:
    if not configured():
        raise VisionError("Falta GEMINI_API_KEY en backend/.env")
    parts = [*(extra_parts or []),
             {"inline_data": {"mime_type": "image/jpeg", "data": _image_b64(image)}},
             {"text": prompt}]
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

REFERENCES_DIR = Path(__file__).parent / "references"

TREAD_PROMPT = """Eres un técnico de taller experto en neumáticos de Rodi Motor Services. La última imagen muestra la banda de rodadura a medir.
Estima la profundidad TOTAL del dibujo (en mm, con un decimal) en tres zonas: interior (inner), centro (center) y exterior (outer), y clasifica el estado según los intervalos de Rodi.

Reglas de medida (OBLIGATORIAS):
1. PROFUNDIDAD COMPLETA HASTA EL FONDO DEL SURCO:
   - Mide SIEMPRE la profundidad completa desde la parte superior del bloque de goma hasta el FONDO REAL del surco (la base del canal), NUNCA solo hasta el testigo de desgaste (TWI).
   - El testigo de desgaste (pequeño resalte transversal dentro del surco) está a 1,6 mm sobre el fondo real del canal. Si la moneda de 1 € se apoya encima del testigo de desgaste en lugar del fondo limpio del surco, debes sumar +1,6 mm a la parte cubierta sobre el testigo (o medir directamente respecto al fondo real del canal junto al testigo).
2. MONEDA DE 1 € (referencia principal si aparece):
   - La corona dorada exterior de una moneda de 1 € mide ~3,5 mm de ancho (y la moneda completa 23,25 mm de diámetro).
   - Comparando el borde del bloque de goma con la moneda apoyada en el fondo del surco: si la goma cubre toda la corona dorada hasta el borde plateado -> >= 3,5 mm; si se ve parte de la corona dorada por encima de la goma -> profundidad = 3,5 mm menos los mm visibles de corona dorada.
3. TESTIGOS (si no hay moneda): si el bloque de goma está a ras del testigo, la profundidad total al fondo del surco es ~1,6 mm; si el bloque sobresale claramente por encima del testigo, suma esa altura a 1,6 mm.
4. NEUMÁTICO NUEVO / REGLA: un neumático nuevo de turismo tiene ~8,0 mm. Si hay regla o plantilla, léela directamente desde el fondo del surco.

Intervalos oficiales de Rodi (semáforo según el mínimo de las 3 zonas):
- < 1,6 mm: "illegal" (Ilegal)
- 1,6 a < 3,0 mm: "change" (Cambiar)
- 3,0 a < 4,0 mm: "plan" (Planificar)
- >= 4,0 mm (hasta 8,0 mm): "ok" (Correcto)

"Interior" (inner) es el lado izquierdo de la foto y "exterior" (outer) el derecho, salvo que la foto indique lo contrario.
Si la moneda está en un solo surco, úsala como escala de píxeles/mm para estimar también los otros dos surcos visibles.
Si se incluyen imágenes de referencia previas, úsalas para calibrar tu estimación con la misma escala e iluminación.
Si la foto no muestra la banda de rodadura, pon visible=false."""

TREAD_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "inner": {"type": "NUMBER"},
        "center": {"type": "NUMBER"},
        "outer": {"type": "NUMBER"},
        "status": {"type": "STRING", "description": "illegal, change, plan o ok según el mínimo de las 3 zonas"},
        "visible": {"type": "BOOLEAN"},
        "reference": {"type": "STRING", "description": "referencia usada: moneda 1€, regla, testigos o ninguna"},
        "notes": {"type": "STRING"},
    },
    "required": ["inner", "center", "outer", "status", "visible"],
}


def _tread_reference_parts(max_refs: int = 4) -> list:
    """Carga fotos de referencia con profundidad real medida (few-shot) desde backend/references/manifest.json."""
    manifest = REFERENCES_DIR / "manifest.json"
    if not manifest.exists():
        return []
    try:
        items = json.loads(manifest.read_text(encoding="utf-8"))
    except Exception:
        return []
    parts = []
    for item in items[:max_refs]:
        img_path = REFERENCES_DIR / item.get("file", "")
        if not img_path.is_file():
            continue
        note = f" ({item['note']})" if item.get("note") else ""
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": _image_b64(img_path, max_side=1024)}})
        parts.append({
            "text": (
                f"EJEMPLO DE REFERENCIA{note}: medida real con profundímetro -> "
                f"inner={item['inner']} mm, center={item['center']} mm, outer={item['outer']} mm."
            )
        })
    return parts


def estimate_tread(image: Path, attempts: int = 2) -> dict:
    """Analiza la banda de rodadura en paralelo (attempts pasadas) y promedia las 3 zonas."""
    refs = _tread_reference_parts()
    temps = [0.1 + 0.15 * i for i in range(max(1, attempts))]
    with ThreadPoolExecutor(max_workers=len(temps)) as pool:
        futures = [pool.submit(_ask, TREAD_PROMPT, image, TREAD_SCHEMA, t, refs) for t in temps]
        readings = [f.result() for f in futures]

    visible = [r for r in readings if r.get("visible")]
    if not visible:
        raise VisionError("No se ve la banda de rodadura. Repite la foto de frente al dibujo.")

    clamp = lambda v: min(max(float(v), 0.0), 10.0)
    avg_mm = {
        z: round(sum(clamp(r[z]) for r in visible) / len(visible), 1)
        for z in ("inner", "center", "outer")
    }
    return {
        "mm": avg_mm,
        "reference": visible[0].get("reference"),
        "notes": visible[0].get("notes"),
        "readings": len(visible),
        "used_few_shot": bool(refs),
        "source": "ia_estimate",
    }
