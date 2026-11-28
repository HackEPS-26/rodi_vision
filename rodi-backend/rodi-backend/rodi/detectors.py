"""Detectores de daños por fotograma.

- MockDetector: sin API, para probar el pipeline y la app.
- ClaudeDetector: LLM con visión. Cambiar o añadir otro (Gemini, GPT) con la
  misma interfaz: analizar(imagen_jpeg: bytes) -> FrameAnalisis.

Las respuestas se guardan en caché en disco (por hash de imagen + versión del
prompt), así iterar no repite llamadas.
"""
import base64
import hashlib
import json
import os
import re
from pathlib import Path

from .schemas import FrameAnalisis, ZONAS, TIPOS

PROMPT_VERSION = "v1"
PROMPT = f"""Eres un perito de taller que revisa la entrada de un vehículo.
En esta imagen, indica desde qué vista se ve el coche y enumera los daños
visibles en carrocería o llantas.

Reglas:
- Ignora reflejos, suciedad, gotas, juntas entre piezas y sombras.
- Solo daños reales: rayadas, golpes/abolladuras, llantas rascadas.
- Si no estás seguro, baja la confianza en lugar de inventar.
- "caja" son coordenadas normalizadas 0-1 [x1, y1, x2, y2].

Valores permitidos:
- vista: {", ".join(ZONAS)}
- tipo: {", ".join(TIPOS)}

Devuelve SOLO JSON, sin texto extra:
{{"vista": "...", "danos": [{{"tipo": "...", "pieza": "...", "caja": [x1,y1,x2,y2], "confianza": 0.0}}]}}
Si no hay daños: "danos": []."""


class MockDetector:
    """Devuelve resultados falsos y deterministas. Útil sin clave de API."""

    def analizar(self, imagen_jpeg: bytes) -> FrameAnalisis:
        h = int(hashlib.sha1(imagen_jpeg).hexdigest(), 16)
        vista = ZONAS[h % 8]
        danos = []
        if h % 5 == 0:
            danos.append({"tipo": "rayada", "pieza": "puerta", "caja": [0.4, 0.4, 0.6, 0.55],
                          "confianza": 0.8})
        return FrameAnalisis(vista=vista, danos=danos)


class ClaudeDetector:
    def __init__(self, model: str | None = None, cache_dir: str = ".cache/llm"):
        import anthropic  # import aquí para no exigirlo con el mock
        self.client = anthropic.Anthropic()  # lee ANTHROPIC_API_KEY
        self.model = model or os.getenv("RODI_MODEL", "claude-sonnet-5-5")
        self.cache = Path(cache_dir)
        self.cache.mkdir(parents=True, exist_ok=True)

    def analizar(self, imagen_jpeg: bytes) -> FrameAnalisis:
        clave = hashlib.sha1(imagen_jpeg + PROMPT_VERSION.encode() + self.model.encode()).hexdigest()
        f = self.cache / f"{clave}.json"
        if f.exists():
            return FrameAnalisis.model_validate_json(f.read_text())

        resp = self.client.messages.create(
            model=self.model,
            max_tokens=1024,
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                             "data": base64.b64encode(imagen_jpeg).decode()}},
                {"type": "text", "text": PROMPT},
            ]}],
        )
        texto = "".join(b.text for b in resp.content if b.type == "text")
        resultado = _parsear(texto)
        f.write_text(resultado.model_dump_json())
        return resultado


def _parsear(texto: str) -> FrameAnalisis:
    """Extrae el JSON de la respuesta y lo valida; si falla, sin daños."""
    m = re.search(r"\{.*\}", texto, re.S)
    if not m:
        return FrameAnalisis()
    try:
        datos = json.loads(m.group(0))
    except json.JSONDecodeError:
        return FrameAnalisis()
    if datos.get("vista") not in ZONAS:
        datos["vista"] = "desconocida"
    datos["danos"] = [d for d in datos.get("danos", []) if d.get("tipo") in TIPOS]
    try:
        return FrameAnalisis.model_validate(datos)
    except Exception:
        return FrameAnalisis()


def crear_detector(nombre: str | None = None):
    nombre = nombre or os.getenv("RODI_DETECTOR", "mock")
    if nombre == "claude":
        return ClaudeDetector()
    return MockDetector()
