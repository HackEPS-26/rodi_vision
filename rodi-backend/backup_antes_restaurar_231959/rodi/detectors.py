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

# v2: matrícula · v3: pre-2000 · v4/v5: demasiado estrictos (perdían daños)
# v6: explica CÓMO se ve cada daño · v7: cajas en formato nativo de Gemini (box_2d)
# v8: lista detallada de lo que NO es un daño (excrementos, resina, hojas, reflejos,
#     líneas de carácter…) y cómo distinguirlo: un color distinto NO es por sí solo un daño.
# OJO: la caché va por versión; cambiar este texto sin subir la versión reutiliza la caché.
PROMPT_VERSION = "v8"

# Criterios compartidos por el detector y el verificador.
NO_ES_DANO = """Lo que NO es un daño (es el error más frecuente; no lo reportes):
- Excrementos de pájaro: manchas blancas, grises, marrones o negras ENCIMA de la
  pintura, con forma de gota o salpicadura y a veces con relieve; sobre todo en
  capó, techo, maletero y parte alta de las puertas.
- Resina o savia de árbol, polen, barro, polvo, gotas de agua secas: puntos o
  manchas difuminadas o pegadas encima, sin bordes de pintura rota.
- Hojas, ramitas o papeles pegados o cerca del coche.
- Reflejos (árboles, cielo, nubes, edificios, farolas, otros coches, la persona
  que graba) y brillos, cuando la superficie es lisa: las líneas reflejadas son
  continuas y suaves. Las sombras.
- Líneas de carácter y nervios de la carrocería: líneas largas, rectas o de
  curva suave, que siguen la forma del coche y se repiten igual en el otro lado.
  Aristas y cambios de plano de la chapa.
- Juntas y huecos REGULARES entre piezas (capó, puertas, portón, paragolpes,
  aletas), gomas y burletes.
- Plásticos negros o grises de serie sin pintar: rejillas, molduras, faldones,
  pasos de rueda, bajos, difusor, carcasas de antinieblas.
- Elementos del coche: matrícula y portamatrícula, emblemas y letras, manetas,
  sensores de aparcamiento, tapa del depósito, catadióptricos, faros y pilotos
  intactos (el dibujo interior del faro no es un daño), lavafaros, antena.
- La propia textura o el desgaste normal del neumático.

Cómo distinguir un daño real de una mancha:
- Un daño ROMPE o DEFORMA la superficie: la pintura tiene bordes nítidos y
  deja ver lo de debajo (imprimación, plástico, metal), hay arañazos con
  dirección, o la chapa está hundida (el reflejo se dobla o se corta).
- Una mancha está ENCIMA de la pintura, sin romperla: excremento, resina, barro.
- Un color distinto NO es por sí solo un daño: piensa primero si es suciedad,
  un reflejo, una pieza de plástico de serie o una sombra.
- Si no puedes señalar qué está roto o deformado, no es un daño."""

