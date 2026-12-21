# Referencia de la API REST

Base: `http://localhost:8080` · Formato: JSON · Autenticación: **HTTP Basic** en todas las rutas.
Documentación interactiva: `http://localhost:8080/docs`.

## Rutas

| Método | Ruta | Rol | Respuesta |
|---|---|---|---|
| GET | `/auth/me` | USER o ADMIN | 200 `{username, roles}` |
| POST | `/trabajos/importar` | ADMIN | 201 `Trabajo` |
| POST | `/trabajos/{id}/procesar` | ADMIN | 200 `text/plain`; 409 si el trabajo no está `PENDIENTE` |
| POST | `/trabajos/{id}/reintentar[?incluir=todos]` | ADMIN | 200 `text/plain`; 409 si no está `FINALIZADO_CON_ERRORES` o no hay nada reintentable |
| GET | `/trabajos` | USER o ADMIN | 200 `Trabajo[]` |
| GET | `/trabajos/{id}` | USER o ADMIN | 200 `Trabajo` |
| GET | `/trabajos/{id}/prompts` | USER o ADMIN | 200 `Prompt[]` |
| GET | `/trabajos/{id}/respuestas` | USER o ADMIN | 200 `Respuesta[]` (ordenadas por `promptId`) |
| GET | `/trabajos/{id}/progreso` | USER o ADMIN | 200 `Progreso` |

### `POST /trabajos/importar`

`multipart/form-data` con dos campos:

- `nombre` (texto): nombre del trabajo.
- `fichero` (archivo): CSV UTF-8 con **una columna**. La primera fila es la cabecera
  (`pregunta`) y cada fila siguiente es un prompt. Máximo **10** preguntas.
  Evita comas y comillas dentro de las preguntas.

Ejemplo de CSV:

```csv
pregunta
Resume en una frase la percepción de la marca Toyota en España.
Indica tres atributos asociados a la marca Renault en España.
```

> En JavaScript usa `FormData` y **no** pongas tú la cabecera `Content-Type`:
> el navegador añade el `boundary` correcto.

### `POST /trabajos/{id}/procesar`

Responde, en texto plano, `Procesamiento del trabajo {id} iniciado`. Es **asíncrono**: la
respuesta llega enseguida y el trabajo pasa a `PROCESANDO`. Consulta `/progreso` para saber
cuándo termina. El servidor envía una pregunta cada 8 s (límite de Groq), así que un trabajo
de 10 preguntas tarda más de un minuto.

### `POST /trabajos/{id}/reintentar`

Solo para trabajos en `FINALIZADO_CON_ERRORES`. Vuelve a enviar los prompts en `ERROR` y deja
el trabajo en `PROCESANDO`; después se sigue con `/progreso` como siempre. Es manual: la API
no reintenta sola al terminar.

- Sin parámetros reenvía solo los errores **transitorios**: HTTP 429 (límite de uso), HTTP 5xx
  y fallos de conexión. Los permanentes (clave inválida, modelo inexistente...) no se
  reintentan porque volverían a fallar.
- `?incluir=todos` reenvía todos los prompts en `ERROR`.
- Los prompts que ya tienen respuesta no se vuelven a enviar. Se puede repetir las veces que
  haga falta.
- Responde, en texto plano, `Reintento del trabajo {id} iniciado: {n} prompts`.
- 409 si el trabajo no está `FINALIZADO_CON_ERRORES` o no tiene errores reintentables
  (el `mensaje` lo explica); 400 si `incluir` tiene un valor distinto de `transitorios` o `todos`.

## Modelos JSON

```jsonc
// Trabajo
{ "id": 7, "nombre": "Mi prueba", "fechaCreacion": "2026-03-02T10:15:30.123456", "estado": "PENDIENTE" }

// Prompt
{ "id": 31, "texto": "Resume ...", "estado": "COMPLETADO", "mensajeError": null }

// Respuesta  (texto en Markdown)
{ "id": 12, "texto": "## Título\n\n- punto 1\n- punto 2", "fechaCreacion": "2026-03-02T10:15:41.5", "promptId": 31 }

// Progreso
{ "total": 10, "pendientes": 4, "procesando": 1, "completados": 4, "errores": 1 }

// Usuario actual
{ "username": "admin", "roles": ["ROLE_ADMIN"] }
```

### Estados

- `Trabajo.estado`: `PENDIENTE` → `PROCESANDO` → `FINALIZADO` | `FINALIZADO_CON_ERRORES`
  (y de `FINALIZADO_CON_ERRORES` otra vez a `PROCESANDO` al reintentar)
- `Prompt.estado`: `PENDIENTE` → `PROCESANDO` → `COMPLETADO` | `ERROR`
- `mensajeError` es `null` salvo en prompts `ERROR`, con el formato
  `OpenAI HTTP <código> (<tipo>): <mensaje>`, por ejemplo
  `OpenAI HTTP 429 (rate_limit_exceeded): Rate limit reached...`. El prefijo `OpenAI` es
  histórico: el error viene de Groq. Si no hubo respuesta del servidor, el texto empieza por
  `No se ha podido establecer comunicación...`.
- Un trabajo ha terminado cuando `pendientes == 0 && procesando == 0`.
- Mientras Groq pide esperar por un 429, el prompt sigue en `PROCESANDO`: la API no informa de
  los reintentos automáticos.

## Errores

Todos los errores tienen este JSON (salvo el 401, ver abajo):

```json
{ "fecha": "2026-03-02T10:15:30", "estado": 400, "error": "CSV INVALIDO",
  "mensaje": "El CSV tiene 11 preguntas y el máximo permitido es 10", "ruta": "/trabajos/importar" }
```

| HTTP | Cuándo | Qué hacer en el frontend |
|---|---|---|
| 400 | CSV vacío, mal formado o con demasiadas preguntas (`error: "CSV INVALIDO"`); parámetro `incluir` no válido | Mostrar `mensaje` al usuario |
| 401 | Falta usuario o es incorrecto | Volver al login. **No incluye** `WWW-Authenticate`, así el navegador no abre su ventana de login |
| 403 | Rol insuficiente (`No tiene permisos para esta operación`) | Ocultar/desactivar botones de admin; avisar |
| 404 | El trabajo no existe | Mostrar "no encontrado" |
| 409 | Procesar un trabajo que no está `PENDIENTE`; reintentar uno que no está `FINALIZADO_CON_ERRORES` o sin errores reintentables | Refrescar el estado del trabajo y mostrar `mensaje` |

## Sugerencias para la interfaz

- Consulta `/progreso` cada 2-3 s **solo mientras** `procesando + pendientes > 0`, y detén el *polling* al terminar o al salir de la página.
- Las respuestas son Markdown: usa una librería (`marked`, `react-markdown`, `ngx-markdown`…) y **sanea** el HTML (por ejemplo con DOMPurify).
- Ofrece el botón *Reintentar* solo a `ROLE_ADMIN` y solo si el trabajo está `FINALIZADO_CON_ERRORES`; pide confirmación porque gasta cuota.
- Agrupa los errores por causa (429, 401...) para que el usuario entienda qué ha pasado.
- Guarda las credenciales solo en memoria o `sessionStorage`, nunca en el código fuente.
- Las fechas no llevan zona horaria: trátalas como hora local del servidor.
