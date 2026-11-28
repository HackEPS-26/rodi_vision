"""Esquema de salida del nivel 5. Compartir con la persona de la app.

Ajustar ZONAS y TIPOS a los nombres exactos que use Rodi en sus anotaciones.
"""
from typing import Literal, Optional
from pydantic import BaseModel, Field

ZONAS = [
    "frontal", "lateral_derecho", "lateral_izquierdo", "trasera",
    "tres_cuartos_delantero_derecho", "tres_cuartos_delantero_izquierdo",
    "tres_cuartos_trasero_derecho", "tres_cuartos_trasero_izquierdo",
    "desconocida",
]
TIPOS = ["rayada", "golpe", "llanta_rascada", "otro"]

Zona = Literal[tuple(ZONAS)]  # type: ignore[valid-type]
Tipo = Literal[tuple(TIPOS)]  # type: ignore[valid-type]


class DanoFrame(BaseModel):
    """Daño visto en un solo fotograma (salida del detector)."""
    tipo: Tipo
    pieza: str = ""                          # p. ej. "puerta trasera derecha"
    caja: Optional[list[float]] = None       # [x1, y1, x2, y2] normalizada 0-1
    confianza: float = Field(ge=0, le=1)


class FrameAnalisis(BaseModel):
    vista: Zona = "desconocida"
    danos: list[DanoFrame] = []


class Dano(BaseModel):
    """Daño final de la ficha (ya agrupado entre fotogramas)."""
    id: int
    zona: Zona
    tipo: Tipo
    pieza: str = ""
    instante_s: float
    confianza: float
    apariciones: int                          # en cuántos fotogramas se vio
    foto: Optional[str] = None                # ruta del recorte


class FichaEntrada(BaseModel):
    video: str
    duracion_s: float
    frames_analizados: int
    zonas_cubiertas: list[Zona]
    zonas_sin_cobertura: list[Zona]
    danos: list[Dano]
