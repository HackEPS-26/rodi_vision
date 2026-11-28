# Rodi Vision

App para la revisión de entrada de vehículos en el taller (reto Rodi Motor Services, HackEPS 2026).

- **`mobile/`**: app móvil (React + Vite + Capacitor). Funciona en el navegador y se compila a iOS y Android.
- **`backend/`**: API (FastAPI + SQLite). Recibe las inspecciones, guarda fotos y vídeos y sirve la web admin.
- **`admin/`**: web admin. Lista las inspecciones y muestra fotos, datos de cada rueda, vídeo e informe. Se actualiza sola cada 4 s.
- **`report/`**: informe para el cliente (`/report/?id=...`). Se abre escaneando el QR.

## Estado actual (v0.1)

| Nivel | Estado |
|---|---|
| N1 · Descifrar el código | ✅ `backend/n1_parser.py` + `score.py n1` (medidas con/sin barra, ZR y (94Y), C/LT y doble índice, llantas 22,5, índices 50-160, DOT de 3 y 4 cifras, fechas futuras rechazadas) |
| N2 · Leer el flanco | 🟡 `backend/ai_vision.py` + `score.py n2`: Gemini lee la foto (2-3 lecturas, votación de medida y DOT por separado). Falta medir el acierto con las fotos de Rodi |
| N3 · Profundidad | ⏳ La foto de la banda se guarda. La IA NO se usa para el desgaste: se medirá con la plantilla de referencia |
| N4 · Informe | ✅ `backend/n4_report.py` + página `report/`: semáforo, diagnóstico por zonas (alineación/presión), antigüedad DOT, recomendación por ejes, QR y PDF (imprimir desde el navegador) |
| N5 · Vuelta 360° | ⏳ El vídeo se sube; falta el análisis |

## Script de corrección (N1 y N2)

`backend/score.py` recibe los datos de prueba y devuelve **un JSON por elemento** (más `resultados.json` con todos).

```bash
cd backend
# N1: texto transcrito del flanco (un código por línea, CSV id,texto o JSON)
python3 score.py n1 examples/n1_ejemplo.txt
python3 score.py n1 --texto "205/55 R16 91V DOT 4B2X 3423"

# N2: fotos del flanco (una foto o una carpeta)
python3 score.py n2 carpeta_de_fotos/

# Opciones
#   -o CARPETA          carpeta de salida (por defecto resultados_n1 / resultados_n2)
#   --formato en        nombres de campo en inglés (por defecto, español)
#   --esperado FICHERO  CSV/JSON con las respuestas correctas -> % de acierto por campo
#   --sin-cache         (N2) volver a leer las fotos
```

Ejemplo de salida (`1.json`):
```json
{"id": "1", "nivel": 1, "entrada": "205/55 R16 91V DOT 4B2X 3423", "medida": "205/55 R16 91V",
 "ancho_mm": 205, "perfil": 55, "construccion": "R", "llanta_pulgadas": 16,
 "indice_carga": 91, "carga_kg": 615, "codigo_velocidad": "V", "velocidad_kmh": 240,
 "dot": "3423", "dot_semana": 34, "dot_anio": 2023, "antiguedad_anios": 3,
 "marcas": [], "valido": true, "avisos": [], "errores": []}
```

- **N1** no usa ningún servicio externo (solo Python 3.9+).
- **N2** usa Gemini (`GEMINI_API_KEY` en `backend/.env`) y Pillow. Lee cada foto 2-3 veces y vota la medida y la fecha DOT por separado; la fecha solo se da por buena si dos lecturas coinciden. Las lecturas se guardan en caché (`backend/data/score_cache/`) para no repetir consultas.
- Si Rodi pide otros nombres de campo, se cambian en `FIELD_NAMES` dentro de `score.py`.

## Arrancar

### 1. Backend + admin
```bash
cd backend
pip install -r requirements.txt
(cd tools && npm install)   # optimizador de los modelos 3D de Sketchfab
python3 -m uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```
- Admin: http://localhost:8000/admin/
- Prueba del N1: http://localhost:8000/api/parse?code=205/55%20R16%2091V%20DOT%204B2X%203423
- Documentación de la API: http://localhost:8000/docs

### 2. App en el navegador (lo más rápido para desarrollar)
```bash
cd mobile
npm install
npm run dev
```
Abre http://localhost:5173. Desde el móvil, en la misma Wi-Fi: `http://IP-DEL-PORTATIL:5173`.

En la app, **Ajustes del servidor** → pon la URL del backend (`http://IP-DEL-PORTATIL:8000`).

> La cámara del navegador del móvil solo funciona con HTTPS. Para probar con la cámara desde el navegador del móvil, usad el túnel (abajo) o la app compilada.

