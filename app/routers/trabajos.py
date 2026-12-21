from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app import repositorio as repo
from app.config import get_settings
from app.csv_import import extraer_preguntas, validar_nombre
from app.db import get_session
from app.schemas import PromptOut, ProgresoOut, RespuestaOut, TrabajoOut
from app.security import requiere_admin, requiere_lectura

router = APIRouter(prefix="/trabajos", tags=["trabajos"])


# --- Escritura (solo ROLE_ADMIN) ------------------------------------------
@router.post(
    "/importar",
    response_model=TrabajoOut,
    status_code=201,
    dependencies=[Depends(requiere_admin)],
)
async def importar_trabajo(
    nombre: str | None = Form(None),
    fichero: UploadFile | None = File(None),
    session: AsyncSession = Depends(get_session),
):
    """Crea un trabajo a partir de un CSV (multipart/form-data: nombre + fichero)."""
    nombre = validar_nombre(nombre)
    contenido = await fichero.read() if fichero is not None else None
    preguntas = extraer_preguntas(contenido, get_settings().max_preguntas_csv)
    trabajo = await repo.crear_trabajo(session, nombre, preguntas)
    return TrabajoOut.de(trabajo)


@router.post(
    "/{id}/procesar",
    response_class=PlainTextResponse,
    dependencies=[Depends(requiere_admin)],
)
async def procesar_trabajo(
    id: int, request: Request, session: AsyncSession = Depends(get_session)
):
    """Marca el trabajo PROCESANDO (atómico) y lanza sus tareas en este proceso."""
    await repo.iniciar_trabajo(session, id)  # 404 si no existe, 409 si no está PENDIENTE
    request.app.state.procesador.iniciar(id)
    return PlainTextResponse(f"Procesamiento del trabajo {id} iniciado")


@router.post(
    "/{id}/reintentar",
    response_class=PlainTextResponse,
    dependencies=[Depends(requiere_admin)],
)
async def reintentar_trabajo(
    id: int,
    request: Request,
    incluir: Literal["transitorios", "todos"] = Query(
        "transitorios",
        description="transitorios: solo errores 429, 5xx y de conexión; "
        "todos: cualquier prompt en ERROR (úsalo tras corregir la clave o el modelo)",
    ),
    session: AsyncSession = Depends(get_session),
):
    """Vuelve a enviar los prompts con error de un trabajo FINALIZADO_CON_ERRORES.

    Atómico: 404 si no existe; 409 si no está FINALIZADO_CON_ERRORES o no hay nada que
    reintentar. Los prompts ya completados no se vuelven a enviar.
    """
    n = await repo.reintentar_trabajo(session, id, todos=(incluir == "todos"))
    request.app.state.procesador.iniciar(id)
    return PlainTextResponse(f"Reintento del trabajo {id} iniciado: {n} prompts")


# --- Lectura (ROLE_USER o ROLE_ADMIN) -------------------------------------
@router.get("", response_model=list[TrabajoOut], dependencies=[Depends(requiere_lectura)])
async def listar_trabajos(session: AsyncSession = Depends(get_session)):
    return [TrabajoOut.de(t) for t in await repo.listar_trabajos(session)]


@router.get("/{id}", response_model=TrabajoOut, dependencies=[Depends(requiere_lectura)])
async def obtener_trabajo(id: int, session: AsyncSession = Depends(get_session)):
    return TrabajoOut.de(await repo.buscar_trabajo(session, id))


@router.get(
    "/{id}/prompts", response_model=list[PromptOut], dependencies=[Depends(requiere_lectura)]
)
async def listar_prompts(id: int, session: AsyncSession = Depends(get_session)):
    return [PromptOut.de(p) for p in await repo.listar_prompts(session, id)]


@router.get(
    "/{id}/respuestas",
    response_model=list[RespuestaOut],
    dependencies=[Depends(requiere_lectura)],
)
async def listar_respuestas(id: int, session: AsyncSession = Depends(get_session)):
    return [RespuestaOut.de(r) for r in await repo.listar_respuestas(session, id)]


@router.get(
    "/{id}/progreso", response_model=ProgresoOut, dependencies=[Depends(requiere_lectura)]
)
async def obtener_progreso(id: int, session: AsyncSession = Depends(get_session)):
    return await repo.obtener_progreso(session, id)
