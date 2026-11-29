# Rodi Vision

App para la revisión de entrada de vehículos en el taller (reto Rodi Motor Services, HackEPS 2026).

- **`mobile/`**: app móvil (React + Vite + Capacitor). Funciona en el navegador y se compila a iOS y Android.
- **`backend/`**: API (FastAPI + SQLite). Recibe las inspecciones, guarda fotos y vídeos y sirve la web admin.
- **`admin/`**: web admin. Lista las inspecciones y muestra fotos, datos de cada rueda, vídeo e informe. Se actualiza sola cada 4 s.
- **`report/`**: informe para el cliente (`/report/?id=...`). Se abre escaneando el QR.
- **`shared/car3d.js`**: visor 3D del coche (estilo escáner, en amarillo Rodi) que usan la app, la web y el informe. Carga el modelo real del coche desde Sketchfab y localiza sus ruedas: quita piezas sueltas lejos del coche, deja una sola llanta si el modelo trae varias superpuestas, reconoce las ruedas por el nombre de la pieza o del material y, si solo hay una rueda, la copia a las cuatro. Si no las encuentra, marca posiciones estimadas.

## Estado actual

| Nivel | Estado |
|---|---|
| N1 · Descifrar el código | ✅ `backend/n1_parser.py` + `score.py n1` (medidas con/sin barra, ZR y (94Y), C/LT y doble índice, llantas 22,5, índices 50-160, DOT de 3 y 4 cifras, fechas futuras rechazadas) |
| N2 · Leer el flanco | 🟡 `backend/ai_vision.py` + `score.py n2`: la IA lee medida, DOT y marca de la foto (2-3 lecturas, votación de medida y DOT por separado). Falta medir el acierto con las fotos de Rodi |
| N3 · Profundidad | 🟡 IA con moneda de 1 € / testigo de desgaste y ejemplos medidos con pie de rey (2, 5 y 6 mm) + `score.py n3`. Error medido con 8 ruedas propias: ~1,8 mm (ver abajo) |
| N4 · Informe | ✅ `backend/n4_report.py` + página `report/`: semáforo, diagnóstico por zonas (alineación/presión), antigüedad DOT, recomendación por ejes, QR y PDF (imprimir desde el navegador) |
| N5 · Vuelta 360° | ✅ Motor de `rodi-backend` (prompt de perito v14) integrado: daños numerados con foto, estado «confirmado» / «pendiente de verificar», posición en el coche 3D y cobertura de las vistas |

## Script de corrección (N1, N2 y N3)

`backend/score.py` recibe los datos de prueba y devuelve **un JSON por elemento**, más `results.json` (todos, con resumen) y `results.csv` (tabla para revisar a ojo).

```bash
cd backend
# N1: texto transcrito del flanco (un código por línea, CSV id,texto o JSON)
python3 score.py n1 examples/n1_ejemplo.txt --validar --esperado examples/n1_respuestas.csv
python3 score.py n1 --texto "205/55 R16 91V DOT 4B2X 3423"

# N2: fotos del flanco (una foto o una carpeta)
python3 score.py n2 carpeta_de_fotos/ --validar

# N3: fotos de la banda. Cada foto suelta = un neumático; cada subcarpeta = un neumático con 1-3 fotos
python3 score.py n3 carpeta_de_fotos/
python3 score.py n3 carpeta_de_fotos/ --esperado medidas.csv   # id,inner,center,outer (o id,mm): error medio en mm

# -o CARPETA salida · --esperado FICHERO % de acierto / error · --validar contra el esquema (N1, N2) · --sin-cache (N2, N3)
```

Las fotos HEIC del iPhone se convierten solas a JPEG (con `sips` en macOS o `pip install pillow-heif`).

### Formato N3 `rodi-vision/tread-reading` v1.0
Mismo sobre que el N1/N2 (`schema`, `version`, `id`, `level`, `source`, `result`, `quality`, `evidence`, `warnings`, `errors`, `processing`), con `result.tread`:

```json
{ "schema": "rodi-vision/tread-reading", "version": "1.0", "id": "IMG_6622", "level": 3,
  "result": { "tread": { "inner_mm": 6.0, "center_mm": 6.5, "outer_mm": 6.0, "min_mm": 6.0, "mean_mm": 6.2,
                         "status": "ok", "status_label": "Correcto", "legal_min_mm": 1.6 } },
  "quality": { "valid": true, "method": "ia_estimate", "photos_used": 1, "twi_zones": [] } }
```
- `status`: semáforo de Rodi sobre la zona más gastada (`illegal` < 1,6 mm · `change` 1,6–3 · `plan` 3–4 · `ok` > 4).
- `method`: `testigo` si la profundidad sale del cálculo con el testigo de desgaste (1,6 mm); `ia_estimate` si es la estimación de la IA con las fotos de referencia.
- Con varias fotos del mismo neumático: en cada zona manda la medida del testigo si la hay; si no, la mediana.

