"""Nivel 4: informe para el cliente.

A partir de los datos de las 4 ruedas (código del flanco + mm por zona) genera:
- estado de cada rueda (semáforo de Rodi),
- diagnóstico por patrón de desgaste (alineación / presión),
- avisos de antigüedad (DOT),
- recomendaciones por eje y una recomendación principal en una frase.
"""
from typing import Optional

from n1_parser import tread_status

POSITIONS = {
    "front_left": "Delantera izquierda",
    "front_right": "Delantera derecha",
    "rear_left": "Trasera izquierda",
    "rear_right": "Trasera derecha",
}
AXLES = {
    "front": {"label": "delantero", "tyres": ("front_left", "front_right")},
    "rear": {"label": "trasero", "tyres": ("rear_left", "rear_right")},
}
STATUS_LABEL = {"ok": "Correcto", "plan": "Planificar", "change": "Cambiar", "illegal": "Ilegal"}
SEVERITY = {None: 0, "ok": 1, "plan": 2, "change": 3, "illegal": 4}

# Umbrales del diagnóstico (mm). Ajustables con la gente de Rodi.
EDGE_WEAR_DIFF = 0.5      # diferencia notable entre zonas -> alineación / dirección
PRESSURE_DIFF = 0.5       # centro vs bordes -> presión
# Con una medida aproximada (estimación de la IA, de 0,5 en 0,5 mm y con más error que eso) un umbral de
# 0,5 mm da avisos falsos: en la prueba con 8 ruedas de desgaste uniforme, 6 salían con «dirección
# desajustada» o «presión». Con la IA se exige 1 mm; con pie de rey, testigo o LiDAR, 0,5 mm.
IMPRECISE_DIFF = 1.0
PRECISE_SOURCES = {"manual", "testigo", "lidar"}
SIDE_DIFF_WARN = 1.5      # diferencia izquierda/derecha en el mismo eje
AGE_REVIEW = 6            # años: revisar
AGE_REPLACE = 10          # años: cambiar aunque tenga dibujo
LEGAL_MIN_MM = 1.6        # límite legal (mm)
KM_PER_MM = 6000          # estimación orientativa (~38.000 km entre 8,0 mm y 1,6 mm)


def mm_es(v: float) -> str:
    """2.2 -> '2,2' (formato español)."""
    return f"{v:.1f}".replace(".", ",")


def estimated_km_left(min_mm: Optional[float]) -> Optional[int]:
    """Traduce la profundidad mínima (mm) a km orientativos restantes hasta el mínimo legal (1,6 mm)."""
    if min_mm is None:
        return None
    usable = max(0.0, float(min_mm) - LEGAL_MIN_MM)
    return int(round((usable * KM_PER_MM) / 500.0) * 500)


def wear_pattern(mm: dict, source: Optional[str] = None) -> Optional[dict]:
    """Diagnóstico a partir de interior / centro / exterior. Necesita las 3 zonas.
    source: de dónde sale la medida (tread_source); si no es precisa, se exige más diferencia."""
    if not all(mm.get(z) is not None for z in ("inner", "center", "outer")):
        return None
    precise = source in PRECISE_SOURCES
    EDGE_WEAR_DIFF = globals()["EDGE_WEAR_DIFF"] if precise else max(globals()["EDGE_WEAR_DIFF"], IMPRECISE_DIFF)
    PRESSURE_DIFF = globals()["PRESSURE_DIFF"] if precise else max(globals()["PRESSURE_DIFF"], IMPRECISE_DIFF)
    i, c, o = mm["inner"], mm["center"], mm["outer"]
    if o - i >= EDGE_WEAR_DIFF and i <= c:
        return {"code": "inner_wear", "title": "Desgaste desproporcionado en el interior",
                "advice": "La dirección/alineación del vehículo puede estar desajustada (caída o convergencia)."}
    if i - o >= EDGE_WEAR_DIFF and o <= c:
        return {"code": "outer_wear", "title": "Desgaste desproporcionado en el exterior",
                "advice": "La dirección/alineación del vehículo puede estar desajustada (caída o convergencia)."}
    if min(i, o) - c >= PRESSURE_DIFF:
        return {"code": "center_wear", "title": "Más desgaste en el centro",
                "advice": "Suele indicar presión demasiado alta. Revisar la presión de inflado."}
    if c - max(i, o) >= PRESSURE_DIFF:
        return {"code": "edges_wear", "title": "Más desgaste en los dos bordes",
                "advice": "Suele indicar presión demasiado baja. Revisar la presión de inflado."}
    if max(i, c, o) - min(i, c, o) >= EDGE_WEAR_DIFF:
        return {"code": "uneven_wear", "title": "Desgaste irregular entre zonas",
                "advice": "Diferencia notable entre interior, centro y exterior: revisar la dirección/alineación y las presiones."}
    return {"code": "even", "title": "Desgaste uniforme", "advice": None}


