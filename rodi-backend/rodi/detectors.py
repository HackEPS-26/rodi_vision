"""Detectores de daños por fotograma.

- MockDetector: sin API, para probar el pipeline y la app.
- GeminiDetector: LLM con visión de Google (RODI_DETECTOR=gemini).
- ClaudeDetector: LLM con visión de Anthropic. Añadir otro (GPT…) con la
  misma interfaz: analizar(imagen_jpeg: bytes) -> FrameAnalisis.

Las respuestas se guardan en caché en disco (por hash de imagen + versión del
prompt), así iterar no repite llamadas.
"""
import base64
import hashlib
import json
import os
import random
import re
from pathlib import Path

from .schemas import DanoFrame, FrameAnalisis, Verificacion, ZONAS, TIPOS

# v2: matrícula · v3: pre-2000 (generoso: encuentra más daños; los falsos los filtra
# el verificador). v4/v5 eran más estrictos y perdían daños reales: se vuelve a v3.
# OJO: la caché va por versión; cambiar este texto sin subir la versión reutiliza la caché.
PROMPT_VERSION = "v3"
PROMPT = f"""Eres un perito de taller que revisa la entrada de un vehículo.
En esta imagen, indica desde qué vista se ve el coche, lee su matrícula si
se ve y enumera los daños visibles en carrocería o llantas.

Matrícula:
- Solo la del coche principal, tal cual aparece, sin espacios ni guiones.
- Formatos españoles posibles:
  · actual (desde 2000): 4 números + 3 letras, p. ej. 1234BCD
  · provincial (1971-2000): 1-2 letras de provincia + 4 números + 1-2 letras,
    p. ej. L1234AB, B5678Z, GI1234BC
  · antigua (antes de 1971): 1-2 letras de provincia + hasta 6 números, p. ej. M123456
- Si no se ve o no se lee con claridad, "matricula": null. No la inventes.

Reglas:
- Ignora reflejos, suciedad, gotas, juntas entre piezas y sombras.
- Solo daños reales: rayadas, golpes/abolladuras, llantas rascadas.
- Si no estás seguro, baja la confianza en lugar de inventar.
- "caja" son coordenadas normalizadas 0-1 [x1, y1, x2, y2].

Valores permitidos:
- vista: {", ".join(ZONAS)}
- tipo: {", ".join(TIPOS)}

Devuelve SOLO JSON, sin texto extra:
{{"vista": "...", "matricula": "1234BCD" | null, "danos": [{{"tipo": "...", "pieza": "...", "caja": [x1,y1,x2,y2], "confianza": 0.0}}]}}
Si no hay daños: "danos": []."""

PROMPT_VERIF_VERSION = "v3"
PROMPT_VERIF = """Eres un perito de taller revisando el trabajo de un sistema automático
que a veces confunde otras cosas con daños.

Imagen 1: el coche completo; la elipse amarilla numerada marca la zona sospechosa
(la elipse la hemos dibujado nosotros, no es parte del coche).
Imagen 2: zoom de esa misma zona.

El sistema dice que ahí hay: {tipo} en {pieza}.

Estima la probabilidad (0 a 1) de que DENTRO de la zona marcada haya un daño
físico real: pintura rayada o levantada, roce, chapa deformada, plástico roto o
llanta arañada. Los daños leves (una rayada fina, un roce) también cuentan.

Guía:
- 0.0-0.2: claramente NO es un daño: es la matrícula, un emblema o logo, una
  maneta, un sensor, la tapa del depósito, una junta normal entre piezas, una
  hoja, o un reflejo evidente; o en la zona no hay nada.
- 0.3-0.6: dudoso: podría ser un daño o un reflejo/suciedad; no se distingue bien.
- 0.7-1.0: se ve un daño.

Devuelve SOLO JSON: {{"probabilidad_dano": 0.0, "que_es": "qué hay en la zona, en pocas palabras"}}"""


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


