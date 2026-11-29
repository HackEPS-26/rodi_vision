# Rodi Vision · Detección de daños en vídeo 360°

Backend del **nivel 5** del reto Rodi (HackEPS 2026). Recibe el vídeo que se graba dando
una vuelta al coche, encuentra los daños de la carrocería y genera la **ficha de entrada**:
matrícula, lista de daños numerados con su foto y un diagrama del coche visto desde arriba
con los daños marcados.

```
vídeo 360° ──► fotogramas nítidos ──► Gemini (perito) ──► agrupar el mismo daño ──► ficha
                 (máx. 30)             + recortes ampliados   entre fotogramas          + fotos
                                                                                        + diagrama
```

## Qué hace

1. **Elige fotogramas.** Muestrea el vídeo a 6 fps y se queda con el más nítido de cada
   ventana de 1,5 s (varianza del Laplaciano), con un máximo de 30 por vídeo.
2. **Analiza cada fotograma con Gemini** con un prompt de *perito de carrocería*:
   - vista del coche, matrícula, color y caja del coche principal;
   - daños con tipo, pieza, caja, confianza, `estado` y `motivo`;
   - lista explícita de lo que **no** es un daño: reflejos, excrementos, hojas, nervios de
     la chapa, juntas, manetas, emblemas, plásticos de serie…
3. **Recortes ampliados.** Además del fotograma entero, analiza sus dos mitades ampliadas,
   cada una en una llamada aparte, para ver picotazos y roces de pocos píxeles.
4. **Limpia y agrupa.**
   - Descarta los daños que caen fuera del coche principal (otros coches aparcados, el suelo).
   - Junta el mismo daño visto en el fotograma y en un recorte.
   - Junta el mismo daño visto en varios fotogramas, por pieza **o por imagen**:
     correlación de la zona, porque el modelo llama distinto a la misma raya en cada
     fotograma.
5. **Corrige el lado** (izquierdo/derecho) con la orientación del coche en la imagen, porque
   los LLM lo confunden.
6. **Genera la salida.**
   - Cada daño con su foto: el daño en amarillo y los otros daños del mismo fotograma en
     blanco.
   - Zoom del daño.
   - Una foto por vista.
   - `diagrama.svg` y `ficha.json`.

Cada daño sale como:
- **`confirmado`**: evidencia visual clara.
- **`revision_humana`**: podría ser un daño, pero no se puede asegurar. Lo confirma el
  recepcionista. Es mejor proponer una duda que inventarse un daño o perderlo.

## Instalación

Requisitos: Python 3.10+ (probado en WSL Ubuntu 22.04).

```bash
cd rodi-backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # y pon tu GEMINI_API_KEY
```