**Error medido (8 ruedas propias, pie de rey, respuestas de la IA a ciegas): 1,79 mm de media.** La foto hecha con el protocolo de la app (de frente, cerca, con moneda) acierta; las hechas desde el suelo con la banda en perspectiva fallan mucho. Banco de pruebas: `python3 eval_n3.py` (`data/n3_eval/verdad.csv`).

### Día de la corrección (la ejecutamos nosotros)

Todo en un comando, con `backend/corregir.sh`:

**1. Preparar los datos** que dé Rodi en una carpeta (los niveles que falten se saltan):
```
datos_rodi/
├── n1.txt (o n1.csv / n1.json)   texto transcrito del flanco, un código por línea
├── n2/                           fotos del flanco (.jpg, .png, .heic…)
└── n3/                           fotos de la banda
    ├── foto_suelta.jpg           → un neumático
    └── neumatico_07/             → un neumático con 1-3 fotos
        ├── a.jpg
        └── b.jpg
```

**2. Comprobar antes de empezar**
- `backend/.env` con `GEMINI_API_KEY` (N2 y N3 la necesitan; el N1 no usa IA).
- Si los modelos buenos de Gemini no tienen cuota, las lecturas del flanco (N2) van a la **cola de la terminal** (`RODI_IA_TERMINAL=1` en el `.env`): tiene que haber una sesión de Claude Code abierta en el Mac respondiendo `backend/data/claude_queue/`. **Quien responda la cola no debe conocer las respuestas correctas** (no abrir las soluciones de Rodi antes de terminar).

**3. Ejecutar**
```bash
cd front-end/backend
./corregir.sh /ruta/a/datos_rodi                 # salida en ./resultados_AAAAMMDD-HHMM
./corregir.sh /ruta/a/datos_rodi /ruta/salida    # o donde queráis
```

**4. Resultado** (lo que se entrega):
```
resultados_.../
├── resultados_n1/   1.json, 2.json, …   + results.json + results.csv
├── resultados_n2/   <foto>.json, …      + results.json + results.csv
├── resultados_n3/   <neumático>.json, … + results.json + results.csv
└── log.txt          todo lo que ha mostrado la ejecución
```
N1 y N2 se validan contra el esquema (`--validar`) en la misma ejecución: el log dice cuántos documentos son correctos.

**Tiempos orientativos:** N1 instantáneo · N3 ~10-20 s por foto · N2 ~20 s por foto con Gemini (más si va por la cola). Si se corta, volver a lanzarlo: lo ya leído sale de la caché (`backend/data/score_cache/`) y no se repite.

**Si Rodi da las respuestas correctas**, después (no antes) se puede medir el acierto: `python3 score.py n1 n1.txt --esperado respuestas.csv` (y lo mismo con `n2` / `n3`; para el N3, CSV `id,inner,center,outer`).

### Formato `rodi-vision/tyre-reading` v1.0
Contrato formal: [`backend/schemas/tyre-reading.schema.json`](backend/schemas/tyre-reading.schema.json) (JSON Schema 2020-12).

```json
{
  "schema": "rodi-vision/tyre-reading", "version": "1.0", "id": "1", "level": 1,
  "source": { "type": "text", "text": "MICHELIN 205/55 R16 91V DOT 4B2X 3423", "file": null, "sha1": null },
  "result": { "tyre": {
    "brand": "Michelin",
    "size": { "text": "205/55 R16", "type_prefix": null, "width_mm": 205, "aspect_ratio_pct": 55,
              "construction": "R", "zr": false, "rim_diameter_in": 16, "commercial": false },
    "service": { "text": "91V", "load_index": 91, "load_kg": 615, "load_index_dual": null, "load_kg_dual": null,
                 "speed_symbol": "V", "speed_max_kmh": 240, "speed_above_max": false },
    "manufacture": { "dot_full": "DOT 4B2X 3423", "plant_code": "4B", "date_code": "3423",
                     "week": 34, "year": 2023, "iso_week": "2023-W34", "age_years": 3 },
    "markings": [] } },
  "quality": { "valid": true, "confidence": { "size": 1.0, "dot": 1.0 }, "dot_status": "confirmed", "readings": null },
  "evidence": { "text_read": null, "dot_candidates": [], "model": "n1_parser (reglas)" },
  "warnings": [], "errors": [],
  "processing": { "engine": "rodi-vision", "engine_version": "0.5", "processed_at": "2026-11-28T18:04:06+00:00", "seconds": null }
}
```

