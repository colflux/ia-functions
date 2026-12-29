"""El motor del chat: ejecuta la entrada `texto` de una arquitectura.

Le da al modelo una lista cerrada de herramientas (locales y remotas, vía el
ToolRegistry), ejecuta las que decida usar, y deja que redacte la respuesta
final con esos resultados. El modelo nunca ejecuta nada directamente.

Qué agente responde, con qué prompt, modelo, herramientas y vueltas, y qué se
hace antes y después lo dice la definición; cada parte es una pieza de
`piezas/`. Aquí queda lo que ninguna arquitectura puede cambiar: la sesión,
«confirmo», el historial, el guardado del turno, la propuesta pendiente, la
ejecución de herramientas y las fuentes sin repetir.

El orquestador es una sola instancia para todo el servicio: lo que cambia en
cada pregunta vive en su Turno, nunca en self.

Con `consultas_a_la_vez`, lo que el modelo pide en una vuelta se ejecuta en varios hilos. En ellos solo
corre la herramienta: el Turno, los ajustes y las piezas se tocan antes y después, en orden y en el hilo
de la pregunta."""

import logging
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import Future
from contextvars import copy_context
from dataclasses import dataclass, field, replace
from functools import partial
from threading import Thread
from typing import Any

from app.arquitecturas import PROMPT_GENERAL as SYSTEM_PROMPT
from app.domain.arquitectura.catalogo import (
    HERRAMIENTA_DE_CARGA, MAX_CONSULTAS_DE_APOYO, RUTA_FUERA, RUTA_POR_DEFECTO,
)
from app.domain.arquitectura.definicion import Agente, Arquitectura, Ruta
from app.domain.arquitectura.por_defecto import arquitectura_por_defecto
from app.domain.models import Message, ModelReply, PendingConfirmation, ToolCall
from app.domain.ports.clasificador_intencion import ClasificadorIntencion
from app.domain.ports.conversation_repository import ConversationRepository
from app.domain.ports.llm_provider import LLMProvider
from app.domain.ports.user_directory import UserDirectory
from app.domain.services.consumo import es_anonimo
from app.domain.services.contexto import autorizacion_actual
from app.domain.services.piezas import Servicios, construir
from app.domain.services.piezas.cierre import (
    INDICACION_CIERRE, INDICACION_ESCRITAS, NOTA_REPETIDA, NOTA_SIN_MAS_BUSQUEDAS, consultas_escritas, es_respuesta,
    sin_restos,
)
from app.domain.services.piezas.declaraciones import declarar
from app.domain.services.piezas.diccionario_previo import DiccionarioPrevio
from app.domain.services.piezas.oferta_excel import AVISO_EXCEL, acepta_excel
from app.domain.services.piezas.prompt_por_pregunta import prompt_inicial
from app.domain.services.piezas.registro import INDICACION_REGISTRO, exige_la_herramienta
from app.domain.services.piezas.seleccion_herramientas import SeleccionHerramientas, agregar
from app.domain.services.piezas.turno import (
    Ajuste, ElegirRuta, PasoPrevio, Rastro, Responder, Turno, canal_de, clave_consulta,
)
from app.domain.services.piezas.varios_agentes import (
    INDICACIONES_UNION, Cupo, a_la_vez, con_aviso, indicaciones_agente, juntar, mensaje_union, repartir,
    texto_final, turno_de_agente,
)
from app.domain.services.tool_registry import ToolRegistry

logger = logging.getLogger("uvicorn.error")

HISTORY_TURNS = 6
HISTORY_MINUTES = 30
HISTORY_MAX_CHARS = 6000

CONFIRMATIONS = {"confirmo", "confirmar", "si confirmo", "sí confirmo", "sí, confirmo"}


def _acotar_historial(mensajes: list[Message], tope: int) -> list[Message]:
    """Deja los mensajes más recientes que quepan en tope caracteres. Acotar por
    tamaño y no solo por número de turnos es lo que evita que una sola respuesta
    larga (un listado de sitios, por ejemplo) arrastre el límite de tokens del
    proveedor en las preguntas siguientes."""
    acumulado = 0
    recortado: list[Message] = []
    for m in reversed(mensajes):
        largo = len(m.text or "")
        if recortado and acumulado + largo > tope:
            break
        acumulado += largo
        recortado.append(m)
    return list(reversed(recortado))


_APOYO = Cupo(MAX_CONSULTAS_DE_APOYO)  # uno para todas las preguntas del servicio


