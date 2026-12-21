"""Autenticación HTTP Basic + BCrypt y autorización por rol.

Reglas (idénticas a SecurityConfig de la versión Java):

    GET  /auth/me                  -> autenticado
    GET  /trabajos/**              -> ROLE_USER o ROLE_ADMIN
    POST /trabajos/importar        -> ROLE_ADMIN
    POST /trabajos/{id}/procesar   -> ROLE_ADMIN

Sin credenciales -> 401. Autenticado sin rol suficiente -> 403.
"""
import asyncio
import base64
import binascii
import logging
from dataclasses import dataclass

import bcrypt
from fastapi import Depends, Request
from fastapi.security import HTTPBasic
from sqlalchemy import select, text

from app.db import sessionmaker
from app.errors import NoAutenticado, SinPermiso
from app.models import Rol, Usuario

log = logging.getLogger("procesamientoia")

# Fuerza 10, la misma que BCryptPasswordEncoder por defecto en Spring:
# los hashes ya existentes de la versión Java siguen siendo válidos.
_ROUNDS = 10
# Para que el tiempo de respuesta no delate si el usuario existe.
_HASH_FALSO = bcrypt.hashpw(b"no-importa", bcrypt.gensalt(_ROUNDS)).decode()


# Solo para que Swagger (/docs) muestre el botón "Authorize". La validación real
# se hace en autenticar(); con auto_error=False este esquema nunca rechaza nada.
_esquema_basic = HTTPBasic(auto_error=False, description="Usuario y contraseña (HTTP Basic)")


@dataclass(frozen=True)
class Autenticado:
    username: str
    roles: list[str]


def hashear(clave: str) -> str:
    return bcrypt.hashpw(clave.encode(), bcrypt.gensalt(_ROUNDS)).decode()


def _verificar(clave: str, hash_: str) -> bool:
    try:
        return bcrypt.checkpw(clave.encode(), hash_.encode())
    except ValueError:  # clave > 72 bytes o hash mal formado
        return False


def _credenciales(request: Request) -> tuple[str, str]:
    cabecera = request.headers.get("authorization", "")
    esquema, _, valor = cabecera.partition(" ")
    if esquema.lower() != "basic" or not valor.strip():
        raise NoAutenticado()
    try:
        bruto = base64.b64decode(valor.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        raise NoAutenticado() from None
    usuario, sep, clave = bruto.partition(":")
    if not sep:
        raise NoAutenticado()
    return usuario, clave


async def autenticar(request: Request, _basic=Depends(_esquema_basic)) -> Autenticado:
    usuario, clave = _credenciales(request)
    # Sesión propia y breve: no interfiere con la transacción del endpoint.
    async with sessionmaker()() as session:
        fila = (
            await session.execute(select(Usuario).where(Usuario.username == usuario))
        ).scalar_one_or_none()
    hash_ = fila.password if fila else _HASH_FALSO
    # BCrypt consume CPU (~100 ms): fuera del bucle de eventos.
    valido = await asyncio.to_thread(_verificar, clave, hash_)
    if fila is None or not valido:
        raise NoAutenticado()
    return Autenticado(username=fila.username, roles=[fila.rol])


async def requiere_autenticado(u: Autenticado = Depends(autenticar)) -> Autenticado:
    return u


async def requiere_lectura(u: Autenticado = Depends(autenticar)) -> Autenticado:
    if not ({Rol.ROLE_USER.value, Rol.ROLE_ADMIN.value} & set(u.roles)):
        raise SinPermiso()
    return u


async def requiere_admin(u: Autenticado = Depends(autenticar)) -> Autenticado:
    if Rol.ROLE_ADMIN.value not in u.roles:
        raise SinPermiso()
    return u


async def sembrar_usuarios(admin_password: str, user_password: str) -> None:
    """Crea admin y user si no existen. Seguro con varios procesos arrancando a la vez."""
    async with sessionmaker()() as session:
        for username, clave, rol in (
            ("admin", admin_password, Rol.ROLE_ADMIN),
            ("user", user_password, Rol.ROLE_USER),
        ):
            existe = (
                await session.execute(select(Usuario.id).where(Usuario.username == username))
            ).first()
            if existe:
                continue
            hash_ = await asyncio.to_thread(hashear, clave)
            res = await session.execute(
                text(
                    "INSERT INTO usuarios (username, password, rol) "
                    "VALUES (:u, :p, :r) ON CONFLICT (username) DO NOTHING"
                ),
                {"u": username, "p": hash_, "r": rol.value},
            )
            if res.rowcount:  # 0 si otro proceso se adelantó
                log.info("Usuario inicial creado: %s", username)
        await session.commit()
