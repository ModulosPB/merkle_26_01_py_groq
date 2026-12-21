"""Acceso a datos.

Las operaciones que varios procesos pueden disputarse (reclamar un prompt,
guardar su resultado, arrancar o finalizar un trabajo) son sentencias SQL
atómicas: el motor decide quién gana, no un `synchronized`.
"""
from datetime import datetime

from sqlalchemy import func, insert, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import RecursoNoEncontrado, TrabajoNoProcesable
from app.groq_client import PREFIJO_ERROR
from app.models import (
    EstadoPrompt,
    EstadoTrabajo,
    Prompt,
    Respuesta,
    Trabajo,
)


# --------------------------------------------------------------------------
# Consultas
# --------------------------------------------------------------------------
async def listar_trabajos(s: AsyncSession) -> list[Trabajo]:
    return list((await s.execute(select(Trabajo).order_by(Trabajo.id))).scalars())


async def buscar_trabajo(s: AsyncSession, trabajo_id: int) -> Trabajo:
    t = await s.get(Trabajo, trabajo_id)
    if t is None:
        raise RecursoNoEncontrado(f"No existe el trabajo con id {trabajo_id}")
    return t


async def listar_prompts(s: AsyncSession, trabajo_id: int) -> list[Prompt]:
    await buscar_trabajo(s, trabajo_id)
    q = select(Prompt).where(Prompt.trabajo_id == trabajo_id).order_by(Prompt.id)
    return list((await s.execute(q)).scalars())


async def listar_respuestas(s: AsyncSession, trabajo_id: int) -> list[Respuesta]:
    await buscar_trabajo(s, trabajo_id)
    q = (
        select(Respuesta)
        .join(Prompt, Prompt.id == Respuesta.prompt_id)
        .where(Prompt.trabajo_id == trabajo_id)
        .order_by(Respuesta.prompt_id)
    )
    return list((await s.execute(q)).scalars())


async def obtener_progreso(s: AsyncSession, trabajo_id: int) -> dict[str, int]:
    await buscar_trabajo(s, trabajo_id)
    q = (
        select(Prompt.estado, func.count())
        .where(Prompt.trabajo_id == trabajo_id)
        .group_by(Prompt.estado)
    )
    cuentas = {estado: n for estado, n in (await s.execute(q)).all()}
    return {
        "total": sum(cuentas.values()),
        "pendientes": cuentas.get(EstadoPrompt.PENDIENTE.value, 0),
        "procesando": cuentas.get(EstadoPrompt.PROCESANDO.value, 0),
        "completados": cuentas.get(EstadoPrompt.COMPLETADO.value, 0),
        "errores": cuentas.get(EstadoPrompt.ERROR.value, 0),
    }


# --------------------------------------------------------------------------
# Importación (transaccional: o se guarda todo o no se guarda nada)
# --------------------------------------------------------------------------
async def crear_trabajo(s: AsyncSession, nombre: str, preguntas: list[str]) -> Trabajo:
    trabajo = Trabajo(
        nombre=nombre,
        fecha_creacion=datetime.now(),
        estado=EstadoTrabajo.PENDIENTE.value,
    )
    s.add(trabajo)
    await s.flush()
    await s.execute(
        insert(Prompt),
        [
            {
                "texto": p,
                "estado": EstadoPrompt.PENDIENTE.value,
                "trabajo_id": trabajo.id,
                "mensaje_error": None,
            }
            for p in preguntas
        ],
    )
    await s.commit()
    return trabajo


# --------------------------------------------------------------------------
# Arranque de un trabajo
# --------------------------------------------------------------------------
async def iniciar_trabajo(s: AsyncSession, trabajo_id: int) -> None:
    """PENDIENTE -> PROCESANDO de forma atómica.

    Si dos peticiones (aunque lleguen a procesos distintos) intentan arrancar el
    mismo trabajo, solo una cumple `estado = 'PENDIENTE'`; la otra recibe 409.
    """
    r = await s.execute(
        text(
            "UPDATE trabajo SET estado = 'PROCESANDO' "
            "WHERE id = :id AND estado = 'PENDIENTE' RETURNING id"
        ),
        {"id": trabajo_id},
    )
    if r.first() is not None:
        await s.commit()
        return
    await s.rollback()
    t = await buscar_trabajo(s, trabajo_id)  # 404 si no existe
    raise TrabajoNoProcesable(
        f"El trabajo {trabajo_id} no puede procesarse: su estado es {t.estado}"
    )


