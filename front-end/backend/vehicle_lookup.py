"""Datos del vehículo a partir de la matrícula (APIs externas).

Proveedores (se usa el primero que tenga clave en backend/.env):
- MyCarPlate  -> MYCARPLATE_API_KEY   (gratis: 100 consultas/mes)  https://mycarplate.online/api
- RegCheck    -> REGCHECK_USERNAME    (gratis: 10 créditos; matrícula de prueba 5428GXS)  https://www.regcheck.org.uk

Devuelve siempre el mismo formato:
{"provider": "...", "brand": "...", "model": "...", "year": 2019, "fuel": "...", "color": "...", "engine": "...", "vin": "..."}
"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

TIMEOUT = 10


def _load_env() -> None:
    """Lee backend/.env (KEY=valor) sin dependencias externas."""
    env = Path(__file__).parent / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env()


class PlateNotFound(LookupError):
    """Respuesta definitiva del proveedor: matrícula inválida o desconocida. Se guarda en caché."""


class _Rejected(Exception):
    pass


def _get(url: str, headers: Optional[dict] = None) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "rodi-vision/0.1", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as res:
            return res.read()
    except urllib.error.HTTPError as e:
        # Mostrar el mensaje del proveedor (p. ej. "Plate ... does not match the expected format")
        try:
            msg = json.loads(e.read()).get("error")
        except Exception:
            msg = None
        if e.code in (400, 404, 422):  # matrícula inválida o no encontrada: respuesta definitiva
            raise _Rejected(msg or f"HTTP {e.code}") from None
        raise RuntimeError(msg or f"HTTP {e.code}") from None  # clave, cuota, servidor caído: reintentable


BRAND_NAMES = {"bmw": "BMW", "mg": "MG", "ds": "DS", "seat": "SEAT", "cupra": "CUPRA", "byd": "BYD", "kgm": "KGM",
               "mercedes-benz": "Mercedes-Benz", "land rover": "Land Rover", "alfa romeo": "Alfa Romeo", "vw": "Volkswagen"}


FUEL_NAMES = {"petrol": "Gasolina", "gasoline": "Gasolina", "diesel": "Diésel", "electric": "Eléctrico",
              "hybrid": "Híbrido", "plug-in hybrid": "Híbrido enchufable", "lpg": "GLP", "cng": "GNC", "hydrogen": "Hidrógeno"}


def fuel_name(v):
    return FUEL_NAMES.get((v or "").strip().lower(), v)


def brand_name(v):
    return BRAND_NAMES.get((v or "").strip().lower(), v)


def _clean(v):
    if isinstance(v, dict):  # RegCheck usa {"CurrentTextValue": "..."}
        v = v.get("CurrentTextValue") or v.get("CurrentValue")
    if v in (None, "", "N/A", "null"):
        return None
    return v.strip().title() if isinstance(v, str) else v


def _year(v) -> Optional[int]:
    m = re.search(r"(19|20)\d{2}", str(v or ""))
    return int(m.group()) if m else None


def lookup_mycarplate(plate: str, key: str) -> Optional[dict]:
    q = urllib.parse.urlencode({"plate": plate, "country": "ES"})
    data = json.loads(_get(f"https://mycarplate.online/api/v1/vehicle?{q}", {"X-API-Key": key}))
    if not data.get("success") or not data.get("data"):
        return None
    d = data["data"]
    engine = " · ".join(x for x in (
        f"{d['engineSize']} cc" if d.get("engineSize") else None,
        f"{d['horsePower']} CV" if d.get("horsePower") else None,
    ) if x)
    return {
        "provider": "MyCarPlate",
        "brand": brand_name(_clean(d.get("make"))),
        "model": _clean(d.get("model")),
        "year": _year(d.get("year")),
        "fuel": fuel_name(_clean(d.get("fuelType"))),
        "color": _clean(d.get("color")),
        "engine": engine or None,
        "env_label": d.get("envLabelCode"),  # etiqueta ambiental DGT: 0, ECO, C, B
        "vin": d.get("vin"),
        # Ayudan a saber la carrocería y la generación (para elegir el modelo 3D)
        "doors": d.get("doors"),
        "versions": (d.get("versionOptions") or [])[:6],
    }


def lookup_regcheck(plate: str, username: str) -> Optional[dict]:
    q = urllib.parse.urlencode({"RegistrationNumber": plate, "username": username})
    xml = _get(f"https://www.regcheck.org.uk/api/reg.asmx/CheckSpain?{q}").decode("utf-8", "replace")
    m = re.search(r"<vehicleJson>(.*?)</vehicleJson>", xml, re.S)
    if not m:
        return None
    raw = m.group(1).replace("&quot;", '"').replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    d = json.loads(raw)
    return {
        "provider": "RegCheck",
        "brand": brand_name(_clean(d.get("MakeDescription") or d.get("CarMake"))),
        "model": _clean(d.get("ModelDescription") or d.get("CarModel")),
        "year": _year(d.get("RegistrationYear") or d.get("RegistrationDate")),
        "fuel": fuel_name(_clean(d.get("Fuel") or d.get("FuelType"))),
        "color": _clean(d.get("Colour") or d.get("Color")),
        "engine": _clean(d.get("EngineSize")),
        "vin": d.get("VechileIdentificationNumber") or d.get("VehicleIdentificationNumber") or d.get("VIN"),
    }


def available_provider() -> Optional[str]:
    if os.environ.get("MYCARPLATE_API_KEY"):
        return "MyCarPlate"
    if os.environ.get("REGCHECK_USERNAME"):
        return "RegCheck"
    return None


def lookup_plate(plate: str) -> dict:
    """Consulta los proveedores configurados. Lanza LookupError con un mensaje claro si no se puede."""
    errors, definitive = [], True
    providers = []
    if os.environ.get("MYCARPLATE_API_KEY"):
        providers.append(("MyCarPlate", lambda: lookup_mycarplate(plate, os.environ["MYCARPLATE_API_KEY"])))
    if os.environ.get("REGCHECK_USERNAME"):
        providers.append(("RegCheck", lambda: lookup_regcheck(plate, os.environ["REGCHECK_USERNAME"])))
    if not providers:
        raise LookupError("No hay ninguna API de matrículas configurada (MYCARPLATE_API_KEY o REGCHECK_USERNAME en backend/.env)")
    for name, fn in providers:
        try:
            r = fn()
            if r and (r["brand"] or r["model"]):
                return r
            errors.append(f"{name} no conoce esta matrícula")
        except _Rejected as e:
            errors.append(f"{name}: {e}")
        except Exception as e:  # red, cuota agotada, clave inválida: no es definitivo
            errors.append(f"{name}: {e}")
            definitive = False
    raise (PlateNotFound if definitive else LookupError)(". ".join(errors))
