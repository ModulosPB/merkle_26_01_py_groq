"""Lectura del CSV de preguntas.

Formato: UTF-8 (con o sin BOM de Excel), primera línea `pregunta`, y una
pregunta por línea. Las líneas en blanco se ignoran.
"""
import re

from app.errors import CsvInvalido

MAX_NOMBRE = 100
MAX_PREGUNTA = 2000


def validar_nombre(nombre: str | None) -> str:
    if nombre is None or not nombre.strip():
        raise CsvInvalido("El nombre del trabajo es obligatorio")
    if len(nombre) > MAX_NOMBRE:
        raise CsvInvalido(f"El nombre del trabajo no puede superar {MAX_NOMBRE} caracteres")
    return nombre


def extraer_preguntas(contenido: bytes | None, maximo: int = 0) -> list[str]:
    """`maximo` > 0 limita las preguntas por fichero (0 = sin límite)."""
    if not contenido:
        raise CsvInvalido("El fichero CSV es obligatorio y no puede estar vacío")
    try:
        texto = contenido.decode("utf-8-sig")  # quita el BOM si existe
    except UnicodeDecodeError:
        raise CsvInvalido("El documento CSV no se ha podido abrir") from None

    lineas = re.split(r"\r\n|\r|\n", texto)
    if lineas[0].strip().lower() != "pregunta":
        raise CsvInvalido("El CSV debe comenzar con la cabecera pregunta")

    preguntas: list[str] = []
    for numero, linea in enumerate(lineas[1:], start=2):
        if not linea.strip():
            continue
        if len(linea) > MAX_PREGUNTA:
            raise CsvInvalido(
                f"La pregunta de la línea {numero} supera los {MAX_PREGUNTA} caracteres"
            )
        preguntas.append(linea)
    if not preguntas:
        raise CsvInvalido("El documento CSV está vacio")
    if maximo > 0 and len(preguntas) > maximo:
        raise CsvInvalido(
            f"El CSV tiene {len(preguntas)} preguntas y el máximo permitido es {maximo}"
        )
    return preguntas
