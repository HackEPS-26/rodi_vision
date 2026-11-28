#!/usr/bin/env python3
"""Rodi Vision · script de corrección de los niveles 1 y 2.

Recibe los datos de prueba y devuelve UN JSON POR ELEMENTO con el formato
`rodi-vision/tyre-reading` (contrato formal en schemas/tyre-reading.schema.json),
más un resumen `results.json` y una tabla `results.csv`.

  Nivel 1 (texto transcrito del flanco):
    python3 score.py n1 codigos.txt                 # un código por línea (# = comentario)
    python3 score.py n1 codigos.csv                 # columnas id,texto (o solo texto)
    python3 score.py n1 codigos.json                # ["205/55 R16 91V", ...] o {"id": "texto"}
    python3 score.py n1 --texto "205/55 R16 91V DOT 4B2X 3423"

  Nivel 2 (fotos del flanco):
    python3 score.py n2 carpeta_de_fotos/
    python3 score.py n2 foto.jpg

  Opciones:
    -o, --salida CARPETA   dónde dejar los JSON (por defecto resultados_n1 / resultados_n2)
    --esperado FICHERO     CSV/JSON con las respuestas correctas: % de acierto por campo
    --validar              comprobar cada JSON contra el esquema (necesita `pip install jsonschema`)
    --sin-cache            (N2) volver a leer las fotos aunque ya se hayan leído
    --hilos N              (N2) fotos en paralelo (por defecto 2, por los límites de la IA)

El N1 no usa ningún servicio externo. El N2 usa Gemini (GEMINI_API_KEY en backend/.env).
"""
import argparse
import csv
import hashlib
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from n1_parser import parse_tyre_code  # noqa: E402

SCHEMA_ID = "rodi-vision/tyre-reading"
SCHEMA_VERSION = "1.1"  # 1.1: result.tyre.model (modelo del neumático)
ENGINE_VERSION = "0.5"
SCHEMA_FILE = HERE / "schemas" / "tyre-reading.schema.json"
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".bmp", ".tif", ".tiff"}
CACHE = HERE / "data" / "score_cache"
DOT_STATUS = {"ok": "confirmed", "single": "single", "doubtful": "doubtful", "not_found": "not_found", "manual": "manual"}


# ------------------------------------------------------------------ formato de salida

def tyre_document(item_id: str, level: int, source: dict, r: dict, seconds=None) -> dict:
    """Convierte el resultado interno (parser N1 o lectura N2) en el documento del contrato."""
    size_txt = (f"{r['width_mm']}/{r['aspect_pct']} {'ZR' if r.get('zr') else r.get('construction') or 'R'}"
                f"{r['rim_in']}{'C' if r.get('commercial') else ''}") if r.get("width_mm") else None
    service_txt = None
    if r.get("load_index") or r.get("speed_symbol"):
        service_txt = f"{r.get('load_index') or ''}{'/' + str(r['load_index_2']) if r.get('load_index_2') else ''}{r.get('speed_symbol') or ''}"
    week, year = r.get("dot_week"), r.get("dot_year")
    if level == 1:
        dot_status = "confirmed" if year else "not_found"
        conf = {"size": 1.0 if r.get("valid") else 0.0, "dot": 1.0 if year else None}
    else:
        dot_status = DOT_STATUS.get(r.get("dot_status"), "not_found")
        conf = {"size": r.get("confidence"),
                "dot": {"confirmed": 1.0, "manual": 1.0, "single": 0.5}.get(dot_status) if year else None}
    return {
        "schema": SCHEMA_ID,
        "version": SCHEMA_VERSION,
        "id": item_id,
        "level": level,
        "source": source,
        "result": {
            "tyre": {
                "brand": r.get("brand"),
                "model": r.get("tyre_model"),
                "size": {
                    "text": size_txt,
                    "type_prefix": r.get("prefix"),
                    "width_mm": r.get("width_mm"),
                    "aspect_ratio_pct": r.get("aspect_pct"),
                    "construction": r.get("construction"),
                    "zr": bool(r.get("zr")),
                    "rim_diameter_in": r.get("rim_in"),
                    "commercial": bool(r.get("commercial")),
                },
                "service": {
                    "text": service_txt,
                    "load_index": r.get("load_index"),
                    "load_kg": r.get("load_kg"),
                    "load_index_dual": r.get("load_index_2"),
                    "load_kg_dual": r.get("load_kg_2"),
                    "speed_symbol": r.get("speed_symbol"),
                    "speed_max_kmh": r.get("speed_kmh"),
                    "speed_above_max": bool(r.get("speed_above")),
                },
                "manufacture": {
                    "dot_full": r.get("dot_full"),
                    "plant_code": r.get("dot_plant"),
                    "date_code": r.get("dot_code") or (f"{week:02d}{year % 100:02d}" if week and year and year >= 2000 else None),
                    "week": week,
                    "year": year,
                    "iso_week": f"{year}-W{week:02d}" if week and year else None,
                    "age_years": r.get("age_years"),
                },
                "markings": r.get("flags") or [],
            }
        },
        "quality": {
            "valid": bool(r.get("valid")),
            "confidence": conf,
            "dot_status": dot_status,
            "readings": r.get("readings") if level == 2 else None,
        },
        "evidence": {
            "text_read": r.get("ai_raw") if level == 2 else None,
            "dot_candidates": r.get("dot_candidates") or [],
            "model": r.get("model") if level == 2 else "n1_parser (reglas)",
        },
        "warnings": r.get("warnings") or [],
        "errors": r.get("errors") or [],
        "processing": {
            "engine": "rodi-vision",
            "engine_version": ENGINE_VERSION,
            "processed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "seconds": seconds,
        },
    }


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
        names = ("texto", "text", "code", "codigo", "código")
        if rows and any(h.strip().lower() in names for h in rows[0]):
            header = [h.strip().lower() for h in rows[0]]
            ti = next(i for i, h in enumerate(header) if h in names)
            ii = header.index("id") if "id" in header else None
            return [(r[ii] if ii is not None else str(n), r[ti]) for n, r in enumerate(rows[1:], 1) if len(r) > ti]
        return [(r[0], r[1]) if len(r) >= 2 else (str(n), r[0]) for n, r in enumerate(rows, 1) if r]
    # Texto: un código por línea (se ignoran líneas vacías y comentarios con #); id = número de código
    codes = [l.strip() for l in path.read_text(encoding="utf-8").splitlines()]
    codes = [l for l in codes if l and not l.startswith("#")]
    return [(str(n), l) for n, l in enumerate(codes, 1)]


