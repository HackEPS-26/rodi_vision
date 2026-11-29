"""Banco de pruebas del N3: profundidad del dibujo medida por la IA frente al pie de rey.

    python3 eval_n3.py                         # data/n3_eval/verdad.csv
    python3 eval_n3.py otra_carpeta/verdad.csv --lecturas 2

verdad.csv: file,inner,center,outer[,nota] (mm medidos con pie de rey o profundímetro).
Las fotos van junto al CSV. Usa exactamente la misma función que la app (ai_vision.estimate_tread),
con las referencias de references/manifest.json. No pongáis como prueba fotos que también sean
referencia, ni otra foto de la misma rueda: el error saldría mejor de lo que es.

Puntuación del reto: error medio <= 0,5 mm completa; hasta 1 mm, parcial.
"""
import argparse
import csv
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import ai_vision

ZONAS = ("inner", "center", "outer")


def semaforo(mm: float) -> str:
    if mm < 1.6:
        return "ilegal"
    if mm < 3:
        return "cambiar"
    if mm < 4:
        return "planificar"
    return "correcto"


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("csv", nargs="?", default=str(Path(__file__).parent / "data" / "n3_eval" / "verdad.csv"))
    ap.add_argument("--lecturas", type=int, default=1, help="lecturas por foto (la app usa 2)")
    ap.add_argument("--hilos", type=int, default=4)
    a = ap.parse_args()

    base = Path(a.csv).parent
    filas = list(csv.DictReader(open(a.csv, encoding="utf-8")))
    print(f"{len(filas)} foto(s) · {a.lecturas} lectura(s) por foto · referencias: "
          f"{len(ai_vision._tread_references()[0])}", file=sys.stderr)

    def medir(f):
        t0 = time.time()
        try:
            r = ai_vision.estimate_tread(base / f["file"], attempts=a.lecturas)
            return f, r, None, time.time() - t0
        except Exception as e:  # una foto que falla no tumba la prueba
            return f, None, str(e), time.time() - t0

    with ThreadPoolExecutor(max_workers=a.hilos) as pool:
        res = list(pool.map(medir, filas))

    errores, filas_out, sem_ok, n_ok = [], [], 0, 0
    print(f"\n{'foto':22} {'real (i/c/e)':>14} {'IA (i/c/e)':>16} {'error':>6}  semáforo")
    for f, r, err, s in res:
        real = {z: float(f[z].replace(",", ".")) for z in ZONAS}
        if err:
            print(f"{f['file']:22} {'/'.join(f'{real[z]:g}' for z in ZONAS):>14} {'FALLO':>16}         {err[:60]}")
            filas_out.append({"file": f["file"], "real": real, "error": err})
            continue
        ia = r["mm"]
        e = sum(abs(ia[z] - real[z]) for z in ZONAS) / 3
        errores.append(e)
        n_ok += 1
        s_real, s_ia = semaforo(min(real.values())), semaforo(min(ia.values()))
        sem_ok += s_real == s_ia
        print(f"{f['file']:22} {'/'.join(f'{real[z]:g}' for z in ZONAS):>14} "
              f"{'/'.join(f'{ia[z]:g}' for z in ZONAS):>16} {e:6.2f}  {s_ia}{'' if s_ia == s_real else ' ✗ (' + s_real + ')'}")
        filas_out.append({"file": f["file"], "real": real, "ia": ia, "error_mm": round(e, 2),
                          "fuente": r.get("source"), "segundos": round(s, 1)})

    if errores:
        mae = sum(errores) / len(errores)
        dentro05 = sum(e <= 0.5 for e in errores)
        dentro1 = sum(e <= 1.0 for e in errores)
        print(f"\nError medio: {mae:.2f} mm  ({'completa' if mae <= 0.5 else 'parcial' if mae <= 1 else 'fuera'})"
              f" · ≤0,5 mm: {dentro05}/{n_ok} · ≤1 mm: {dentro1}/{n_ok} · semáforo correcto: {sem_ok}/{n_ok}"
              f" · fallos: {len(res) - n_ok}")
    out = base / "resultados_n3.json"
    out.write_text(json.dumps(filas_out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Detalle en {out}")


if __name__ == "__main__":
    main()