def tyre_report(position: str, tyre: dict) -> dict:
    mm = {k: v for k, v in (tyre.get("tread_mm") or {}).items() if v is not None}
    sw = tyre.get("sidewall") or {}
    min_mm = min(mm.values()) if mm else None
    status = tread_status(min_mm)
    findings = []

    if status == "illegal":
        findings.append({"level": "illegal", "text": f"Dibujo por debajo del mínimo legal (1,6 mm): {mm_es(min_mm)} mm."})
    elif status == "change":
        findings.append({"level": "change", "text": f"Queda poco dibujo ({mm_es(min_mm)} mm). Recomendamos cambiarlo."})
    elif status == "plan":
        findings.append({"level": "plan", "text": f"{mm_es(min_mm)} mm: planificar el cambio en los próximos meses."})

    pattern = wear_pattern(mm, tyre.get("tread_source"))
    if pattern and pattern["advice"]:
        findings.append({"level": "plan", "text": f"{pattern['title']}. {pattern['advice']}"})

    age = sw.get("age_years")
    if age is not None:
        if age >= AGE_REPLACE:
            findings.append({"level": "change", "text": f"Tiene {age} años. A partir de {AGE_REPLACE} años se recomienda cambiarlo aunque tenga dibujo."})
            status = max(status, "change", key=lambda s: SEVERITY[s])
        elif age >= AGE_REVIEW:
            findings.append({"level": "plan", "text": f"Tiene {age} años: la goma pierde agarre con el tiempo. Revisar grietas en el flanco."})

    return {
        "position": position,
        "label": POSITIONS[position],
        "measured": bool(mm),
        "photo": bool(tyre.get("tread_photo")),
        "tread_mm": mm,
        "min_mm": min_mm,
        "estimated_km": estimated_km_left(min_mm),
        "status": status,
        "status_label": STATUS_LABEL.get(status, "Profundidad pendiente"),
        "pattern": pattern,
        "size": f"{sw['width_mm']}/{sw['aspect_pct']} R{sw['rim_in']}" if sw.get("width_mm") else None,
        "size_full": (f"{sw['width_mm']}/{sw['aspect_pct']} R{sw['rim_in']} {sw.get('load_index') or ''}{sw.get('speed_symbol') or ''}".strip()
                      if sw.get("width_mm") else None),
        "brand": sw.get("brand"),
        "tyre_model": sw.get("tyre_model"),
        "tyre_name": " ".join(x for x in (sw.get("brand"), sw.get("tyre_model")) if x) or None,
        "load_index": sw.get("load_index"),
        "speed_symbol": sw.get("speed_symbol"),
        "age_years": age,
        "dot": f"semana {sw['dot_week']} de {sw['dot_year']}" if sw.get("dot_year") else None,
        "findings": findings,
    }


