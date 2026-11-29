# Rodi Vision

Revisión de entrada de vehículos en el taller con el móvil: neumáticos, desgaste y carrocería.
Reto **Rodi Motor Services** · HackEPS 2026.

El mecánico abre la app, escanea la matrícula y recorre el coche:

1. **Medidas del neumático:** foto del flanco; la IA lee la medida, el DOT y la marca.
2. **Desgaste:** foto de la banda de cada rueda, de cerca y de frente al dibujo, con una moneda de 1 € en el surco o junto al testigo de desgaste.
3. **Vuelta de 360°:** un vídeo dando la vuelta al coche; se detectan los daños de la carrocería.

Con todo eso se genera el **informe para el cliente** (semáforo por rueda, recomendaciones, daños con foto, QR) y el taller lo gestiona desde su **web**.

## Estructura del repositorio

| Carpeta | Qué hay | Detalle |
|---|---|---|
| [`front-end/`](front-end/README.md) | App móvil (React + Capacitor, iOS y Android), servidor (FastAPI + SQLite), web del taller, informe del cliente y visor 3D del coche | [README](front-end/README.md) |
| [`rodi-backend/`](rodi-backend/README.md) | Motor de detección de daños en el vídeo de 360° (N5). El servidor de `front-end/` lo usa directamente | [README](rodi-backend/README.md) |

## Puesta en marcha rápida

```bash
# 1. Servidor (desde front-end/backend)
cd front-end/backend
pip install -r requirements.txt
cp .env.example .env        # y rellenad las claves (ver abajo)
python3 -m uvicorn main:app --host 0.0.0.0 --port 8000 --reload
# Web del taller: http://localhost:8000/admin/

# 2. App (desde front-end/mobile)
cd front-end/mobile
npm install
npm run dev                 # navegador: http://localhost:5173
```

Para compilar la app a iOS/Android, el túnel HTTPS y la API completa: [`front-end/README.md`](front-end/README.md).

## Script de corrección (niveles 1, 2 y 3)

```bash
cd front-end/backend
./corregir.sh /ruta/a/datos_rodi      # n1.txt, n2/ y n3/ dentro → un JSON por elemento en resultados_*/
```
Detalle (formatos de entrada y salida, tiempos, qué comprobar antes): [`front-end/README.md` → Script de corrección](front-end/README.md#script-de-corrección-n1-n2-y-n3).

## Claves y datos

- Las claves (matrículas, Gemini, Sketchfab) van en `front-end/backend/.env`. **Nunca se suben a git**: se pasan en privado dentro del equipo. Plantilla: `front-end/backend/.env.example`.
- Los vídeos y fotos de Rodi **no se pueden publicar**: van en `data/` (fuera de git).
