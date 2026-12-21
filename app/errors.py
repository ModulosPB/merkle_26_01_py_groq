"""Excepciones de dominio y manejadores globales.

Todos los errores devuelven el mismo JSON que la versión Java:

    {"fecha": "...", "estado": 404, "error": "Not Found",
     "mensaje": "...", "ruta": "/trabajos/99"}
"""
import logging
from datetime import datetime
from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger("procesamientoia")


class RecursoNoEncontrado(Exception):
    pass


class TrabajoNoProcesable(Exception):
    pass


class CsvInvalido(Exception):
    pass


class NoAutenticado(Exception):
    pass


class SinPermiso(Exception):
    pass


class GroqError(Exception):
    """Error al hablar con Groq. El mensaje se guarda en Prompt.mensaje_error.

    `retry_after` son los segundos que Groq pide esperar (cabecera retry-after
    de los 429), o None si no la envió.
    """

    def __init__(self, mensaje: str, codigo_http: int, retry_after: float | None = None):
        super().__init__(mensaje)
        self.codigo_http = codigo_http
        self.retry_after = retry_after


def _error(request: Request, estado: int, error: str, mensaje: str, **extra) -> JSONResponse:
    cuerpo = {
        "fecha": datetime.now().isoformat(),
        "estado": estado,
        "error": error,
        "mensaje": mensaje,
        "ruta": request.url.path,
    }
    cuerpo.update(extra)
    return JSONResponse(cuerpo, status_code=estado)


def registrar_manejadores(app: FastAPI) -> None:
    @app.exception_handler(RecursoNoEncontrado)
    async def _no_encontrado(request: Request, ex: RecursoNoEncontrado):
        return _error(request, 404, "Not Found", str(ex))

    @app.exception_handler(TrabajoNoProcesable)
    async def _no_procesable(request: Request, ex: TrabajoNoProcesable):
        return _error(request, 409, "Conflict", str(ex))

    @app.exception_handler(CsvInvalido)
    async def _csv(request: Request, ex: CsvInvalido):
        return _error(request, 400, "CSV INVALIDO", str(ex))

    @app.exception_handler(GroqError)
    async def _groq(request: Request, ex: GroqError):
        return _error(request, ex.codigo_http, "Error de Groq", str(ex))

    # 401 sin cabecera WWW-Authenticate: evita el cuadro de login del navegador.
    @app.exception_handler(NoAutenticado)
    async def _401(request: Request, ex: NoAutenticado):
        return _error(request, 401, "Unauthorized", "Credenciales no válidas")

    @app.exception_handler(SinPermiso)
    async def _403(request: Request, ex: SinPermiso):
        return _error(request, 403, "Forbidden", "No tiene permisos para esta operación")

    @app.exception_handler(RequestValidationError)
    async def _validacion(request: Request, ex: RequestValidationError):
        errores = {}
        for e in ex.errors():
            campo = ".".join(str(p) for p in e["loc"] if p not in ("body", "path", "query"))
            errores[campo or "peticion"] = e["msg"]
        return _error(
            request, 400, "Bad Request", "Existen datos no validos", erroresValidacion=errores
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, ex: StarletteHTTPException):
        try:
            frase = HTTPStatus(ex.status_code).phrase
        except ValueError:
            frase = "Error"
        return _error(request, ex.status_code, frase, str(ex.detail))

    @app.exception_handler(Exception)
    async def _inesperado(request: Request, ex: Exception):
        log.exception("Error no controlado en %s", request.url.path)
        return _error(request, 500, "Internal Server Error", "Error interno del servidor")
