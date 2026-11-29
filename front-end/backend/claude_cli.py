"""Reserva de la IA de visión: Claude Code en el propio ordenador (suscripción de Claude).

Cuando Gemini falla (saturado, sin cuota o sin respuesta), se ejecuta en la terminal:

    claude -p "<prompt>" --output-format json --json-schema '<esquema>' --allowedTools Read ...

dentro de una carpeta temporal con las imágenes. Claude solo puede LEER esas imágenes
(--allowedTools Read), no edita nada ni ejecuta comandos, y la sesión no se guarda.

Requisitos: Claude Code instalado y con sesión iniciada (`claude auth login`).
Configuración opcional en backend/.env:
    CLAUDE_FALLBACK=0             desactivar la reserva
    CLAUDE_FALLBACK_MODEL=sonnet  modelo (sonnet, haiku, opus)

Nota: usa el límite de uso de tu suscripción y es más lento que una API (arranca un proceso).
Pensado para el prototipo del hackathon; en producción iría con la API de Anthropic.
"""
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from PIL import Image, ImageOps

import vehicle_lookup  # noqa: F401  (carga backend/.env)

TIMEOUT = 150
_slots = threading.Semaphore(2)  # como mucho 2 procesos de Claude a la vez


class ClaudeError(Exception):
    pass


def _bin():
    return shutil.which("claude") or str(Path.home() / ".local/bin/claude")


def available() -> bool:
    return os.environ.get("CLAUDE_FALLBACK", "1") != "0" and Path(_bin()).exists()


def status() -> dict:
    """¿Está instalada y con sesión? (para /api/status)"""
    if not available():
        return {"available": False, "logged_in": False}
    try:
        r = subprocess.run([_bin(), "auth", "status"], capture_output=True, text=True, timeout=20)
        return {"available": True, "logged_in": bool(json.loads(r.stdout).get("loggedIn"))}
    except Exception:
        return {"available": True, "logged_in": False}


def _to_json_schema(s):
    """Esquema estilo Gemini ("OBJECT", "STRING"...) -> JSON Schema estándar."""
    if isinstance(s, dict):
        out = {}
        for k, v in s.items():
            if k == "type" and isinstance(v, str):
                out[k] = v.lower()
            elif k == "nullable":
                continue
            else:
                out[k] = _to_json_schema(v)
        if s.get("nullable") and isinstance(out.get("type"), str):
            out["type"] = [out["type"], "null"]
        return out
    if isinstance(s, list):
        return [_to_json_schema(x) for x in s]
    return s


def _save_image(img, dest: Path):
    if isinstance(img, (bytes, bytearray)) and dest.suffix == ".jpg":
        dest.write_bytes(img)  # ya viene preparada (vídeo): sin recomprimir
        return
    if isinstance(img, (str, Path)):
        im = ImageOps.exif_transpose(Image.open(img)).convert("RGB")
    else:
        im = Image.open(io.BytesIO(img)).convert("RGB")
    im.thumbnail((1600, 1600))
    im.save(dest, "JPEG", quality=88)


_login_cache = {"t": 0.0, "ok": False}


def logged_in(max_age: float = 300) -> bool:
    """¿Claude Code instalado y con sesión? (se consulta como mucho cada 5 min). No depende de CLAUDE_FALLBACK."""
    import time
    if time.time() - _login_cache["t"] < (max_age if _login_cache["ok"] else 15):  # sin sesión: volver a mirar pronto
        return _login_cache["ok"]
    ok = False
    if Path(_bin()).exists():
        try:
            r = subprocess.run([_bin(), "auth", "status"], capture_output=True, text=True, timeout=20)
            ok = bool(json.loads(r.stdout).get("loggedIn"))
        except Exception:
            ok = False
    _login_cache.update(t=time.time(), ok=ok)
    return ok


def ask_json(prompt: str, images: list, schema: dict, names: list = None, timeout: float = TIMEOUT,
             model: str = None, force: bool = False) -> dict:
    """Misma interfaz que ai_vision.ask_json, pero resuelto por Claude Code en local.

    names: nombre de cada imagen en la carpeta (por defecto image_1.jpg...). force: usarlo aunque
    CLAUDE_FALLBACK=0 (p. ej. el análisis de vídeo, que elige Claude a propósito)."""
    if not (force and Path(_bin()).exists()) and not available():
        raise ClaudeError("Claude Code no está instalado")
    with _slots, tempfile.TemporaryDirectory(prefix="rodi-claude-") as tmp:
        names_out = []
        for n, img in enumerate(images, 1):
            name = names[n - 1] if names else f"image_{n}.jpg"
            _save_image(img, Path(tmp) / name)
            names_out.append(name)
        names = names_out
        full = prompt
        if names:
            full += ("\n\nLas imágenes están en la carpeta actual: " + ", ".join(names) +
                     " (en ese orden). Ábrelas con la herramienta Read antes de responder.")
        full += "\nResponde únicamente con el JSON que se pide."
        cmd = [
            _bin(), "-p", full,
            "--output-format", "json",
            "--json-schema", json.dumps(_to_json_schema(schema)),
            "--allowedTools", "Read",
            "--model", model or os.environ.get("CLAUDE_FALLBACK_MODEL", "sonnet"),
            "--no-session-persistence",
            "--strict-mcp-config",
        ]
        try:
            r = subprocess.run(cmd, cwd=tmp, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise ClaudeError("Claude no ha respondido a tiempo") from None
        try:
            out = json.loads(r.stdout)
        except json.JSONDecodeError:
            raise ClaudeError(f"Respuesta no válida de Claude: {(r.stderr or r.stdout)[-200:]}") from None
        if out.get("is_error"):
            raise ClaudeError(f"Claude: {out.get('result')}")
        if isinstance(out.get("structured_output"), dict):
            return out["structured_output"]
        text = (out.get("result") or "").strip().strip("`")
        if text.startswith("json"):
            text = text[4:]
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            raise ClaudeError("Claude no ha devuelto JSON") from None