class GeminiDetector:
    """LLM con visión de Google (clave creada en Google AI Studio)."""

    def __init__(self, model: str | None = None, cache_dir: str = ".cache/llm"):
        from google import genai  # pip install google-genai
        if not os.getenv("GEMINI_API_KEY"):
            raise RuntimeError("Falta GEMINI_API_KEY en el archivo .env")
        from google.genai import types
        # Sin timeout, una llamada con Gemini saturado puede quedarse colgada minutos
        # y el frontend nunca recibe respuesta. Si salta, se prueba el siguiente modelo.
        timeout_s = float(os.getenv("RODI_TIMEOUT_S", "40"))
        self.client = genai.Client(http_options=types.HttpOptions(timeout=int(timeout_s * 1000)))
        # RODI_MODEL admite una lista separada por comas: si el primero está
        # saturado (503) se pasa al siguiente automáticamente.
        lista = model or os.getenv("RODI_MODEL", "gemini-3.6-flash,gemini-3.8-flash,gemini-flash-lite-latest")
        self.modelos = [m.strip() for m in lista.split(",") if m.strip()]
        # flash-lite es rápido y casi nunca está saturado: siempre como último recurso
        if "gemini-flash-lite-latest" not in self.modelos:
            self.modelos.append("gemini-flash-lite-latest")
        self.model = self.modelos[0]
        self._sin_thinking_config: set[str] = set()  # modelos que rechazan thinking_level
        self.cache = Path(cache_dir)
        self.cache.mkdir(parents=True, exist_ok=True)
        print(f"Gemini: usando {self.model} (alternativas: {', '.join(self.modelos[1:]) or 'ninguna'})")

    def _cache(self, imagen_jpeg: bytes, modelo: str) -> Path:
        clave = hashlib.sha1(imagen_jpeg + PROMPT_VERSION.encode() + modelo.encode()).hexdigest()
        return self.cache / f"{clave}.json"

    def analizar(self, imagen_jpeg: bytes) -> FrameAnalisis:
        from google.genai import types

        for m in self.modelos:  # reutiliza caché de cualquier modelo de la lista
            if self._cache(imagen_jpeg, m).exists():
                return FrameAnalisis.model_validate_json(self._cache(imagen_jpeg, m).read_text())

        texto, modelo = self._llamar([types.Part.from_bytes(data=imagen_jpeg, mime_type="image/jpeg"), PROMPT])
        resultado = _parsear(texto)
        self._cache(imagen_jpeg, modelo).write_text(resultado.model_dump_json())
        return resultado

    def verificar(self, marcada_jpeg: bytes, detalle_jpeg: bytes, tipo: str, pieza: str) -> Verificacion:
        """Segunda opinión sobre un daño candidato: ¿es real o un reflejo/textura?"""
        from google.genai import types

        clave = hashlib.sha1(marcada_jpeg + detalle_jpeg + tipo.encode() + pieza.encode()
                             + PROMPT_VERIF_VERSION.encode()).hexdigest()
        f = self.cache / f"verif_{clave}.json"
        if f.exists():
            return Verificacion.model_validate_json(f.read_text())
        texto, _ = self._llamar([
            types.Part.from_bytes(data=marcada_jpeg, mime_type="image/jpeg"),
            types.Part.from_bytes(data=detalle_jpeg, mime_type="image/jpeg"),
            PROMPT_VERIF.format(tipo=tipo.replace("_", " "), pieza=pieza or "la carrocería"),
        ])
        resultado = _parsear_verificacion(texto)
        f.write_text(resultado.model_dump_json())
        return resultado

    def _llamar(self, contents: list) -> tuple[str, str]:
        """Llama a Gemini con reintentos y cambio de modelo. Devuelve (texto, modelo usado)."""
        import time
        from google.genai import types, errors

        # Empieza por el último modelo que funcionó; si falla, prueba los siguientes.
        inicio = self.modelos.index(self.model)
        # La cuota gratuita es por minuto: con varias rondas espaciadas se recupera sola.
        rondas = int(os.getenv("RODI_RONDAS", "5"))
        for ronda in range(rondas):
            for modelo in self.modelos[inicio:] + self.modelos[:inicio]:
                for intento in range(2):
                    try:
                        config = dict(response_mime_type="application/json", temperature=0)
                        if modelo not in self._sin_thinking_config:
                            # Sin esto, cada fotograma puede tardar >1 min "pensando".
                            config["thinking_config"] = types.ThinkingConfig(thinking_level="low")
                        resp = self.client.models.generate_content(
                            model=modelo,
                            contents=contents,
                            config=types.GenerateContentConfig(**config),
                        )
                        if modelo != self.model:
                            print(f"  → Usando {modelo}")
                            self.model = modelo
                        return resp.text or "", modelo
                    except Exception as e:
                        if not isinstance(e, errors.APIError):
                            if "imeout" in type(e).__name__ or "imeout" in str(e):
                                print(f"  {modelo}: sin respuesta (timeout).")
                                break  # al siguiente modelo
                            raise
                        code = getattr(e, "code", None)
                        if code == 400 and "hinking" in str(e) and modelo not in self._sin_thinking_config:
                            self._sin_thinking_config.add(modelo)
                            continue  # reintenta sin thinking_config
                        if code == 404:
                            print(f"  {modelo} no existe para tu clave (404).")
                            break
                        if code not in (429, 500, 503):
                            raise
                        print(f"  {modelo}: error {code}.")
                        if intento == 0:
                            time.sleep(2)
            if ronda == rondas - 1:
                break
            espera = 15 + 10 * ronda + random.uniform(0, 5)  # con jitter: los hilos no reintentan a la vez
            print(f"  Todos los modelos saturados; reintento en {espera:.0f}s…")
            time.sleep(espera)
        raise RuntimeError("Todos los modelos de RODI_MODEL fallan ahora mismo. "
                           "Espera unos minutos o añade otro modelo a la lista.")