**Por qué este formato**
- **Un mismo sobre para todos los niveles**: cambia solo `result` (`tyre` en N1/N2; `tread` en N3 y `damages` en N5 cuando existan).
- **Versionado** (`schema` + `version`): añadir campos es una versión menor y no rompe a quien ya lo lee.
- **Estructura de la norma del neumático**: medida (ETRTO), descripción de servicio (carga + velocidad), fabricación (DOT/TIN) y marcas.
- **Unidades en el nombre** (`width_mm`, `load_kg`, `speed_max_kmh`) y **fechas ISO** (`2023-W34`): sin ambigüedad.
- **Calidad y evidencia separadas del dato**: confianza por campo, estado del DOT (`confirmed` = dos lecturas coinciden, `single`, `doubtful`, `not_found`, `manual`), texto leído y modelo usado. No solo damos el dato: decimos lo seguros que estamos y por qué.
- **Validable**: `--validar` comprueba cada documento contra el esquema.

**Requisitos**: N1 solo Python 3.9+. N2 usa Gemini (`GEMINI_API_KEY` en `backend/.env`) y Pillow; cada foto se lee 2-3 veces y la fecha DOT solo se confirma si dos lecturas coinciden. Las lecturas del modelo bueno se guardan en caché (`backend/data/score_cache/`).

## N3 · Profundidad del dibujo

- **Protocolo de la foto:** de cerca y de frente al dibujo, con una moneda de 1 € en el surco (la corona dorada mide ~3,5 mm) o donde se vea el testigo de desgaste (1,6 mm).
- **IA (Gerard):** ejemplos medidos con pie de rey de 2, 5 y 6 mm (`backend/references/manifest.json`, few-shot). Dos lecturas en paralelo y se promedian; si una falla, vale la otra.
- **Método del testigo:** la IA solo marca tres puntos (parte alta del taco, parte alta del testigo y fondo del surco) y el servidor calcula `1,6 mm × (surco ÷ testigo)` en píxeles: la medida sale de un cálculo, no de una impresión de la IA.
- **LiDAR (desactivado en la app):** el plugin nativo `TreadScan` (`mobile/ios/App/App/TreadScan.swift`, ARKit `sceneDepth`) sigue en el código, pero el botón no se muestra (`LIDAR_ENABLED = false` en `mobile/src/App.jsx`): con surcos de 2–8 mm su ruido (±0,5–1 mm a 25–35 cm) no aportaba frente a la foto.
- **Límites:** con fotos hechas desde el suelo, con la banda en perspectiva, la IA no llega a ±0,5 mm. En la prueba con 8 ruedas propias medidas con pie de rey (`eval_n3.py`, respuestas a ciegas) el error medio fue de 1,79 mm con Claude y 1,89 mm con Gemini; la única foto hecha con el protocolo (de frente y con moneda) acertó.

## IA: qué responde cada consulta

Las consultas con imágenes (flanco, desgaste, vídeo) pueden ir a tres sitios, según `backend/.env`:

| Opción | Cuándo se usa | Variables |
|---|---|---|
| **Gemini** (API) | Por defecto, si hay `GEMINI_API_KEY` y cuota | `GEMINI_API_KEY` |
| **Claude Code sin interfaz** (`claude -p`, `backend/claude_cli.py`) | Si Gemini falla y en ese ordenador hay una sesión de Claude Code iniciada (suscripción del usuario). Totalmente automático | `CLAUDE_FALLBACK=1`, `CLAUDE_FALLBACK_MODEL` |
| **Cola de la terminal** (`backend/terminal_queue.py`, `damage_video.TerminalDetector`) | Sin cuota de Gemini ni `claude -p`: el servidor deja cada consulta en `backend/data/claude_queue/<trabajo>/` (imágenes, `prompt.md`, `schema.json` y un fichero `PENDIENTE`) y espera hasta 45 min a que aparezca `respuesta.json`. La responde una sesión de Claude Code abierta en el Mac que vigila la carpeta | `RODI_IA_TERMINAL=1`, `RODI_VIDEO_IA=terminal`, `RODI_TERMINAL_ESPERA_S` |

