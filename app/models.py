"""Modelo de datos: Trabajo -> Prompt -> Respuesta, más Usuario y el limitador."""
import enum
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class EstadoTrabajo(str, enum.Enum):
    PENDIENTE = "PENDIENTE"
    PROCESANDO = "PROCESANDO"
    FINALIZADO = "FINALIZADO"
    FINALIZADO_CON_ERRORES = "FINALIZADO_CON_ERRORES"


class EstadoPrompt(str, enum.Enum):
    PENDIENTE = "PENDIENTE"
    PROCESANDO = "PROCESANDO"
    COMPLETADO = "COMPLETADO"
    ERROR = "ERROR"


class Rol(str, enum.Enum):
    ROLE_USER = "ROLE_USER"
    ROLE_ADMIN = "ROLE_ADMIN"


class Base(DeclarativeBase):
    pass


class Trabajo(Base):
    __tablename__ = "trabajo"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    nombre: Mapped[str] = mapped_column(String(100), nullable=False)
    # Hora local del servidor, sin zona (igual que LocalDateTime en Java).
    fecha_creacion: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    estado: Mapped[str] = mapped_column(String(30), nullable=False)


class Prompt(Base):
    __tablename__ = "prompt"
    __table_args__ = (Index("ix_prompt_trabajo_estado_id", "trabajo_id", "estado", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    texto: Mapped[str] = mapped_column(String(2000), nullable=False)
    estado: Mapped[str] = mapped_column(String(30), nullable=False)
    trabajo_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("trabajo.id"), nullable=False
    )
    mensaje_error: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    # Cuándo lo reclamó un procesador (para detectar procesos caídos).
    procesando_desde: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class Respuesta(Base):
    __tablename__ = "respuesta"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    texto: Mapped[str] = mapped_column(Text, nullable=False)
    fecha_creacion: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    prompt_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("prompt.id"), nullable=False, unique=True
    )


class Usuario(Base):
    __tablename__ = "usuarios"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    username: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    password: Mapped[str] = mapped_column(String(100), nullable=False)  # BCrypt
    rol: Mapped[str] = mapped_column(String(20), nullable=False)
