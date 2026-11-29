"""Banco de pruebas del N5 con los vídeos de Rodi (sus fichas de entrada como referencia).

    python3 eval_n5.py                       # todos los vídeos de data/rodi_videos/videos-360
    python3 eval_n5.py elisenda jordi        # solo algunos
    python3 eval_n5.py --solo-evaluar        # no analiza: vuelve a puntuar el último resultado

Para cada vídeo compara los daños detectados con la tabla de la ficha (<video>.txt):
un daño de Rodi cuenta como encontrado si detectamos la misma pieza (paragolpes, puerta,
aleta...) en el mismo lado, o algo en el mismo lado en el tramo de tiempo donde Rodi lo ve.
Las detecciones que no casan con nada se listan para revisarlas a mano: la ficha de Rodi
no tiene por qué ser exhaustiva.

Los vídeos y fichas son datos de Rodi: están en data/ (fuera de git) y no se publican.
"""
import argparse
import json
import re
import sys
import time
import unicodedata
from pathlib import Path

import damage_video

BASE = Path(__file__).parent
VIDEOS = BASE / "data" / "rodi_videos" / "videos-360"
OUT = BASE / "data" / "n5_eval"

PARTS = [  # (clase, palabras clave) — lo más específico primero
    ("retrovisor", ("retrovisor", "espejo")),
    ("faro", ("faro", "optica", "piloto")),
    ("llanta", ("llanta", "rueda", "tapacubos", "neumatico")),
    ("porton", ("porton", "maletero", "compuerta")),
    ("paragolpes", ("paragolpes", "parachoques", "defensa")),
    ("capo", ("capo",)),
    ("techo", ("techo",)),
    ("estribo", ("estribo", "talonera", "bajo de puerta", "faldon", "umbral")),
    ("aleta", ("aleta", "guardabarros", "combustible", "deposito", "tapon")),
    ("puerta", ("puerta", "maneta")),
]


def norm(t: str) -> str:
    return unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower()


def part_class(text: str):
    """La pieza que se nombra primero ('portón/paragolpes junto al piloto' -> portón)."""
    t = norm(text)
    hits = [(t.find(k), cls) for cls, keys in PARTS for k in keys if k in t]
    return min(hits)[1] if hits else None


def part_classes(text: str) -> set:
    t = norm(text)
    return {cls for cls, keys in PARTS for k in keys if k in t}


def side(text: str):
    t = norm(text)
    if "ambos" in t or "los dos" in t:
        return "ambos"
    if "izquierd" in t or "izq" in t:
        return "izq"
    if "derech" in t or "dcha" in t or "der." in t:
        return "der"
    return None


def end(text: str):
    t = norm(text)
    if "delanter" in t or "frontal" in t or "capo" in t:
        return "del"
    if "traser" in t or "porton" in t:
        return "tras"
    return None


def parse_times(text: str) -> list:
    """'0:10-0:13 y 0:46-0:48' -> [(10, 13), (46, 48)]; 'Todo el vídeo' -> [(0, 9999)]."""
    if "todo" in norm(text):
        return [(0, 9999)]
    out = []
    for a, b in re.findall(r"(\d+:\d\d)(?:\s*-\s*(\d+:\d\d))?", text):
        s = lambda x: int(x.split(":")[0]) * 60 + int(x.split(":")[1])  # noqa: E731
        out.append((s(a), s(b) if b else s(a)))
    return out


def parse_truth(txt: Path) -> dict:
    lines = txt.read_text(encoding="utf-8").splitlines()
    meta = {"plate": None, "vehicle": None, "items": []}
    for ln in lines:
        if ln.startswith("Matrícula:"):
            meta["plate"] = re.sub(r"\s", "", ln.split(":", 1)[1])
        if ln.startswith("Vehículo:"):
            meta["vehicle"] = ln.split(":", 1)[1].strip()
        cols = [c.strip() for c in ln.split("|")]
        if len(cols) >= 5 and cols[0].isdigit():
            meta["items"].append({"n": int(cols[0]), "zone": cols[1], "what": cols[2], "certainty": cols[3],
                                  "times": parse_times(cols[4])})
    return meta


def sides_ok(a, b):
    return a is None or b is None or a == b or "ambos" in (a, b)


def match(truth: list, damages: list) -> tuple:
    """Emparejamiento voraz uno a uno. Devuelve (pares, rodi_sin_encontrar, detecciones_sin_pareja)."""
    cands = []
    for i, g in enumerate(truth):
        g_txt = f"{g['zone']} {g['what']}"
        g_cls, g_side, g_end = part_class(g["zone"]) or part_class(g["what"]), side(g["zone"]), end(g["zone"])
        g_all = part_classes(g["zone"]) or {g_cls}  # Rodi a veces nombra dos piezas: "portón/paragolpes"
        for j, d in enumerate(damages):
            d_txt = f"{d.get('part') or ''} {d.get('zone') or ''}"
            d_cls, d_side, d_end = part_class(d.get("part") or "") , side(d_txt), end(d_txt)
            t = d.get("time_s")
            in_time = t is not None and any(a - 2 <= t <= b + 2 for a, b in g["times"])
            score = 0
            if g_cls and d_cls in g_all and sides_ok(g_side, d_side) and (g_end is None or d_end is None or g_end == d_end):
                score = 3 + (1 if in_time else 0)
            elif in_time and sides_ok(g_side, d_side) and (g_cls is None or d_cls is None):
                score = 2  # pieza sin identificar en uno de los dos: vale el mismo lado y el mismo momento
            if score:
                cands.append((score, i, j))
        del g_txt
    pairs, used_g, used_d = [], set(), set()
    for score, i, j in sorted(cands, key=lambda x: -x[0]):
        if i in used_g or j in used_d:
            continue
        pairs.append((i, j, score))
        used_g.add(i)
        used_d.add(j)
    return pairs, [i for i in range(len(truth)) if i not in used_g], [j for j in range(len(damages)) if j not in used_d]


