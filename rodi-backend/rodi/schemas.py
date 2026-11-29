"""Esquema de salida del nivel 5. Compartir con la persona de la app.

Ajustar ZONAS y TIPOS a los nombres exactos que use Rodi en sus anotaciones.
"""
from typing import Literal, Optional
from pydantic import BaseModel, Field, field_validator

ZONAS = [
    "frontal", "lateral_derecho", "lateral_izquierdo", "trasera",
    "tres_cuartos_delantero_derecho", "tres_cuartos_delantero_izquierdo",
    "tres_cuartos_trasero_derecho", "tres_cuartos_trasero_izquierdo",
    "desconocida",
]
# picotazos, deterioro y falta_pieza: añadidos tras revisar las fichas de entrada de Rodi
# (pintura quemada por el sol, faros opacos, tapacubos o tapa del depósito que faltan…)
TIPOS = ["rayada", "golpe", "picotazos", "llanta_rascada", "deterioro", "falta_pieza", "otro"]

Zona = Literal[tuple(ZONAS)]  # type: ignore[valid-type]
Tipo = Literal[tuple(TIPOS)]  # type: ignore[valid-type]
# "confirmado": evidencia visual clara · "revision_humana": posible daño, que lo mire una persona (xji)
Estado = Literal["confirmado", "revision_humana"]


class DanoFrame(BaseModel):
    """Daño visto en un solo fotograma (salida del detector)."""
    tipo: Tipo
    pieza: str = ""                          # p. ej. "puerta trasera derecha"
    descripcion: str = ""                    # qué se ve, p. ej. "manchas negras de pintura saltada"
    caja: Optional[list[float]] = None       # [x1, y1, x2, y2] normalizada 0-1
    imagen: int = 1                          # en qué imagen de la consulta está la caja (1 = fotograma completo)
    confianza: float = Field(ge=0, le=1)
    estado: Estado = "confirmado"            # lo decide el propio detector (prompt "perito")
    motivo: Optional[str] = None             # qué se ve / por qué necesita revisión

    @field_validator("estado", mode="before")
    @classmethod
    def _normalizar_estado(cls, v):
        v = str(v or "confirmado").strip().lower().replace(" ", "_")
        return "confirmado" if v.startswith("confirm") else "revision_humana"

    @field_validator("caja", mode="before")
    @classmethod
    def _normalizar_caja(cls, v):
        """Los LLM mezclan escalas: 0-1, 0-1000 (Gemini) o píxeles. Todo a 0-1."""
        if not isinstance(v, (list, tuple)) or len(v) != 4:
            return None
        try:
            v = [float(x) for x in v]
        except (TypeError, ValueError):
            return None
        v = [x / 1000 if x > 1 else x for x in v]
        v = [min(1.0, max(0.0, x)) for x in v]
        x1, x2 = sorted((v[0], v[2]))
        y1, y2 = sorted((v[1], v[3]))
        # Una rayada fina da una caja casi sin ancho (o alto): se ensancha alrededor
        # de su centro en vez de perderla (si no, la foto sale sin círculo).
        minimo = 0.02
        if x2 - x1 < minimo:
            c = (x1 + x2) / 2
            x1, x2 = max(0.0, c - minimo / 2), min(1.0, c + minimo / 2)
        if y2 - y1 < minimo:
            c = (y1 + y2) / 2
            y1, y2 = max(0.0, c - minimo / 2), min(1.0, c + minimo / 2)
        return [x1, y1, x2, y2]

    @field_validator("confianza", mode="before")
    @classmethod
    def _normalizar_confianza(cls, v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return 0.0
        return v / 100 if v > 1 else v  # a veces devuelven 85 en vez de 0.85


class FrameAnalisis(BaseModel):
    vista: Zona = "desconocida"
    # Hacia dónde apunta el morro EN LA IMAGEN: izquierda | derecha | camara | fondo.
    # Con esto se calcula el lado del coche (los LLM confunden su izquierda con la de la imagen).
    morro: Optional[str] = None
    # Caja del COCHE PRINCIPAL en el fotograma [x1, y1, x2, y2] 0-1: los daños fuera de ella
    # (otro coche aparcado detrás, el suelo…) se descartan.
    coche: Optional[list[float]] = None
    color: Optional[str] = None               # color de la pintura, referencia para los daños
    matricula: Optional[str] = None           # leída en este fotograma, si se ve
    danos: list[DanoFrame] = []


class Verificacion(BaseModel):
    """Segunda opinión del LLM sobre un daño candidato."""
    probabilidad: float = 0.5                 # de que sea un daño real
    categoria: str = "dudoso"                 # dano | matricula | emblema | … | dudoso | sin_dano
    motivo: str = ""                          # qué ve el verificador en la zona

    @field_validator("probabilidad", mode="before")
    @classmethod
    def _conf(cls, v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return 0.5
        return min(1.0, max(0.0, v / 100 if v > 1 else v))


class Posicion(BaseModel):
    """Dónde pintar el daño sobre un coche genérico visto desde arriba (ver rodi/posicion.py).
    x: 0 trasera -> 1 morro · y: 0 lado izquierdo -> 1 lado derecho · z: 0 suelo -> 1 techo"""
    x: float
    y: float
    z: float
    lado: Literal["izquierdo", "derecho", "centro"]


class Dano(BaseModel):
    """Daño final de la ficha (ya agrupado entre fotogramas)."""
    id: int
    zona: Zona
    tipo: Tipo
    pieza: str = ""
    instante_s: float
    confianza: float
    apariciones: int                          # en cuántos fotogramas se vio
    foto: Optional[str] = None                # fotograma completo con el daño rodeado
    foto_detalle: Optional[str] = None        # zoom del daño (apoyo)
    posicion: Optional[Posicion] = None       # para el diagrama 2D / 3D
    # "confirmado": el verificador lo ve claro · "revisar": dudoso, que lo confirme el recepcionista
    estado: Estado = "confirmado"
    probabilidad: Optional[float] = None      # según el verificador (None si no se verificó)
    nota: str = ""                            # qué ve el verificador en la zona
    motivo: Optional[str] = None              # qué ve el detector y, si es revisión humana, por qué duda
    origen: Literal["fotograma", "estado_general"] = "fotograma"  # estado_general: visto con las fotos clave juntas


class FichaEntrada(BaseModel):
    matricula: str = "SIN_MATRICULA"
    matricula_origen: Literal["video", "manual", "ninguna"] = "ninguna"
    matricula_lecturas: int = 0               # fotogramas que leyeron esa matrícula
    color: Optional[str] = None               # color del coche (el más votado entre fotogramas)
    fecha: str = ""                           # AAAAMMDD-HHMMSS del análisis
    video: str
    duracion_s: float
    frames_analizados: int
    zonas_cubiertas: list[Zona]
    zonas_sin_cobertura: list[Zona]
    danos: list[Dano]
    diagrama: Optional[str] = None            # SVG del coche con los daños numerados
    # El fotograma más nítido de cada vista del coche (zona -> ruta de la foto), como en la ficha de Rodi
    fotos_clave: dict[str, str] = {}
