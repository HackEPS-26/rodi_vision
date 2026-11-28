"""Dónde está cada daño sobre un coche genérico, a partir de la zona y la pieza.

Sistema de coordenadas (coche visto desde arriba, como la diapositiva 9 del reto):
  x: 0 = trasera  ->  1 = morro
  y: 0 = lado izquierdo del coche  ->  1 = lado derecho   (izquierdo/derecho del conductor)
  z: 0 = suelo  ->  1 = techo   (solo para un posible 3D)

Con x, y el frontend pinta el punto en un diagrama 2D; con x, y, z, en un 3D.
Es aproximado a propósito: sirve para ver "dónde" está el daño, no para medir.
"""
from __future__ import annotations

import unicodedata

from .schemas import Posicion

# (palabras clave, x, z, tipo de pieza). Primera coincidencia gana: lo más específico arriba.
#   tipo "lateral": está en un costado (y = borde del coche)
#   tipo "extremo": está delante/detrás (y = centro, o hacia la esquina si se sabe el lado)
#   tipo "centro":  en el eje del coche (techo, parabrisas…)
_PIEZAS = [
    (("tapa del deposito", "tapa de combustible", "boca de combustible", "tapon de combustible"), 0.22, 0.55, "lateral"),
    (("llanta delanter", "rueda delanter", "neumatico delanter", "tapacubos delanter"), 0.78, 0.15, "lateral"),
    (("llanta traser", "rueda traser", "neumatico traser", "tapacubos traser"), 0.22, 0.15, "lateral"),
    (("aleta delanter", "guardabarros delanter"), 0.82, 0.45, "lateral"),
    (("aleta traser", "guardabarros traser"), 0.18, 0.45, "lateral"),
    (("puerta delanter",), 0.60, 0.45, "lateral"),
    (("puerta trasera", "puerta posterior"), 0.40, 0.45, "lateral"),
    (("paragolpes delanter", "parachoques delanter", "defensa delanter"), 0.98, 0.25, "extremo"),
    (("paragolpes trasero", "parachoques trasero", "defensa trasera"), 0.02, 0.25, "extremo"),
    (("luna trasera", "luneta"), 0.22, 0.80, "centro"),
    (("parabrisas",), 0.72, 0.80, "centro"),
    (("retrovisor", "espejo"), 0.68, 0.70, "lateral"),
    (("faro", "optica delanter"), 0.95, 0.45, "extremo"),
    (("piloto", "luz trasera", "optica trasera"), 0.04, 0.50, "extremo"),
    (("capo",), 0.86, 0.60, "centro"),
    (("maletero", "porton", "portón", "compuerta"), 0.08, 0.55, "centro"),
    (("parrilla", "calandra", "rejilla"), 0.98, 0.40, "extremo"),
    (("techo",), 0.50, 1.00, "centro"),
    (("estribo", "talonera", "umbral", "faldon", "bajos"), 0.50, 0.10, "lateral"),
    (("pilar",), 0.50, 0.75, "lateral"),
    (("puerta",), 0.50, 0.45, "lateral"),
    (("llanta", "rueda", "neumatico", "tapacubos"), None, 0.15, "lateral"),
    (("aleta", "guardabarros"), None, 0.45, "lateral"),
    (("paragolpes", "parachoques"), None, 0.25, "extremo"),
]

# Si la pieza no dice nada útil, la zona (vista) decide: (x, y)
_ZONAS = {
    "frontal": (0.98, 0.5),
    "trasera": (0.02, 0.5),
    "lateral_izquierdo": (0.5, 0.0),
    "lateral_derecho": (0.5, 1.0),
    "tres_cuartos_delantero_izquierdo": (0.85, 0.1),
    "tres_cuartos_delantero_derecho": (0.85, 0.9),
    "tres_cuartos_trasero_izquierdo": (0.15, 0.1),
    "tres_cuartos_trasero_derecho": (0.15, 0.9),
    "desconocida": (0.5, 0.5),
}

_RUEDAS_DELANTE, _RUEDAS_DETRAS = 0.78, 0.22


def _txt(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    return s.lower().replace("_", " ").replace("-", " ")


def _lado(pieza: str, zona: str) -> str:
    for texto in (pieza, zona):  # la pieza manda; si no lo dice, la zona
        if "izquierd" in texto:
            return "izquierdo"
        if "derech" in texto:
            return "derecho"
    return "centro"


def _mitad(pieza: str, zona: str) -> str | None:
    """¿Parte delantera o trasera? (para piezas genéricas como 'rueda')."""
    for texto in (pieza, zona):
        if "delanter" in texto or "frontal" in texto:
            return "delantera"
        if "traser" in texto or "posterior" in texto:
            return "trasera"
    return None


def calcular_posicion(zona: str, pieza: str) -> Posicion:
    p, z_txt = _txt(pieza), _txt(zona)
    lado = _lado(p, z_txt)
    zx, zy = _ZONAS.get(zona, (0.5, 0.5))

    for claves, x, z, tipo in _PIEZAS:
        if any(c in p for c in claves):
            if x is None:  # pieza genérica: delante o detrás según el texto o la zona
                mitad = _mitad(p, z_txt)
                if tipo == "extremo":
                    x = 0.98 if mitad == "delantera" else 0.02 if mitad == "trasera" else zx
                else:
                    x = _RUEDAS_DELANTE if mitad == "delantera" else \
                        _RUEDAS_DETRAS if mitad == "trasera" else zx
            if tipo == "lateral":
                y = 0.0 if lado == "izquierdo" else 1.0 if lado == "derecho" else zy
            elif tipo == "extremo":
                y = 0.25 if lado == "izquierdo" else 0.75 if lado == "derecho" else 0.5
            else:
                y = 0.5
            return Posicion(x=x, y=y, z=z, lado=lado)

    # pieza desconocida o vacía ("lateral", "carrocería"…): solo la zona
    return Posicion(x=zx, y=zy, z=0.45, lado=lado)