PROMPT_VERSION_VERIF_BASE = PROMPT_VERSION  # el verificador cambia si cambian los criterios
PROMPT = f"""Eres un perito de taller que revisa la entrada de un vehículo.
En esta imagen, indica desde qué vista se ve el coche, su color, lee su
matrícula si se ve y enumera los daños REALES visibles en carrocería o llantas,
también los pequeños. Igual de importante: no confundas con daños la suciedad,
los reflejos ni las formas normales del coche.

Matrícula:
- Solo la del coche principal, tal cual aparece, sin espacios ni guiones.
- Formatos españoles posibles:
  · actual (desde 2000): 4 números + 3 letras, p. ej. 1234BCD
  · provincial (1971-2000): 1-2 letras de provincia + 4 números + 1-2 letras,
    p. ej. L1234AB, B5678Z, GI1234BC
  · antigua (antes de 1971): 1-2 letras de provincia + hasta 6 números, p. ej. M123456
- Si no se ve o no se lee con claridad, "matricula": null. No la inventes.

Cómo se ve cada daño (usa el color de la pintura del coche como referencia):
- "rayada": arañazos o roces que rompen la pintura, con bordes nítidos y a
  menudo con dirección. En coches claros asoma algo más oscuro (imprimación,
  plástico); en coches oscuros, algo más claro. Los desconchones (pintura
  saltada con borde nítido, p. ej. por piedras) también son "rayada".
- "golpe": bollo, abolladura o pieza deformada. Un bollo también refleja la luz,
  pero su reflejo está DEFORMADO: las líneas reflejadas se doblan, ondulan o
  cortan de forma irregular. Un paragolpes desencajado, hundido o con un hueco
  IRREGULAR respecto a la aleta también es "golpe".
- "llanta_rascada": arañazos o zonas peladas en el borde o los radios de la llanta.
- "otro": faro o piloto roto, plástico roto o agrietado, pieza que falta.
- Donde suelen estar: esquinas y parte baja de los paragolpes, junto a los pasos
  de rueda, bordes de las llantas y puertas (golpes de aparcamiento).
- Cada daño por separado: si en la misma pieza hay una rayada y un golpe, son dos.

{NO_ES_DANO}

- "box_2d": caja ajustada al daño en formato [ymin, xmin, ymax, xmax], con
  enteros de 0 a 1000 (0,0 = esquina superior izquierda de la imagen).
- "confianza": lo seguro que estás de que es un daño (no la omitas por dudar).
- "descripcion": qué se ve, en pocas palabras (p. ej. "manchas negras de pintura saltada").

Valores permitidos:
- vista: {", ".join(ZONAS)}
- tipo: {", ".join(TIPOS)}

Devuelve SOLO JSON, sin texto extra:
{{"vista": "...", "color": "blanco", "matricula": "1234BCD" | null, "danos": [{{"tipo": "...", "pieza": "...", "descripcion": "...", "box_2d": [ymin,xmin,ymax,xmax], "confianza": 0.0}}]}}
Si no hay daños: "danos": []."""

# Categorías que el verificador puede usar para DESCARTAR un candidato.
# "reflejo" solo vale para superficies lisas: un bollo (reflejo deformado) es "dano".
NO_DANOS = ["excremento_pajaro", "suciedad_o_resina", "hoja", "reflejo", "linea_de_caracter",
            "junta_entre_piezas", "plastico_de_serie", "matricula", "emblema", "maneta",
            "sensor", "tapa_deposito", "faro_o_piloto_intacto", "sin_dano"]

