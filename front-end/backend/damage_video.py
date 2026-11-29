"""N5 · daños en el vídeo de 360°, integrado en la inspección.

El motor es el de `rodi-backend/rodi` (xji): extrae fotogramas nítidos, la IA detecta daños en
cada uno, los agrupa entre fotogramas, pide una segunda opinión de cada candidato y calcula
dónde está cada daño en el coche. Aquí solo se añade:

- RodiVisionDetector: el mismo prompt y los mismos criterios que su GeminiDetector, pero las
  llamadas pasan por ai_vision.ask_json (cadena de modelos de Gemini con reservas y cooldowns,
  sin depender del SDK google-genai) y con respuesta estructurada (esquema JSON).
- analyze(): ejecuta su pipeline y lo convierte al formato de la inspección
  (insp["damages"] + insp["video_analysis"]) con fotos servidas desde /files.
"""
import hashlib
import json
import os
import sys
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

import ai_vision
import claude_cli
import terminal_queue

# Menos fotogramas y menos llamadas a la vez que en su servidor: la cuota gratuita de Gemini es corta.
# 1 fotograma por segundo: en las fichas de Rodi cada daño se ve 1-3 s del vídeo.
os.environ.setdefault("RODI_WORKERS", "3")
os.environ.setdefault("RODI_UMBRAL_DESCARTE", "0.25")
os.environ.setdefault("RODI_VENTANA_S", "1.0")
PATIENCE = float(os.environ.get("RODI_PATIENCE_S", "240"))  # esperar a la cuota por minuto de Gemini
CONFIDENCE_MIN = float(os.environ.get("RODI_CONFIANZA_MIN", "0.35"))  # lo dudoso pasa al verificador

RODI_DIR = Path(__file__).resolve().parents[2] / "rodi-backend"
if str(RODI_DIR) not in sys.path:
    sys.path.insert(0, str(RODI_DIR))

try:
    from rodi import damage as engine  # noqa: E402
    from rodi import detectors as rdet  # noqa: E402
    from rodi.schemas import FrameAnalisis, TIPOS, Verificacion, ZONAS  # noqa: E402
    IMPORT_ERROR = None
except Exception as e:  # p. ej. falta opencv: el resto del servidor sigue funcionando
    engine = rdet = None
    IMPORT_ERROR = f"{type(e).__name__}: {e}"

CACHE = Path(__file__).parent / "data" / "damage_cache"

TYPE_LABELS = {"rayada": "Rayada", "golpe": "Golpe", "picotazos": "Picotazos", "llanta_rascada": "Llanta rascada",
               "deterioro": "Deterioro", "falta_pieza": "Falta una pieza", "otro": "Otro daño"}
ZONE_LABELS = {
    "frontal": "Frontal", "trasera": "Trasera",
    "lateral_izquierdo": "Lateral izquierdo", "lateral_derecho": "Lateral derecho",
    "tres_cuartos_delantero_izquierdo": "Delantera izquierda", "tres_cuartos_delantero_derecho": "Delantera derecha",
    "tres_cuartos_trasero_izquierdo": "Trasera izquierda", "tres_cuartos_trasero_derecho": "Trasera derecha",
    "desconocida": "Sin determinar",
}


def available() -> bool:
    return engine is not None and (ai_vision.configured() or claude_cli.logged_in())


def _frame_schema():
    return {
        "type": "OBJECT",
        "properties": {
            "vista": {"type": "STRING", "enum": ZONAS},
            "morro": {"type": "STRING", "enum": ["izquierda", "derecha", "camara", "fondo"]},
            # caja del coche principal en la imagen 1: los daños fuera de ella se descartan (prompt v13+)
            "coche": {"type": "ARRAY", "items": {"type": "INTEGER"}, "nullable": True},
            "color": {"type": "STRING", "nullable": True},
            "matricula": {"type": "STRING", "nullable": True},
            "danos": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "tipo": {"type": "STRING", "enum": TIPOS},
                        "pieza": {"type": "STRING"},
                        "descripcion": {"type": "STRING"},
                        "box_2d": {"type": "ARRAY", "items": {"type": "INTEGER"}},
                        "confianza": {"type": "NUMBER"},
                        "estado": {"type": "STRING", "enum": ["confirmado", "revision_humana"]},
                        "motivo": {"type": "STRING"},
                    },
                    "required": ["tipo", "pieza", "box_2d", "confianza", "estado", "motivo"],
                },
            },
        },
        "required": ["vista", "morro", "danos"],
    }


