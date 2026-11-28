"""Procesar vídeos sin la API, para iterar rápido y para el script de corrección.

  python scripts/damage_cli.py data/videos/coche_01.mp4 --detector claude
  python scripts/damage_cli.py data/videos/*.mp4 -o resultados_n5.json
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dotenv import load_dotenv  # noqa: E402

from rodi.damage import analizar_video  # noqa: E402
from rodi.detectors import crear_detector  # noqa: E402

load_dotenv()
p = argparse.ArgumentParser()
p.add_argument("videos", nargs="+")
p.add_argument("--detector", default=None, help="mock | claude (por defecto RODI_DETECTOR)")
p.add_argument("--confianza-min", type=float, default=0.5)
p.add_argument("--fps", type=float, default=6.0)
p.add_argument("--matricula", default="", help="matrícula del coche (carpeta de salida)")
p.add_argument("-o", "--output", default=None)
a = p.parse_args()

import time  # noqa: E402

det = crear_detector(a.detector)
fichas = []
for v in a.videos:
    t0 = time.time()
    fichas.append(analizar_video(v, det, salida_dir="salida", confianza_min=a.confianza_min,
                                 fps_muestreo=a.fps, matricula=a.matricula).model_dump())
    print(f"⏱  {Path(v).name}: {time.time() - t0:.1f} s", file=sys.stderr)
texto = json.dumps(fichas if len(fichas) > 1 else fichas[0], ensure_ascii=False, indent=2)
if a.output:
    Path(a.output).write_text(texto)
    print(f"Guardado en {a.output}")
else:
    print(texto)