def _ejecutar_a_la_vez(tareas: list[Callable[[], Any]], tope: int) -> list[Any]:
    """El resultado de cada tarea, en su orden. Trabajan el hilo de la pregunta y hasta `tope` - 1 de apoyo;
    si el servicio no tiene libres, las hace todas el de la pregunta. Lo que una lance se lanza aquí.

    Cada hilo de apoyo corre con una copia del contexto de quien llama: ahí van la sesión de la persona y
    la conversación a la que se carga el consumo."""
    futuros: list[Future] = [Future() for _ in tareas]
    pendientes = deque(zip(futuros, tareas))
    cupo = _APOYO

    def atender() -> None:
        while True:
            try:
                futuro, tarea = pendientes.popleft()
            except IndexError:  # ya no queda ninguna
                return
            try:
                futuro.set_result(tarea())
            except BaseException as exc:
                futuro.set_exception(exc)

    def apoyar() -> None:
        try:
            atender()
        finally:
            cupo.devolver()

    for _ in range(min(tope, len(tareas)) - 1):
        if not cupo.tomar(1):
            break
        try:
            Thread(target=copy_context().run, args=(apoyar,), name="consulta", daemon=True).start()
        except RuntimeError:  # no se pudo crear: su parte la hacen los demás
            cupo.devolver()
            break
    atender()
    return [futuro.result() for futuro in futuros]


@dataclass
class _Consulta:
    """Una herramienta que pidió el modelo."""
    pedida: ToolCall  # como la pidió: así se reconoce si la repite
    call: ToolCall    # como se ejecuta, revisada por los ajustes
    avisos: list[str] = field(default_factory=list)
    repetida: bool = False  # el modelo ya tiene su resultado, o lo recibe en esta misma vuelta
    frenada: bool = False   # ya se buscó antes de preguntarle, y no le quedan más búsquedas
    permitida: bool = True  # el agente la tiene disponible


@dataclass(frozen=True)
class _AgenteListo:
    """Un agente de la definición con sus piezas ya construidas."""
    definicion: Agente
    seleccion: SeleccionHerramientas
    antes: tuple[PasoPrevio, ...]
    ajustes: tuple[Ajuste, ...]


