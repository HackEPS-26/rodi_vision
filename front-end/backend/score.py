#!/usr/bin/env python3
"""Rodi Vision · script de corrección de los niveles 1 y 2.

Recibe los datos de prueba y devuelve UN JSON POR ELEMENTO, más un resumen con todos.

  Nivel 1 (texto transcrito del flanco):
    python3 score.py n1 codigos.txt                 # un código por línea
    python3 score.py n1 codigos.csv                 # columnas id,texto (o solo texto)
    python3 score.py n1 codigos.json                # ["205/55 R16 91V", ...] o {"id": "texto"}
    python3 score.py n1 --texto "205/55 R16 91V DOT 4B2X 3423"

  Nivel 2 (fotos del flanco):
    python3 score.py n2 carpeta_de_fotos/
    python3 score.py n2 foto.jpg

  Opciones:
    -o, --salida CARPETA   dónde dejar los JSON (por defecto resultados_n1 / resultados_n2)
    --formato es|en        nombres de los campos en español (por defecto) o en inglés
    --esperado FICHERO     CSV/JSON con las respuestas correctas: calcula el % de acierto
    --sin-cache            (N2) volver a leer las fotos aunque ya se hayan leído
    --hilos N              (N2) fotos en paralelo (por defecto 2, por los límites de la IA)

El N1 no usa ningún servicio externo. El N2 usa Gemini (GEMINI_API_KEY en backend/.env).
Si Rodi pide otros nombres de campo, basta con cambiar FIELD_NAMES más abajo.
"""
import argparse
import csv
import hashlib
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from n1_parser import parse_tyre_code  # noqa: E402

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".bmp", ".tif", ".tiff"}
CACHE = HERE / "data" / "score_cache"

# Nombre de cada campo en el JSON de salida. Cambiar aquí si Rodi pide otro formato.
FIELD_NAMES = {
    "es": {
        "id": "id", "level": "nivel", "input": "entrada", "size": "medida",
        "width_mm": "ancho_mm", "aspect_pct": "perfil", "construction": "construccion", "rim_in": "llanta_pulgadas",
        "load_index": "indice_carga", "load_kg": "carga_kg", "load_index_2": "indice_carga_2", "load_kg_2": "carga_kg_2",
        "speed_symbol": "codigo_velocidad", "speed_kmh": "velocidad_kmh",
        "dot_code": "dot", "dot_week": "dot_semana", "dot_year": "dot_anio", "age_years": "antiguedad_anios",
        "flags": "marcas", "valid": "valido", "warnings": "avisos", "errors": "errores",
        "read_text": "texto_leido", "confidence": "confianza", "dot_status": "dot_estado", "seconds": "tiempo_s",
    },
    "en": {
        "id": "id", "level": "level", "input": "input", "size": "size",
        "width_mm": "width_mm", "aspect_pct": "aspect_ratio", "construction": "construction", "rim_in": "rim_diameter_in",
        "load_index": "load_index", "load_kg": "load_kg", "load_index_2": "load_index_2", "load_kg_2": "load_kg_2",
        "speed_symbol": "speed_rating", "speed_kmh": "max_speed_kmh",
        "dot_code": "dot_date_code", "dot_week": "dot_week", "dot_year": "dot_year", "age_years": "age_years",
        "flags": "flags", "valid": "valid", "warnings": "warnings", "errors": "errors",
        "read_text": "read_text", "confidence": "confidence", "dot_status": "dot_status", "seconds": "seconds",
    },
}


def size_text(r: dict):
    if not r.get("width_mm"):
        return None
    load = f"{r['load_index']}" + (f"/{r['load_index_2']}" if r.get("load_index_2") else "") if r.get("load_index") else ""
    return f"{r['width_mm']}/{r['aspect_pct']} {'ZR' if r.get('zr') else r.get('construction', 'R')}{r['rim_in']}" + \
        (f"{'C' if r.get('commercial') else ''} {load}{r.get('speed_symbol') or ''}" if load or r.get("speed_symbol") else "")


