"""Datos de ejemplo para desarrollar un cliente sin gastar llamadas a Groq.

Se cargan UNA sola vez, solo si la base de datos no tiene ningún trabajo
(CARGAR_DATOS_DEMO=true). Son filas normales: nada de esto se envía a Groq y los
textos de las respuestas están escritos a mano. La marca "AutoNova" es ficticia.

Cubren todos los estados que una interfaz debe saber pintar:

    FINALIZADO              respuestas con Markdown (títulos, listas, tabla)
    FINALIZADO_CON_ERRORES  prompts COMPLETADO y prompts ERROR (429 y 401)
    PROCESANDO              completados, uno en curso y pendientes (barra de progreso)
    PENDIENTE               listo para pulsar "Procesar" (esto sí llama a Groq)
"""
from datetime import datetime, timedelta

from sqlalchemy import func, select, text

from app.db import sessionmaker
from app.models import (
    EstadoPrompt,
    EstadoTrabajo,
    Prompt,
    Respuesta,
    Trabajo,
)

_LOCK_DEMO = 727_274_002

_AVISO = "> *Texto de ejemplo escrito a mano para desarrollar la interfaz; no lo ha generado Groq.*\n\n"

_RESPUESTA_GENERAL = _AVISO + """## Percepción general de AutoNova

AutoNova se percibe como una marca **cercana y práctica**, asociada a:

- Buena relación calidad-precio.
- Diseño sobrio y fiable.
- Una red de talleres extensa.

Entre los puntos de mejora aparecen la *imagen de marca* y la oferta eléctrica.
"""

_RESPUESTA_COMPARATIVA = _AVISO + """## AutoNova frente a la competencia

| Aspecto | AutoNova | Competidor A | Competidor B |
|---|---|---|---|
| Precio | Medio | Alto | Bajo |
| Fiabilidad | Alta | Alta | Media |
| Imagen | Neutra | Premium | Económica |

**Conclusión:** compite sobre todo en *equilibrio* entre precio y fiabilidad.
"""

_RESPUESTA_LISTA = _AVISO + """## Atributos más citados

1. **Fiabilidad** — la mención más frecuente.
2. **Consumo contenido**.
3. **Valor de reventa**.

Otros atributos, como la tecnología a bordo, se citan con menos frecuencia.
"""

_RESPUESTA_CRITICAS = _AVISO + """## Críticas habituales

- Interior poco *aspiracional*.
- Pocas versiones eléctricas.
- Equipamiento tecnológico por debajo de la media.

> Las críticas se concentran en la gama alta.
"""

_RESPUESTA_CORTA = _AVISO + "Respuesta breve de ejemplo."


def _prompt(trabajo: Trabajo, texto: str, estado: EstadoPrompt, error: str | None = None) -> Prompt:
    return Prompt(
        texto=texto,
        estado=estado.value,
        trabajo_id=trabajo.id,
        mensaje_error=error,
        procesando_desde=None,
    )


async def cargar_datos_demo(incluir_en_curso: bool = True) -> bool:
    """Devuelve True si cargó los datos, False si ya había trabajos.

    Seguro con varios procesos arrancando a la vez (bloqueo consultivo).
    `incluir_en_curso=False` omite el trabajo PROCESANDO: si la vigilancia de
    huérfanos estuviera activa, lo reanudaría y gastaría llamadas reales.
    """
    ahora = datetime.now()
    async with sessionmaker()() as s:
        async with s.begin():
            await s.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _LOCK_DEMO})
            hay = (await s.execute(select(func.count()).select_from(Trabajo))).scalar_one()
            if hay:
                return False

            async def crear(nombre: str, estado: EstadoTrabajo, hace: timedelta) -> Trabajo:
                t = Trabajo(nombre=nombre, estado=estado.value, fecha_creacion=ahora - hace)
                s.add(t)
                await s.flush()
                return t

            async def anadir(t: Trabajo, texto: str, estado: EstadoPrompt,
                             respuesta: str | None = None, error: str | None = None,
                             hace: timedelta = timedelta(minutes=1)) -> None:
                p = _prompt(t, texto, estado, error)
                s.add(p)
                await s.flush()
                if respuesta is not None:
                    s.add(Respuesta(texto=respuesta, fecha_creacion=ahora - hace, prompt_id=p.id))

            C, E, P, X = (EstadoPrompt.COMPLETADO, EstadoPrompt.ERROR,
                          EstadoPrompt.PENDIENTE, EstadoPrompt.PROCESANDO)

            # 1) Terminado, con respuestas en Markdown
            t1 = await crear("Demo · AutoNova en España", EstadoTrabajo.FINALIZADO, timedelta(days=2))
            await anadir(t1, "¿Cuál es la percepción general de AutoNova en España?", C, _RESPUESTA_GENERAL)
            await anadir(t1, "¿Cómo se compara AutoNova con sus competidores?", C, _RESPUESTA_COMPARATIVA)
            await anadir(t1, "¿Qué atributos se asocian más a AutoNova?", C, _RESPUESTA_LISTA)
            await anadir(t1, "¿Cuáles son las principales críticas a AutoNova?", C, _RESPUESTA_CRITICAS)

            # 2) Terminado con errores (formato real del mensaje que guarda la API)
            t2 = await crear("Demo · Con errores de Groq", EstadoTrabajo.FINALIZADO_CON_ERRORES,
                             timedelta(days=1))
            await anadir(t2, "¿Qué imagen tiene AutoNova entre los jóvenes?", C, _RESPUESTA_CORTA)
            await anadir(t2, "¿Cómo se valora la fiabilidad de AutoNova?", C, _RESPUESTA_CORTA)
            await anadir(t2, "¿Qué opinan los clientes del servicio posventa?", C, _RESPUESTA_CORTA)
            await anadir(t2, "¿Cómo se percibe el precio de AutoNova?", E,
                         error="OpenAI HTTP 429 (rate_limit_exceeded): Rate limit reached for model `openai/gpt-oss-120b` in organization `org_xxx` on requests per minute (RPM): Limit 10")
            await anadir(t2, "¿Qué modelos de AutoNova son los más valorados?", E,
                         error="OpenAI HTTP 401 (invalid_api_key): Invalid API Key")

            # 3) En curso (estático: nadie lo procesa)
            if incluir_en_curso:
                t3 = await crear("Demo · En curso", EstadoTrabajo.PROCESANDO, timedelta(hours=2))
                await anadir(t3, "¿Qué valores transmite AutoNova?", C, _RESPUESTA_CORTA)
                await anadir(t3, "¿Cómo es la imagen de AutoNova en el medio rural?", C, _RESPUESTA_CORTA)
                await anadir(t3, "¿Qué opinión hay sobre el diseño de AutoNova?", X)
                await anadir(t3, "¿Cómo se percibe la seguridad de AutoNova?", P)
                await anadir(t3, "¿Qué se opina de su gama eléctrica?", P)
                await anadir(t3, "¿Qué se opina de su valor de reventa?", P)

            # 4) Pendiente: listo para procesar (esto SÍ llama a Groq)
            t4 = await crear("Demo · Listo para procesar", EstadoTrabajo.PENDIENTE, timedelta(minutes=5))
            await anadir(t4, "Resume en una frase la percepción de la marca Toyota en España.", P)
            await anadir(t4, "Indica en una frase tres atributos asociados a la marca Renault en España.", P)
            await anadir(t4, "Resume en una frase la imagen de la marca Volkswagen en España.", P)
    return True