class AgentOrchestrator:
    def __init__(
        self,
        llm: LLMProvider,
        tools: ToolRegistry,
        conversations: ConversationRepository,
        router=None,
        reglas=None,
        descargas=None,
        system_prompt: str | None = None,
        definicion: Arquitectura | None = None,
        modelos: Mapping[str, LLMProvider] | None = None,
        clasificador: ClasificadorIntencion | None = None,
        usuarios: UserDirectory | None = None,
    ) -> None:
        """`definicion` None = el bot de hoy. `modelos` lleva el proveedor de cada agente que no
        usa `llm`. `system_prompt` None = el de la definición; la evaluación inyecta otro por corrida.
        `clasificador` solo hace falta si la definición trae pasos que clasifican, y `usuarios`, si trae
        «excel_con_sesion»."""
        definicion = definicion or arquitectura_por_defecto(SYSTEM_PROMPT)
        entrada = definicion.entradas["texto"]
        self._nombre = definicion.nombre
        self._respuestas = definicion.respuestas
        # Una entrada con «agente» es una entrada con una sola ruta.
        self._rutas = entrada.rutas or {RUTA_POR_DEFECTO: Ruta(RUTA_POR_DEFECTO, agente=entrada.agente)}
        fuera = self._rutas.get(RUTA_FUERA)
        self._texto_fuera = self._respuestas[fuera.respuesta] if fuera and fuera.respuesta else None
        agentes = entrada.agentes
        if system_prompt and len(agentes) != 1:
            raise ValueError(f"No se puede inyectar system_prompt en la arquitectura «{definicion.nombre}»: su entrada "
                             f"«texto» lleva a {len(agentes)} agentes ({', '.join(agentes) or 'ninguno'}) y debe "
                             "llevar a uno solo.")
        self._system_prompt = system_prompt
        self._llm = llm
        self._modelos = dict(modelos or {})
        self._tools = tools
        self._conversations = conversations
        self._descargas = descargas
        servicios = Servicios(tools, reglas, clasificador, usuarios)
        self._pasos = construir(entrada.pasos, servicios)
        self._salida = construir(entrada.salida, servicios)
        self._agentes = {nombre: _AgenteListo(agente, SeleccionHerramientas(agente.herramientas, router),
                                              construir(agente.antes, servicios), construir(agente.ajustes, servicios))
                         for nombre, agente in ((n, definicion.agentes[n]) for n in agentes)}
        self._diccionarios = {ruta.nombre: DiccionarioPrevio(tools, **ruta.varios.diccionario)
                              for ruta in self._rutas.values() if ruta.varios}

    def respond(self, question: str, external_user_id: str, autorizacion: str | None = None,
                rastro: Rastro | None = None) -> dict:
        """Con un `rastro`, deja en él la ruta, los agentes, los temas, las probabilidades y lo que se le
        ofreció al modelo. Lo usa la evaluación; la respuesta es la misma con él o sin él."""
        # La sesión la leen las herramientas que escriben (registrar mediciones);
        # el modelo no la ve.
        marca = autorizacion_actual.set(autorizacion)
        try:
            return self._responder(question, external_user_id, rastro or Rastro())
        finally:
            autorizacion_actual.reset(marca)

    def _responder(self, question: str, external_user_id: str, rastro: Rastro) -> dict:
        text = (question or "").strip()

        if text.lower().rstrip(".!") in CONFIRMATIONS:
            return self._resolve_confirmation(external_user_id)

        history = self._conversations.recent_messages(external_user_id, HISTORY_TURNS, HISTORY_MINUTES)
        acepta = acepta_excel(text, history)
        pregunta = text + (AVISO_EXCEL if acepta else "")
        turno = Turno(text, con_sesion=bool(autorizacion_actual.get()), canal=canal_de(external_user_id),
                      acepta_excel=acepta, historial=history,
                      sin_conversacion_propia=es_anonimo(external_user_id), texto_fuera=self._texto_fuera,
                      mensajes=[*_acotar_historial(history, HISTORY_MAX_CHARS), Message(role="user", text=pregunta)])

        for paso in self._pasos:
            decision = paso.decidir(turno)
            if isinstance(decision, Responder):
                self._registrar_ruta("(la respondió un paso)", None)
                return self._responder_fijo(external_user_id, text, decision.texto)
            if isinstance(decision, ElegirRuta):
                turno.ruta = decision.ruta
                if decision.final:
                    break

        ruta = self._ruta(turno.ruta)
        self._llenar_rastro(rastro, turno, ruta)
        if ruta.respuesta:
            self._registrar_ruta(ruta.nombre, None)
            return self._responder_fijo(external_user_id, text, self._respuestas[ruta.respuesta])
        if ruta.varios:
            unida = self._responder_con_varios(turno, ruta, external_user_id, rastro)
            if unida:
                return unida
        # Si los de una mixta no pudieron, la pregunta la atiende el general desde el principio.
        agente = ruta.agente or self._rutas[RUTA_POR_DEFECTO].agente
        rastro.agentes += (agente,)
        self._registrar_ruta(ruta.nombre, agente)
        return self._responder_con_agente(turno, self._agentes[agente], external_user_id, rastro)

    @staticmethod
    def _llenar_rastro(rastro: Rastro, turno: Turno, ruta: Ruta) -> None:
        """Los agentes no van aquí: cada uno se anota cuando se llama."""
        rastro.ruta, rastro.temas = ruta.nombre, turno.temas
        rastro.agentes = rastro.fallaron = rastro.ofrecidas = rastro.bloques = rastro.pedidas = ()
        if turno.clasificacion is not None:
            rastro.clasificada, rastro.causa = True, turno.clasificacion.causa
            rastro.es_del_tema = turno.clasificacion.es_del_tema
            rastro.probabilidades = dict(turno.clasificacion.temas)

    def _ruta(self, elegida: str | None) -> Ruta:
        if elegida is not None and elegida not in self._rutas:
            # Sin el nombre: lo que elige la ruta puede haberlo sacado del mensaje de la persona.
            logger.warning("ARQUITECTURA %s | un paso eligió una ruta que no existe; sigue por %s",
                           self._nombre, RUTA_POR_DEFECTO)
            elegida = None
        return self._rutas[elegida or RUTA_POR_DEFECTO]

    def _registrar_ruta(self, ruta: str, agente: str | None) -> None:
        logger.info("ARQUITECTURA %s | ruta=%s | agente=%s", self._nombre, ruta, agente or "ninguno")

    def _responder_fijo(self, external_user_id: str, pregunta: str, respuesta: str) -> dict:
        self._conversations.save_turn(external_user_id, pregunta, respuesta, [], None)
        return {"answer": respuesta, "sources": [], "tools_used": [], "pending_confirmation": None}

    def _responder_con_agente(self, turno: Turno, agente: _AgenteListo, external_user_id: str,
                              rastro: Rastro) -> dict:
        reply = self._trabajar(turno, agente, agente.antes, rastro=rastro)
        rastro.pedidas = tuple(dict.fromkeys(turno.pedidas))
        if reply and reply.text:
            answer = reply.text
        elif turno.fuentes:
            answer = ("Encontré información relacionada, pero no alcancé a armar la respuesta. "
                      "Pregúntamelo de nuevo de forma más concreta, o por partes.")
        else:
            answer = ("No pude completar la consulta con las herramientas disponibles. "
                      "Intenta reformular la pregunta o indicar el sitio por su nombre o número.")
        return self._entregar(turno, answer, external_user_id)

    def _responder_con_varios(self, turno: Turno, ruta: Ruta, external_user_id: str, rastro: Rastro) -> dict | None:
        """Los agentes de los temas trabajan a la vez y el de unión escribe la respuesta (ver
        piezas/varios_agentes.py). None si no la hubo: no se guardó nada y `turno` sigue como
        estaba, salvo la búsqueda en el diccionario, que ya no hay que repetir."""
        varios = ruta.varios
        terminos, fuentes = self._diccionarios[ruta.nombre].terminos(turno)
        reparto = repartir(varios.agentes, turno.temas, bool(terminos))
        if not reparto:
            logger.warning("ARQUITECTURA %s | la ruta %s no tiene agente para todos los temas", self._nombre,
                           ruta.nombre)
            return None

        turnos = {nombre: turno_de_agente(turno, terminos) for nombre in reparto}
        for suyo in turnos.values():
            suyo.sin_conversacion_propia = turno.sin_conversacion_propia
        textos = a_la_vez({nombre: partial(self._investigar, turnos[nombre], self._agentes[nombre], temas)
                           for nombre, temas in reparto.items()}, varios.segundos_por_agente)
        if textos is None:  # no hubo cupo
            return None
        rastro.agentes += tuple(reparto)
        self._registrar_ruta(ruta.nombre, ", ".join(reparto))
        fallaron = [nombre for nombre, texto in textos.items() if texto is None]
        for nombre in fallaron:
            turnos[nombre].detenido = True
        rastro.fallaron += tuple(fallaron)
        if len(fallaron) == len(reparto):
            return None

        faltaron = [tema for nombre in fallaron for tema in reparto[nombre]]
        mensaje = mensaje_union(turno.texto, terminos, {reparto[n]: t for n, t in textos.items() if t is not None},
                                faltaron)
        unida = a_la_vez({varios.union: partial(self._unir, mensaje, varios.union)}, varios.segundos_por_agente)
        if unida is None:
            return None
        rastro.agentes += (varios.union,)
        self._registrar_ruta(ruta.nombre, varios.union)
        respuesta = unida[varios.union]
        if respuesta is None:
            rastro.fallaron += (varios.union,)
            return None
        unido = juntar(turno, [t for n, t in turnos.items() if n not in fallaron], fuentes, bool(terminos))
        rastro.pedidas = tuple(unido.pedidas)
        return self._entregar(unido, con_aviso(respuesta, faltaron), external_user_id)

    def _investigar(self, turno: Turno, agente: _AgenteListo, temas: tuple[str, ...]) -> str | None:
        """Lo que entrega uno de los agentes que trabajan a la vez. El diccionario ya se buscó."""
        antes = [pieza for pieza in agente.antes if not isinstance(pieza, DiccionarioPrevio)]
        return texto_final(self._trabajar(turno, agente, antes, f"\n\n{indicaciones_agente(temas)}"))

    def _unir(self, mensaje: Message, nombre: str) -> str | None:
        prompt = f"{self._agentes[nombre].definicion.prompt}\n\n{INDICACIONES_UNION}"
        return texto_final(self._modelos.get(nombre, self._llm).converse([mensaje], [], prompt))

    def _trabajar(self, turno: Turno, agente: _AgenteListo, antes: Iterable[PasoPrevio], indicaciones: str = "",
                  rastro: Rastro | None = None) -> ModelReply | None:
        """Arma las herramientas y el prompt del agente, ejecuta sus piezas previas y conversa con su
        modelo. Las `indicaciones` van al final del prompt, en todas las vueltas."""
        turno.disponibles = agente.seleccion.disponibles(self._tools.list_tools())
        turno.ajustes = agente.ajustes
        turno.sin_repetir = agente.definicion.no_repetir_consultas
        visibles = agente.seleccion.primera_vuelta(turno)
        for pieza in antes:
            if turno.detenido:
                return None
            pieza.preparar(turno)
        # Lo que consultó una pieza ya aparece en la conversación: se declara también.
        visibles = agregar(visibles, turno.disponibles, [*turno.herramientas_usadas, *turno.declarar])
        if self._system_prompt:  # el que inyecta la evaluación reemplaza todo: es justo el que se mide
            inicial, bloques, completo = self._system_prompt, (), self._system_prompt
        else:
            inicial, bloques = prompt_inicial(agente.definicion, turno, visibles)
            completo = agente.definicion.prompt
        siguientes = agente.seleccion.siguientes(turno, visibles)
        if len(siguientes) < len(turno.disponibles) and not self._system_prompt:
            completo, _ = prompt_inicial(agente.definicion, turno, siguientes)
        if rastro:
            rastro.ofrecidas, rastro.bloques = tuple(t.name for t in visibles), bloques
        return self._conversar(turno, agente.definicion, visibles, inicial + indicaciones, completo + indicaciones,
                               siguientes)

    def _entregar(self, turno: Turno, answer: str, external_user_id: str) -> dict:
        """Lo que se hace una sola vez con la respuesta: piezas de salida, Excel, guardar el turno."""
        for pieza in self._salida:
            answer = pieza.aplicar(turno, answer)
        fuentes = self._dedupe_sources(turno.fuentes)
        descargas = self._preparar_excel(turno)
        if turno.hojas_excel and not descargas:
            answer += "\n\nNo se pudo preparar el Excel en este momento; intenta de nuevo más tarde."

        self._conversations.save_turn(external_user_id, turno.texto, answer, turno.herramientas_usadas,
                                      turno.propuesta)
        return {
            "answer": answer,
            "sources": fuentes,
            "tools_used": list(dict.fromkeys(turno.herramientas_usadas)),
            "pending_confirmation": turno.propuesta.arguments if turno.propuesta else None,
            "descargas": descargas,
        }

    def _conversar(self, turno: Turno, agente: Agente, visibles: list, inicial: str, completo: str,
                   siguientes: list) -> ModelReply | None:
        """El bucle de tool-calling: lo que el modelo responde cuando deja de pedir herramientas, o su
        última respuesta si se le acabaron las vueltas. Con cierre_obligado, en la última ya no las
        puede pedir, y lo que no sea una respuesta no sale de aquí (None). Lo mismo pasa antes si insiste
        en buscar cuando ya no le quedan búsquedas (`limite_busquedas` del turno). Con exigir_registro, si
        contesta un registro sin llamar a su herramienta, se le pide una sola vez que la llame. Una pieza de
        salida (`pedir_de_nuevo`) puede pedir una vez que consulte algo y otra que escriba la respuesta de nuevo."""
        llm = self._modelos.get(agente.nombre, self._llm)
        tope = agente.consultas_a_la_vez or 1
        reply = None
        cierre = insiste = por_consultar = consulto = False
        reescribir: str | None = None  # lo que se le indica si hay que pedirle otra vez la respuesta: una sola vez
        nota: list[Message] = []  # si lo que se le indica es consultar algo: su borrador y la indicación, para una llamada
        primera: ModelReply | None = None  # la que se le pidió escribir de nuevo por una pieza de salida
        sin_registro: ModelReply | None = None  # lo que contestó antes del reintento de exigir_registro
        for vuelta in range(agente.max_vueltas):
            if turno.detenido:  # ya nadie espera la respuesta: no se gasta otra llamada
                return None
            # La primera vuelta va con la seleccion del enrutador, que es donde esta
            # el ahorro. Si hace falta una segunda, la pregunta ya demostro que
            # necesita varios pasos: ahi importa mas no dejar al modelo sin la
            # herramienta que le falta que ahorrar tokens. Quitarlas del todo se
            # probo y se descarto: con el historial lleno de llamadas el modelo
            # imitaba el protocolo en texto plano e inventaba resultados. Por eso
            # en el cierre siguen declaradas y es el proveedor quien las prohibe.
            # Solo cambia lo que lee el modelo: el enrutador ya eligió con las originales.
            # Con `despues`, las que casi nunca se usaban no van: 1 de 543 respuestas pidió otra. Las que ya usó siempre van.
            declaradas = declarar(visibles if vuelta == 0 else agregar(siguientes, turno.disponibles,
                                                                       turno.herramientas_usadas), agente.herramientas)
            # El prompt sigue a las herramientas: con todas declaradas hacen falta todos sus bloques.
            prompt = inicial if vuelta == 0 else completo
            cierre = insiste or (agente.cierre_obligado and vuelta == agente.max_vueltas - 1)
            if cierre:
                reply = llm.converse(turno.mensajes, declaradas, f"{prompt}\n\n{INDICACION_CIERRE}", solo_texto=True)
            else:
                if sin_registro and HERRAMIENTA_DE_CARGA not in turno.herramientas_usadas:
                    prompt = f"{prompt}\n\n{INDICACION_REGISTRO}"
                if reescribir and not por_consultar:
                    prompt = f"{prompt}\n\n{reescribir}"
                reply = llm.converse([*turno.mensajes, *nota], declaradas, prompt)
                nota = []
            if turno.detenido:  # el plazo venció mientras respondía: lo que pidió ya no se ejecuta
                return None
            if cierre or not reply.tool_calls:
                # Hace falta una vuelta para llamarla y otra para responder con lo que diga.
                if (agente.exigir_registro and not sin_registro and not reply.saturado
                        and vuelta + 2 < agente.max_vueltas and exige_la_herramienta(turno)):
                    logger.info("AGENTE %s contestó sin llamar a %s: se le pide una vez", agente.nombre,
                                HERRAMIENTA_DE_CARGA)
                    sin_registro = reply
                    continue
                if (agente.cierre_obligado and not cierre and not reescribir
                        and consultas_escritas(reply.text or "")):
                    logger.info("AGENTE %s escribió consultas en la respuesta: se le pide otra vez", agente.nombre)
                    reescribir = INDICACION_ESCRITAS
                    continue
                # Una vez para que consulte y otra para que la escriba de nuevo: lo segundo se ve con lo que consultó.
                if (agente.cierre_obligado and not cierre and not reply.saturado
                        and (not reescribir or (por_consultar and vuelta + 1 < agente.max_vueltas))):
                    consulto, reescribir = por_consultar, None
                    for pieza in self._salida:
                        if consulto and pieza.pide_consultar:
                            continue
                        reescribir = pieza.pedir_de_nuevo(turno, reply.text or "")
                        if reescribir:
                            por_consultar = pieza.pide_consultar
                            break
                    if reescribir:
                        if por_consultar:
                            nota = [Message(role="assistant", text=reply.text), Message(role="user", text=reescribir)]
                            siguientes = turno.disponibles  # la que se le pide puede no estar entre las de sus temas
                        logger.info("AGENTE %s: una pieza de salida pide otra respuesta", agente.nombre)
                        primera = reply
                        continue
                break
            turno.mensajes.append(Message(role="assistant", text=reply.text, tool_calls=reply.tool_calls))
            encadenadas: list[dict] = []
            for tanda in self._tandas(reply.tool_calls, tope):
                if turno.detenido:
                    return None
                self._atender_tanda(turno, tanda, tope, encadenadas)
            self._encadenar(turno, encadenadas)
            if turno.limite_busquedas:
                insiste = turno.limite_busquedas.toca_cerrar([c.name for c in reply.tool_calls])
        if sin_registro and HERRAMIENTA_DE_CARGA not in turno.herramientas_usadas \
                and (reply.saturado or not es_respuesta(reply, turno.disponibles)):
            reply = sin_registro  # el reintento no sirvió de nada: queda lo que ya había contestado
        if primera and (reply.saturado or not es_respuesta(reply, turno.disponibles)):
            reply = primera
        reply = sin_restos(reply, turno.disponibles)  # lo que quede sin JSON de argumentos es lo que sale
        if (cierre or agente.cierre_obligado) and not es_respuesta(reply, turno.disponibles):
            # Sin el texto: puede traer lo que escribió la persona.
            logger.warning("AGENTE %s no terminó con una respuesta: se descarta lo que escribió", agente.nombre)
            return None
        return reply

    @staticmethod
    def _tandas(llamadas: list[ToolCall], tope: int) -> Iterator[list[ToolCall]]:
        """Las llamadas de una vuelta en grupos que se pueden ejecutar a la vez, en orden. Registrar una
        medición va siempre sola: empieza cuando terminó lo anterior, y lo siguiente la espera."""
        tanda: list[ToolCall] = []
        for call in llamadas:
            sola = tope == 1 or call.name == HERRAMIENTA_DE_CARGA
            if sola and tanda:
                yield tanda
                tanda = []
            tanda.append(call)
            if sola:
                yield tanda
                tanda = []
        if tanda:
            yield tanda

    def _atender_tanda(self, turno: Turno, llamadas: list[ToolCall], tope: int, encadenadas: list[dict]) -> None:
        """Ejecuta las llamadas y entrega los resultados en el orden en que se pidieron, como si hubieran
        ido una por una."""
        consultas = self._preparar(turno, llamadas)
        resultados = iter(_ejecutar_a_la_vez(
            [partial(self._llamar, turno, c.call) for c in consultas
             if c.permitida and not c.repetida and not c.frenada], tope))
        for consulta in consultas:
            call = consulta.call
            if consulta.permitida:  # también si no se ejecuta por repetida: la decisión fue del modelo
                turno.pedidas.append(call.name)
            if consulta.repetida:
                logger.info("HERRAMIENTA %s | repetida: no se ejecuta otra vez", call.name)
                turno.agregar_resultado(consulta.pedida, {"nota": NOTA_REPETIDA})
                continue
            if consulta.frenada:
                logger.info("HERRAMIENTA %s | ya no quedan búsquedas: no se ejecuta", call.name)
                turno.agregar_resultado(consulta.pedida, {"nota": NOTA_SIN_MAS_BUSQUEDAS})
                continue
            if consulta.permitida:
                result = next(resultados)
                if result is None and turno.detenido:  # no se alcanzó a ejecutar, y ya nadie la espera
                    return
                turno.herramientas_usadas.append(call.name)
                logger.info("HERRAMIENTA %s | args=%s | resultado=%s", call.name, call.arguments, str(result)[:400])
            else:
                logger.warning("HERRAMIENTA %s no está disponible para el agente: no se ejecuta", call.name)
                result = {"error": f"Herramienta no disponible: {call.name}"}
            self._entregar_resultado(turno, consulta, result, encadenadas)

    def _preparar(self, turno: Turno, llamadas: list[ToolCall]) -> list[_Consulta]:
        """Decide qué se ejecuta y con qué argumentos. Un agente solo ejecuta lo que tiene disponible, pida
        lo que pida el modelo. Un nombre que no existe sigue al registro, que contesta que no la conoce."""
        disponibles = {t.name for t in turno.disponibles}
        consultas: list[_Consulta] = []
        vistas: set[tuple[str, str]] = set()
        for pedida in llamadas:
            consulta = _Consulta(pedida, pedida)
            consultas.append(consulta)
            clave = clave_consulta(pedida.name, pedida.arguments)
            limite = turno.limite_busquedas
            if limite and limite.frena(pedida.name):  # antes que repetida: una frenada no dejó resultado
                consulta.frenada = True
                continue
            if clave in vistas or turno.ya_entregada(pedida.name, pedida.arguments):
                consulta.repetida = True
                continue
            vistas.add(clave)
            if limite:
                limite.contar(pedida.name)
            for ajuste in turno.ajustes:
                argumentos, aviso = ajuste.revisar_argumentos(turno, pedida.name, consulta.call.arguments)
                if aviso:
                    consulta.call = replace(consulta.call, arguments=argumentos)
                    consulta.avisos.append(aviso)
            consulta.permitida = pedida.name in disponibles or not self._tools.tiene(pedida.name)
        return consultas

    def _llamar(self, turno: Turno, call: ToolCall) -> dict[str, Any] | None:
        """Lo único que corre en los hilos de apoyo: no cambia el Turno. None si ya nadie espera."""
        return None if turno.detenido else self._tools.call_tool(call.name, call.arguments)

    def _entregar_resultado(self, turno: Turno, consulta: _Consulta, result: dict[str, Any],
                            encadenadas: list[dict]) -> None:
        call, avisos = consulta.call, consulta.avisos
        if avisos and "error" not in result:
            result["avisos"] = avisos
        encadenada = result.pop("consultar_tambien", None)
        if encadenada:
            encadenadas.append(encadenada)
        turno.fuentes.extend(result.pop("sources", None) or [])
        for pieza in self._salida:
            pieza.al_usar_herramienta(turno, call.name, call.arguments, result)
        result.pop("por_dia", None)  # detalle para las piezas: el modelo recibe lo que ellas concluyen

        proposal = result.pop("pending_confirmation", None)
        herramienta_confirmar = result.pop("confirmar_con", None)
        if proposal and herramienta_confirmar:
            turno.propuesta = PendingConfirmation(id="", tool_name=herramienta_confirmar, arguments=proposal)

        # Filas completas para el Excel: no pasan por el modelo (serían miles),
        # se guardan aparte y el modelo solo sabe que quedaron incluidas.
        exportar = result.pop("exportar", None)
        if exportar:
            turno.hojas_excel.append(exportar)
            result["excel"] = (f"Incluido en el Excel: hoja «{exportar.get('titulo')}» con "
                               f"{len(exportar.get('filas') or [])} filas. El botón de descarga aparece "
                               "debajo de tu respuesta; no pegues las filas en el texto.")
        turno.agregar_resultado(consulta.pedida, result)

    def _preparar_excel(self, turno: Turno) -> list[dict]:
        if not turno.hojas_excel or not self._descargas:
            return []
        try:
            excel = self._descargas.guardar(turno.hojas_excel)
        except Exception:
            logger.exception("EXCEL no se pudo generar")
            return []
        return [excel] if excel else []

    def _resolve_confirmation(self, external_user_id: str) -> dict:
        pending = self._conversations.latest_pending(external_user_id)
        if not pending:
            answer = "No hay ninguna propuesta pendiente de confirmar."
            self._conversations.save_turn(external_user_id, "confirmo", answer, [], None)
            return {"answer": answer, "sources": [], "tools_used": [], "pending_confirmation": None}

        if not self._tools.tiene(pending.tool_name):
            # Una propuesta guardada con una herramienta que ya no existe no se puede
            # completar; sin esto, el registro devolvía su error interno y la
            # persona lo leía como si fuera la respuesta.
            answer = "Esa propuesta ya no se puede completar. No se guardó nada."
            self._conversations.resolve_pending(pending.id)
            self._conversations.save_turn(external_user_id, "confirmo", answer, [], None)
            return {"answer": answer, "sources": [], "tools_used": [], "pending_confirmation": None}

        result = self._tools.call_tool(pending.tool_name, pending.arguments)
        self._conversations.resolve_pending(pending.id)

        answer = result.get("mensaje") or result.get("error", "Listo.")
        self._conversations.save_turn(external_user_id, "confirmo", answer, [pending.tool_name], None)
        return {"answer": answer, "sources": [], "tools_used": [pending.tool_name], "pending_confirmation": None}

    def _encadenar(self, turno: Turno, encadenadas: list[dict]) -> None:
        """Consultas que una herramienta pide hacer además de la suya (clave
        "consultar_tambien"). Se ejecutan de una vez, sin esperar a que el modelo
        lo decida: así un "no hay mediciones en la plataforma" llega junto con lo
        que haya en los archivos subidos, y el modelo no puede responder que no
        hay datos sin haber mirado (probado: con solo la indicación, le decía a
        la persona que usara la herramienta en vez de usarla)."""
        disponibles = {t.name for t in turno.disponibles}
        hechas: set[tuple[str, str]] = set()
        for pedido in encadenadas:
            if turno.detenido:
                return
            nombre = pedido.get("herramienta")
            argumentos = pedido.get("argumentos") or {}
            clave = clave_consulta(nombre, argumentos)
            if nombre not in disponibles or clave in hechas or turno.ya_entregada(nombre, argumentos):
                continue
            limite = turno.limite_busquedas
            if limite and limite.frena(nombre):
                continue
            hechas.add(clave)
            if limite:
                limite.contar(nombre)
            llamada = ToolCall(name=nombre, arguments=argumentos)
            resultado = self._tools.call_tool(nombre, argumentos)
            logger.info("ENCADENADA %s | args=%s | resultado=%s", nombre, argumentos, str(resultado)[:400])
            turno.herramientas_usadas.append(nombre)
            turno.fuentes.extend(resultado.pop("sources", None) or [])
            turno.mensajes.append(Message(role="assistant", text="", tool_calls=[llamada]))
            turno.agregar_resultado(llamada, resultado)

    @staticmethod
    def _dedupe_sources(sources: list[dict]) -> list[dict]:
        unique: dict[tuple, dict] = {}
        for s in sources:
            key = (s["source"], s["content"])  # el contenido entero: fragmentos de una misma página difieren
            if key not in unique or s["score"] > unique[key]["score"]:
                unique[key] = s
        return sorted(unique.values(), key=lambda s: s["score"], reverse=True)