def _verif_schema():
    return {
        "type": "OBJECT",
        "properties": {
            "categoria": {"type": "STRING", "enum": ["dano", "dudoso"] + rdet.NO_DANOS},
            "probabilidad_dano": {"type": "NUMBER"},
            "que_es": {"type": "STRING"},
        },
        "required": ["categoria", "probabilidad_dano", "que_es"],
    }


def _en_fotograma(result):
    """El prompt (v14) pide las cajas SIEMPRE en coordenadas del fotograma completo, aunque el
    daño se vea mejor en un recorte: que el motor no las reconvierta como si fueran del recorte."""
    for d in result.danos:
        d.imagen = 1
    return result


class _Counted:
    def __init__(self):
        CACHE.mkdir(parents=True, exist_ok=True)
        self.calls = self.failed = self.cached = 0
        self._lock = threading.Lock()

    def _count(self, field):
        with self._lock:
            setattr(self, field, getattr(self, field) + 1)


class RodiVisionDetector(_Counted):
    """Interfaz de los detectores de xji (analizar / verificar) sobre ai_vision (Gemini)."""
    provider = "gemini"

    def analizar(self, imagen_jpeg: bytes, contexto: Optional[bytes] = None,
                 recortes: Optional[list] = None) -> "FrameAnalisis":
        extra = b"".join(recortes or []) + (contexto or b"")
        key = hashlib.sha1(imagen_jpeg + extra + rdet.PROMPT_VERSION.encode()).hexdigest()
        f = CACHE / f"{key}.json"
        if f.exists():
            self._count("cached")
            return FrameAnalisis.model_validate_json(f.read_text())
        self._count("calls")
        try:
            data = ai_vision.ask_json(rdet.PROMPT, [imagen_jpeg] + list(recortes or []) + ([contexto] if contexto else []),
                                      _frame_schema(),
                                      temperature=0, patience=PATIENCE)
        except ai_vision.VisionError:
            self._count("failed")  # un fotograma sin respuesta no tumba el análisis
            return FrameAnalisis()
        result = _en_fotograma(rdet._parsear(json.dumps(data)))
        f.write_text(result.model_dump_json())
        return result

    def analizar_detalle(self, imagen_jpeg: bytes, recortes: Optional[list] = None) -> "FrameAnalisis":
        """Foto clave de una vista: el mismo análisis, con el modelo preciso si hay cuota (si no, el lite)."""
        key = hashlib.sha1(b"detalle" + imagen_jpeg + b"".join(recortes or []) + rdet.PROMPT_VERSION.encode()).hexdigest()
        f = CACHE / f"detalle_{key}.json"
        if f.exists():
            self._count("cached")
            return FrameAnalisis.model_validate_json(f.read_text())
        self._count("calls")
        try:
            data = ai_vision.ask_json(rdet.PROMPT, [imagen_jpeg] + list(recortes or []), _frame_schema(),
                                      temperature=0, accurate=True, patience=PATIENCE)
        except ai_vision.VisionError:
            self._count("failed")
            return None
        result = _en_fotograma(rdet._parsear(json.dumps(data)))
        if ai_vision.last_provider == "gemini":  # solo se guarda la respuesta del modelo preciso
            f.write_text(result.model_dump_json())
        return result

    def estado_general(self, vistas: list, color: str = "") -> list:
        """Fotos clave de todas las vistas juntas -> [(índice de la foto, DanoFrame)] de deterioro / piezas que faltan."""
        prompt = rdet.PROMPT_GENERAL.format(n=len(vistas), color=color or "color desconocido",
                                            vistas=", ".join(ZONE_LABELS.get(z, z).lower() for z, _ in vistas))
        imgs = [j for _, j in vistas]
        key = hashlib.sha1(b"".join(imgs) + prompt.encode() + rdet.PROMPT_GENERAL_VERSION.encode()).hexdigest()
        f = CACHE / f"general_{key}.json"
        if f.exists():
            self._count("cached")
            data = json.loads(f.read_text())
        else:
            self._count("calls")
            schema = {"type": "OBJECT", "properties": {"problemas": {"type": "ARRAY", "items": {
                "type": "OBJECT", "properties": {
                    "foto": {"type": "INTEGER"}, "tipo": {"type": "STRING", "enum": ["deterioro", "falta_pieza"]},
                    "pieza": {"type": "STRING"}, "descripcion": {"type": "STRING"},
                    "box_2d": {"type": "ARRAY", "items": {"type": "INTEGER"}}, "confianza": {"type": "NUMBER"}},
                "required": ["foto", "tipo", "pieza", "descripcion", "confianza"]}}}, "required": ["problemas"]}
            try:
                data = ai_vision.ask_json(prompt, imgs, schema, temperature=0, accurate=True, patience=PATIENCE)
            except ai_vision.VisionError:
                self._count("failed")
                return []
            f.write_text(json.dumps(data))
        out = []
        for p in data.get("problemas") or []:
            d = rdet._parsear(json.dumps({"vista": "desconocida", "danos": [p]})).danos
            if d:
                out.append((int(p.get("foto", 0)) - 1, d[0]))
        return out

    def verificar(self, marcada_jpeg: bytes, detalle_jpeg: bytes, tipo: str, pieza: str,
                  descripcion: str = "", color: str = "") -> "Verificacion":
        prompt = rdet.PROMPT_VERIF.format(
            tipo=tipo.replace("_", " "), pieza=pieza or "la carrocería",
            descripcion=descripcion or "sin descripción", color=color or "desconocido",
            no_danos=", ".join(f'"{x}"' for x in rdet.NO_DANOS))
        key = hashlib.sha1(marcada_jpeg + detalle_jpeg + prompt.encode() + rdet.PROMPT_VERIF_VERSION.encode()).hexdigest()
        f = CACHE / f"verif_{key}.json"
        if f.exists():
            self._count("cached")
            return Verificacion.model_validate_json(f.read_text())
        self._count("calls")
        try:
            # La segunda opinión prefiere los modelos precisos (son pocas llamadas)
            data = ai_vision.ask_json(prompt, [marcada_jpeg, detalle_jpeg], _verif_schema(), temperature=0, accurate=True,
                                      patience=PATIENCE)
        except ai_vision.VisionError:
            self._count("failed")
            return Verificacion(probabilidad=0.5, motivo="el verificador no ha respondido")
        result = rdet._parsear_verificacion(json.dumps(data))
        f.write_text(result.model_dump_json())
        return result


