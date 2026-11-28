"""Modelos 3D reales de los coches (Sketchfab Download API).

- search_candidates(brand, model, year): busca, filtra (licencia libre, peso razonable) y ordena.
- download(uid, dest_dir): descarga el GLB del modelo elegido (una vez; luego se sirve desde el servidor).

Licencias: solo Creative Commons. Hay que mostrar autor y licencia junto al modelo (CC-BY).
Configuración: SKETCHFAB_API_TOKEN en backend/.env.
"""
import json
import math
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

import vehicle_lookup  # noqa: F401  (carga backend/.env)

API = "https://api.sketchfab.com/v3"
TIMEOUT = 30
# Los modelos se optimizan en el servidor (sin texturas, ~80.000 triángulos), así que se
# aceptan modelos originales pesados: suelen ser los de más calidad.
MAX_MB = 90               # tamaño del GLB original en Sketchfab
MAX_FACES = 1_500_000
TARGET_TRIANGLES = 80_000
TOOLS = Path(__file__).parent / "tools"
# Palabras que suelen indicar que no es el coche de calle normal
BAD_WORDS = ["wreck", "crash", "destroy", "damaged", "rusty", "race", "racing", "racecar", "rally", "drift",
             "police", "taxi", "ambulance", "lego", "minecraft", "toy", "cartoon", "chibi", "concept",
             "interior", "engine", "wheel", "rim", "tire", "seat only", "kit", "body kit", "rig", "animation",
             "low poly psx", "ps1", "psx", "pixel", "voxel", "chassis", "frame", "scan of", "printable",
             # piezas sueltas, no el coche entero
             "vent", "part", "parts", "bumper", "grill", "grille", "mirror", "door", "hood", "bonnet", "spoiler",
             "headlight", "taillight", "light", "lights", "exhaust", "brake", "caliper", "dashboard", "steering"]
SHOW_MAX = 8


class SketchfabError(Exception):
    pass


def configured() -> bool:
    return bool(os.environ.get("SKETCHFAB_API_TOKEN"))


def _get_json(url: str, auth: bool = False) -> dict:
    headers = {"User-Agent": "rodi-vision/0.1"}
    if auth:
        headers["Authorization"] = f"Token {os.environ['SKETCHFAB_API_TOKEN']}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=TIMEOUT) as res:
            return json.loads(res.read())
    except urllib.error.HTTPError as e:
        raise SketchfabError(f"Sketchfab respondió {e.code}") from None
    except urllib.error.URLError as e:
        raise SketchfabError(f"Sin conexión con Sketchfab: {e.reason}") from None
    except (TimeoutError, OSError) as e:  # p. ej. lectura que tarda demasiado
        raise SketchfabError(f"Sketchfab no responde ({e})") from None


def _tokens(text: str) -> list:
    return [t for t in re.split(r"[^a-z0-9]+", (text or "").lower()) if t]


# "Serie 1" -> "1 series" en inglés, que es como suelen titularse los modelos
MODEL_ALIASES = {
    r"serie (\d)": r"\1 series", r"clase ([a-z]+)": r"\1 class", r"classe ([a-z]+)": r"\1 class",
}


def _queries(brand: str, model: str, year: Optional[int]) -> list:
    b, m = (brand or "").strip(), (model or "").strip()
    qs = [f"{b} {m}"]
    for pat, rep in MODEL_ALIASES.items():
        alt = re.sub(pat, rep, m.lower())
        if alt != m.lower():
            qs.insert(0, f"{b} {alt}")
    if year:
        qs.append(f"{b} {m} {year}")
    seen, out = set(), []
    for q in qs:
        if q.lower() not in seen:
            seen.add(q.lower())
            out.append(q)
    return out


def _score(m: dict, brand: str, model: str, year: Optional[int]) -> Optional[float]:
    name = (m.get("name") or "").lower()
    toks = set(_tokens(name))
    lic = (m.get("license") or {}).get("label") or ""
    if not lic.startswith("CC"):
        return None
    glb = (m.get("archives") or {}).get("glb") or {}
    size_mb = (glb.get("size") or 0) / 1e6
    faces = m.get("faceCount") or 0
    if not glb or size_mb > MAX_MB or faces > MAX_FACES or faces < 300:
        return None

    score = 0.0
    btoks = _tokens(brand)
    mtoks = [t for t in _tokens(model) if t not in ("serie", "series", "clase", "class")]
    if all(t in toks for t in btoks):
        score += 4
    else:
        score -= 3
    matched = sum(1 for t in mtoks if t in toks)
    score += 3 * matched - (2 if mtoks and matched == 0 else 0)
    # Palabras completas: "toy" no debe penalizar a "Toyota", ni "rim" a "trim"
    if any(re.search(rf"(^|[^a-z0-9]){re.escape(w)}($|[^a-z0-9])", name) for w in BAD_WORDS):
        score -= 4
    years = [int(y) for y in re.findall(r"(?:19|20)\d{2}", name)]
    if year and years:
        if len(years) >= 2 and min(years) <= year <= max(years):
            score += 3  # "2011-2019" y el coche es de 2017: generación correcta
        else:
            diff = min(abs(y - year) for y in years)
            score += 2 if diff <= 2 else (0.5 if diff <= 5 else -1)
    # Calidad: modelos con detalle y populares en Sketchfab
    if faces < 8_000:
        score -= 2  # demasiado simples: parecen una caja
    elif faces >= 30_000:
        score += 1
    score += 0.8 * math.log10((m.get("viewCount") or 0) + 1)   # 1.000 vistas -> +2,4
    score += 1.0 * math.log10((m.get("likeCount") or 0) + 1)   # 100 likes -> +2
    if m.get("staffpickedAt"):
        score += 1
    score -= size_mb / 60  # algo de preferencia por lo que se descarga rápido
    return round(score, 2)