La clave se crea en [Google AI Studio](https://aistudio.google.com/). **El `.env` no se sube
a git.**

> **Cuota de Gemini.** Con la cuenta gratuita, los modelos `gemini-3.6-flash` y
> `gemini-3.8-flash` solo permiten **20 llamadas al día** por proyecto, y un vídeo necesita
> entre 20 y 90. Para usarlos de verdad, la clave tiene que ser de un proyecto **con
> facturación activada**. Sin ella, el backend usa `gemini-flash-lite-latest`, que funciona
> pero detecta peor.

## Configuración (`.env`)

| Variable | Por defecto | Qué hace |
|---|---|---|
| `GEMINI_API_KEY` | — | Clave de Gemini (obligatoria con `RODI_DETECTOR=gemini`) |
| `RODI_DETECTOR` | `mock` | `gemini` (real) · `mock` (resultados falsos, sin API, para probar la app) |
| `RODI_MODEL` | `gemini-3.6-flash,gemini-3.8-flash,gemini-flash-lite-latest` | Modelos en orden de preferencia: si uno falla o se queda sin cuota, se pasa al siguiente |
| `RODI_WORKERS` | `8` | Llamadas simultáneas. **Con la clave gratuita usad `3`** para no chocar con el límite por minuto |
| `RODI_RECORTES` | `1` | `1` = fotograma + 2 recortes ampliados (3 llamadas por fotograma, encuentra más picotazos) · `0` = solo el fotograma (3 veces más rápido y barato) |
| `RODI_MAX_FRAMES` | `30` | Máximo de fotogramas por vídeo (en vídeos largos se espacian más) |
| `RODI_VENTANA_S` | `1.5` | Separación mínima entre fotogramas, en segundos |
| `RODI_MAX_LADO` | `1280` | Lado mayor, en píxeles, de las imágenes que se envían |
| `RODI_TIMEOUT_S` | `40` | Tiempo máximo por llamada; si se pasa, se prueba el siguiente modelo |
| `RODI_RONDAS` | `5` | Rondas de reintento cuando todos los modelos están saturados |
| `RODI_PARECIDO_MIN` | `0.55` | Parecido mínimo de imagen para juntar el mismo daño entre fotogramas |
| `RODI_VERIFICAR` | `0` | `1` = segunda llamada por cada daño para confirmarlo o descartarlo (más llamadas) |
| `RODI_CONTEXTO` | `0` | `1` = envía también el fotograma 0,5 s después (un reflejo se mueve, un daño no) |

Si una cuota diaria se agota, ese modelo se deja de probar hasta el día siguiente. Si se
agotan todos, la API responde **503** con el mensaje *"Cuota diaria de Gemini agotada…"*.
Los vídeos ya analizados siguen funcionando, porque salen de la caché (`.cache/llm/`).

## API

Para arrancarla:

```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

| Método | Ruta | Qué hace |
|---|---|---|
| `GET` | `/health` | Comprueba que está viva y qué detector usa |
| `POST` | `/api/damage/video` | Analiza un vídeo 360°. Campos `multipart`: `video` (fichero) y `matricula` (opcional; si se envía, manda sobre la leída en el vídeo) |
| `POST` | `/api/damage/images` | Lo mismo con fotos sueltas: `imagenes` (varios ficheros) y `matricula` |
| `GET` | `/api/vehiculos/{matricula}` | Historial de fichas de un coche, de la más reciente a la más antigua (entrada frente a salida) |
| `GET` | `/salida/...` | Fotos, zoom y diagramas de las fichas (las URL vienen en el JSON) |

Ejemplo:

```bash
curl -F "video=@data/videos/rodi/sergi.mp4" http://localhost:8000/api/damage/video
```

Respuesta (resumida):

```json
{
  "matricula": "8958NBR",
  "matricula_origen": "video",
  "color": "blanco",
  "fecha": "20261129-042718",
  "video": "sergi.mp4",
  "frames_analizados": 23,
  "zonas_cubiertas": ["frontal", "lateral_derecho", "trasera"],
  "zonas_sin_cobertura": ["lateral_izquierdo"],
  "danos": [
    {
      "id": 1,
      "tipo": "rayada",
      "pieza": "puerta delantera derecha",
      "zona": "lateral_derecho",
      "estado": "confirmado",
      "motivo": "Arañazo vertical visible bajo la maneta",
      "confianza": 0.8,
      "instante_s": 9.5,
      "apariciones": 3,
      "foto": "/salida/8958NBR/8958NBR_20261129-042718/dano_1.jpg",
      "foto_detalle": "/salida/8958NBR/8958NBR_20261129-042718/dano_1_detalle.jpg",
      "posicion": {"x": 0.62, "y": 0.95, "z": 0.4, "lado": "derecho"}
    }
  ],
  "diagrama": "/salida/8958NBR/8958NBR_20261129-042718/diagrama.svg",
  "fotos_clave": {"frontal": "/salida/8958NBR/8958NBR_20261129-042718/vista_frontal.jpg"}
}
```

- **Tipos de daño:** `rayada`, `golpe`, `picotazos`, `llanta_rascada`, `deterioro`,
  `falta_pieza`, `otro`.
- **`estado`:** `confirmado` o `revision_humana`.
- **`posicion`:** sitúa el daño en un coche genérico visto desde arriba (x: 0 trasera → 1
  morro; y: 0 lado izquierdo → 1 lado derecho; z: altura). La usa el diagrama y sirve para
  un visor 3D.
- **Sin matrícula:** si no se lee y no se envía, la ficha va a `SIN_MATRICULA`.

## Línea de comandos

```bash
# Analizar uno o varios vídeos (misma salida que la API)
python scripts/damage_cli.py "data/videos/mi_video.mp4" --matricula 1234BCD -o ficha.json

# Evaluar con los 5 vídeos de ejemplo de Rodi: muestra lo detectado junto a la ficha
# de referencia (<video>.txt) y, al final, qué modelo ha respondido
python scripts/evaluar.py
python scripts/evaluar.py data/videos/rodi/sergi.mp4

# Ver qué modelos de Gemini tiene disponibles tu clave
python scripts/listar_modelos_gemini.py
```

Los vídeos de ejemplo van en `data/videos/rodi/` (`angel`, `bea`, `elisenda`, `jordi`,
`sergi`, cada uno con su `.txt` y `.pdf` de referencia). `data/` y `salida/` no se suben a git.

## Salida en disco

Una carpeta por análisis, agrupadas por matrícula:

```
salida/
└── 8958NBR/
    └── 8958NBR_20261129-042718/
        ├── ficha.json            ficha completa (lo mismo que devuelve la API)
        ├── diagrama.svg          coche visto desde arriba con los daños numerados
        ├── dano_1.jpg            fotograma con el daño 1 en amarillo (y los demás en blanco)
        ├── dano_1_detalle.jpg    zoom del daño
        ├── vista_frontal.jpg     una foto por vista, con todos sus daños marcados
        └── ...
```

## Estructura del código

```
rodi-backend/
├── app/main.py             API FastAPI
├── rodi/
│   ├── damage.py           pipeline: fotogramas, recortes, filtros, agrupación, fotos y ficha
│   ├── detectors.py        prompt del perito, detector Gemini (reintentos, cuotas, caché) y mock
│   ├── schemas.py          modelos de datos (DanoFrame, Dano, FichaEntrada…)
│   ├── posicion.py         pieza/zona → posición en el coche visto desde arriba
│   └── diagrama.py         diagrama SVG
└── scripts/                damage_cli.py, evaluar.py, listar_modelos_gemini.py
```

**Caché:** cada respuesta de Gemini se guarda en `.cache/llm/`, con una clave que depende de
la imagen, la versión del prompt (`PROMPT_VERSION`) y el modelo. Repetir un vídeo cuesta
segundos y no gasta cuota. **Si cambias el prompt, cambia `PROMPT_VERSION`** (y no
reutilices un nombre ya usado), o seguirás viendo respuestas antiguas.

## Limitaciones conocidas

- **La calidad del vídeo manda.** Con 464×832 o luz de parking, un picotazo son pocos
  píxeles. Ningún modelo lo asegura: va a `revision_humana` o se escapa. Grabad despacio
  y cerca de los paragolpes y los bajos.
- **Flash-lite** (el modelo gratuito) se salta daños sutiles y a veces da cajas poco
  precisas. Con `gemini-3.6-flash` (con facturación) debería ir mejor, pero no lo hemos
  podido medir con los 5 vídeos.
- **Coches sintéticos o de juguete:** el modelo interpreta las rayas dibujadas como
  decoración pintada, no como daño.
- **Tiempo:** con recortes son 3 llamadas por fotograma. La primera pasada de un vídeo
  tarda un par de minutos con clave de pago y bastante más con la gratuita (límite por
  minuto). Las siguientes salen de la caché.