# ---------------------------------------------------------------- Claude Code (terminal del Mac)

VIDEO_AI = os.environ.get("RODI_VIDEO_IA", "auto")  # auto (Claude si tiene sesión, si no Gemini) | claude | gemini
CLAUDE_MODEL = os.environ.get("CLAUDE_VIDEO_MODEL", "sonnet")
CLAUDE_BATCH = int(os.environ.get("CLAUDE_VIDEO_LOTE", "8"))  # fotogramas por consulta


def _batch_prompt(items: list) -> str:
    """Las instrucciones son las mismas del detector (tipos de daño, lo que NO es un daño...),
    adaptadas a varios fotogramas por consulta."""
    criterios = rdet.CRITERIOS  # criterios del perito (xji), los mismos que el detector por fotograma
    lista = "\n".join(f"- Fotograma {n}: f{n:02d}_completo.jpg y f{n:02d}_zoom.jpg (segundo {t} del vídeo)"
                      for n, (_, _, t) in enumerate(items, 1))
    return f"""Eres un perito de taller que revisa la entrada de un vehículo a partir de un vídeo
grabado dando la vuelta al coche. Te paso {len(items)} fotogramas, en orden. De cada uno hay dos imágenes:
"_completo" (el fotograma entero) y "_zoom" (su parte inferior AMPLIADA, donde están paragolpes,
pasos de rueda, llantas y bajos de las puertas: busca ahí los daños pequeños).

{lista}

Para CADA fotograma indica desde qué vista se ve el coche ("vista"), hacia dónde apunta el morro
EN LA IMAGEN ("morro": izquierda, derecha, camara o fondo), el color, la matrícula si se lee, y los
daños REALES visibles, también los pequeños y el desgaste. Si un daño se ve en varios fotogramas,
repórtalo en cada uno donde se vea. Igual de importante: no confundas con daños la suciedad,
los reflejos ni las formas normales del coche (los reflejos se mueven de un fotograma a otro;
un daño sigue en el mismo sitio de la chapa). Lo que no puedas asegurar, como "revision_humana".

{criterios}
- "imagen": 1 si la caja es del "_completo", 2 si es del "_zoom" (preferible para los daños pequeños).
- "box_2d": caja ajustada al daño en ESA imagen, [ymin, xmin, ymax, xmax] con enteros de 0 a 1000.
- vista: {", ".join(ZONAS)}
- tipo: {", ".join(TIPOS)}

Devuelve el JSON con "fotogramas": uno por fotograma, en orden, con su número "n"."""


