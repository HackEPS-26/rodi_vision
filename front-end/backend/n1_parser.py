"""Nivel 1: interpreta el texto del flanco de un neumático.

Ejemplo: "205/55 R16 91V DOT 4B2X 3423" ->
ancho 205 mm, perfil 55 %, radial, llanta 16", carga 615 kg, 240 km/h, semana 34 de 2023.

Versión inicial: cubre los formatos habituales de turismo. Se ampliará (LT, C, doble índice, DOT antiguos...).
"""
import re
from datetime import date
from typing import Optional

LOAD_INDEX_KG = {
    60: 250, 61: 257, 62: 265, 63: 272, 64: 280, 65: 290, 66: 300, 67: 307, 68: 315, 69: 325,
    70: 335, 71: 345, 72: 355, 73: 365, 74: 375, 75: 387, 76: 400, 77: 412, 78: 425, 79: 437,
    80: 450, 81: 462, 82: 475, 83: 487, 84: 500, 85: 515, 86: 530, 87: 545, 88: 560, 89: 580,
    90: 600, 91: 615, 92: 630, 93: 650, 94: 670, 95: 690, 96: 710, 97: 730, 98: 750, 99: 775,
    100: 800, 101: 825, 102: 850, 103: 875, 104: 900, 105: 925, 106: 950, 107: 975, 108: 1000,
    109: 1030, 110: 1060, 111: 1090, 112: 1120, 113: 1150, 114: 1180, 115: 1215, 116: 1250,
    117: 1285, 118: 1320, 119: 1360, 120: 1400, 121: 1450, 122: 1500, 123: 1550, 124: 1600,
    125: 1650, 126: 1700, 127: 1750, 128: 1800, 129: 1850, 130: 1900,
}

SPEED_KMH = {
    "J": 100, "K": 110, "L": 120, "M": 130, "N": 140, "P": 150, "Q": 160, "R": 170,
    "S": 180, "T": 190, "U": 200, "H": 210, "V": 240, "W": 270, "Y": 300,
}

SIZE_RE = re.compile(
    r"(?P<prefix>P|LT)?\s*(?P<width>\d{3})\s*/\s*(?P<aspect>\d{2})\s*"
    r"(?P<construction>ZR|R|D|B)\s*(?P<rim>\d{2})\s*(?P<commercial>C)?"
    r"(?:\s*(?P<load>\d{2,3})(?:\s*/\s*(?P<load2>\d{2,3}))?\s*\(?(?P<speed>[A-Z])\)?)?",
    re.IGNORECASE,
)
DOT_RE = re.compile(r"DOT[\sA-Z0-9]*?(?P<date>\d{4})\b", re.IGNORECASE)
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
    result = {"raw": raw, "valid": False, "errors": []}

    m = SIZE_RE.search(up)
    missing = []
    if not m:
        result["errors"].append("No se encuentra la medida (p. ej. 205/55 R16 91V). Haz una foto más clara del flanco.")
    else:
        width, aspect, rim = int(m["width"]), int(m["aspect"]), int(m["rim"])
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
            "load_kg": LOAD_INDEX_KG.get(load) if load is not None else None,
            "load_index_2": int(m["load2"]) if m["load2"] else None,
            "speed_symbol": speed,
            "speed_kmh": SPEED_KMH.get(speed) if speed is not None else None,
        })
        if width % 5 != 0 or not 125 <= width <= 355:
            result["errors"].append(f"Ancho improbable: {width}")
        if aspect % 5 != 0 or not 25 <= aspect <= 85:
            result["errors"].append(f"Perfil improbable: {aspect}")
        if not 10 <= rim <= 24:
            result["errors"].append(f"Llanta improbable: {rim}")
        if load is None:
            missing.append("índice de carga")
        elif load not in LOAD_INDEX_KG:
            result["errors"].append(f"Índice de carga desconocido: {load}")
        if speed is None:
            missing.append("símbolo de velocidad")
        elif speed not in SPEED_KMH:
            result["errors"].append(f"Símbolo de velocidad desconocido: {speed}")

    d = DOT_RE.search(up)
    if d:
        week, yy = int(d["date"][:2]), int(d["date"][2:])
        year = 2000 + yy
        if not 1 <= week <= 53:
            result["errors"].append(f"Semana DOT imposible: {week}")
        elif year > today.year:
            result["errors"].append(f"Año DOT en el futuro: {year}")
        else:
            age = today.year - year - (1 if today.isocalendar()[1] < week else 0)
            result.update({"dot_week": week, "dot_year": year, "age_years": max(age, 0)})
    elif m:
        missing.append("código DOT (fecha)")

    result["missing"] = missing
    result["flags"] = [name for name, pat in FLAGS.items() if re.search(pat, up)]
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
