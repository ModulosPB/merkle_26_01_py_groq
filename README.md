# Procesamiento masivo de consultas a IA — versión Python + PostgreSQL + Groq

Réplica de la aplicación Java/Spring Boot (`procesamientoia`) con **FastAPI**,
**SQLAlchemy 2 (asyncio)** y **PostgreSQL**, preparada para ejecutarse en
**varios procesos** (varios workers de uvicorn y/o varios contenedores).

El contrato REST es el mismo que el de la versión Java, de modo que el cliente
web actual debería funcionar sin cambios.

**Esta es la variante Groq**: clon de `procesamientoia_py` que, en lugar de OpenAI,
envía los prompts a [Groq](https://console.groq.com) (API compatible con OpenAI,
endpoint `/chat/completions`). Ver «Diferencias con la versión OpenAI» más abajo.

## Requisitos

| Componente | Versión |
|---|---|
| Python | 3.13 (imagen: `3.13.4`, ver `PYTHON_VERSION`) |
| PostgreSQL | 18 (imagen oficial `postgres:18`) |
| Docker + Docker Compose | para el despliegue |

## API

| Método | Ruta | Rol | Respuesta |
|---|---|---|---|
| GET | `/auth/me` | autenticado | 200 `{username, roles}` |
| POST | `/trabajos/importar` | ADMIN | 201 `Trabajo` (multipart: `nombre`, `fichero`) |
| POST | `/trabajos/{id}/procesar` | ADMIN | 200 texto plano · 409 si no está `PENDIENTE` |
| POST | `/trabajos/{id}/reintentar[?incluir=todos]` | ADMIN | 200 texto plano · 409 si no está `FINALIZADO_CON_ERRORES` o no hay nada que reintentar |
| GET | `/trabajos` | USER, ADMIN | 200 `[Trabajo]` |
| GET | `/trabajos/{id}` | USER, ADMIN | 200 `Trabajo` |
| GET | `/trabajos/{id}/prompts` | USER, ADMIN | 200 `[Prompt]` |
| GET | `/trabajos/{id}/respuestas` | USER, ADMIN | 200 `[Respuesta]` (con `promptId`) |
| GET | `/trabajos/{id}/progreso` | USER, ADMIN | 200 `{total, pendientes, procesando, completados, errores}` |

HTTP Basic + BCrypt. Sin credenciales → 401; sin rol suficiente → 403. Todos los
errores tienen el formato `{fecha, estado, error, mensaje, ruta}`.
El CSV debe ser UTF-8, con la cabecera `pregunta` y una pregunta por línea.

## Reintentar los prompts con error

Un trabajo que termina en `FINALIZADO_CON_ERRORES` puede reintentarse **a mano**
(no hay reintento automático) con `POST /trabajos/{id}/reintentar`:

- Por defecto solo se reenvían los errores **transitorios**: HTTP 429, HTTP 5xx y
  fallos de conexión. Los errores permanentes (clave inválida, modelo inexistente…)
  no se reintentan porque volverían a fallar y gastarían cuota.
- `?incluir=todos` reenvía todos los prompts en `ERROR`.
- Los prompts con respuesta no se vuelven a enviar. El trabajo pasa a `PROCESANDO`
  y vuelve a terminar como cualquier otro. Se puede repetir las veces que haga falta.
- Dos peticiones simultáneas: una responde 200 y la otra 409.

```bash
curl -u admin:CLAVE -X POST "http://localhost:8001/trabajos/7/reintentar"
curl -u admin:CLAVE -X POST "http://localhost:8001/trabajos/7/reintentar?incluir=todos"
```

## Cómo funciona con varios procesos

En Java la corrección dependía de `synchronized` (válido solo dentro de una JVM).
Aquí **ningún estado compartido vive en memoria**; lo decide PostgreSQL:

| Problema | Solución |
|---|---|
| Dos procesadores no deben coger el mismo prompt | `UPDATE … WHERE id = (SELECT … FOR UPDATE SKIP LOCKED LIMIT 1)` |
| Respetar el límite de Groq entre *todos* los procesos | Limitador compartido: fila `rate_limiter`, reserva atómica de huecos con el reloj de la BD |
| Un trabajo solo puede arrancarse una vez | `UPDATE trabajo SET estado='PROCESANDO' WHERE estado='PENDIENTE'` (el perdedor recibe 409) |
| Cerrar el trabajo cuando acaba el último prompt | Se hace en una transacción posterior al commit del prompt: nunca se queda sin cerrar |
| Un proceso cae con prompts en curso | `lease` (`PROMPT_LEASE_SEGUNDOS`): pasado ese tiempo el prompt vuelve a poder reclamarse |
| Un proceso cae y deja un trabajo a medias | Cada proceso vigila: si un trabajo `PROCESANDO` lleva `ADOPCION_INACTIVIDAD_SEGUNDOS` sin actividad y tiene trabajo pendiente, lo adopta |
| Parada ordenada (`docker stop`) | Los prompts en curso se devuelven a `PENDIENTE` |
| Arranque simultáneo de varios procesos | Migraciones con `pg_advisory_lock`; usuarios iniciales con `ON CONFLICT DO NOTHING` |

**Reanudación tras un reinicio.** Si paras o recreas el contenedor (`docker compose up -d --build`)
mientras hay un trabajo en curso, los prompts que estaban en vuelo vuelven a `PENDIENTE` y el
trabajo queda en `PROCESANDO`. Al arrancar de nuevo, la vigilancia lo **reanuda sola** pasados
`ADOPCION_INACTIVIDAD_SEGUNDOS` (120 s) sin actividad, aunque tú no pulses «Procesar». Con
`ADOPCION_ACTIVA=false` no se reanuda nada solo (y un trabajo a medias se queda parado).
En el log aparece como `Adoptando el trabajo huérfano <id>`.

Garantía: **al menos una vez**. Si un proceso muere justo tras enviar un prompt
a Groq y antes de guardar la respuesta, ese prompt puede enviarse de nuevo; nunca se
pierde ni se guarda dos veces (`respuesta.prompt_id` es único).

Reintentos: solo ante un 429, hasta `GROQ_MAX_REINTENTOS` veces y pasando por el limitador
antes de cada intento. Si Groq envía la cabecera `retry-after`, se espera exactamente eso **para todas las tareas y procesos a la vez** (el limitador compartido retrasa el siguiente envío);
si no, 2 s → 4 s → 8 s (`GROQ_ESPERA_REINTENTO_MS`). Si `retry-after` supera
`GROQ_ESPERA_MAXIMA_SEGUNDOS` (p. ej. cuota diaria agotada) no se reintenta y el prompt queda
en `ERROR` con el mensaje de Groq.

## Despliegue con Docker

```bash
cp .env.example .env      # (en Windows: copy .env.example .env) y rellenarlo
docker compose up -d --build
```

Variables de `.env`:

| Variable | Obligatoria | Descripción |
|---|---|---|
| `API_HOST` | sí | Dominio público; Caddy le pide el certificado HTTPS |
| `DB_PASSWORD` | sí | Contraseña del usuario `alumno` de PostgreSQL |
| `GROQ_API_KEY` | sí | Clave de Groq, `gsk_…` (nunca en el código ni en Git) |
| `ADMIN_PASSWORD`, `USER_PASSWORD` | sí | Contraseñas iniciales de `admin` y `user` (se guardan con BCrypt) |
| `PYTHON_VERSION` | no (`3.13.4`) | Versión de Python de la imagen (argumento de construcción) |
| `GROQ_MODEL` | no (`openai/gpt-oss-120b`) | Modelo de Groq (`llama-3.3-70b-versatile` se apagó el 16/08/2026) |
| `GROQ_INTERVALO_MS` | no (`8000`) | Separación mínima entre envíos a Groq, global a todos los procesos (8000 ≈ 7,5 pet./min; el plan gratuito permite 10 pet./min y 8.000 tokens/min) |
| `GROQ_MAX_TOKENS` | no (`1024`) | Tope de tokens de salida (`max_completion_tokens`, incluye razonamiento). Groq comprueba el límite por minuto con una estimación previa: un tope bajo evita 429 innecesarios. Si una respuesta se corta, se guarda con un aviso. `0` = no se envía |
| `GROQ_MAX_REINTENTOS` | no (`5`) | Reintentos ante 429 |
| `GROQ_REASONING_EFFORT` | no (`low`) | `reasoning_effort` enviado a Groq: `low`, `medium` o `high` en gpt-oss (Qwen3.8 admite además `none` y `default`). Menos razonamiento = menos tokens. Vacío = no se envía |
| `GROQ_ESPERA_MAXIMA_SEGUNDOS` | no (`60`) | Si Groq pide esperar más en un 429, no se reintenta |
| `WEB_CONCURRENCY` | no (`2`) | Procesos uvicorn por contenedor |
| `PROCESAMIENTO_NUMERO_TAREAS` | no (`4`) | Tareas simultáneas por trabajo y proceso |
| `CORS_ALLOWED_ORIGINS` | no | Orígenes del cliente web, separados por comas |

Servicios:

* `postgres`: PostgreSQL 18; publicado como `127.0.0.1:5434` (5432 dentro del contenedor).
* `api`: ejecuta `alembic upgrade head` y arranca `WEB_CONCURRENCY` procesos uvicorn.
  Publica `127.0.0.1:8001` solo para pruebas locales (quítalo para usar `--scale`).
* `caddy`: HTTPS automático hacia `api:8000`.

Para más capacidad: `docker compose up -d --scale api=3` (Caddy reparte por DNS) o
sube `WEB_CONCURRENCY`. Todo sigue coordinado por la base de datos.

### Notas sobre PostgreSQL 18

* **Volumen:** desde la 18 la imagen oficial guarda los datos en
  `/var/lib/postgresql/18/docker` y el volumen se monta en **`/var/lib/postgresql`**
  (no en `/var/lib/postgresql/data`, como hasta la 17). Montarlo en la ruta antigua hace
  que el contenedor falle o que los datos no se guarden en el volumen.
* **Actualizar desde otra versión mayor:** un volumen creado con PostgreSQL 17 (o
  anterior) no sirve para la 18; hay que migrarlo con `pg_upgrade` o con
  `pg_dump`/`pg_restore`.

### Cambiar la versión de Python

`PYTHON_VERSION` se pasa como argumento de construcción desde `docker-compose.yml`
al `Dockerfile`. Para cambiarla, ponla en `.env` y reconstruye:

```bash
docker compose up -d --build
```

## Desarrollo y pruebas

Entorno virtual (Python 3.13):

```powershell
# Windows (PowerShell)
py -3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1      # si lo bloquea: Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
python -m pip install --upgrade pip
pip install -r requirements-dev.txt
```

```bash
# Linux / macOS / WSL
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
```

Las pruebas necesitan un PostgreSQL **vacío y desechable** (¡VACÍAN las tablas! nunca
las apuntes a una base de datos con datos). Una forma rápida es el propio compose:

```bash
docker compose up -d postgres
export TEST_DATABASE_URL=postgresql+psycopg://alumno:<DB_PASSWORD>@127.0.0.1:5432/procesamientoia
pytest                       # todas
pytest -m "not multiproceso" # solo las rápidas, en un único proceso
```

* `tests/test_api.py`: contrato REST, seguridad, errores, reintentos.
* `tests/test_multiproceso.py`: procesos uvicorn reales (reclamación sin duplicados,
  limitador compartido, arranque simultáneo, caída con `kill -9` y adopción).
* `tests/test_groq.py`: formato chat/completions, `retry-after`, razonamiento `<think>`.
* `tests/fake_groq.py`: Groq simulado (429 con y sin `retry-after`, 401, respuesta vacía…).