`RODI_VIDEO_IA` elige el detector del vídeo: `auto` (Claude si tiene sesión, si no Gemini), `claude`, `gemini`, `terminal` o **`xji`**: el detector de `rodi-backend` tal cual (`scripts/damage_cli.py`: Gemini `RODI_MODEL`, fotograma + sus dos mitades ampliadas en consultas aparte, umbral 0,5), con la clave y la caché de `rodi-backend/.env` y `.cache/llm` (un vídeo ya analizado con el CLI sale al instante). Con jordi encuentra ~7 de los 10 daños de la ficha de Rodi (la cola, 3). Gasta ~90 consultas por vídeo; si más de la mitad fallan (cuota), repite el vídeo con la cola de la terminal.

> **Ojo:** con la cola de la terminal, si nadie la atiende, los análisis se quedan esperando y caducan a los 45 min. En un ordenador sin esa sesión, usad `RODI_VIDEO_IA=auto` y `RODI_IA_TERMINAL=0`.

## N5 · Daños en el vídeo de 360°

El motor es el de `../rodi-backend/rodi`, hecho por xji (ver su [README](../rodi-backend/README.md)): fotogramas nítidos → daños por fotograma con IA → agrupar el mismo daño entre fotogramas → segunda opinión de cada candidato (descarta reflejos, suciedad, sensores...) → posición en el coche y cobertura de las 8 zonas. `backend/damage_video.py` lo integra en la inspección:

- Al subir el vídeo desde la app se analiza en segundo plano (`insp.video_analysis.status`: `analyzing` → `done` / `error`).
- Las llamadas a la IA pasan por `ai_vision.ask_json`, que usa la misma cadena de modelos de Gemini con reservas y respuesta estructurada. No hace falta el SDK `google-genai`. Las respuestas se guardan en `data/damage_cache`, así que repetir un análisis solo consulta los fotogramas que fallaron.
- Los daños (`insp.damages`) salen numerados sobre el coche 3D y en la app, en la web del taller y en el informe del cliente («Carrocería a la entrada»). El taller confirma o descarta los que quedan «por confirmar».
- Se comprueba que la matrícula leída en el vídeo coincida con la de la inspección.
- Requiere `opencv-python-headless`. Ajustes: `RODI_VENTANA_S` (por defecto 1 s entre fotogramas) y `RODI_WORKERS` (por defecto 3 llamadas a la vez).

### Cómo analiza el vídeo

Desde la v14 del prompt, cada recorte ampliado se analiza en su propia llamada y las cajas van siempre en coordenadas del fotograma completo. Además, el modelo marca la caja del coche principal y se descartan los daños fuera de ella (otros coches, el suelo). Con la cola de la terminal se analizan varios fotogramas por consulta, cada uno con su parte inferior ampliada.

1. **Barrido** a 1 fotograma por segundo (el más nítido de cada segundo). Cada consulta lleva el fotograma completo más sus mitades superior e inferior **ampliadas**: en vídeos de móvil a 464×832, un picotazo ocupa muy pocos píxeles. La IA dice en qué imagen ve cada daño y su caja se pasa a coordenadas del fotograma.
2. **Lado del coche calculado con geometría**, no preguntado (los modelos confunden su izquierda con la de la imagen):
   - en las vistas laterales y de tres cuartos, el morro apuntando a la izquierda de la imagen significa que se ve el lado izquierdo del coche;
   - en la vista frontal, la derecha de la imagen es el lado izquierdo del coche, y en la trasera, al revés;
   - además se suaviza a lo largo de la vuelta: un fotograma suelto con el lado contrario al de sus vecinos se corrige.
3. **Fotos clave:** el fotograma más nítido de cada una de las 8 vistas. Se analizan otra vez con el modelo preciso (cuando hay cuota) y salen en el informe, como en la ficha de Rodi.
4. **Estado general:** las 8 fotos clave juntas, para el desgaste que se ve comparando (techo quemado por el sol, faros opacos, tapacubos que falta…).
5. **Agrupar** el mismo daño entre fotogramas y **segunda opinión** de cada candidato. Solo se descarta lo que claramente no es un daño (reflejo, sensor, matrícula…); lo dudoso queda «Pendiente de verificar».

Tipos de daño: rayada, golpe, picotazos, llanta rascada, deterioro, falta una pieza y otro.

### Banco de pruebas con los vídeos de Rodi
```bash
cd backend
python3 eval_n5.py                  # analiza los 5 vídeos de data/rodi_videos/videos-360 y compara con sus fichas
python3 eval_n5.py --solo-evaluar   # vuelve a puntuar el último análisis
```
Un daño de la ficha de Rodi cuenta como encontrado si detectamos la misma pieza en el mismo lado, o algo en el mismo lado y en el mismo tramo del vídeo cuando una de las dos piezas no está identificada. Los vídeos son datos de Rodi: van en `backend/data/` (fuera de git) y no se publican.