def read_n2_items(path: Path) -> list:
    files = sorted(p for p in path.iterdir() if p.suffix.lower() in IMAGE_EXT) if path.is_dir() else [path]
    return [(p.stem, p) for p in files]


# ------------------------------------------------------------------ niveles

def run_n1(items):
    return [tyre_document(safe_id(i), 1, {"type": "text", "text": text, "file": None, "sha1": None}, parse_tyre_code(text))
            for i, text in items]


def run_n2_one(item, use_cache):
    item_id, image = item
    t = time.time()
    sha1 = hashlib.sha1(image.read_bytes()).hexdigest()
    cached = CACHE / f"n2_{sha1}.json"
    if use_cache and cached.exists():
        r = json.loads(cached.read_text())
    else:
        import ai_vision
        try:
            r = ai_vision.read_sidewall(image)
            # Solo se guarda una lectura del modelo bueno: si ha respondido un "lite" (que no ve bien
            # el DOT), la próxima ejecución lo vuelve a intentar.
            if ai_vision.last_provider != "gemini-lite":
                CACHE.mkdir(parents=True, exist_ok=True)
                cached.write_text(json.dumps(r, ensure_ascii=False))
            else:
                r.setdefault("warnings", []).append("Leída con un modelo de reserva: el DOT puede faltar. Vuelve a ejecutar más tarde.")
        except Exception as e:  # nunca romper la corrección por una foto
            r = {"valid": False, "errors": [f"No se ha podido leer la foto: {e}"]}
    source = {"type": "image", "text": None, "file": image.name, "sha1": sha1}
    return tyre_document(safe_id(item_id), 2, source, r, seconds=round(time.time() - t, 1))


def run_n2(items, use_cache, threads):
    with ThreadPoolExecutor(max_workers=max(1, threads)) as ex:
        return list(ex.map(lambda it: run_n2_one(it, use_cache), items))


# ------------------------------------------------------------------ validación y evaluación

def validate(docs) -> int:
    try:
        import jsonschema
    except ImportError:
        print("Para validar instala jsonschema: pip install jsonschema", file=sys.stderr)
        return 1
    validator = jsonschema.Draft202012Validator(json.loads(SCHEMA_FILE.read_text()))
    bad = 0
    for d in docs:
        errs = sorted(validator.iter_errors(d), key=lambda e: list(e.path))
        if errs:
            bad += 1
            print(f"  ✗ {d['id']}: " + "; ".join(f"{'/'.join(map(str, e.path)) or '(raíz)'}: {e.message}" for e in errs[:3]))
    print(f"Validación contra {SCHEMA_FILE.name}: {len(docs) - bad}/{len(docs)} documentos correctos")
    return bad


FIELDS = [("width_mm", ("size", "width_mm")), ("aspect_ratio_pct", ("size", "aspect_ratio_pct")),
          ("rim_diameter_in", ("size", "rim_diameter_in")), ("load_index", ("service", "load_index")),
          ("speed_symbol", ("service", "speed_symbol")), ("dot_week", ("manufacture", "week")),
          ("dot_year", ("manufacture", "year"))]
PARSER_KEY = {"width_mm": "width_mm", "aspect_ratio_pct": "aspect_pct", "rim_diameter_in": "rim_in",
              "load_index": "load_index", "speed_symbol": "speed_symbol", "dot_week": "dot_week", "dot_year": "dot_year"}