def _parsear_verificacion(texto: str) -> Verificacion:
    """Probabilidad de que el candidato sea un daño real, según el verificador."""
    m = re.search(r"\{.*\}", texto, re.S)
    try:
        datos = json.loads(m.group(0)) if m else {}
        return Verificacion(probabilidad=datos.get("probabilidad_dano", 0.5),
                            motivo=str(datos.get("que_es", ""))[:200])
    except Exception:
        # respuesta ilegible: no se descarta, queda "a revisar"
        return Verificacion(probabilidad=0.5, motivo="el verificador no respondió bien")


def _parsear(texto: str) -> FrameAnalisis:
    """Extrae el JSON de la respuesta y lo valida; si falla, sin daños."""
    m = re.search(r"\{.*\}", texto, re.S)
    if not m:
        return FrameAnalisis()
    try:
        datos = json.loads(m.group(0))
    except json.JSONDecodeError:
        return FrameAnalisis()
    if not isinstance(datos, dict):
        return FrameAnalisis()
    vista = datos.get("vista") if datos.get("vista") in ZONAS else "desconocida"
    danos = []
    for d in datos.get("danos") or []:  # validar uno a uno: un daño mal formado no tira los demás
        if not isinstance(d, dict):
            continue
        if d.get("tipo") not in TIPOS:
            d["tipo"] = "otro"
        try:
            danos.append(DanoFrame.model_validate(d))
        except Exception:
            pass
    matricula = datos.get("matricula")
    matricula = re.sub(r"[^A-Za-z0-9]", "", matricula).upper() if isinstance(matricula, str) else ""
    return FrameAnalisis(vista=vista, matricula=matricula or None, danos=danos)


def crear_detector(nombre: str | None = None):
    nombre = nombre or os.getenv("RODI_DETECTOR", "mock")
    if nombre == "claude":
        return ClaudeDetector()
    if nombre == "gemini":
        return GeminiDetector()
    return MockDetector()
