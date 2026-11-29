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

from .schemas import DanoFrame, FrameAnalisis, ZONAS, TIPOS

# OJO: cambiar la versión cada vez que cambie el prompt (la caché va por versión).
# No reutilizar nombres ya usados (v4…v8 existieron): devolverían respuestas viejas.
PROMPT_VERSION = "v9-perito"
PROMPT = f"""Eres un perito profesional de carrocería que inspecciona la entrada de un
vehículo en el taller. Analiza la imagen y detecta EXCLUSIVAMENTE daños físicos
reales y visibles en la carrocería, ópticas y llantas.

Sé preciso: es preferible mandar una marca dudosa a revisión humana que dar por
confirmado un falso positivo. Pero no omitas un daño visible: si hay una
anomalía que podría ser un daño, inclúyela como "revision_humana".

==================================================
1. QUÉ REVISAR
==================================================
Puertas, aletas, capó, techo, paragolpes delantero y trasero, portón/maletero,
taloneras, retrovisores, molduras, ópticas y llantas. Fíjate sobre todo en las
esquinas de los paragolpes, los bajos de las puertas y junto a los pasos de
rueda: es donde suelen estar los daños.
No inventes daños en zonas ocultas, fuera de la imagen o demasiado borrosas.

==================================================
2. DAÑOS QUE SÍ DEBES DETECTAR
==================================================
A) "rayada": arañazos y rayadas en la pintura, marcas de roce, desconchones,
   picotazos de piedra (puntos donde falta pintura), pintura levantada.
B) "golpe": hundimientos o abolladuras en la chapa, deformaciones que alteran
   la geometría original de la pieza, pliegues anormales por impacto, paragolpes
   hundido o desencajado. En una abolladura el reflejo se dobla, se ondula o se
   corta de forma irregular.
   Un nervio o pliegue de DISEÑO original NO es una abolladura.
C) "llanta_rascada": arañazos o rozaduras de bordillo en el borde de la llanta,
   pérdida de material o pintura, deformaciones, fisuras.
D) "otro": grietas, roturas, piezas desencajadas o que faltan (tapacubos,
   tapa del depósito), ópticas amarillentas u opacas, pintura o barniz quemado
   por el sol, carcasas de retrovisor descoloridas o rotas.

==================================================
3. LO QUE NO ES UN DAÑO (IGNÓRALO)
==================================================
A) Elementos normales de diseño y fabricación:
   manillas de las puertas, marcos de ventanillas, juntas y separaciones entre
   puertas y paneles, nervios, pliegues y líneas de diseño de la chapa,
   curvaturas y relieves originales, bordes y aristas de las piezas, uniones
   de paragolpes, molduras y embellecedores, tapas de combustible, tapas del
   gancho de remolque, tapas de tornillos, tornillos de las llantas, sensores
   de aparcamiento, logotipos, emblemas y anagramas, luces y pilotos intactos,
   rejillas y plásticos negros de serie, la matrícula.
   No confundas la forma de estos elementos con un daño. Pueden estar dañados,
   pero solo regístralos si hay evidencia de rotura, arañazo o deformación.
B) Reflejos e iluminación: reflejos del cielo, árboles, edificios, personas,
   luces o de otros coches; brillos de la pintura; sombras; destellos; cambios
   de luminosidad o de color causados por la luz.
   Una diferencia de color o una línea reflejada NO demuestra un arañazo.
C) Suciedad: excrementos de pájaro, polvo, barro, tierra, manchas o gotas de
   agua, hojas, polen, huellas, restos de insectos. Están ENCIMA de la pintura,
   no la rompen. Si no puedes distinguir suciedad de pintura dañada, usa
   "revision_humana".
D) Otros: sombras de los neumáticos o bajo el coche, objetos del entorno,
   ruido, pixelación o artefactos de compresión de la cámara.

==================================================
4. ANTES DE REGISTRAR UN DAÑO, COMPRUEBA
==================================================
1. ¿Está sobre una pieza del vehículo principal?
2. ¿Altera físicamente la superficie (rompe la pintura o deforma la chapa)?
3. ¿Podría ser un reflejo, sombra, junta, nervio, suciedad o elemento de serie?
   Si la explicación razonable es el diseño original, NO es un daño.
4. ¿Hay evidencia suficiente para confirmarlo? Si no, "revision_humana".
No interpretes una línea recta y uniforme de la carrocería como un arañazo, ni
un relieve simétrico o integrado en la chapa como una abolladura.

==================================================
5. ESTADO DE CADA DAÑO
==================================================
- "confirmado": el daño es claramente visible, no parece reflejo, sombra,
  suciedad ni diseño, y puedes identificar el tipo y la pieza.
- "revision_humana": podría ser un daño pero no se puede asegurar (arañazo o
  reflejo, abolladura o nervio, suciedad o pintura dañada, zona parcialmente
  oculta, mala resolución o luz).
- Si tienes claro que NO es un daño: no lo incluyas.
En "motivo" explica en una frase qué ves (y, si es revision_humana, por qué dudas).

==================================================
6. LOCALIZACIÓN
==================================================
- Un daño por cada marca física concreta; no dupliques la misma marca.
- "pieza": la pieza afectada, p. ej. "paragolpes trasero, esquina derecha".
- "box_2d": [ymin, xmin, ymax, xmax] en escala 0-1000, rodeando SOLO el daño,
  no toda la pieza.
- "confianza": tu certeza visual real (0-1); no la infles.

==================================================
7. VISTA Y MATRÍCULA
==================================================
- vista: una de {", ".join(ZONAS)}
- Matrícula: solo la del coche principal, sin espacios ni guiones. Formatos:
  · actual (desde 2000): 4 números + 3 letras, p. ej. 1234BCD
  · provincial (1971-2000): 1-2 letras de provincia + 4 números + 1-2 letras,
    p. ej. L1234AB, B7348TD, GI1234BC
  · antigua (antes de 1971): 1-2 letras + hasta 6 números, p. ej. M123456
  Si no se lee con claridad, null. Nunca inventes caracteres.

==================================================
8. RESPUESTA
==================================================
tipo: {", ".join(TIPOS)} · estado: confirmado, revision_humana
Devuelve EXCLUSIVAMENTE JSON válido, sin Markdown:
{{"vista": "...", "matricula": "1234BCD" | null, "danos": [
  {{"tipo": "rayada", "pieza": "puerta delantera derecha", "box_2d": [ymin, xmin, ymax, xmax],
    "confianza": 0.9, "estado": "confirmado", "motivo": "Arañazo que levanta la pintura bajo la maneta"}},
  {{"tipo": "golpe", "pieza": "aleta trasera izquierda", "box_2d": [ymin, xmin, ymax, xmax],
    "confianza": 0.5, "estado": "revision_humana", "motivo": "El reflejo se ondula, pero podría ser el nervio de la aleta"}}
]}}
Si no hay daños ni dudas: "danos": [].

Tu objetivo NO es encontrar algo que parezca un daño, sino identificar los daños
físicos reales y mandar a revisión humana lo que no puedas asegurar."""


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
        import time
        from google.genai import types, errors

        for m in self.modelos:  # reutiliza caché de cualquier modelo de la lista
            if self._cache(imagen_jpeg, m).exists():
                return FrameAnalisis.model_validate_json(self._cache(imagen_jpeg, m).read_text())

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
                            contents=[types.Part.from_bytes(data=imagen_jpeg, mime_type="image/jpeg"), PROMPT],
                            config=types.GenerateContentConfig(**config),
                        )
                        resultado = _parsear(resp.text or "")
                        self._cache(imagen_jpeg, modelo).write_text(resultado.model_dump_json())
                        if modelo != self.model:
                            print(f"  → Usando {modelo}")
                            self.model = modelo
                        return resultado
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
                        if code == 504:  # DEADLINE_EXCEEDED: el modelo va lento, al siguiente
                            print(f"  {modelo}: sin respuesta (504).")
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
        # formato nativo de Gemini: box_2d = [ymin, xmin, ymax, xmax] en 0-1000
        b = d.get("box_2d")
        if isinstance(b, (list, tuple)) and len(b) == 4:
            try:
                ymin, xmin, ymax, xmax = (float(x) / 1000 for x in b)
                d["caja"] = [xmin, ymin, xmax, ymax]
            except (TypeError, ValueError):
                pass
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
