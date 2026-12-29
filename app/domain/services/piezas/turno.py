"""Lo que comparten las piezas mientras se responde una pregunta.

Las piezas y el orquestador son una sola instancia para todo el servicio, así que no guardan
nada de nadie: todo lo que cambia durante una pregunta vive en su Turno, que nace y muere con ella.
"""
import json
import logging
from dataclasses import dataclass, field
from typing import Any

from app.domain.arquitectura.catalogo import CANALES
from app.domain.models import Message, PendingConfirmation, ToolCall, ToolSpec
from app.domain.ports.clasificador_intencion import Clasificacion

logger = logging.getLogger("uvicorn.error")


def clave_consulta(nombre: str, argumentos: dict[str, Any]) -> tuple[str, str]:
    """Dos consultas son la misma si piden la misma herramienta con los mismos argumentos, en cualquier
    orden. Con `exportar` es otra: trae las filas del Excel."""
    return nombre, json.dumps(argumentos, sort_keys=True, default=str)


def canal_de(external_user_id: str | None) -> str | None:
    """El canal por el que escribe la persona, según el identificador que ese canal envía a /chat
    («telegram-…»); None: la web."""
    return next((canal for canal in CANALES if (external_user_id or "").startswith(f"{canal}-")), None)


class Ajuste:
    """Pieza de `ajustes` de un agente: cambia lo que una herramienta recibe del modelo, o lo que el
    modelo recibe de ella."""

    def revisar_argumentos(self, turno: "Turno", herramienta: str,
                           argumentos: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
        """Los argumentos con los que se ejecuta y, si los cambió, un aviso para el modelo. Los que
        recibe no se modifican."""
        return argumentos, None

    def ajustar(self, herramienta: str, resultado: dict[str, Any],
                argumentos: dict[str, Any] | None = None) -> dict[str, Any]:
        """El resultado para el modelo, sabiendo con qué argumentos se consultó. El que recibe no se
        modifica: devuelve otro, o el mismo."""
        return resultado

    def ajustar_en_turno(self, turno: "Turno", herramienta: str, resultado: dict[str, Any],
                         argumentos: dict[str, Any] | None = None) -> dict[str, Any]:
        """Es el que se llama. Lo cambia la pieza que además necesita mirar la pregunta o corregir lo
        anotado en el turno, como las fuentes."""
        return self.ajustar(herramienta, resultado, argumentos)


@dataclass
class LimiteBusquedas:
    """Cuántas veces más se ejecuta una herramienta en esta pregunta, después de que una pieza previa ya la
    usó. Sin esto el modelo seguía buscando lo mismo con otras palabras hasta gastar todas las vueltas."""
    herramienta: str
    restantes: int
    vueltas: int = field(init=False)  # las que puede gastar pidiendo solo esa herramienta

    def __post_init__(self) -> None:
        self.vueltas = self.restantes

    def frena(self, herramienta: str) -> bool:
        """Si esta petición ya no se ejecuta."""
        return herramienta == self.herramienta and not self.restantes

    def contar(self, herramienta: str) -> None:
        """Anota una que sí se va a ejecutar."""
        if herramienta == self.herramienta:
            self.restantes -= 1

    def toca_cerrar(self, pedidas: list[str]) -> bool:
        """Se llama al final de cada vuelta. True si el modelo volvió a pedir solo esa herramienta cuando ya
        no le quedaban vueltas para hacerlo: en la siguiente responde con lo que tiene."""
        if self.herramienta not in pedidas:
            return False
        self.vueltas -= 1
        return self.vueltas < 0 and set(pedidas) == {self.herramienta}


@dataclass
class Turno:
    texto: str
    con_sesion: bool = False
    canal: str | None = None    # ver canal_de; None: la web
    acepta_excel: bool = False  # dijo que sí a la oferta de Excel de la respuesta anterior
    ruta: str | None = None     # la que eligió un paso; None: por_defecto
    historial: list[Message] = field(default_factory=list)  # lo conversado antes, sin recortar
    sin_conversacion_propia: bool = False  # anónimo: el historial no es de quien pregunta
    texto_fuera: str | None = None         # la respuesta fija de la ruta «fuera», si la hay
    clasificacion: Clasificacion | None = None  # None: no se ha pedido; la comparten los pasos
    temas: tuple[str, ...] = ()                 # los que detectó el paso que clasifica
    disponibles: list[ToolSpec] = field(default_factory=list)  # las del agente que responde
    ajustes: tuple[Ajuste, ...] = ()                           # los del agente que responde
    mensajes: list[Message] = field(default_factory=list)      # la conversación que ve el modelo
    declarar: list[str] = field(default_factory=list)  # las que una pieza pide desde la primera vuelta
    herramientas_usadas: list[str] = field(default_factory=list)  # también las que consultó el código
    pedidas: list[str] = field(default_factory=list)  # solo las que pidió el modelo; lo lee la evaluación
    fuentes: list[dict] = field(default_factory=list)
    hojas_excel: list[dict] = field(default_factory=list)
    propuesta: PendingConfirmation | None = None
    hubo_datos: bool = False                # lo anota oferta_excel
    departamentos: list[dict] = field(default_factory=list)  # los anota nombrar_departamentos
    vereda_comun: str | None = None         # la anota decir_vereda: la de todos los sitios de un municipio
    sin_excel: str | None = None            # lo anota excel_con_sesion: por qué no se prepara
    registro_incompleto: dict[str, Any] | None = None  # lo anota registro_claro: lo que falta para registrar
    unidad_a_medias: str | None = None      # la anota unidad_completa: «nmol», sin área ni tiempo
    lugares_por_nombre: dict[tuple[str, str], Any] = field(default_factory=dict)  # los anota todo_el_lugar
    consultas_con_datos: list[bool] = field(default_factory=list)  # las anota solo_con_fuente
    comparacion: tuple[str, bool] | None = None  # la anota sin_confirmar_de_mas: la conclusión y si depende de la hora
    de_todo_el_proyecto: str | None = None  # lo anota decir_que_es_del_proyecto
    metodo_sin_dato: bool = False           # lo anota sin_suponer_metodo
    frase_diccionario: str | None = None   # la anota frase_diccionario
    busqueda_diccionario: dict[str, Any] | None = None  # la previa, sin filtrar; None: no se ha hecho
    hay_terminos: bool = False  # esa búsqueda encontró en la pregunta alguna expresión del diccionario
    detenido: bool = False  # se le acabó el tiempo: nadie espera ya lo que encuentre
    sin_repetir: bool = False  # la opción no_repetir_consultas del agente que responde
    entregadas: set[tuple[str, str]] = field(default_factory=set)  # las consultas que el modelo ya tiene
    limite_busquedas: LimiteBusquedas | None = None  # lo pone documentos_previos; None: sin límite

    def ya_entregada(self, nombre: str, argumentos: dict[str, Any]) -> bool:
        """El agente no repite consultas y el modelo ya tiene en la conversación el resultado de esta,
        la haya pedido él, una pieza previa u otra herramienta."""
        return self.sin_repetir and clave_consulta(nombre, argumentos) in self.entregadas

    def agregar_resultado(self, llamada: ToolCall, resultado: dict[str, Any]) -> None:
        """Entrega al modelo lo que devolvió una herramienta, pasado por los ajustes del agente. Todo
        resultado entra a la conversación por aquí: quien necesite el completo lo lee antes."""
        self.entregadas.add(clave_consulta(llamada.name, llamada.arguments))
        for ajuste in self.ajustes:
            try:
                resultado = ajuste.ajustar_en_turno(self, llamada.name, resultado, llamada.arguments)
            except Exception:  # sin el ajuste la pregunta se atiende igual
                logger.exception("AJUSTE %s falló con %s", type(ajuste).__name__, llamada.name)
        self.mensajes.append(Message(role="tool", tool_call_id=llamada.id, tool_name=llamada.name,
                                     tool_result=resultado))


@dataclass
class Rastro:
    """Cómo se atendió una pregunta, para la evaluación. Quien pregunta crea uno y se lo pasa a
    `respond`, que lo llena: no viaja en la respuesta ni queda en el orquestador. No lleva textos
    de la persona."""
    ruta: str | None = None           # None: «confirmo» o una respuesta fija, antes de elegir ruta
    agentes: tuple[str, ...] = ()     # los que se llamaron, en orden; vacío si fue un texto fijo
    fallaron: tuple[str, ...] = ()    # de una mixta: los que no entregaron nada, a tiempo o del todo
    temas: tuple[str, ...] = ()       # los detectados, también si la pregunta siguió al general
    clasificada: bool = False         # se le preguntó al clasificador
    causa: str = ""                   # por qué no pudo clasificar
    es_del_tema: float | None = None  # None: no se clasificó o no se pudo
    probabilidades: dict[str, float] = field(default_factory=dict)  # tema → probabilidad
    # Las herramientas que pidió el modelo, sin las que consultó el código por su cuenta (búsquedas previas y
    # consultas encadenadas). Detalle también: no distingue el camino.
    pedidas: tuple[str, ...] = field(default=(), compare=False)
    # De la primera vuelta del agente que responde solo; vacíos si la respuesta la unieron varios. Son
    # detalle: dos preguntas atendidas por el mismo camino tienen rastros iguales aunque difieran aquí.
    ofrecidas: tuple[str, ...] = field(default=(), compare=False)  # las herramientas que se le declararon
    bloques: tuple[str, ...] = field(default=(), compare=False)    # los de `prompt_por_pregunta` que llevó


@dataclass(frozen=True)
class Responder:
    """Un paso de la entrada contesta él mismo y la pregunta termina ahí."""
    texto: str


@dataclass(frozen=True)
class ElegirRuta:
    """Un paso de la entrada dice por cuál de las rutas de la definición sigue la pregunta. Con
    `final` los demás pasos no se ejecutan: ninguno puede cambiar, por ejemplo, un rechazo."""
    ruta: str
    final: bool = False


class PasoEntrada:
    """Pieza de `pasos`: mira la pregunta antes de que la atienda un agente."""

    def decidir(self, turno: Turno) -> Responder | ElegirRuta | None:
        raise NotImplementedError


class PasoPrevio:
    """Pieza de `antes` de un agente: prepara la conversación antes de la primera llamada."""

    def preparar(self, turno: Turno) -> None:
        raise NotImplementedError


class PasoSalida:
    """Pieza de `salida`: transforma la respuesta del modelo."""

    # Lo que devuelve `pedir_de_nuevo` pide consultar algo: el modelo lo lee como último mensaje, después de lo que iba a
    # responder. Al final del prompt no lo atendía la mitad de las veces.
    pide_consultar = False

    def al_usar_herramienta(self, turno: Turno, nombre: str, argumentos: dict[str, Any],
                            resultado: dict[str, Any]) -> None:
        """Se llama con el resultado de cada herramienta que pidió el modelo, antes de
        entregárselo. Para las piezas que necesitan saber qué datos hubo."""

    def pedir_de_nuevo(self, turno: Turno, respuesta: str) -> str | None:
        """Qué indicarle al modelo si la pieza dejaría la respuesta sin nada útil; None si no hace falta. Se le
        pide una sola vez."""
        return None

    def aplicar(self, turno: Turno, respuesta: str) -> str:
        raise NotImplementedError
