"""Aspecto del coche para el modelo 3D: tipo de carrocería y color.

No hay ninguna API que diga la carrocería de cada matrícula, así que se deduce del modelo
con una tabla de los coches más habituales en España. Si no se reconoce: compacto.
"""
import re
from typing import Optional

LUXURY = {"bmw", "mercedes", "mercedes-benz", "audi", "porsche", "land rover", "range rover", "volvo", "lexus",
          "jaguar", "maserati", "tesla", "genesis", "ds", "alfa romeo", "cupra"}

VAN = ["kangoo", "berlingo", "partner", "caddy", "transit", "tourneo", "vito", "viano", "clase v", "v-class",
       "trafic", "expert", "jumpy", "doblo", "combo", "rifter", "sprinter", "ducato", "master", "crafter",
       "transporter", "multivan", "california", "proace", "nv200", "townstar", "citan", "jumper", "boxer",
       "movano", "vivaro", "talento", "scudo", "dokker", "express", "ludix", "zafira life", "spacetourer", "traveller"]

SUV = ["qashqai", "juke", "x-trail", "ariya", "tucson", "kona", "santa fe", "bayon", "ix35", "ioniq 5",
       "sportage", "sorento", "niro", "stonic", "xceed", "ev6", "3008", "2008", "5008", "4008", "captur", "kadjar",
       "austral", "arkana", "koleos", "symbioz", "arona", "ateca", "tarraco", "formentor", "terramar", "tiguan",
       "t-roc", "t-cross", "taigo", "touareg", "id.4", "id.5", "rav4", "c-hr", "yaris cross", "land cruiser", "bz4x",
       "cx-3", "cx-30", "cx-5", "cx-60", "kuga", "puma", "ecosport", "explorer", "mustang mach", "duster", "jogger",
       "bigster", "karoq", "kodiaq", "kamiq", "enyaq", "mokka", "crossland", "grandland", "frontera", "compass",
       "renegade", "avenger", "wrangler", "c3 aircross", "c5 aircross", "c4 x", "e-c4", "500x", "600", "tonale",
       "stelvio", "evoque", "velar", "discovery", "defender", "macan", "cayenne", "xc40", "xc60", "xc90", "ex30",
       "model y", "q2", "q3", "q4", "q5", "q7", "q8", "x1", "x2", "x3", "x4", "x5", "x6", "x7", "ix1", "ix3",
       "gla", "glb", "glc", "gle", "gls", "eqa", "eqb", "eqc", "ux", "nx", "rx", "vitara", "s-cross", "jimny",
       "outlander", "eclipse cross", "asx", "forester", "outback", "zs", "hs", "marvel", "atto 3", "seal u",
       "korando", "tivoli", "torres", "rexton", "sandero stepway", "e-pace", "f-pace", "levante", "grecale", "dr 5", "dr 6"]

SEDAN = ["a4", "a5", "a6", "a7", "a8", "serie 3", "serie 4", "serie 5", "serie 7", "3er", "5er", "i4", "i5",
         "clase c", "clase e", "clase s", "c-class", "e-class", "cla", "passat", "arteon", "octavia", "superb",
         "model 3", "model s", "508", "insignia", "mondeo", "avensis", "camry", "accord", "giulia", "s60", "s90",
         "toledo", "jetta", "civic sedan", "corolla sedan", "elantra", "ioniq 6", "seal", "mazda6", "mazda 6", "talisman",
         "c-elysee", "logan", "taycan", "panamera", "is", "es", "ls", "xe", "xf", "ghibli", "quattroporte", "ds 9"]

COLORS = {
    "blanco": "#eef2f5", "white": "#eef2f5", "blanc": "#eef2f5",
    "negro": "#20242a", "black": "#20242a",
    "gris": "#9aa3ad", "grey": "#9aa3ad", "gray": "#9aa3ad", "plata": "#c9d1d9", "silver": "#c9d1d9", "plateado": "#c9d1d9",
    "rojo": "#e0353b", "red": "#e0353b", "granate": "#8e2430", "burdeos": "#8e2430",
    "azul": "#2f6fe0", "blue": "#2f6fe0", "marino": "#1f3a7a",
    "verde": "#2fa860", "green": "#2fa860",
    "amarillo": "#f4c430", "yellow": "#f4c430",
    "naranja": "#f07c1e", "orange": "#f07c1e",
    "marron": "#7b5a3c", "marrón": "#7b5a3c", "brown": "#7b5a3c", "beige": "#d9c7a3",
}


def _has(model: str, keys) -> bool:
    return any(re.search(rf"(^|[^a-z0-9]){re.escape(k)}($|[^a-z0-9])", model) for k in keys)


def body_type(brand: Optional[str], model: Optional[str]) -> str:
    b = (brand or "").lower().strip()
    m = f"{(model or '').lower()} "
    lux = b in LUXURY
    if _has(m, VAN):
        return "van"
    if _has(m, SUV):
        return "suv-luxury" if lux else "suv"
    if _has(m, SEDAN):
        return "sedan-sports" if lux else "sedan"
    return "hatchback-sports"


def color_hex(color: Optional[str]) -> Optional[str]:
    c = (color or "").lower()
    for name, hexv in COLORS.items():
        if name in c:
            return hexv
    return None