# --------------------------------------------------------------------------
# Reintento de los prompts con error
# --------------------------------------------------------------------------
# Errores que se arreglan solos esperando: 429, 5xx y fallos de conexión. Los demás
# (401 clave, 404 modelo, 400 petición, respuesta cortada por GROQ_MAX_TOKENS...) darían
# el mismo resultado hasta que alguien cambie la configuración.
_PATRON_TRANSITORIO = "^" + PREFIJO_ERROR + " (429|5[0-9][0-9])[ :]"
_SQL_TRANSITORIO = (
    " AND ((mensaje_error ~ :patron AND mensaje_error NOT LIKE '%cortada por el límite%')"
    " OR mensaje_error LIKE 'No se ha podido establecer comunicación%')"
)


async def reintentar_trabajo(s: AsyncSession, trabajo_id: int, todos: bool = False) -> int:
    """FINALIZADO_CON_ERRORES -> PROCESANDO y los prompts ERROR vuelven a PENDIENTE.

    Todo en una transacción: si dos peticiones (de cualquier proceso) lo intentan a la vez,
    solo una cumple `estado = 'FINALIZADO_CON_ERRORES'`; la otra recibe 409. Si no hay
    ningún prompt que reintentar, no se cambia nada. Devuelve cuántos prompts se reintentan.
    """
    r = await s.execute(
        text(
            "UPDATE trabajo SET estado = 'PROCESANDO' "
            "WHERE id = :id AND estado = 'FINALIZADO_CON_ERRORES' RETURNING id"
        ),
        {"id": trabajo_id},
    )
    if r.first() is None:
        await s.rollback()
        t = await buscar_trabajo(s, trabajo_id)  # 404 si no existe
        raise TrabajoNoProcesable(
            f"El trabajo {trabajo_id} no puede reintentarse: su estado es {t.estado} "
            "(solo se reintentan los trabajos FINALIZADO_CON_ERRORES)"
        )
    filtro = "" if todos else _SQL_TRANSITORIO
    params: dict = {"id": trabajo_id}
    if not todos:
        params["patron"] = _PATRON_TRANSITORIO
    r = await s.execute(
        text(
            "UPDATE prompt SET estado = 'PENDIENTE', mensaje_error = NULL, "
            "procesando_desde = NULL "
            "WHERE trabajo_id = :id AND estado = 'ERROR'" + filtro + " RETURNING id"
        ),
        params,
    )
    n = len(r.all())
    if n == 0:
        await s.rollback()
        raise TrabajoNoProcesable(
            f"El trabajo {trabajo_id} no tiene prompts con error transitorio (429, 5xx o "
            "conexión) que reintentar; usa ?incluir=todos para reintentar también el resto"
        )
    await s.commit()
    return n


# --------------------------------------------------------------------------
# Cola de prompts (la usan los procesadores, con sesiones cortas)
# --------------------------------------------------------------------------
_RECLAMAR = text(
    """
    UPDATE prompt
       SET estado = 'PROCESANDO', procesando_desde = now()
     WHERE id = (
            SELECT id FROM prompt
             WHERE trabajo_id = :t
               AND ( estado = 'PENDIENTE'
                     OR (estado = 'PROCESANDO'
                         AND procesando_desde <= now() - make_interval(secs => :lease)) )
             ORDER BY id
               FOR UPDATE SKIP LOCKED
             LIMIT 1)
 RETURNING id, texto
    """
)


async def reclamar_siguiente(s: AsyncSession, trabajo_id: int, lease_s: float):
    """Toma el siguiente prompt PENDIENTE (o abandonado) sin bloquear a los demás.

    FOR UPDATE SKIP LOCKED hace que dos procesadores nunca obtengan el mismo
    prompt, esté cada uno en el proceso que esté. Equivale a
    obtenerSiguientePendiente() de la versión Java, sin `synchronized`.
    """
    fila = (await s.execute(_RECLAMAR, {"t": trabajo_id, "lease": lease_s})).first()
    await s.commit()
    return fila  # (id, texto) o None