def to_output(item_id: str, level: int, source: str, r: dict, fmt: str, extra=None) -> dict:
    names = FIELD_NAMES[fmt]
    out = {
        "id": item_id, "level": level, "input": source, "size": size_text(r),
        **{k: r.get(k) for k in ("width_mm", "aspect_pct", "construction", "rim_in", "load_index", "load_kg",
                                  "load_index_2", "load_kg_2", "speed_symbol", "speed_kmh",
                                  "dot_code", "dot_week", "dot_year", "age_years")},
        "flags": r.get("flags") or [],
        "valid": bool(r.get("valid")),
        "warnings": r.get("warnings") or [],
        "errors": r.get("errors") or [],
        **(extra or {}),
    }
    return {names.get(k, k): v for k, v in out.items()}


# ------------------------------------------------------------------ entradas

def safe_id(text: str) -> str:
    keep = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in text)
    return keep.strip("_")[:80] or "elemento"


def read_n1_items(path: Path) -> list:
    """[(id, texto)] desde .txt, .csv o .json."""
    suffix = path.suffix.lower()
    if suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return [(str(k), str(v)) for k, v in data.items()]
        items = []
        for n, x in enumerate(data, 1):
            if isinstance(x, dict):
                items.append((str(x.get("id") or n), str(x.get("texto") or x.get("text") or x.get("code") or "")))
            else:
                items.append((str(n), str(x)))
        return items
    if suffix == ".csv":
        rows = list(csv.reader(path.read_text(encoding="utf-8-sig").splitlines()))
        if rows and any(h.strip().lower() in ("texto", "text", "code", "codigo", "código") for h in rows[0]):
            header = [h.strip().lower() for h in rows[0]]
            ti = next(i for i, h in enumerate(header) if h in ("texto", "text", "code", "codigo", "código"))
            ii = header.index("id") if "id" in header else None
            return [(r[ii] if ii is not None else str(n), r[ti]) for n, r in enumerate(rows[1:], 1) if len(r) > ti]
        return [(r[0], r[1]) if len(r) >= 2 else (str(n), r[0]) for n, r in enumerate(rows, 1) if r]
    # Texto: un código por línea (se ignoran líneas vacías y comentarios con #); id = número de código
    lines = [l.strip() for l in path.read_text(encoding="utf-8").splitlines()]
    codes = [l for l in lines if l and not l.startswith("#")]
    return [(str(n), l) for n, l in enumerate(codes, 1)]


def read_n2_items(path: Path) -> list:
    if path.is_dir():
        files = sorted(p for p in path.iterdir() if p.suffix.lower() in IMAGE_EXT)
    else:
        files = [path]
    return [(p.stem, p) for p in files]


# ------------------------------------------------------------------ niveles

def run_n1(items, fmt):
    return [to_output(safe_id(i), 1, text, parse_tyre_code(text), fmt) for i, text in items]


def _cache_key(image: Path) -> str:
    return hashlib.sha1(image.read_bytes()).hexdigest()


def run_n2_one(item, fmt, use_cache):
    item_id, image = item
    t = time.time()
    key = _cache_key(image)
    cached = CACHE / f"n2_{key}.json"
    if use_cache and cached.exists():
        r = json.loads(cached.read_text())
    else:
        import ai_vision
        try:
            r = ai_vision.read_sidewall(image)
            # Solo se guarda en caché una lectura del modelo bueno: si ha respondido un "lite"
            # (que no ve bien el DOT), la próxima ejecución lo vuelve a intentar.
            if ai_vision.last_provider != "gemini-lite":
                CACHE.mkdir(parents=True, exist_ok=True)
                cached.write_text(json.dumps(r, ensure_ascii=False))
            else:
                r.setdefault("warnings", []).append("Leída con un modelo de reserva: el DOT puede faltar. Vuelve a ejecutar más tarde.")
        except Exception as e:  # nunca romper la corrección por una foto
            r = {"valid": False, "errors": [f"No se ha podido leer la foto: {e}"]}
    extra = {"read_text": r.get("ai_raw"), "confidence": r.get("confidence"), "dot_status": r.get("dot_status"),
             "seconds": round(time.time() - t, 1)}
    return to_output(safe_id(item_id), 2, image.name, r, fmt, extra)


