# Guía del profesor (no se reparte a los alumnos)

Esta carpeta es la plantilla que se entrega. Cada alumno ejecuta **su propia copia** de la API
y de PostgreSQL en su ordenador, con **su propia clave gratuita de Groq**.

## 1. La decisión clave: una clave por alumno

Los límites de Groq se aplican **por organización (cuenta)**, no por clave. En el plan gratuito, con
`openai/gpt-oss-120b`: 10 peticiones/min, 8.000 tokens/min, **100 peticiones/día** y 200.000 tokens/día
(compruébalo en <https://console.groq.com/settings/limits>, puede cambiar).

Si repartes **una sola clave** a un grupo, esos 100 diarios se reparten entre toda la clase: con 20
alumnos son 5 peticiones por cabeza y el 429 aparece enseguida (y los límites por minuto se disputan
entre todos). Por eso el kit asume que **cada alumno crea su cuenta gratuita en
<https://console.groq.com>**, genera su clave en *API Keys* y la pone en su `.env`. No hace falta
tarjeta, y cada alumno tiene sus propios 100 diarios.

Alternativas si no quieres que creen cuentas:

- **Cuenta de pago (Developer)** del centro: límites mucho mayores y pago por uso. A fecha de hoy el
  plan Developer puede tener lista de espera; compruébalo en la consola.
- Una clave compartida **solo para demostraciones** controladas por ti (no para que programen).
  Para esa opción baja `MAX_PREGUNTAS_CSV` a 3 o 5 y avisa de que el 429 es normal.

Nunca repartas tu clave personal. Si alguna se filtra, revócala en la consola (*API Keys*).

## 2. Qué hay que preparar

1. **Imagen de la API** publicada o distribuida (sección 3).
2. Instrucciones para crear la cuenta y la clave de Groq (sección 1; está en el README del alumno).
3. Repositorio plantilla con el contenido de `kit_alumno/` (sin `PROFESOR.md`).

## 3. Distribuir la imagen

Desde la raíz del proyecto (`procesamientoia_groq`, donde está el `Dockerfile`):

```bash
docker build -t procesamientoia-groq-api:kit .
```

### Opción A · Registro (GitHub Container Registry)

```bash
docker tag procesamientoia-groq-api:kit ghcr.io/<ORGANIZACION>/procesamientoia-groq-api:1
echo <TOKEN_CON_write:packages> | docker login ghcr.io -u <USUARIO> --password-stdin
docker push ghcr.io/<ORGANIZACION>/procesamientoia-groq-api:1
```

Haz el paquete **público** (Package settings → Change visibility) para que los alumnos no necesiten
iniciar sesión, y en el `.env` de la plantilla (o en las instrucciones) pon:

```
API_IMAGE=ghcr.io/<ORGANIZACION>/procesamientoia-groq-api:1
```

La imagen **no contiene claves**: la clave de Groq se inyecta al arrancar desde el `.env` de cada alumno.

### Opción B · Sin Internet en el aula (fichero)

```bash
docker save procesamientoia-groq-api:kit -o procesamientoia-groq-api.tar   # en tu equipo
docker load -i procesamientoia-groq-api.tar                                # en el de cada alumno
```

Reparte el `.tar` por USB o red del centro. Los alumnos aún necesitan la imagen
`postgres:18` (se descarga la primera vez; si no hay Internet, expórtala igual con `docker save postgres:18`).
Ojo: sin Internet tampoco hay acceso a Groq, así que esta opción solo sirve para trabajar con los
datos de ejemplo.

## 4. Palancas de cuota (variables del `docker-compose.yml`)

| Variable | Efecto | Valor del kit |
|---|---|---|
| `GROQ_MODEL` | Modelo usado. Con el plan gratuito, `openai/gpt-oss-120b` o `openai/gpt-oss-20b` | `openai/gpt-oss-120b` |
| `GROQ_INTERVALO_MS` | Pausa mínima entre peticiones; 8000 = 7,5/min, por debajo del límite de 10/min | `8000` |
| `GROQ_MAX_TOKENS` | Tope de tokens de salida; evita pasar los 8.000 tokens/min | `1024` |
| `GROQ_REASONING_EFFORT` | Esfuerzo de razonamiento de gpt-oss (`low` gasta menos tokens) | `low` |
| `MAX_PREGUNTAS_CSV` | Máximo de preguntas por CSV; protege los 100 diarios | `10` |
| `PROCESAMIENTO_NUMERO_TAREAS` | Tareas concurrentes (comparten el limitador, no suben el ritmo) | `2` |

Un alumno con la cuenta gratuita agota sus 100 peticiones con 10 trabajos de 10 preguntas. Si quieres
que dispongan de más margen, baja `MAX_PREGUNTAS_CSV` a 5.

Para fijar valores para todo el grupo sin tocar el compose, añádelos al `.env` de la plantilla.

## 5. Qué ven los alumnos y qué NO

- Usuarios fijos `admin/admin` y `user/user`, PostgreSQL `alumno/alumno`: solo escuchan en `127.0.0.1`
  (no son accesibles desde la red del aula). No uses este compose en un servidor compartido.
- `/docs` (Swagger) está activo para facilitar el trabajo; en producción está desactivado.
- Los datos viven en el volumen `pg_data` de cada alumno; `docker compose down -v` los reinicia.
- El nombre del proyecto de Compose es `procesamientoia_groq_kit`, distinto del de desarrollo
  (`procesamientoia_groq`): puedes probar el kit en tu equipo sin pisar tus datos. Si ejecutas a la
  vez el kit y tu compose de desarrollo, chocan los puertos (usa `API_PORT` y `DB_PORT` en el kit).

## 6. Comportamiento ante los límites (para explicarlo en clase)

- La API pausa entre peticiones (8 s) para no superar los 10/min.
- Ante un 429 por minuto espera lo que indica Groq (`retry-after`), pausa a todas las tareas y
  reintenta hasta 5 veces. No lo muestra en pantalla: el prompt sigue como `PROCESANDO`.
- Ante un límite diario (la espera supera 60 s) no reintenta: el prompt queda en `ERROR`.
- El trabajo acaba en `FINALIZADO_CON_ERRORES` y el administrador puede usar
  `POST /trabajos/{id}/reintentar`. Solo reenvía errores transitorios (429, 5xx, conexión) salvo
  que se pase `?incluir=todos`.
- Para provocar un 429 sin gastar los 100 diarios: en el `.env` pon `GROQ_INTERVALO_MS=1000` y
  `GROQ_ESPERA_MAXIMA_SEGUNDOS=1` y procesa un CSV de 10 preguntas.

## 7. Actualizar la imagen durante el curso

1. Reconstruye y publica con otra etiqueta (`:2`) o reparte un nuevo `.tar`.
2. Los alumnos cambian `API_IMAGE` en su `.env` y ejecutan `docker compose pull api && docker compose up -d`
   (o `docker load` + `docker compose up -d`). Los datos no se pierden.
3. Si el cambio altera la base de datos, la API aplica las migraciones sola al arrancar (Alembic).

## 8. Comprobaciones antes de la primera clase

- [ ] `docker compose --env-file .env.example config -q` sin errores.
- [ ] Un equipo limpio hace `docker compose up -d`, abre `/docs` y ve los 4 trabajos de ejemplo.
- [ ] Un CSV de 11 preguntas (`datos/demasiadas_11_preguntas.csv`) responde 400.
- [ ] Un CSV de 3 preguntas (`datos/ejemplo_3_preguntas.csv`) se procesa con una clave de Groq real y
      las respuestas aparecen en `/respuestas` (esto no lo he podido probar con Groq real).
- [ ] Cada alumno ha creado su cuenta y su clave de Groq antes de la clase.
- [ ] Los alumnos con Windows tienen Docker Desktop con WSL 2 funcionando.
- [ ] Los puertos 8080 y 5433 están libres (o se cambian con `API_PORT`/`DB_PORT`).