def _batch_schema():
    frame = _frame_schema()
    frame["properties"]["n"] = {"type": "INTEGER"}
    frame["required"] = ["n"] + frame["required"]
    return {"type": "OBJECT", "properties": {"fotogramas": {"type": "ARRAY", "items": frame}}, "required": ["fotogramas"]}


class ClaudeVideoDetector(_Counted):
    """Analiza el vídeo con Claude Code en la terminal de este Mac (suscripción de Claude).
    Varios fotogramas por consulta y como mucho dos consultas a la vez."""
    ventana_s = float(os.environ.get("CLAUDE_VIDEO_VENTANA_S", "1.5"))
    provider = "claude"

    def analizar_lote(self, items: list) -> list:
        lotes = [items[i:i + CLAUDE_BATCH] for i in range(0, len(items), CLAUDE_BATCH)]
        with ThreadPoolExecutor(max_workers=2) as ex:
            partes = list(ex.map(self._lote, lotes))
        return [r for parte in partes for r in parte]

    def _lote(self, items: list) -> list:
        imgs, names = [], []
        for n, (full, crops, _) in enumerate(items, 1):
            imgs += [full, crops[0]]
            names += [f"f{n:02d}_completo.jpg", f"f{n:02d}_zoom.jpg"]
        prompt = _batch_prompt(items)
        key = hashlib.sha1(b"".join(imgs) + prompt.encode() + CLAUDE_MODEL.encode()).hexdigest()
        f = CACHE / f"claude_{key}.json"
        if f.exists():
            self._count("cached")
            data = json.loads(f.read_text())
        else:
            self._count("calls")
            try:
                data = claude_cli.ask_json(prompt, imgs, _batch_schema(), names=names, timeout=900,
                                           model=CLAUDE_MODEL, force=True)
                f.write_text(json.dumps(data))
            except claude_cli.ClaudeError as e:
                print(f"  Claude: {e}")
                self._count("failed")
                return [FrameAnalisis() for _ in items]
        by_n = {fr.get("n"): fr for fr in data.get("fotogramas") or [] if isinstance(fr, dict)}
        out = []
        for n in range(1, len(items) + 1):
            fr = by_n.get(n)
            out.append(rdet._parsear(json.dumps(fr)) if fr else FrameAnalisis())
        return out


QUEUE = Path(__file__).parent / "data" / "claude_queue"
TERMINAL_WAIT = float(os.environ.get("RODI_TERMINAL_ESPERA_S", "2700"))  # 45 min