def run_n2(items, fmt, use_cache, threads):
    with ThreadPoolExecutor(max_workers=max(1, threads)) as ex:
        return list(ex.map(lambda it: run_n2_one(it, fmt, use_cache), items))


# ------------------------------------------------------------------ evaluación con respuestas correctas

def evaluate(results, expected_path: Path, fmt: str):
    """Compara con un CSV/JSON de respuestas: id + texto correcto (p. ej. "205/55 R16 91V DOT 3423")."""
    names = FIELD_NAMES[fmt]
    truth = dict(read_n1_items(expected_path))
    fields = ["width_mm", "aspect_pct", "rim_in", "load_index", "speed_symbol", "dot_week", "dot_year"]
    ok = {f: 0 for f in fields}
    total = {f: 0 for f in fields}
    full = 0
    lines = []
    for r in results:
        exp_text = truth.get(r[names["id"]])
        if exp_text is None:
            continue
        exp = parse_tyre_code(exp_text)
        all_ok = True
        for f in fields:
            if exp.get(f) is None:
                continue
            total[f] += 1
            if r.get(names[f]) == exp.get(f):
                ok[f] += 1
            else:
                all_ok = False
        full += all_ok
        if not all_ok:
            lines.append(f"  ✗ {r[names['id']]}: esperado «{exp_text}» · leído «{r.get(names['size']) or '-'}» DOT {r.get(names['dot_code']) or '-'}")
    n = sum(1 for r in results if r[names["id"]] in truth)
    print(f"\nAcierto sobre {n} elementos con respuesta conocida:")
    for f in fields:
        if total[f]:
            print(f"  {names[f]:20} {100 * ok[f] / total[f]:5.1f} %  ({ok[f]}/{total[f]})")
    if n:
        print(f"  {'TODO CORRECTO':20} {100 * full / n:5.1f} %  ({full}/{n})")
    if lines:
        print("Fallos:\n" + "\n".join(lines))


# ------------------------------------------------------------------ main

def main():
    ap = argparse.ArgumentParser(description="Rodi Vision · corrección N1 (texto) y N2 (fotos)")
    ap.add_argument("nivel", choices=["n1", "n2"])
    ap.add_argument("entrada", nargs="?", help="fichero o carpeta de entrada")
    ap.add_argument("--texto", help="(N1) un único código de neumático")
    ap.add_argument("-o", "--salida", help="carpeta de salida")
    ap.add_argument("--formato", choices=["es", "en"], default="es")
    ap.add_argument("--esperado", help="respuestas correctas para calcular el acierto")
    ap.add_argument("--sin-cache", action="store_true")
    ap.add_argument("--hilos", type=int, default=2)
    a = ap.parse_args()

    if a.nivel == "n1":
        if a.texto:
            items = [("1", a.texto)]
        elif a.entrada:
            items = read_n1_items(Path(a.entrada))
        else:
            ap.error("indica un fichero o --texto")
        results = run_n1(items, a.formato)
    else:
        if not a.entrada:
            ap.error("indica una foto o una carpeta de fotos")
        items = read_n2_items(Path(a.entrada))
        if not items:
            ap.error("no hay fotos en la entrada")
        print(f"Leyendo {len(items)} foto(s) con IA…", file=sys.stderr)
        results = run_n2(items, a.formato, not a.sin_cache, a.hilos)

    out = Path(a.salida or f"resultados_{a.nivel}")
    out.mkdir(parents=True, exist_ok=True)
    names = FIELD_NAMES[a.formato]
    for r in results:
        (out / f"{r[names['id']]}.json").write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "resultados.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    valid = sum(1 for r in results if r[names["valid"]])
    print(f"{len(results)} elemento(s) · {valid} válido(s) · JSON en {out}/")
    for r in results:
        print(f"  {r[names['id']]:>12} → {r[names['size']] or '—':24} DOT {r.get(names['dot_code']) or '—':5} "
              f"{'' if r[names['valid']] else '⚠ ' + '; '.join(r[names['errors']])}")
    if a.esperado:
        evaluate(results, Path(a.esperado), a.formato)


if __name__ == "__main__":
    main()
