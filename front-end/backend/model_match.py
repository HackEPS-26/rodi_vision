"""Paso intermedio entre los datos de la matrícula y el modelo 3D.

1. vehicle_profile(): con marca, modelo, año, puertas y versión, Gemini deduce la generación,
   la carrocería y cómo se suele titular ese coche en Sketchfab (búsquedas en inglés).
2. rerank(): Gemini mira las miniaturas de los candidatos (con su título, etiquetas y
   descripción) y puntúa de 0 a 10 si es el mismo coche, carrocería y generación.

Si Gemini no está configurado o falla, se sigue con la puntuación por nombre de siempre.
"""
import io
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from PIL import Image

import ai_vision

BODY_STYLES = ["compacto", "berlina", "familiar", "SUV", "monovolumen", "coupé", "descapotable", "furgoneta", "pick-up"]

PROFILE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "generation": {"type": "STRING", "description": "generación y código, p. ej. '2ª generación (E150)'"},
        "body_style": {"type": "STRING", "enum": BODY_STYLES},
        "doors": {"type": "INTEGER"},
        "years": {"type": "STRING", "description": "años de fabricación de esa generación, p. ej. '2006-2012'"},
        "summary": {"type": "STRING", "description": "una línea en español, p. ej. 'Toyota Auris 2ª gen. (E150), compacto 5 puertas'"},
        "queries": {"type": "ARRAY", "items": {"type": "STRING"},
                    "description": "3-5 búsquedas en inglés para Sketchfab, de más a menos específica"},
        "confident": {"type": "BOOLEAN"},
    },
    "required": ["generation", "body_style", "summary", "queries", "confident"],
}


def vehicle_profile(v: dict) -> Optional[dict]:
    if not ai_vision.configured() or not v.get("brand") or not v.get("model"):
        return None
    facts = [f"Marca: {v.get('brand')}", f"Modelo: {v.get('model')}"]
    if v.get("year"):
        facts.append(f"Año de matriculación: {v['year']}")
    if v.get("doors"):
        facts.append(f"Puertas: {v['doors']}")
    if v.get("fuel"):
        facts.append(f"Combustible: {v['fuel']}")
    if v.get("engine"):
        facts.append(f"Motor: {v['engine']}")
    if v.get("versions"):
        facts.append("Versiones posibles: " + "; ".join(v["versions"][:6]))
    prompt = (
        "Eres un experto en automoción del mercado español. Con estos datos de la DGT de un coche, "
        "deduce su generación exacta, carrocería y años de esa generación. Después propone búsquedas en inglés "
        "para encontrar un modelo 3D de ESE coche en Sketchfab (los autores suelen poner marca, modelo, "
        "generación o código de chasis, año y carrocería: 'hatchback', 'sedan', 'wagon', 'estate', 'touring'...). "
        "Si el año cae en un cambio de generación, elige la más probable y pon confident=false.\n\n"
        + "\n".join(facts)
    )
    try:
        p = ai_vision.ask_json(prompt, [], PROFILE_SCHEMA, temperature=0.2)
    except ai_vision.VisionError:
        return None
    p["queries"] = [q for q in (p.get("queries") or []) if isinstance(q, str) and q.strip()][:5]
    return p


RANK_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "ranking": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "index": {"type": "INTEGER"},
                    "score": {"type": "INTEGER", "description": "0-10"},
                    "same_model": {"type": "BOOLEAN"},
                    "body_style": {"type": "STRING"},
                    "reason": {"type": "STRING", "description": "motivo breve en español"},
                },
                "required": ["index", "score", "same_model", "reason"],
            },
        },
    },
    "required": ["ranking"],
}


def _thumb_bytes(url: str) -> Optional[bytes]:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "rodi-vision/0.1"}), timeout=15) as r:
            img = Image.open(io.BytesIO(r.read())).convert("RGB")
        img.thumbnail((384, 384))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=85)
        return buf.getvalue()
    except Exception:
        return None


def rerank(profile: Optional[dict], v: dict, candidates: list, max_items: int = 8) -> list:
    """Añade match_score / match_reason a los candidatos mirando sus miniaturas. Devuelve la lista ordenada."""
    if not candidates or not ai_vision.configured():
        return candidates
    top = candidates[:max_items]
    with ThreadPoolExecutor(max_workers=6) as ex:
        thumbs = list(ex.map(lambda c: _thumb_bytes(c["thumbnail"]) if c.get("thumbnail") else None, top))
    items = [(c, t) for c, t in zip(top, thumbs) if t]
    if not items:
        return candidates
    target = profile["summary"] if profile else f"{v.get('brand')} {v.get('model')} {v.get('year') or ''}"
    lines = []
    for n, (c, _) in enumerate(items, 1):
        desc = (c.get("description") or "").replace("\n", " ")[:160]
        tags = ", ".join((c.get("tags") or [])[:10])
        lines.append(f"Imagen {n}: «{c['name']}» · etiquetas: {tags or '-'} · descripción: {desc or '-'}")
    prompt = (
        f"Busco un modelo 3D de este coche concreto: {target}"
        + (f" (generación {profile['generation']}, {profile['body_style']}, años {profile.get('years') or '?'})" if profile else "")
        + ".\n\nTe paso las miniaturas de los candidatos, en orden, con su título y etiquetas. Puntúa cada uno de 0 a 10:\n"
        "- 10: misma marca, modelo, generación y carrocería.\n"
        "- 7-8: mismo modelo y carrocería, generación cercana o versión deportiva del mismo coche.\n"
        "- 4-6: mismo modelo pero otra carrocería (p. ej. familiar en vez de compacto) o generación lejana.\n"
        "- 0-3: otro coche, solo una pieza, maqueta, muy modificado, de carreras o calidad muy pobre.\n"
        "Fíjate en la forma de la imagen (número de puertas, portón, techo) más que en el título.\n\n"
        + "\n".join(lines)
    )
    try:
        res = ai_vision.ask_json(prompt, [t for _, t in items], RANK_SCHEMA, temperature=0.1)
    except ai_vision.VisionError:
        return candidates
    by_index = {r.get("index"): r for r in res.get("ranking") or []}
    for n, (c, _) in enumerate(items, 1):
        r = by_index.get(n)
        if r:
            c["match_score"] = max(0, min(10, int(r.get("score", 0))))
            c["match_same_model"] = bool(r.get("same_model"))
            c["match_reason"] = r.get("reason")
            c["match_body"] = r.get("body_style")
    # Primero lo que la IA ha valorado (por su nota y, a igualdad, por la puntuación por nombre)
    return sorted(candidates, key=lambda c: (-(c.get("match_score", -1)), -c.get("score", 0)))