def axle_report(key: str, tyres: dict) -> dict:
    axle = AXLES[key]
    left, right = (tyres[p] for p in axle["tyres"])
    worst = max((left["status"], right["status"]), key=lambda s: SEVERITY[s])
    notes = []

    if left["min_mm"] is not None and right["min_mm"] is not None:
        diff = abs(left["min_mm"] - right["min_mm"])
        if diff >= SIDE_DIFF_WARN:
            notes.append(f"Hay {mm_es(diff)} mm de diferencia entre la rueda izquierda y la derecha.")
    if left["size"] and right["size"] and left["size"] != right["size"]:
        notes.append(f"Las medidas no coinciden ({left['size']} y {right['size']}). En un mismo eje deben ser iguales.")
    # Mismo eje: misma marca y modelo (si no, agarre y desgaste distintos a cada lado)
    if left["brand"] and right["brand"] and left["brand"].lower() != right["brand"].lower():
        notes.append(f"Marcas distintas en el mismo eje ({left['brand']} y {right['brand']}): se recomienda montar la misma.")
    elif left["tyre_model"] and right["tyre_model"] and left["tyre_model"].lower() != right["tyre_model"].lower():
        notes.append(f"Modelos distintos en el mismo eje ({left['tyre_model']} y {right['tyre_model']}).")
    for field, name in (("load_index", "índice de carga"), ("speed_symbol", "código de velocidad")):
        if left[field] and right[field] and left[field] != right[field]:
            notes.append(f"El {name} no coincide entre izquierda y derecha ({left[field]} y {right[field]}).")

    if worst in ("illegal", "change"):
        action = f"Cambiar los dos neumáticos del eje {axle['label']}"
    elif worst == "plan":
        action = f"Planificar el cambio del eje {axle['label']}"
    else:
        action = None
    return {"key": key, "label": f"Eje {axle['label']}", "status": worst, "action": action, "notes": notes}


def build_report(inspection: dict) -> dict:
    raw = inspection.get("tyres") or {}
    tyres = {p: tyre_report(p, raw.get(p) or {}) for p in POSITIONS}
    axles = [axle_report(k, tyres) for k in AXLES]
    measured = sum(1 for t in tyres.values() if t["measured"])
    worst = max((t["status"] for t in tyres.values()), key=lambda s: SEVERITY[s])

    actions = [a["action"] for a in axles if a["action"]]
    alignment = sorted({t["label"].lower() for t in tyres.values()
                        if t["pattern"] and t["pattern"]["code"] in ("inner_wear", "outer_wear", "uneven_wear")})
    pressure = any(t["pattern"] and t["pattern"]["code"] in ("center_wear", "edges_wear") for t in tyres.values())

    if measured == 0:
        headline = "Profundidad del dibujo pendiente de medir"
    elif worst == "illegal":
        bad = [t["label"].lower() for t in tyres.values() if t["status"] == "illegal"]
        headline = f"No circular: {', '.join(bad)} por debajo del mínimo legal"
    elif all(a["status"] in ("change", "illegal") for a in axles):
        headline = "Recomendación: cambiar los 4 neumáticos"
    elif actions:
        headline = "Recomendación: " + " y ".join(a[0].lower() + a[1:] for a in actions)
    elif measured < 4:
        headline = "Las ruedas medidas están en buen estado"
    else:
        headline = "Neumáticos en buen estado"

    extra = []
    # Neumáticos montados: "Bridgestone Turanza T005 · 205/55 R16 91W" (uno por combinación distinta)
    combos = []
    for t in tyres.values():
        label = " · ".join(x for x in (t.get("tyre_name"), t.get("size_full")) if x)
        if label and label not in combos:
            combos.append(label)
    if combos:
        extra.append(("Neumáticos: " if len(combos) == 1 else "Neumáticos (distintos): ") + " | ".join(combos))
    if alignment:
        extra.append("Posible problema de dirección/alineación: desgaste irregular en " + ", ".join(alignment) + ".")
    if pressure:
        extra.append("Revisar las presiones de inflado.")
    if 0 < measured < 4:
        extra.append(f"Solo se ha{'' if measured == 1 else 'n'} medido la profundidad de {measured} de 4 ruedas.")
    # N5: daños de carrocería vistos en el vídeo de 360° (los descartados por el mecánico no cuentan)
    damages = [d for d in inspection.get("damages") or [] if d.get("status") != "dismissed"]
    if damages:
        review = sum(1 for d in damages if d.get("status") == "review")
        extra.append(f"Carrocería: {len(damages)} daño{'s' if len(damages) != 1 else ''} a la entrada"
                     + (f" ({review} por confirmar)" if review else "") + ".")

    kms = [t["estimated_km"] for t in tyres.values() if t["estimated_km"] is not None]
    return {
        "inspection_id": inspection["id"],
        "plate": inspection["plate"],
        "date": inspection["created_at"],
        "status": worst,
        "status_label": STATUS_LABEL.get(worst, "Profundidad pendiente"),
        "headline": headline,
        "extra": extra,
        "axles": axles,
        "tyres": tyres,
        "measured": measured,
        "min_estimated_km": min(kms) if kms else None,
    }