| Versión | Daños de Rodi encontrados | Claros (alta / media-alta) | Matrículas |
|---|---|---|---|
| Base (motor original, 1 fotograma cada 2 s) | — (falla por la cuota por minuto) | — | — |
| v9: nuevos tipos de daño, contexto temporal y estado general | 7 / 29 | 3 / 11 | 5 / 5 |
| v10: recortes ampliados y verificador menos estricto | 9 / 29 | 5 / 11 | 5 / 5 |

Con el prompt de perito de xji y el motor de `main`, respondiendo desde la cola de la terminal, el vídeo `elisenda` sale con los 6 daños de su ficha (3 de 3 claros). Es un solo vídeo: falta repetir la prueba con los otros 4.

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
La URL del servidor que lleva la app compilada sale de `mobile/.env.production.local` (`VITE_API_URL=http://IP-DEL-PORTATIL:8000`); se puede cambiar después en Ajustes de la app. Si al reinstalar sigue apuntando a una URL antigua, es la guardada en Ajustes: cambiadla allí.

```bash
cd mobile
npm run build
npx cap sync
npx cap open ios       # abre Xcode → elegir iPhone → ▶
npx cap open android   # abre Android Studio → ▶
```
- iOS necesita Xcode y una cuenta de Apple (la gratuita sirve para instalar en vuestro propio iPhone).
- Android necesita Android Studio. Gradle necesita **JDK 21**: el JDK que trae Android Studio es más nuevo y falla (`Unsupported class file major version`). En Android Studio: *Settings → Build Tools → Gradle → Gradle JDK*; en terminal, `JAVA_HOME` apuntando a un JDK 21 y `./gradlew assembleDebug` en `mobile/android`.
- Los permisos de cámara, micrófono y conexión HTTP al portátil ya están configurados.

## API

| Método | Ruta | Qué hace |
|---|---|---|
| POST | `/api/inspections` | Crea una inspección `{"plate": "1234ABC"}` |
| GET | `/api/inspections` | Lista todas |
| GET | `/api/inspections/{id}` | Detalle |
| POST | `/api/inspections/{id}/tyres/{posicion}` | Sube una rueda (multipart): `sidewall`, `tread`, `code`, `inner`, `center`, `outer` |
| POST | `/api/inspections/{id}/video` | Sube el vídeo de 360° (`video`) y lanza el análisis de daños (N5) en segundo plano |
| POST | `/api/inspections/{id}/video/analyze` | Vuelve a analizar el vídeo |
| POST | `/api/inspections/{id}/damages/{n}` | El taller confirma o descarta un daño `{"status": "confirmed" \| "dismissed" \| "review"}` |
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
Configuración en `backend/.env` (copiad `backend/.env.example`). Al cambiarlo, reiniciad el backend. **El `.env` no se sube a git**: las claves se pasan en privado dentro del equipo. Todos los que usen las mismas claves comparten la cuota.

| Servicio | Para qué | Plan gratuito |
|---|---|---|
| [MyCarPlate](https://mycarplate.online/api) | Marca, modelo, año, combustible y color a partir de la matrícula | 100 consultas/mes |
| [RegCheck](https://www.regcheck.org.uk) | Alternativa a MyCarPlate | 10 créditos; `5428GXS` es gratis para probar |
| [Sketchfab](https://sketchfab.com/settings/password) | Modelo 3D real de cada coche (marca, modelo y año). Se elige solo si coincide claramente; en la web del taller se puede cambiar. Se descarga una vez a `backend/data/models3d/` y se optimiza (sin texturas, ~80.000 triángulos) con `backend/tools/optimize-glb.mjs`. Solo licencias Creative Commons: el autor y la licencia se muestran bajo el modelo | Gratis con cuenta (`SKETCHFAB_API_TOKEN`) |
| [Google Gemini](https://aistudio.google.com/apikey) | Elegir el modelo 3D (`backend/model_match.py`): deduce generación y carrocería del coche y compara las miniaturas de Sketchfab con él (nota 0-10; ≥7 exacto, 5-6 «aproximado»). N2: leer la medida y el DOT de la foto del flanco. Si un modelo está saturado se prueba el siguiente (`MODELS` en `ai_vision.py`) | Nivel gratuito de AI Studio |

Las consultas de matrícula se guardan en caché (tabla `plate_lookups`), así que cada matrícula solo gasta un crédito. La app solo consulta la API cuando la matrícula está completa.

## Datos
Los datos de Rodi **no se pueden publicar**. `backend/data/` y `datos_rodi/` están en `.gitignore`.
