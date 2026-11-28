"""Nivel 1: interpreta el texto del flanco de un neumático.

Ejemplo: "205/55 R16 91V DOT 4B2X 3423" ->
ancho 205 mm, perfil 55 %, radial, llanta 16", carga 615 kg, 240 km/h, semana 34 de 2023.

Versión inicial: cubre los formatos habituales de turismo. Se ampliará (LT, C, doble índice, DOT antiguos...).
"""
import re
from datetime import date
from typing import Optional

LOAD_INDEX_KG = {
    50: 190, 51: 195, 52: 200, 53: 206, 54: 212, 55: 218, 56: 224, 57: 230, 58: 236, 59: 243,
    60: 250, 61: 257, 62: 265, 63: 272, 64: 280, 65: 290, 66: 300, 67: 307, 68: 315, 69: 325,
    70: 335, 71: 345, 72: 355, 73: 365, 74: 375, 75: 387, 76: 400, 77: 412, 78: 425, 79: 437,
    80: 450, 81: 462, 82: 475, 83: 487, 84: 500, 85: 515, 86: 530, 87: 545, 88: 560, 89: 580,
    90: 600, 91: 615, 92: 630, 93: 650, 94: 670, 95: 690, 96: 710, 97: 730, 98: 750, 99: 775,
    100: 800, 101: 825, 102: 850, 103: 875, 104: 900, 105: 925, 106: 950, 107: 975, 108: 1000,
    109: 1030, 110: 1060, 111: 1090, 112: 1120, 113: 1150, 114: 1180, 115: 1215, 116: 1250,
    117: 1285, 118: 1320, 119: 1360, 120: 1400, 121: 1450, 122: 1500, 123: 1550, 124: 1600,
    125: 1650, 126: 1700, 127: 1750, 128: 1800, 129: 1850, 130: 1900,
    # Furgonetas y camiones
    131: 1950, 132: 2000, 133: 2060, 134: 2120, 135: 2180, 136: 2240, 137: 2300, 138: 2360, 139: 2430,
    140: 2500, 141: 2575, 142: 2650, 143: 2725, 144: 2800, 145: 2900, 146: 3000, 147: 3075, 148: 3150,
    149: 3250, 150: 3350, 151: 3450, 152: 3550, 153: 3650, 154: 3750, 155: 3875, 156: 4000, 157: 4125,
    158: 4250, 159: 4375, 160: 4500,
}

SPEED_KMH = {
    "B": 50, "C": 60, "D": 65, "E": 70, "F": 80, "G": 90,
    "J": 100, "K": 110, "L": 120, "M": 130, "N": 140, "P": 150, "Q": 160, "R": 170,
    "S": 180, "T": 190, "U": 200, "H": 210, "V": 240, "W": 270, "Y": 300,
}

SIZE_RE = re.compile(
    r"(?P<prefix>P|LT)?\s*(?P<width>\d{3})\s*[/\s]\s*(?P<aspect>\d{2})\s*"  # 205/55 o 205 55
    r"(?P<construction>ZR|R|D|B)\s*(?P<rim>\d{2}(?:[.,]5)?)\s*(?P<commercial>C)?"   # R16, ZR17, R22.5, R16C
    r"(?:\s*\(?\s*(?P<load>\d{2,3})(?:\s*/\s*(?P<load2>\d{2,3}))?\s*(?P<speed>[A-Z])\s*\)?)?",  # 91V, (94Y), 121/118S
    re.IGNORECASE,
)
# Fecha DOT: 4 cifras (semana+año, desde 2000) o 3 cifras (semana+último dígito del año, antes de 2000)
DOT_RE = re.compile(r"DOT[\sA-Z0-9]*?(?<!\d)(?P<date>\d{4}|\d{3})(?!\d)", re.IGNORECASE)
# Fabricantes habituales en Europa (para reconocer la marca en el texto del flanco)
BRANDS = ["Michelin", "Bridgestone", "Continental", "Goodyear", "Pirelli", "Dunlop", "Hankook", "Kumho", "Nexen",
          "Toyo", "Yokohama", "Falken", "Firestone", "BFGoodrich", "Uniroyal", "Nokian", "Vredestein", "Cooper",
          "General", "Barum", "Semperit", "Kleber", "Fulda", "Sava", "Kormoran", "Matador", "Laufenn", "Giti",
          "Nankang", "Linglong", "Triangle", "Sailun", "Westlake", "Goodride", "Maxxis", "Avon", "GT Radial",
          "Debica", "Tigar", "Riken", "Petlas", "Lassa", "Starmaxx", "Imperial", "Minerva", "Tracmax", "Rotalla"]