class TerminalDetector(ClaudeVideoDetector):
    """Claude en la terminal de este Mac (la sesión de Claude Code abierta): el servidor deja cada lote
    de fotogramas en data/claude_queue/<trabajo>/ (imágenes + prompt.md + schema.json) y espera a que
    aparezca respuesta.json. Claude, desde la terminal, mira las imágenes y escribe la respuesta."""
    provider = "terminal"

    def _lote(self, items: list) -> list:
        imgs, names = [], []
        for n, (full, crops, _) in enumerate(items, 1):
            imgs += [full, crops[0]]
            names += [f"f{n:02d}_completo.jpg", f"f{n:02d}_zoom.jpg"]
        prompt = _batch_prompt(items)
        key = hashlib.sha1(b"".join(imgs) + prompt.encode() + b"terminal").hexdigest()
        cached = CACHE / f"terminal_{key}.json"
        if cached.exists() and terminal_queue.use_cache():
            self._count("cached")
            data = json.loads(cached.read_text())
        else:
            self._count("calls")
            job = QUEUE / f"{time.strftime('%Y%m%d-%H%M%S')}_{key[:8]}"
            job.mkdir(parents=True, exist_ok=True)
            for name, img in zip(names, imgs):
                (job / name).write_bytes(img)
            (job / "prompt.md").write_text(prompt, encoding="utf-8")
            schema = claude_cli._to_json_schema(_batch_schema())
            (job / "schema.json").write_text(json.dumps(schema, ensure_ascii=False, indent=1), encoding="utf-8")
            (job / "PENDIENTE").write_text(f"{len(items)} fotogramas\n")
            answer, t0, data = job / "respuesta.json", time.time(), None
            while time.time() - t0 < TERMINAL_WAIT:
                if answer.exists():
                    try:
                        data = json.loads(answer.read_text(encoding="utf-8"))
                        break
                    except json.JSONDecodeError:
                        pass  # se está escribiendo
                time.sleep(2)
            (job / "PENDIENTE").unlink(missing_ok=True)
            if data is None:
                self._count("failed")
                (job / "CADUCADO").write_text("sin respuesta\n")
                return [FrameAnalisis() for _ in items]
            cached.write_text(json.dumps(data))
        by_n = {fr.get("n"): fr for fr in data.get("fotogramas") or [] if isinstance(fr, dict)}
        return [rdet._parsear(json.dumps(by_n[n])) if n in by_n else FrameAnalisis() for n in range(1, len(items) + 1)]


RODI_BACKEND = Path(__file__).resolve().parents[2] / "rodi-backend"