def _thumb(m: dict) -> Optional[str]:
    imgs = sorted((m.get("thumbnails") or {}).get("images") or [], key=lambda i: i.get("width", 0))
    good = [i for i in imgs if i.get("width", 0) >= 256]
    return (good or imgs or [{}])[0].get("url")


def search_candidates(brand: str, model: str, year: Optional[int] = None, extra_queries=None, limit: int = SHOW_MAX) -> list:
    if not brand or not model:
        return []
    found = {}
    queries = list(dict.fromkeys([*(extra_queries or []), *_queries(brand, model, year)]))[:7]
    for q in queries:
        params = urllib.parse.urlencode({"type": "models", "downloadable": "true", "q": q, "count": 24})
        for m in _get_json(f"{API}/search?{params}").get("results", []):
            if m["uid"] in found:
                continue
            s = _score(m, brand, model, year)
            if s is None:
                continue
            found[m["uid"]] = {
                "uid": m["uid"],
                "name": m.get("name"),
                "author": (m.get("user") or {}).get("displayName") or (m.get("user") or {}).get("username"),
                "license": (m.get("license") or {}).get("label"),
                "faces": m.get("faceCount"),
                "views": m.get("viewCount"),
                "likes": m.get("likeCount"),
                "size_mb": round(((m.get("archives") or {}).get("glb") or {}).get("size", 0) / 1e6, 1),
                "thumbnail": _thumb(m),
                "viewer_url": m.get("viewerUrl"),
                "tags": [t.get("name") for t in (m.get("tags") or []) if t.get("name")][:12],
                "description": (m.get("description") or "")[:300],
                "score": s,
            }
    return sorted(found.values(), key=lambda c: -c["score"])[:limit]


def optimize(src: Path, dest: Path) -> dict:
    """Quita texturas y simplifica con tools/optimize-glb.mjs (Node). Devuelve {"before", "after"}."""
    node = shutil.which("node")
    if not node or not (TOOLS / "node_modules").exists():
        raise SketchfabError("Falta Node o las herramientas (cd backend/tools && npm install)")
    r = subprocess.run([node, str(TOOLS / "optimize-glb.mjs"), str(src), str(dest), str(TARGET_TRIANGLES)],
                       capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise SketchfabError(f"No se ha podido optimizar el modelo: {r.stderr.strip()[-300:]}")
    return json.loads(r.stdout.strip().splitlines()[-1])


def download(uid: str, dest_dir: Path) -> Path:
    """Descarga el GLB (si no está ya) y lo optimiza para el móvil. Devuelve la ruta local."""
    if not re.fullmatch(r"[0-9a-f]{32}", uid or ""):
        raise SketchfabError("Identificador de modelo no válido")
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{uid}.glb"
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    if not configured():
        raise SketchfabError("Falta SKETCHFAB_API_TOKEN en backend/.env")
    info = _get_json(f"{API}/models/{uid}/download", auth=True).get("glb")
    if not info or not info.get("url"):
        raise SketchfabError("Este modelo no se puede descargar en GLB")
    if (info.get("size") or 0) > MAX_MB * 1.2e6:
        raise SketchfabError("El modelo es demasiado grande")
    raw = dest_dir / f"{uid}.orig.glb"
    tmp = raw.with_suffix(".part")
    with urllib.request.urlopen(urllib.request.Request(info["url"], headers={"User-Agent": "rodi-vision/0.1"}), timeout=300) as res, tmp.open("wb") as f:
        while chunk := res.read(1 << 16):
            f.write(chunk)
    tmp.rename(raw)
    try:
        optimize(raw, dest)
    except SketchfabError:
        if raw.stat().st_size <= 15e6:
            shutil.copyfile(raw, dest)  # sin optimizar, pero lo bastante ligero
        else:
            raise
    finally:
        raw.unlink(missing_ok=True)  # el original no hace falta
    return dest