def evaluate(name: str, result: dict) -> dict:
    truth = parse_truth(VIDEOS / f"{name}.txt")
    damages, va = result["damages"], result["analysis"]
    pairs, missed, extra = match(truth["items"], damages)
    strong = [g for g in truth["items"] if norm(g["certainty"]).startswith(("alta", "media-alta"))]
    strong_found = sum(1 for i, _, _ in pairs if truth["items"][i] in strong)
    return {
        "video": name, "vehicle": truth["vehicle"],
        "plate_truth": truth["plate"], "plate_read": va.get("plate_read"),
        "plate_ok": (va.get("plate_read") or "").upper() == (truth["plate"] or "").upper(),
        "rodi": len(truth["items"]), "found": len(pairs), "strong": len(strong), "strong_found": strong_found,
        "detected": len(damages), "unmatched": len(extra), "coverage_pct": va.get("coverage_pct"),
        "pairs": [{"rodi": f"{truth['items'][i]['n']}. {truth['items'][i]['zone']} · {truth['items'][i]['what']}",
                   "ours": f"{damages[j]['id']}. {damages[j]['type_label']} · {damages[j]['part']} ({damages[j]['time_s']}s, {damages[j]['status']})",
                   "score": s} for i, j, s in pairs],
        "missed": [f"{truth['items'][i]['n']}. {truth['items'][i]['zone']} · {truth['items'][i]['what']} [{truth['items'][i]['certainty']}]" for i in missed],
        "extra": [f"{damages[j]['id']}. {damages[j]['type_label']} · {damages[j]['part']} ({damages[j]['time_s']}s, {damages[j]['status']}) — {damages[j].get('note') or ''}" for j in extra],
        "ai_calls": va.get("ai_calls"), "ai_failed": va.get("ai_failed"), "seconds": va.get("seconds"),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("videos", nargs="*")
    ap.add_argument("--solo-evaluar", action="store_true")
    ap.add_argument("--etiqueta", default="", help="nombre de la prueba (p. ej. v9-contexto)")
    a = ap.parse_args()
    names = a.videos or sorted(p.stem for p in VIDEOS.glob("*.mp4"))
    OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    for name in names:
        res_file = OUT / f"{name}.json"
        if not a.solo_evaluar:
            t0 = time.time()
            print(f"== {name}: analizando…", flush=True)
            truth = parse_truth(VIDEOS / f"{name}.txt")
            damages, analysis = damage_video.analyze(VIDEOS / f"{name}.mp4", OUT / name, OUT, plate=truth["plate"])
            res_file.write_text(json.dumps({"damages": damages, "analysis": analysis}, ensure_ascii=False, indent=1))
            print(f"   {time.time() - t0:.0f}s", flush=True)
        r = evaluate(name, json.loads(res_file.read_text()))
        rows.append(r)
        print(f"\n### {name} · {r['vehicle']} · matrícula {r['plate_read']} ({'ok' if r['plate_ok'] else 'MAL, es ' + str(r['plate_truth'])})")
        print(f"Rodi {r['rodi']} · encontrados {r['found']} · claros (alta/media-alta) {r['strong_found']}/{r['strong']} · "
              f"detectados {r['detected']} · sin pareja {r['unmatched']} · cobertura {r['coverage_pct']}% · "
              f"IA {r['ai_calls']} llamadas, {r['ai_failed']} fallos")
        for p in r["pairs"]:
            print(f"  ✓ {p['rodi']}\n      ↳ {p['ours']}")
        for m in r["missed"]:
            print(f"  ✗ {m}")
        for e in r["extra"]:
            print(f"  ? {e}")
    tot = {k: sum(r[k] for r in rows) for k in ("rodi", "found", "strong", "strong_found", "detected", "unmatched")}
    print(f"\n=== TOTAL{(' · ' + a.etiqueta) if a.etiqueta else ''}: encontrados {tot['found']}/{tot['rodi']} "
          f"({100 * tot['found'] // max(1, tot['rodi'])}%) · claros {tot['strong_found']}/{tot['strong']} · "
          f"detecciones sin pareja {tot['unmatched']}/{tot['detected']} · matrículas {sum(r['plate_ok'] for r in rows)}/{len(rows)}")
    (OUT / f"resumen{('_' + a.etiqueta) if a.etiqueta else ''}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    sys.exit(main())