PROMPT_VERIF_VERSION = "v5-" + PROMPT_VERSION_VERIF_BASE
PROMPT_VERIF = """Eres un perito de taller revisando un posible daño de un coche de color {color}.

Imagen 1: el coche completo; la elipse amarilla numerada marca la zona
(la elipse la hemos dibujado nosotros, no es parte del coche).
Imagen 2: zoom de esa misma zona, sin marcas.

Un primer sistema, que a menudo se equivoca, dice que ahí hay: {tipo} en {pieza}
({descripcion}). Tu trabajo es comprobarlo con ojo crítico.

Qué SÍ es un daño:
- Rayada o desconchón: la pintura está rota, con bordes nítidos, y deja ver lo de
  debajo (imprimación, plástico, metal); los arañazos suelen tener dirección.
- Golpe o bollo: la superficie está hundida o deformada. Un bollo también
  refleja la luz, pero el reflejo se dobla, se ondula o se corta de forma
  irregular: eso es "dano", no "reflejo". Un paragolpes desencajado o con un
  hueco irregular respecto a la aleta también es un golpe.
- Llanta rascada: el borde o los radios tienen zonas peladas o arañadas.
- Faro o piloto roto, plástico roto o agrietado.

""" + NO_ES_DANO.replace("{", "{{").replace("}", "}}") + """

Clasifica qué hay en la zona con "categoria", eligiendo UNA de:
- "dano": hay un daño real (aunque sea leve)
- {no_danos}: es eso, no un daño
- "dudoso": de verdad no se distingue si es un daño o no

Devuelve SOLO JSON:
{{"categoria": "...", "probabilidad_dano": 0.0, "que_es": "qué hay en la zona, en pocas palabras"}}"""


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
        self._agotados: set[str] = set()             # modelos con la cuota diaria agotada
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

    def verificar(self, marcada_jpeg: bytes, detalle_jpeg: bytes, tipo: str, pieza: str,
                  descripcion: str = "", color: str = "") -> Verificacion:
        """Segunda opinión sobre un daño candidato."""
        from google.genai import types

        texto_prompt = PROMPT_VERIF.format(
            tipo=tipo.replace("_", " "), pieza=pieza or "la carrocería",
            descripcion=descripcion or "sin descripción", color=color or "desconocido",
            no_danos=", ".join(f'"{x}"' for x in NO_DANOS))
        clave = hashlib.sha1(marcada_jpeg + detalle_jpeg + texto_prompt.encode()
                             + PROMPT_VERIF_VERSION.encode()).hexdigest()
        f = self.cache / f"verif_{clave}.json"
        if f.exists():
            return Verificacion.model_validate_json(f.read_text())
        texto, _ = self._llamar([
            types.Part.from_bytes(data=marcada_jpeg, mime_type="image/jpeg"),
            types.Part.from_bytes(data=detalle_jpeg, mime_type="image/jpeg"),
            texto_prompt,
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
            vivos = [m for m in self.modelos[inicio:] + self.modelos[:inicio] if m not in self._agotados]
            if not vivos:
                break  # todos con la cuota DIARIA agotada: esperar no sirve
            for modelo in vivos:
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
                        if code == 504:  # DEADLINE_EXCEEDED: el modelo va lento, al siguiente
                            print(f"  {modelo}: sin respuesta (504).")
                            break
                        if code not in (429, 500, 503):
                            raise
                        if code == 429 and "per day" in str(e).lower():
                            print(f"  {modelo}: cuota DIARIA agotada, no se vuelve a probar hoy.")
                            self._agotados.add(modelo)
                            break
                        print(f"  {modelo}: error {code}.")
                        if intento == 0:
                            time.sleep(2)
            if ronda == rondas - 1 or len(self._agotados) == len(self.modelos):
                break
            espera = 15 + 10 * ronda + random.uniform(0, 5)  # con jitter: los hilos no reintentan a la vez
            print(f"  Todos los modelos saturados; reintento en {espera:.0f}s…")
            time.sleep(espera)
        if len(self._agotados) == len(self.modelos):
            raise RuntimeError("Cuota diaria de Gemini agotada en todos los modelos de RODI_MODEL. "
                               "Usa otra GEMINI_API_KEY en el .env o espera al reinicio diario.")
        raise RuntimeError("Todos los modelos de RODI_MODEL fallan ahora mismo. "
                           "Espera unos minutos o añade otro modelo a la lista.")


def _parsear_verificacion(texto: str) -> Verificacion:
    """Probabilidad de que el candidato sea un daño real, según el verificador."""
    m = re.search(r"\{.*\}", texto, re.S)
    try:
        datos = json.loads(m.group(0)) if m else {}
        categoria = str(datos.get("categoria", "dudoso")).strip().lower().replace(" ", "_")
        if categoria not in NO_DANOS + ["dano", "dudoso"]:
            # variantes ("excremento", "reflejo_normal", "suciedad"…) -> categoría conocida
            categoria = next((n for n in NO_DANOS if n.split("_")[0] in categoria), "dudoso")
        return Verificacion(probabilidad=datos.get("probabilidad_dano", 0.5), categoria=categoria,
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
        # Formato nativo de Gemini: box_2d = [ymin, xmin, ymax, xmax] en 0-1000.
        # Se pasa a nuestra "caja" [x1, y1, x2, y2] en 0-1.
        b = d.pop("box_2d", None)
        if isinstance(b, (list, tuple)) and len(b) == 4:
            try:
                ymin, xmin, ymax, xmax = (float(x) for x in b)
                d["caja"] = [xmin / 1000, ymin / 1000, xmax / 1000, ymax / 1000]
            except (TypeError, ValueError):
                pass
        try:
            danos.append(DanoFrame.model_validate(d))
        except Exception:
            pass
    matricula = datos.get("matricula")
    matricula = re.sub(r"[^A-Za-z0-9]", "", matricula).upper() if isinstance(matricula, str) else ""
    color = datos.get("color")
    color = color.strip().lower()[:30] if isinstance(color, str) and color.strip() else None
    return FrameAnalisis(vista=vista, color=color, matricula=matricula or None, danos=danos)


def crear_detector(nombre: str | None = None):
    nombre = nombre or os.getenv("RODI_DETECTOR", "mock")
    if nombre == "claude":
        return ClaudeDetector()
    if nombre == "gemini":
        return GeminiDetector()
    return MockDetector()
