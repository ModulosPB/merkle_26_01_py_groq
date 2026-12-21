"""Esquemas JSON. Los nombres de los campos son los mismos que en la API Java."""
from datetime import datetime

from pydantic import BaseModel

from app.models import Prompt, Respuesta, Trabajo


class TrabajoOut(BaseModel):
    id: int
    nombre: str
    fechaCreacion: datetime
    estado: str

    @classmethod
    def de(cls, t: Trabajo) -> "TrabajoOut":
        return cls(id=t.id, nombre=t.nombre, fechaCreacion=t.fecha_creacion, estado=t.estado)


class PromptOut(BaseModel):
    id: int
    texto: str
    estado: str
    mensajeError: str | None

    @classmethod
    def de(cls, p: Prompt) -> "PromptOut":
        return cls(id=p.id, texto=p.texto, estado=p.estado, mensajeError=p.mensaje_error)


class RespuestaOut(BaseModel):
    id: int
    texto: str
    fechaCreacion: datetime
    promptId: int

    @classmethod
    def de(cls, r: Respuesta) -> "RespuestaOut":
        return cls(id=r.id, texto=r.texto, fechaCreacion=r.fecha_creacion, promptId=r.prompt_id)


class ProgresoOut(BaseModel):
    total: int
    pendientes: int
    procesando: int
    completados: int
    errores: int


class UsuarioActualOut(BaseModel):
    username: str
    roles: list[str]
