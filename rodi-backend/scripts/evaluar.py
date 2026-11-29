"""Analiza los vídeos de ejemplo de Rodi y muestra al lado la ficha de referencia
(<nombre>.txt) para comparar a ojo recall, falsos positivos y revisiones humanas.

    python scripts/evaluar.py                      # todos los de data/videos/rodi
    python scripts/evaluar.py data/videos/rodi/bea.mp4
"""
import glob
import os
import sys
import time
from pathlib import Path

# Rutas relativas a la raíz del proyecto, se lance desde donde se lance
RAIZ = Path(__file__).resolve().parent.parent
rutas_usuario = [str(Path(v).resolve()) for v in sys.argv[1:]]
os.chdir(RAIZ)
sys.path.insert(0, str(RAIZ))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(RAIZ / ".env")
from rodi.damage import analizar_video  # noqa: E402
from rodi.detectors import crear_detector  # noqa: E402

videos = rutas_usuario or sorted(glob.glob("data/videos/rodi/*.mp4"))
if not videos:
    sys.exit(f"No hay vídeos en {RAIZ / 'data/videos/rodi'}")
det = crear_detector()
total = {"confirmado": 0, "revision_humana": 0}
for v in videos:
    t0 = time.time()
    f = analizar_video(v, det, salida_dir="salida")
    print(f"\n{'=' * 70}\n{Path(v).name}  ·  matrícula {f.matricula}  ·  {f.frames_analizados} fotogramas"
          f"  ·  {time.time() - t0:.0f}s")
    print("--- DETECTADO")
    for d in f.danos:
        total[d.estado] += 1
        print(f"  {d.id:2d} {'CONF ' if d.estado == 'confirmado' else 'DUDA '} {d.tipo:14s} "
              f"t={d.instante_s:5.1f}s  {d.pieza}  | {d.motivo or ''}")
    if f.danos:
        print(f"  fotos: {Path(f.danos[0].foto).parent}")
    ref = Path(v).with_suffix(".txt")
    if ref.exists():
        print("--- REFERENCIA (ficha de Rodi)")
        for linea in ref.read_text(encoding="utf-8").splitlines():
            if linea[:2].strip().isdigit():
                print("  " + linea)
print(f"\nTotal: {total['confirmado']} confirmados, {total['revision_humana']} en revisión humana")
if getattr(det, "uso", None):
    print("Respuestas nuevas por modelo (el resto, de la caché):", det.uso)