def evaluate(docs, expected_path: Path):
    """Compara con un CSV/JSON de respuestas: id + texto correcto (p. ej. "205/55 R16 91V DOT 3423")."""
    truth = dict(read_n1_items(expected_path))
    ok = {f: 0 for f, _ in FIELDS}
    total = {f: 0 for f, _ in FIELDS}
    full, fails, n = 0, [], 0
    for d in docs:
        exp_text = truth.get(d["id"])
        if exp_text is None:
            continue
        n += 1
        exp = parse_tyre_code(exp_text)
        tyre = d["result"]["tyre"]
        all_ok = True
        for f, (sec, key) in FIELDS:
            want = exp.get(PARSER_KEY[f])
            if want is None:
                continue
            total[f] += 1
            if tyre[sec][key] == want:
                ok[f] += 1
            else:
                all_ok = False
        full += all_ok
        if not all_ok:
            got = f"{tyre['size']['text'] or '-'} {tyre['service']['text'] or ''} DOT {tyre['manufacture']['date_code'] or '-'}"
            fails.append(f"  ✗ {d['id']}: esperado «{exp_text}» · obtenido «{got}»")
    print(f"\nAcierto sobre {n} elementos con respuesta conocida:")
    for f, _ in FIELDS:
        if total[f]:
            print(f"  {f:18} {100 * ok[f] / total[f]:5.1f} %  ({ok[f]}/{total[f]})")
    if n:
        print(f"  {'TODO CORRECTO':18} {100 * full / n:5.1f} %  ({full}/{n})")
    if fails:
        print("Fallos:\n" + "\n".join(fails))


# ------------------------------------------------------------------ salida

def write_outputs(docs, out: Path, level: int):
    out.mkdir(parents=True, exist_ok=True)
    for d in docs:
        (out / f"{d['id']}.json").write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    valid = sum(1 for d in docs if d["quality"]["valid"])
    with_dot = sum(1 for d in docs if d["result"]["tyre"]["manufacture"]["year"])
    batch = {
        "schema": f"{SCHEMA_ID}/batch", "version": SCHEMA_VERSION, "level": level,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "summary": {"items": len(docs), "valid": valid, "with_dot": with_dot},
        "items": docs,
    }
    (out / "results.json").write_text(json.dumps(batch, ensure_ascii=False, indent=2), encoding="utf-8")
    # Tabla para revisarlo a ojo (o abrir en Excel)
    with (out / "results.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["id", "medida", "servicio", "carga_kg", "velocidad_kmh", "marca", "dot", "semana", "año",
                    "antigüedad", "marcas", "válido", "dot_estado", "avisos/errores"])
        for d in docs:
            t, q = d["result"]["tyre"], d["quality"]
            w.writerow([d["id"], t["size"]["text"], t["service"]["text"], t["service"]["load_kg"], t["service"]["speed_max_kmh"],
                        t["brand"], t["manufacture"]["date_code"], t["manufacture"]["week"], t["manufacture"]["year"],
                        t["manufacture"]["age_years"], " ".join(t["markings"]), q["valid"], q["dot_status"],
                        "; ".join(d["errors"] + d["warnings"])])
    return valid, with_dot


def main():
    ap = argparse.ArgumentParser(description="Rodi Vision · corrección N1 (texto) y N2 (fotos)")
    ap.add_argument("nivel", choices=["n1", "n2"])
    ap.add_argument("entrada", nargs="?", help="fichero o carpeta de entrada")
    ap.add_argument("--texto", help="(N1) un único código de neumático")
    ap.add_argument("-o", "--salida", help="carpeta de salida")
    ap.add_argument("--esperado", help="respuestas correctas para calcular el acierto")
    ap.add_argument("--validar", action="store_true", help="validar cada JSON contra el esquema")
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
        docs, level = run_n1(items), 1
    else:
        if not a.entrada:
            ap.error("indica una foto o una carpeta de fotos")
        items = read_n2_items(Path(a.entrada))
        if not items:
            ap.error("no hay fotos en la entrada")
        print(f"Leyendo {len(items)} foto(s) con IA…", file=sys.stderr)
        docs, level = run_n2(items, not a.sin_cache, a.hilos), 2

    out = Path(a.salida or f"resultados_{a.nivel}")
    valid, with_dot = write_outputs(docs, out, level)
    print(f"{len(docs)} elemento(s) · {valid} válido(s) · {with_dot} con fecha DOT · resultados en {out}/")
    for d in docs:
        t = d["result"]["tyre"]
        msg = "; ".join(d["errors"]) if d["errors"] else ""
        print(f"  {d['id']:>14} → {(t['size']['text'] or '—') + ' ' + (t['service']['text'] or ''):26} "
              f"DOT {t['manufacture']['date_code'] or '—':5} {('⚠ ' + msg) if msg else ''}")
    if a.validar:
        validate(docs)
    if a.esperado:
        evaluate(docs, Path(a.esperado))


if __name__ == "__main__":
    main()
