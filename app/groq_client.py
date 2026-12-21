"""Cliente de Groq (API compatible con OpenAI, endpoint /chat/completions).

Solo se ocupa de la comunicación: no toca la base de datos, no espera turnos
y no reintenta. Los mensajes de error conservan el formato de la versión Java:

    OpenAI HTTP 401 (invalid_api_key): Invalid API Key

El prefijo "OpenAI HTTP" se mantiene a propósito: el cliente web actual
(procesamientoia-web2, utils.js) interpreta los errores con una expresión
anclada a él. Si algún día se actualiza el cliente, basta con cambiar
PREFIJO_ERROR.

Groq envía la cabecera `retry-after` (segundos) en los 429; se guarda en la
excepción para que el procesador la respete.
"""
import re

import httpx

from app.errors import GroqError

PREFIJO_ERROR = "OpenAI HTTP"
LONGITUD_MAXIMA_MENSAJE = 1000  # tamaño de prompt.mensaje_error

# Algunos modelos de razonamiento (p. ej. Qwen) pueden dejar su razonamiento
# dentro del contenido entre estas marcas; no forma parte de la respuesta.
_RAZONAMIENTO = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def _recortar(mensaje: str) -> str:
    if len(mensaje) <= LONGITUD_MAXIMA_MENSAJE:
        return mensaje
    return mensaje[: LONGITUD_MAXIMA_MENSAJE - 1] + "…"


def _retry_after(resp: httpx.Response) -> float | None:
    valor = resp.headers.get("retry-after")
    if not valor:
        return None
    try:
        segundos = float(valor)
    except ValueError:
        return None
    return segundos if segundos >= 0 else None


def _describir_error(resp: httpx.Response) -> str:
    codigo = ""
    detalle = ""
    cuerpo = resp.text
    if cuerpo and cuerpo.strip():
        try:
            error = resp.json().get("error", {})
            if isinstance(error, dict):
                codigo = str(error.get("code") or error.get("type") or "")
                detalle = str(error.get("message") or "")
        except ValueError:
            detalle = cuerpo  # no es JSON: se guarda el texto tal cual
    mensaje = f"{PREFIJO_ERROR} {resp.status_code}"
    if codigo.strip():
        mensaje += f" ({codigo})"
    detalle = detalle.strip() or resp.reason_phrase or "sin detalle en la respuesta"
    return _recortar(f"{mensaje}: {detalle}")


AVISO_CORTADA = (
    "\n\n> ⚠️ Respuesta cortada por el límite de tokens de salida (GROQ_MAX_TOKENS)."
)


def _extraer_texto(datos: dict) -> str:
    try:
        eleccion = datos["choices"][0]
        contenido = eleccion["message"]["content"]
    except (KeyError, IndexError, TypeError):
        eleccion, contenido = {}, None
    cortada = isinstance(eleccion, dict) and eleccion.get("finish_reason") == "length"
    texto = _RAZONAMIENTO.sub("", contenido).strip() if isinstance(contenido, str) else ""
    if not texto:
        if cortada:
            raise GroqError(
                f"{PREFIJO_ERROR} 502: respuesta cortada por el límite de tokens "
                "antes de generar texto (sube GROQ_MAX_TOKENS o baja GROQ_REASONING_EFFORT)",
                502,
            )
        raise GroqError(f"{PREFIJO_ERROR} 502: la respuesta no contiene texto", 502)
    return texto + AVISO_CORTADA if cortada else texto


class ClienteGroq:
    def __init__(
        self,
        api_key: str,
        model: str,
        url: str,
        timeout: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
        reasoning_effort: str = "",
        max_tokens: int = 0,
    ):
        self._model = model
        self._reasoning_effort = reasoning_effort
        self._max_tokens = max_tokens
        self._url = url
        self._http = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
            transport=transport,
        )

    async def enviar_prompt(self, texto: str) -> str:
        cuerpo: dict = {
            "model": self._model,
            "messages": [{"role": "user", "content": texto}],
        }
        if self._reasoning_effort:
            cuerpo["reasoning_effort"] = self._reasoning_effort
        if self._max_tokens > 0:
            cuerpo["max_completion_tokens"] = self._max_tokens
        try:
            resp = await self._http.post(self._url, json=cuerpo)
        except httpx.HTTPError as e:
            raise GroqError(
                _recortar(
                    "No se ha podido establecer comunicación con OpenAI: "
                    f"{type(e).__name__}: {e}"
                ),
                503,
            ) from e

        if resp.is_error:
            raise GroqError(_describir_error(resp), resp.status_code, _retry_after(resp))
        if not resp.content:
            raise GroqError(f"{PREFIJO_ERROR} 502: respuesta vacía", 502)
        try:
            datos = resp.json()
        except ValueError as e:
            raise GroqError(
                f"{PREFIJO_ERROR} 502: no se ha podido interpretar la respuesta JSON", 502
            ) from e
        return _extraer_texto(datos)

    async def cerrar(self) -> None:
        await self._http.aclose()
