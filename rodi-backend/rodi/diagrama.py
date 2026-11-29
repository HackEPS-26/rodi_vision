"""Diagrama SVG del coche visto desde arriba con los daños numerados
(como la "fitxa d'entrada" de la diapositiva 9 del reto).

Plan B para el frontend (basta un <img src=...>) y sirve tal cual para el
informe del cliente. El morro del coche está a la derecha.
"""
from html import escape

from .schemas import FichaEntrada

COLORES = {  # por tipo de daño
    "golpe": "#E53935",
    "rayada": "#FB8C00",
    "picotazos": "#F9A825",
    "llanta_rascada": "#8E24AA",
    "deterioro": "#6D4C41",
    "falta_pieza": "#1E88E5",
    "otro": "#546E7A",
}
NOMBRES = {"golpe": "Golpe", "rayada": "Rayada", "picotazos": "Picotazos", "llanta_rascada": "Llanta rascada",
           "deterioro": "Deterioro", "falta_pieza": "Falta pieza", "otro": "Otro"}

ANCHO = 540
# caja de la carrocería dentro del SVG
CX1, CY1, CX2, CY2 = 70, 70, 450, 230
R = 13  # radio de los marcadores


def _a_svg(x: float, y: float) -> tuple[float, float]:
    """Posición normalizada (0-1) -> píxeles del SVG."""
    return CX1 + x * (CX2 - CX1), CY1 + y * (CY2 - CY1)


def _separar(puntos: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Si dos daños caen en el mismo sitio, los separa para que se lean los números."""
    colocados: list[tuple[float, float]] = []
    paso = 2 * R + 3
    for x0, y0 in puntos:
        # en el morro o la trasera se separa en vertical; en el resto, en horizontal
        vertical = x0 <= CX1 + 30 or x0 >= CX2 - 30
        px, py = x0, y0
        for i in range(1, 16):
            if all((px - qx) ** 2 + (py - qy) ** 2 >= paso ** 2 for qx, qy in colocados):
                break
            d = paso * ((i + 1) // 2) * (1 if i % 2 else -1)  # +1, -1, +2, -2…
            px, py = (x0, y0 + d) if vertical else (x0 + d, y0)
        colocados.append((px, py))
    return colocados


def _coche() -> str:
    ruedas = ""
    for x in (0.22, 0.78):
        rx, _ = _a_svg(x, 0)
        for ry in (CY1 - 10, CY2 - 12):
            ruedas += f'<rect x="{rx - 28}" y="{ry}" width="56" height="22" rx="6" fill="#2b2b2b"/>'
    return f"""
  {ruedas}
  <rect x="{CX1}" y="{CY1}" width="{CX2 - CX1}" height="{CY2 - CY1}" rx="55"
        fill="#ffffff" stroke="#5f6368" stroke-width="3"/>
  <rect x="{_a_svg(0.27, 0)[0]}" y="{CY1 + 30}" width="{_a_svg(0.70, 0)[0] - _a_svg(0.27, 0)[0]}"
        height="{CY2 - CY1 - 60}" rx="18" fill="#f1f3f4" stroke="#9aa0a6" stroke-width="2"/>
  <text x="{CX2 + 18}" y="{(CY1 + CY2) / 2 + 5}" font-size="13" fill="#5f6368">delante ▶</text>
  <text x="{CX1 - 18}" y="{(CY1 + CY2) / 2 + 5}" font-size="13" fill="#5f6368"
        text-anchor="end">detrás</text>
  <text x="{(CX1 + CX2) / 2}" y="{CY1 - 22}" font-size="12" fill="#5f6368"
        text-anchor="middle">lado izquierdo</text>
  <text x="{(CX1 + CX2) / 2}" y="{CY2 + 32}" font-size="12" fill="#5f6368"
        text-anchor="middle">lado derecho</text>"""


def generar_svg(ficha: FichaEntrada) -> str:
    danos = [d for d in ficha.danos if d.posicion]
    puntos = _separar([_a_svg(d.posicion.x, d.posicion.y) for d in danos])

    marcadores = ""
    for d, (px, py) in zip(danos, puntos):
        color = COLORES.get(d.tipo, "#546E7A")
        if d.estado == "revision_humana":  # hueco y discontinuo: posible daño, a confirmar
            circulo = (f'<circle cx="{px:.0f}" cy="{py:.0f}" r="{R}" fill="#fff" stroke="{color}" '
                       f'stroke-width="3" stroke-dasharray="4 3"/>')
            color_num = color
        else:
            circulo = (f'<circle cx="{px:.0f}" cy="{py:.0f}" r="{R}" fill="{color}" '
                       f'stroke="#fff" stroke-width="2.5"/>')
            color_num = "#fff"
        marcadores += (
            f'<g><title>{escape(f"{d.id}. {NOMBRES.get(d.tipo, d.tipo)} · {d.pieza}")}</title>'
            f'{circulo}<text x="{px:.0f}" y="{py + 4.5:.0f}" font-size="13" font-weight="700" '
            f'fill="{color_num}" text-anchor="middle">{d.id}</text></g>'
        )

    # leyenda: una línea por daño
    y0 = CY2 + 70
    leyenda = ""
    for i, d in enumerate(ficha.danos):
        y = y0 + i * 22
        color = COLORES.get(d.tipo, "#546E7A")
        texto = f"{NOMBRES.get(d.tipo, d.tipo)} · {d.pieza or d.zona.replace('_', ' ')}"
        revisar = d.estado == "revision_humana"
        leyenda += (
            (f'<circle cx="{CX1 - 40}" cy="{y - 4}" r="9" fill="#fff" stroke="{color}" '
             f'stroke-width="2.5" stroke-dasharray="3 2"/>' if revisar else
             f'<circle cx="{CX1 - 40}" cy="{y - 4}" r="9" fill="{color}"/>')
            + f'<text x="{CX1 - 40}" y="{y}" font-size="11" font-weight="700" '
            f'fill="{color if revisar else "#fff"}" text-anchor="middle">{d.id}</text>'
            f'<text x="{CX1 - 22}" y="{y}" font-size="14" fill="#202124">{escape(texto)}'
            + ('<tspan fill="#80868b"> (revisión humana)</tspan>' if revisar else '') + '</text>'
        )
    if not ficha.danos:
        leyenda = (f'<text x="{ANCHO / 2}" y="{y0}" font-size="14" fill="#1e8e3e" '
                   f'text-anchor="middle">Sin daños detectados</text>')

    alto = y0 + max(1, len(ficha.danos)) * 22 + 10
    f = ficha.fecha
    fecha = f"{f[6:8]}/{f[4:6]}/{f[0:4]} {f[9:11]}:{f[11:13]}" if len(f) >= 13 else ""
    titulo = escape(f"{ficha.matricula}  ·  {fecha}  ·  {len(ficha.danos)} daño(s)")

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {ANCHO} {alto}" width="{ANCHO}" height="{alto}"
     font-family="system-ui, -apple-system, Segoe UI, Roboto, sans-serif">
  <rect width="100%" height="100%" fill="#ffffff"/>
  <text x="{ANCHO / 2}" y="26" font-size="16" font-weight="700" fill="#202124"
        text-anchor="middle">{titulo}</text>
  {_coche()}
  {marcadores}
  {leyenda}
</svg>
"""