Las pruebas multiproceso usan los puertos 8101, 8102 y 9101.

### Windows nativo

Pensado para ejecutarse en Linux (Docker o WSL). En Windows nativo hay dos limitaciones
conocidas, **no probadas**:

* `psycopg` en modo asíncrono no funciona con el bucle de eventos por defecto de Windows
  (`ProactorEventLoop`); haría falta `SelectorEventLoop`.
* `tests/test_multiproceso.py` usa `os.killpg`, que Windows no tiene.

En Windows, usa el entorno virtual para el editor y las dependencias, y ejecuta la
aplicación y las pruebas con Docker o WSL.

## Diferencias con la versión OpenAI (`procesamientoia_py`)

| | OpenAI | Groq (esta versión) |
|---|---|---|
| Endpoint | `POST /v1/responses` | `POST https://api.groq.com/openai/v1/chat/completions` |
| Petición | `{"model", "input"}` | `{"model", "messages": [{"role": "user", "content"}]}` |
| Respuesta leída | `output[].content[].output_text` | `choices[0].message.content` (se descarta `<think>…</think>`) |
| Variables | `OPENAI_*` | `GROQ_*` |
| Modelo por defecto | `gpt-5.5` | `openai/gpt-oss-120b` |
| Intervalo por defecto | 1000 ms | 8000 ms (plan gratuito de Groq: 10 peticiones/min, 100/día, 8K tokens/min) |
| Razonamiento | — | `reasoning_effort: "low"` (configurable con `GROQ_REASONING_EFFORT`) |
| 429 | espera 2/4/8 s | respeta `retry-after`; no reintenta si supera `GROQ_ESPERA_MAXIMA_SEGUNDOS` |
| Puertos en el equipo | 5433 (BD), 8000 (API) | 5434 (BD), 8001 (API): pueden convivir ambas versiones |

Los mensajes de error conservan el prefijo `OpenAI HTTP <código> (<tipo>): …` (y
`No se ha podido establecer comunicación con OpenAI…`) aunque el proveedor sea Groq: el cliente
web (`procesamientoia-web2`) los interpreta con expresiones ancladas a ese texto. Se cambia en
una constante (`PREFIJO_ERROR` en `app/groq_client.py`) junto con `src/utils.js` del cliente.

Los límites de Groq dependen del plan, de la organización y del modelo; consúltalos en
<https://console.groq.com/docs/rate-limits>. Con el plan gratuito suele agotarse antes la cuota
diaria de tokens que la de peticiones.

Siguen disponibles los ajustes opcionales `MAX_PREGUNTAS_CSV`, `CARGAR_DATOS_DEMO`
y `ADOPCION_ACTIVA`, y Swagger con botón **Authorize** si `HABILITAR_DOCS=true`.

## Estado de la verificación

* **Probado (Linux, Python 3.13, PostgreSQL 16):** 67 pruebas, incluidas las de procesos
  reales; arranque completo con `docker-entrypoint.sh` y 3 procesos sobre una base vacía.
* **No probado todavía:** llamadas reales a la API de Groq (solo contra un servidor simulado),
  construcción de la imagen Docker, `docker compose up` completo con esta versión,
  PostgreSQL 18, Python 3.13.4 exacto, Windows nativo y el cliente web real.

## Diferencias con la versión Java

* `Prompt.mensajeError` es `null` hasta que hay un error (en Oracle `''` se guardaba como `NULL`).
* Se validan `nombre` (≤ 100) y cada pregunta (≤ 2000): 400 en vez de un 500.
* El CSV se importa en una sola transacción; uno inválido no deja nada guardado.
* `/respuestas` se ordena por `promptId`.
* `fechaCreacion` es hora local del servidor, sin zona, igual que `LocalDateTime`
  (en Docker, UTC salvo que se defina `TZ`).
* Los hashes BCrypt de `USUARIOS` son compatibles: se pueden copiar tal cual.
* `/docs` (Swagger) está desactivado; se activa con `HABILITAR_DOCS=true`.