def _env_file_value(path: Path, key: str) -> Optional[str]:
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith(key + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'") or None
    except OSError:
        pass
    return None


class XjiGeminiDetector(_Counted):
    """El detector de vídeo de xji tal cual (rodi-backend: scripts/damage_cli.py): Gemini fotograma a
    fotograma, con sus dos mitades ampliadas en consultas aparte (3 por fotograma) y el modelo bueno
    (RODI_MODEL de rodi-backend/.env, p. ej. gemini-3.6-flash). Usa la clave y la caché de rodi-backend,
    así un vídeo que ya analizó el CLI sale al instante. RODI_VIDEO_IA=xji."""
    provider = "gemini-xji"

    def __init__(self):
        super().__init__()
        from google import genai
        from google.genai import types
        env = RODI_BACKEND / ".env"
        key = os.environ.get("RODI_VIDEO_GEMINI_API_KEY") or _env_file_value(env, "GEMINI_API_KEY") \
            or os.environ.get("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("Falta la clave de Gemini para el detector de xji (rodi-backend/.env)")
        modelos = os.environ.get("RODI_VIDEO_MODEL") or _env_file_value(env, "RODI_MODEL") or ""
        # Solo los modelos buenos: con el «lite» detecta peor y, con el límite por minuto, tarda más
        # que pasar el vídeo a Claude (cola de la terminal). RODI_XJI_LITE=1 para permitirlo.
        buenos = [m.strip() for m in modelos.split(",") if m.strip() and (os.environ.get("RODI_XJI_LITE") == "1"
                                                                          or "lite" not in m)]
        os.environ.setdefault("GEMINI_API_KEY", key)  # GeminiDetector solo comprueba que exista
        os.environ["RODI_RONDAS"] = os.environ.get("RODI_XJI_RONDAS", "1")  # sin rondas de espera: fallar rápido
        self.det = rdet.GeminiDetector(model=",".join(buenos) or None, cache_dir=str(RODI_BACKEND / ".cache" / "llm"))
        if os.environ.get("RODI_XJI_LITE") != "1":  # GeminiDetector añade el lite por su cuenta: quitarlo
            self.det.modelos = [m for m in self.det.modelos if "lite" not in m] or self.det.modelos
            self.det.model = self.det.modelos[0]
        self.det.client = genai.Client(api_key=key, http_options=types.HttpOptions(
            timeout=int(float(os.getenv("RODI_XJI_TIMEOUT_S", "30")) * 1000)))

    def disponible(self) -> bool:
        """Prueba rápida (1 consulta) de que algún modelo bueno responde; si no, ni se empieza."""
        from google.genai import types
        for m in self.det.modelos:
            try:
                self.det.client.models.generate_content(
                    model=m, contents="Responde solo: ok",
                    config=types.GenerateContentConfig(max_output_tokens=5))
                return True
            except Exception as e:
                print(f"  Gemini (xji) {m}: no disponible ({str(e)[:80]})")
        return False

    def analizar(self, imagen_jpeg: bytes, contexto: Optional[bytes] = None,
                 recortes: Optional[list] = None) -> "FrameAnalisis":
        self._count("calls")
        try:
            return self.det.analizar(imagen_jpeg, contexto=contexto, recortes=recortes)
        except Exception as e:  # al primer fallo se corta: el vídeo entero pasa a Claude (cola)
            print(f"  Gemini (xji): {str(e)[:120]}")
            self._count("failed")
            raise GeminiNoVa(str(e)) from None


class GeminiNoVa(RuntimeError):
    """El detector de xji (Gemini) no responde: el vídeo se repite con la cola de la terminal."""


def make_detector():
    if VIDEO_AI in ("xji", "gemini-xji"):
        return XjiGeminiDetector()
    if VIDEO_AI == "claude" or (VIDEO_AI == "auto" and claude_cli.logged_in()):
        return ClaudeVideoDetector()
    if VIDEO_AI == "terminal":
        return TerminalDetector()
    return RodiVisionDetector()


def _norm_plate(p: Optional[str]) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", p or "") if ch.isalnum()).upper()


def to_viewer(pos) -> Optional[dict]:
    """Posición de xji (x 0 trasera→1 morro, y 0 izquierda→1 derecha, z 0 suelo→1 techo)
    -> coordenadas del visor 3D (x +izquierda, y altura 0-1, z +delante, en -1..1)."""
    if not pos:
        return None
    return {"x": round((0.5 - pos.y) * 2, 3), "y": round(max(0.12, min(1.0, pos.z)), 3), "z": round((pos.x - 0.5) * 2, 3)}


def _url(path, uploads: Path) -> Optional[str]:
    if not path:
        return None
    return "/files/" + Path(path).resolve().relative_to(uploads.resolve()).as_posix()


def analyze(video_path: Path, out_dir: Path, uploads: Path, plate: Optional[str] = None) -> tuple:
    """Devuelve (damages, video_analysis). Lanza RuntimeError si no se puede analizar."""
    if engine is None:
        raise RuntimeError(f"Falta el motor de vídeo ({IMPORT_ERROR}). Instala: pip install opencv-python-headless")
    t0 = time.time()
    det = make_detector()
    if det.provider == "gemini" and not ai_vision.configured():
        raise RuntimeError("Falta GEMINI_API_KEY en backend/.env (o iniciar sesión en Claude Code)")
    out_dir.mkdir(parents=True, exist_ok=True)
    if det.provider == "gemini-xji" and terminal_queue.enabled() and not det.disponible():
        print("  Gemini (xji) sin modelos buenos disponibles: el vídeo va directamente a la cola de la terminal")
        det = TerminalDetector()
    try:
        # con el detector de xji, su mismo umbral (scripts/damage_cli.py: 0,5) para dar su misma ficha
        conf_min = float(os.environ.get("RODI_XJI_CONFIANZA_MIN", "0.5")) if det.provider == "gemini-xji" else CONFIDENCE_MIN
        ficha = engine.analizar_video(str(video_path), det, salida_dir=str(out_dir), confianza_min=conf_min)
    except ValueError as e:  # vídeo ilegible
        raise RuntimeError(str(e)) from None
    except GeminiNoVa:
        if not terminal_queue.enabled():
            raise RuntimeError("Gemini no responde (sin cuota) y la cola de la terminal está desactivada") from None
        print("  Gemini (xji) ha fallado a mitad de vídeo: paso a la cola de la terminal")
        det = TerminalDetector()
        ficha = engine.analizar_video(str(video_path), det, salida_dir=str(out_dir), confianza_min=CONFIDENCE_MIN)
    if det.provider == "terminal" and det.failed:
        raise RuntimeError("Claude no ha respondido desde la terminal del Mac. Vuelve a lanzar el análisis.")
    if det.calls and det.failed >= det.calls * 0.5 and not det.cached:
        raise RuntimeError(f"La IA no ha respondido en {det.failed} de {det.calls} consultas (Gemini saturado o sin cuota). "
                           "Vuelve a intentarlo en unos minutos.")

    damages = []
    for d in ficha.danos:
        damages.append({
            "id": d.id,
            "type": d.tipo, "type_label": TYPE_LABELS.get(d.tipo, d.tipo),
            "part": d.pieza, "zone": d.zona, "zone_label": ZONE_LABELS.get(d.zona, d.zona),
            "label": f"{d.id} · {TYPE_LABELS.get(d.tipo, d.tipo)}",
            "status": "confirmed" if d.estado == "confirmado" else "review",
            "ai_status": "confirmed" if d.estado == "confirmado" else "review",
            "probability": d.probabilidad, "confidence": d.confianza,
            "seen_frames": d.apariciones, "time_s": d.instante_s,
            "photo": _url(d.foto, uploads), "photo_detail": _url(d.foto_detalle, uploads),
            "note": d.nota,
            "origin": d.origen,
            "position": d.posicion.model_dump() if d.posicion else None,
            "viewer": to_viewer(d.posicion),
        })

    folder = Path(ficha.diagrama).parent if ficha.diagrama else None
    discarded = []
    if folder and (folder / "descartados.json").exists():
        for x in json.loads((folder / "descartados.json").read_text(encoding="utf-8")):
            discarded.append({"type_label": TYPE_LABELS.get(x["tipo"], x["tipo"]), "part": x.get("pieza"),
                              "reason": x.get("motivo"), "category": x.get("categoria"),
                              "photo": _url(folder / x["foto"], uploads) if x.get("foto") else None})

    read = ficha.matricula if ficha.matricula_origen == "video" else None
    warnings = []
    if ficha.zonas_sin_cobertura:
        warnings.append("Zonas sin ver en el vídeo: " + ", ".join(ZONE_LABELS.get(z, z).lower() for z in ficha.zonas_sin_cobertura))
    plate_match = None
    if read and plate:
        plate_match = _norm_plate(read) == _norm_plate(plate)
        if not plate_match:
            warnings.append(f"La matrícula del vídeo ({read}) no coincide con la de la inspección ({plate})")
    if det.failed:
        warnings.append(f"{det.failed} consulta(s) a la IA sin respuesta: puede faltar algún daño")

    analysis = {
        "status": "done",
        "engine": "rodi-backend/rodi (N5)",
        "provider": getattr(det, "provider", "gemini"),
        "prompt_version": rdet.PROMPT_VERSION,
        "duration_s": ficha.duracion_s,
        "frames_analyzed": ficha.frames_analizados,
        "zones_covered": ficha.zonas_cubiertas,
        "zones_missing": ficha.zonas_sin_cobertura,
        "coverage_pct": round(100 * len(ficha.zonas_cubiertas) / 8),
        "plate_read": read, "plate_reads": ficha.matricula_lecturas, "plate_match": plate_match,
        "color": ficha.color,
        "diagram": _url(ficha.diagrama, uploads),
        "key_frames": [{"zone": z, "zone_label": ZONE_LABELS.get(z, z), "photo": _url(p, uploads),
                        "damages": [d["id"] for d in damages if d["zone"] == z]}
                       for z, p in ficha.fotos_clave.items()],
        "clean_zones": [ZONE_LABELS.get(z, z) for z in ficha.zonas_cubiertas if not any(d["zone"] == z for d in damages)],
        "discarded": discarded,
        "warnings": warnings,
        "ai_calls": det.calls, "ai_failed": det.failed, "ai_cached": det.cached,
        "seconds": round(time.time() - t0, 1),
    }
    return damages, analysis