FLAGS = {
    "XL": r"\bXL\b|REINFORCED",
    "RF": r"\bRF\b|RUN\s*FLAT|RUNFLAT|\bRFT\b",
    "M+S": r"M\s*\+\s*S|\bM/S\b|\bMS\b",
    "3PMSF": r"3PMSF",
}


def parse_tyre_code(text: str, today: Optional[date] = None) -> dict:
    today = today or date.today()
    raw = (text or "").strip()
    up = raw.upper()
    result = {"raw": raw, "valid": False, "errors": [], "warnings": []}

    m = SIZE_RE.search(up)
    if not m:
        result["errors"].append("No se encuentra la medida (p. ej. 205/55 R16 91V)")
    else:
        width, aspect = int(m["width"]), int(m["aspect"])
        rim = float(m["rim"].replace(",", "."))
        rim = int(rim) if rim.is_integer() else rim
        load = int(m["load"]) if m["load"] else None
        speed = m["speed"].upper() if m["speed"] else None
        construction = m["construction"].upper()
        result.update({
            "prefix": (m["prefix"] or "").upper() or None,
            "width_mm": width,
            "aspect_pct": aspect,
            "construction": "R" if construction == "ZR" else construction,
            "zr": construction == "ZR",
            "rim_in": rim,
            "commercial": bool(m["commercial"]),
            "load_index": load,
            "load_kg": LOAD_INDEX_KG.get(load) if load else None,
            "load_index_2": int(m["load2"]) if m["load2"] else None,
            "load_kg_2": LOAD_INDEX_KG.get(int(m["load2"])) if m["load2"] else None,
            "speed_symbol": speed,
            "speed_kmh": SPEED_KMH.get(speed) if speed else None,
            "speed_above": construction == "ZR" and speed == "Y" and "(" in up,  # (Y) en ZR: más de 300 km/h
        })
        if load is None:
            result["warnings"].append("No aparecen el índice de carga ni el código de velocidad")
        if width % 5 != 0 or not 125 <= width <= 355:
            result["errors"].append(f"Ancho improbable: {width}")
        if aspect % 5 != 0 or not 25 <= aspect <= 85:
            result["errors"].append(f"Perfil improbable: {aspect}")
        if not 10 <= rim <= 24:
            result["errors"].append(f"Llanta improbable: {rim}")
        if load is not None and load not in LOAD_INDEX_KG:
            result["errors"].append(f"Índice de carga desconocido: {load}")
        if speed is not None and speed not in SPEED_KMH:
            result["errors"].append(f"Símbolo de velocidad desconocido: {speed}")

    d = DOT_RE.search(up)
    if d:
        code = d["date"]
        week = int(code[:2])
        if len(code) == 4:
            year = 2000 + int(code[2:])
        else:  # antes del 2000: 3 cifras, el año solo indica la última cifra (década ambigua)
            year = 1990 + int(code[2])
            result["warnings"].append("DOT anterior al año 2000: la década es ambigua (se asume 199x)")
        this_week = today.isocalendar()[1]
        if not 1 <= week <= 53:
            result["errors"].append(f"Semana DOT imposible: {week}")
        elif year > today.year or (year == today.year and week > this_week):
            result["errors"].append(f"Fecha DOT en el futuro: semana {week} de {year}")
        else:
            age = today.year - year - (1 if this_week < week else 0)
            result.update({"dot_code": code, "dot_week": week, "dot_year": year, "age_years": max(age, 0)})

    result["flags"] = [name for name, pat in FLAGS.items() if re.search(pat, up)]
    result["brand"] = next((b for b in BRANDS if re.search(rf"\b{re.escape(b.upper())}\b", up)), None)
    # Código DOT completo (TIN): "DOT" + fábrica + tamaño/fabricante + fecha. La fábrica son los 2 primeros caracteres.
    tin = re.search(r"DOT\s*([A-Z0-9]{2})([A-Z0-9 ]{0,14}?)\s*(?<!\d)(\d{3,4})(?!\d)", up)
    if tin:
        result["dot_full"] = " ".join(f"DOT {tin.group(1)}{tin.group(2)} {tin.group(3)}".split())
        result["dot_plant"] = tin.group(1)
    result["valid"] = m is not None and not result["errors"]
    return result


def tread_status(mm: Optional[float]) -> Optional[str]:
    """Semáforo de Rodi: <1,6 ilegal · 1,6-3 cambiar · 3-4 planificar · >4 correcto."""
    if mm is None:
        return None
    if mm < 1.6:
        return "illegal"
    if mm < 3:
        return "change"
    if mm < 4:
        return "plan"
    return "ok"


if __name__ == "__main__":
    import json
    print(json.dumps(parse_tyre_code("205/55 R16 91V DOT 4B2X 3423", date(2026, 11, 28)), indent=2, ensure_ascii=False))
