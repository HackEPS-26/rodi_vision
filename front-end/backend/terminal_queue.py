"""Cola para que Claude, en la terminal de este Mac, resuelva consultas de IA.

Cuando Gemini no responde (sin cuota, saturado...) y RODI_IA_TERMINAL=1, ai_vision.ask_json deja
la consulta en data/claude_queue/<trabajo>/:
    image_1.jpg ...      las imágenes, en orden
    prompt.md            las instrucciones
    schema.json          el JSON que hay que devolver
    PENDIENTE            marca de trabajo sin responder
y espera a que aparezca respuesta.json (lo escribe Claude desde la terminal).
Es el mismo mecanismo que usa el vídeo de 360° (damage_video.TerminalDetector).
"""
import hashlib
import io
import json
import os
import time
from pathlib import Path

from PIL import Image, ImageOps

QUEUE = Path(__file__).parent / "data" / "claude_queue"
CACHE = Path(__file__).parent / "data" / "terminal_cache"
WAIT = float(os.environ.get("RODI_TERMINAL_ESPERA_S", "2700"))


class TerminalTimeout(Exception):
    pass


# «Volver a medir / leer / analizar»: durante un rato no se usan las respuestas guardadas, para que
# la consulta se repita de verdad (si no, devolvería al instante la misma respuesta, p. ej. «no se ve»).
_fresh_until = 0.0


def bypass_cache(seconds: float) -> None:
    global _fresh_until
    _fresh_until = max(_fresh_until, time.time() + seconds)


def use_cache() -> bool:
    return time.time() >= _fresh_until


def enabled() -> bool:
    return os.environ.get("RODI_IA_TERMINAL", "0") == "1" or os.environ.get("RODI_VIDEO_IA") == "terminal"


def _jpeg(img) -> bytes:
    if isinstance(img, (bytes, bytearray)):
        return bytes(img)
    im = ImageOps.exif_transpose(Image.open(img)).convert("RGB")
    im.thumbnail((1600, 1600))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return buf.getvalue()


def _plain_schema(s):
    """Esquema estilo Gemini -> JSON Schema legible."""
    if isinstance(s, dict):
        out = {k: _plain_schema(v) for k, v in s.items() if k != "nullable"}
        if isinstance(out.get("type"), str):
            out["type"] = out["type"].lower()
            if s.get("nullable"):
                out["type"] = [out["type"], "null"]
        return out
    if isinstance(s, list):
        return [_plain_schema(x) for x in s]
    return s


def ask(prompt: str, images: list, schema: dict, kind: str = "consulta", wait: float = WAIT) -> dict:
    if kind == "matricula":
        wait = min(wait, 150)  # la app espera la respuesta en pantalla: no tiene sentido más
    imgs = [_jpeg(i) for i in images]
    key = hashlib.sha1(b"".join(imgs) + prompt.encode() + json.dumps(schema, sort_keys=True).encode()).hexdigest()
    CACHE.mkdir(parents=True, exist_ok=True)
    cached = CACHE / f"{key}.json"
    if cached.exists() and use_cache():
        return json.loads(cached.read_text())
    # Nombre fijo por contenido: si varias lecturas piden lo mismo a la vez (p. ej. las 2-3 lecturas
    # que se votan), comparten el mismo trabajo en vez de crear varios.
    job = QUEUE / f"{kind}_{key[:12]}"
    job.mkdir(parents=True, exist_ok=True)
    (job / "CADUCADO").unlink(missing_ok=True)
    if not (job / "PENDIENTE").exists():
        (job / "respuesta.json").unlink(missing_ok=True)  # respuesta antigua de este mismo trabajo
    names = []
    for n, img in enumerate(imgs, 1):
        (job / f"image_{n}.jpg").write_bytes(img)
        names.append(f"image_{n}.jpg")
    text = prompt
    if names:
        text += "\n\nImágenes (en este orden): " + ", ".join(names)
    (job / "prompt.md").write_text(text, encoding="utf-8")
    (job / "schema.json").write_text(json.dumps(_plain_schema(schema), ensure_ascii=False, indent=1), encoding="utf-8")
    (job / "PENDIENTE").write_text(f"{kind}\n")
    answer, t0 = job / "respuesta.json", time.time()
    try:
        while time.time() - t0 < wait:
            if answer.exists():
                try:
                    data = json.loads(answer.read_text(encoding="utf-8"))
                    cached.write_text(json.dumps(data))
                    return data
                except json.JSONDecodeError:
                    pass  # se está escribiendo
            time.sleep(1.5)
    finally:
        (job / "PENDIENTE").unlink(missing_ok=True)
    (job / "CADUCADO").write_text("sin respuesta\n")
    raise TerminalTimeout("Claude no ha respondido desde la terminal del Mac")