### 3. Acceso por HTTPS desde cualquier sitio (Cloudflare Tunnel)
```bash
brew install cloudflared
cloudflared tunnel --url http://localhost:8000
```
Da una URL `https://xxxx.trycloudflare.com`. Ponedla en Ajustes del servidor de la app.

El QR del informe usa la URL con la que se llama al servidor. Para que el cliente lo pueda abrir desde su móvil, usad el túnel o fijad la URL pública:
```bash
PUBLIC_URL=https://xxxx.trycloudflare.com python3 -m uvicorn main:app --host 0.0.0.0 --port 8000
```

### 4. Compilar a iOS / Android
```bash
cd mobile
npm run build
npx cap sync
npx cap open ios       # abre Xcode → elegir iPhone → ▶
npx cap open android   # abre Android Studio → ▶
```
- iOS necesita Xcode y una cuenta de Apple (la gratuita sirve para instalar en vuestro propio iPhone).
- Android necesita Android Studio.
- Los permisos de cámara, micrófono y conexión HTTP al portátil ya están configurados.

## API

| Método | Ruta | Qué hace |
|---|---|---|
| POST | `/api/inspections` | Crea una inspección `{"plate": "1234ABC"}` |
| GET | `/api/inspections` | Lista todas |
| GET | `/api/inspections/{id}` | Detalle |
| POST | `/api/inspections/{id}/tyres/{posicion}` | Sube una rueda (multipart): `sidewall`, `tread`, `code`, `inner`, `center`, `outer` |
| POST | `/api/inspections/{id}/video` | Sube el vídeo de 360° (`video`) |
| POST | `/api/inspections/{id}/complete` | Marca la inspección como terminada |
| GET | `/api/inspections/{id}/report` | Informe N4 en JSON |
| GET | `/api/inspections/{id}/qr.svg` | QR que apunta al informe del cliente |
| GET | `/api/lookup/{matricula}` | Datos del vehículo: nuestra base de datos + API de matrículas |
| GET/POST/PUT/DELETE | `/api/vehicles[/{matricula}]` | Gestión de vehículos |
| DELETE | `/api/inspections/{id}` | Eliminar inspección |
| POST | `/api/inspections/{id}/tyres/{posicion}/analyze` | Volver a analizar las fotos de una rueda |
| GET | `/api/status` | Qué servicios externos están configurados |
| GET | `/api/vehicles/{matricula}/model3d/candidates` | Modelos 3D reales candidatos (Sketchfab) |
| POST | `/api/vehicles/{matricula}/model3d` | Elegir modelo 3D `{"uid": "..."}` o `{"uid": null}` para el genérico |
| GET | `/api/parse?code=...` | Prueba del N1 |

Posiciones: `front_left`, `front_right`, `rear_left`, `rear_right`.

## Servicios externos
Configuración en `backend/.env` (copiad `backend/.env.example`). Al cambiarlo, reiniciad el backend.

| Servicio | Para qué | Plan gratuito |
|---|---|---|
| [MyCarPlate](https://mycarplate.online/api) | Marca, modelo, año, combustible y color a partir de la matrícula | 100 consultas/mes |
| [RegCheck](https://www.regcheck.org.uk) | Alternativa a MyCarPlate | 10 créditos; `5428GXS` es gratis para probar |
| [Sketchfab](https://sketchfab.com/settings/password) | Modelo 3D real de cada coche (marca, modelo y año). Se elige solo si coincide claramente; en la web del taller se puede cambiar. Se descarga una vez a `backend/data/models3d/` y se optimiza (sin texturas, ~80.000 triángulos) con `backend/tools/optimize-glb.mjs`. Solo licencias Creative Commons: el autor y la licencia se muestran bajo el modelo | Gratis con cuenta (`SKETCHFAB_API_TOKEN`) |
| [Google Gemini](https://aistudio.google.com/apikey) | Elegir el modelo 3D (`backend/model_match.py`): deduce generación y carrocería del coche y compara las miniaturas de Sketchfab con él (nota 0-10; ≥7 exacto, 5-6 «aproximado»). N2: leer la medida y el DOT de la foto del flanco. Si un modelo está saturado se prueba el siguiente (`MODELS` en `ai_vision.py`) | Nivel gratuito de AI Studio |

Las consultas de matrícula se guardan en caché (tabla `plate_lookups`), así que cada matrícula solo gasta un crédito. La app solo consulta la API cuando la matrícula está completa.

## Datos
Los datos de Rodi **no se pueden publicar**. `backend/data/` y `datos_rodi/` están en `.gitignore`.
