#!/usr/bin/env bash
# Rodi Vision · corrección de los niveles 1, 2 y 3 en un solo comando.
#
#   ./corregir.sh CARPETA_DATOS [CARPETA_SALIDA]
#
# CARPETA_DATOS puede contener (los que falten se saltan):
#   n1.txt | n1.csv | n1.json | n1/   texto transcrito del flanco (N1)
#   n2/                               fotos del flanco (N2)
#   n3/                               fotos de la banda (N3): foto suelta = neumático; subcarpeta = neumático con 1-3 fotos
#
# Salida (por defecto ./resultados_AAAAMMDD-HHMM): resultados_n1/, resultados_n2/, resultados_n3/
# con un JSON por elemento + results.json + results.csv, y log.txt con todo lo que se ha hecho.
set -u
AQUI="$(cd "$(dirname "$0")" && pwd)"
DATOS="${1:?Uso: ./corregir.sh CARPETA_DATOS [CARPETA_SALIDA]}"
SALIDA="${2:-$PWD/resultados_$(date +%Y%m%d-%H%M)}"
[ -d "$DATOS" ] || { echo "No existe la carpeta $DATOS"; exit 1; }
mkdir -p "$SALIDA"
LOG="$SALIDA/log.txt"
exec > >(tee -a "$LOG") 2>&1

echo "Rodi Vision · corrección · $(date '+%Y-%m-%d %H:%M:%S')"
echo "Datos:  $DATOS"
echo "Salida: $SALIDA"
if [ ! -f "$AQUI/.env" ]; then
  echo "⚠ Falta $AQUI/.env (GEMINI_API_KEY): el N1 funciona, pero el N2 y el N3 necesitan la IA."
fi

nivel() {  # nivel n2 ENTRADA [opciones]
  local n="$1" entrada="$2"; shift 2
  echo; echo "================ $(echo "$n" | tr a-z A-Z) · $entrada"
  local t0=$SECONDS
  python3 "$AQUI/score.py" "$n" "$entrada" -o "$SALIDA/resultados_$n" "$@"
  echo "($(echo "$n" | tr a-z A-Z): $((SECONDS - t0)) s)"
}

# N1: el primer fichero o carpeta n1 que exista
for f in "$DATOS"/n1.txt "$DATOS"/n1.csv "$DATOS"/n1.json; do
  [ -f "$f" ] && { nivel n1 "$f" --validar; break; }
done
if [ -d "$DATOS/n1" ]; then
  for f in "$DATOS"/n1/*; do [ -f "$f" ] && nivel n1 "$f" --validar -o "$SALIDA/resultados_n1_$(basename "${f%.*}")"; done
fi
[ -d "$DATOS/n2" ] && nivel n2 "$DATOS/n2" --validar
[ -d "$DATOS/n3" ] && nivel n3 "$DATOS/n3"

echo; echo "Listo: $SALIDA"
ls -1 "$SALIDA"
