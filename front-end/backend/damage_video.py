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
from pathlib import Path
from typing import Optional

import ai_vision

# Menos fotogramas y menos llamadas a la vez que en su servidor: la cuota gratuita de Gemini es corta.
os.environ.setdefault("RODI_WORKERS", "4")
os.environ.setdefault("RODI_VENTANA_S", "2.0")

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

TYPE_LABELS = {"rayada": "Rayada", "golpe": "Golpe", "llanta_rascada": "Llanta rascada", "otro": "Otro daño"}
ZONE_LABELS = {
    "frontal": "Frontal", "trasera": "Trasera",
    "lateral_izquierdo": "Lateral izquierdo", "lateral_derecho": "Lateral derecho",
    "tres_cuartos_delantero_izquierdo": "Delantera izquierda", "tres_cuartos_delantero_derecho": "Delantera derecha",
    "tres_cuartos_trasero_izquierdo": "Trasera izquierda", "tres_cuartos_trasero_derecho": "Trasera derecha",
    "desconocida": "Sin determinar",
}


def available() -> bool:
    return engine is not None and ai_vision.configured()


def _frame_schema():
    return {
        "type": "OBJECT",
        "properties": {
            "vista": {"type": "STRING", "enum": ZONAS},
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
                    },
                    "required": ["tipo", "pieza", "box_2d", "confianza"],
                },
            },
        },
        "required": ["vista", "danos"],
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


class RodiVisionDetector:
    """Interfaz de los detectores de xji (analizar / verificar) sobre ai_vision."""

    def __init__(self):
        CACHE.mkdir(parents=True, exist_ok=True)
        self.calls = self.failed = self.cached = 0
        self._lock = threading.Lock()

    def _count(self, field):
        with self._lock:
            setattr(self, field, getattr(self, field) + 1)

    def analizar(self, imagen_jpeg: bytes) -> "FrameAnalisis":
        f = CACHE / f"{hashlib.sha1(imagen_jpeg + rdet.PROMPT_VERSION.encode()).hexdigest()}.json"
        if f.exists():
            self._count("cached")
            return FrameAnalisis.model_validate_json(f.read_text())
        self._count("calls")
        try:
            data = ai_vision.ask_json(rdet.PROMPT, [imagen_jpeg], _frame_schema(), temperature=0)
        except ai_vision.VisionError:
            self._count("failed")  # un fotograma sin respuesta no tumba el análisis
            return FrameAnalisis()
        result = rdet._parsear(json.dumps(data))
        f.write_text(result.model_dump_json())
        return result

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
            data = ai_vision.ask_json(prompt, [marcada_jpeg, detalle_jpeg], _verif_schema(), temperature=0, accurate=True)
        except ai_vision.VisionError:
            self._count("failed")
            return Verificacion(probabilidad=0.5, motivo="el verificador no ha respondido")
        result = rdet._parsear_verificacion(json.dumps(data))
        f.write_text(result.model_dump_json())
        return result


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
    if not ai_vision.configured():
        raise RuntimeError("Falta GEMINI_API_KEY en backend/.env")
    t0 = time.time()
    det = RodiVisionDetector()
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        ficha = engine.analizar_video(str(video_path), det, salida_dir=str(out_dir))
    except ValueError as e:  # vídeo ilegible
        raise RuntimeError(str(e)) from None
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
        "prompt_version": rdet.PROMPT_VERSION,
        "duration_s": ficha.duracion_s,
        "frames_analyzed": ficha.frames_analizados,
        "zones_covered": ficha.zonas_cubiertas,
        "zones_missing": ficha.zonas_sin_cobertura,
        "coverage_pct": round(100 * len(ficha.zonas_cubiertas) / 8),
        "plate_read": read, "plate_reads": ficha.matricula_lecturas, "plate_match": plate_match,
        "color": ficha.color,
        "diagram": _url(ficha.diagrama, uploads),
        "discarded": discarded,
        "warnings": warnings,
        "ai_calls": det.calls, "ai_failed": det.failed, "ai_cached": det.cached,
        "seconds": round(time.time() - t0, 1),
    }
    return damages, analysis
