"""Groq simulado para las pruebas (POST /openai/v1/chat/completions).

El comportamiento depende de una marca dentro del texto del prompt:

    [401]          -> 401 invalid_api_key
    [503-una-vez]  -> 503 la primera vez (la app no lo reintenta), 200 después
    [429-siempre]  -> 429 siempre
    [429-una-vez]  -> 429 la primera vez, 200 después
    [429-espera-2] -> 429 con retry-after: 0.05 la primera vez, 200 después
    [429-espera-larga] -> 429 con retry-after: 3600 (cuota diaria agotada)
    [pensando]     -> 200 con razonamiento <think>...</think> dentro del contenido
    [sin-texto]    -> 200 pero sin texto en choices
    [cortada]      -> 200 con finish_reason "length" y texto parcial
    [cortada-sin-texto] -> finish_reason "length" y contenido vacío
    [lento]        -> tarda 1,5 s
    (otro)         -> 200 con "Respuesta a: <texto>"

Cada petición recibida se anota (hora, pid, texto) en memoria y, si existe la
variable FAKE_LOG, también en ese fichero (una línea JSON por petición).
"""
import asyncio
import json
import os
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

RECIBIDAS: list[dict] = []
CUERPOS: list[dict] = []  # cuerpo JSON completo de cada petición
_vistas_429: set[str] = set()


def _anotar(texto: str) -> None:
    reg = {"t": time.time(), "pid": os.getpid(), "input": texto}
    RECIBIDAS.append(reg)
    ruta = os.environ.get("FAKE_LOG")
    if ruta:
        with open(ruta, "a", encoding="utf-8") as f:
            f.write(json.dumps(reg) + "\n")


def _error(estado: int, codigo: str, mensaje: str, retry_after: str | None = None) -> JSONResponse:
    cabeceras = {"retry-after": retry_after} if retry_after else None
    return JSONResponse(
        {"error": {"message": mensaje, "type": codigo, "code": codigo}},
        status_code=estado,
        headers=cabeceras,
    )


app = FastAPI()


@app.post("/openai/v1/chat/completions")
async def responses(request: Request):
    cuerpo = await request.json()
    mensajes = cuerpo.get("messages") or [{}]
    texto = str(mensajes[-1].get("content", ""))
    CUERPOS.append(cuerpo)
    _anotar(texto)

    if "[lento]" in texto:
        await asyncio.sleep(1.5)
    if "[401]" in texto:
        return _error(401, "invalid_api_key", "Incorrect API key provided: sk-***")
    if "[503-una-vez]" in texto and texto not in _vistas_429:
        _vistas_429.add(texto)
        return _error(503, "service_unavailable", "Service temporarily unavailable")
    if "[429-siempre]" in texto:
        return _error(429, "rate_limit_exceeded", "Rate limit reached")
    if "[429-una-vez]" in texto and texto not in _vistas_429:
        _vistas_429.add(texto)
        return _error(429, "rate_limit_exceeded", "Rate limit reached")
    if "[429-espera-larga]" in texto:
        return _error(429, "rate_limit_exceeded", "Rate limit reached for tokens per day", "3600")
    if "[429-espera-larga-2]" in texto and texto not in _vistas_429:
        _vistas_429.add(texto)
        return _error(429, "rate_limit_exceeded", "Rate limit reached for tokens per minute", "0.8")
    if "[429-espera-2]" in texto and texto not in _vistas_429:
        _vistas_429.add(texto)
        return _error(429, "rate_limit_exceeded", "Rate limit reached", "0.05")
    if "[sin-texto]" in texto:
        return {"choices": []}
    if "[cortada-sin-texto]" in texto:
        return {"choices": [{"index": 0, "finish_reason": "length",
                             "message": {"role": "assistant", "content": ""}}]}
    if "[cortada]" in texto:
        return {"choices": [{"index": 0, "finish_reason": "length",
                             "message": {"role": "assistant", "content": "Respuesta a medias"}}]}
    contenido = f"Respuesta a: {texto}"
    if "[pensando]" in texto:
        contenido = f"<think>razonamiento interno</think>\n\n{contenido}"
    return {"choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": contenido}}]}