async def guardar_respuesta(s: AsyncSession, prompt_id: int, texto: str) -> bool:
    """Guarda la respuesta y marca el prompt COMPLETADO en una sola transacción.

    Devuelve False si el prompt ya no estaba PROCESANDO (otro procesador lo
    resolvió tras vencer el `lease`): en ese caso no se duplica nada.
    """
    r = await s.execute(
        text(
            "UPDATE prompt SET estado = 'COMPLETADO', mensaje_error = NULL, "
            "procesando_desde = NULL "
            "WHERE id = :id AND estado = 'PROCESANDO' RETURNING trabajo_id"
        ),
        {"id": prompt_id},
    )
    fila = r.first()
    if fila is None:
        await s.rollback()
        return False
    await s.execute(
        text(
            "INSERT INTO respuesta (texto, fecha_creacion, prompt_id) "
            "VALUES (:texto, :fecha, :pid) ON CONFLICT (prompt_id) DO NOTHING"
        ),
        {"texto": texto, "fecha": datetime.now(), "pid": prompt_id},
    )
    await s.commit()
    await _actualizar_estado_trabajo(s, fila.trabajo_id)
    return True


async def marcar_error(s: AsyncSession, prompt_id: int, mensaje: str) -> bool:
    r = await s.execute(
        text(
            "UPDATE prompt SET estado = 'ERROR', mensaje_error = :m, "
            "procesando_desde = NULL "
            "WHERE id = :id AND estado = 'PROCESANDO' RETURNING trabajo_id"
        ),
        {"id": prompt_id, "m": mensaje[:1000]},
    )
    fila = r.first()
    if fila is None:
        await s.rollback()
        return False
    await s.commit()
    await _actualizar_estado_trabajo(s, fila.trabajo_id)
    return True


async def liberar_prompt(s: AsyncSession, prompt_id: int) -> None:
    """Devuelve un prompt a PENDIENTE (parada ordenada del proceso)."""
    await s.execute(
        text(
            "UPDATE prompt SET estado = 'PENDIENTE', procesando_desde = NULL "
            "WHERE id = :id AND estado = 'PROCESANDO'"
        ),
        {"id": prompt_id},
    )
    await s.commit()


async def _actualizar_estado_trabajo(s: AsyncSession, trabajo_id: int) -> None:
    """Cierra el trabajo cuando ya no quedan prompts PENDIENTE ni PROCESANDO.

    Se ejecuta en una transacción DISTINTA de la que cambió el prompt (después
    de su commit). Así, si dos procesos terminan los dos últimos prompts a la
    vez, el que haga commit en segundo lugar ve ya los dos resultados y cierra
    el trabajo: ninguno se queda esperando al otro.
    """
    await s.execute(
        text(
            """
            UPDATE trabajo
               SET estado = CASE
                     WHEN EXISTS (SELECT 1 FROM prompt
                                   WHERE trabajo_id = :t AND estado = 'ERROR')
                     THEN 'FINALIZADO_CON_ERRORES' ELSE 'FINALIZADO' END
             WHERE id = :t AND estado = 'PROCESANDO'
               AND NOT EXISTS (SELECT 1 FROM prompt
                                WHERE trabajo_id = :t
                                  AND estado IN ('PENDIENTE', 'PROCESANDO'))
            """
        ),
        {"t": trabajo_id},
    )
    await s.commit()


async def buscar_trabajos_huerfanos(
    s: AsyncSession, inactividad_s: float, lease_s: float
) -> list[int]:
    """Trabajos PROCESANDO que nadie está atendiendo y aún tienen trabajo por hacer."""
    q = text(
        """
        SELECT t.id FROM trabajo t
         WHERE t.estado = 'PROCESANDO'
           AND NOT EXISTS (SELECT 1 FROM prompt p
                            WHERE p.trabajo_id = t.id AND p.estado = 'PROCESANDO'
                              AND p.procesando_desde > now() - make_interval(secs => :inact))
           AND EXISTS (SELECT 1 FROM prompt p
                        WHERE p.trabajo_id = t.id
                          AND (p.estado = 'PENDIENTE'
                               OR (p.estado = 'PROCESANDO'
                                   AND p.procesando_desde <= now() - make_interval(secs => :lease))))
         ORDER BY t.id
        """
    )
    filas = (await s.execute(q, {"inact": inactividad_s, "lease": lease_s})).all()
    await s.rollback()
    return [f.id for f in filas]
