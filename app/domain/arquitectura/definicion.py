"""La definición de una arquitectura del asistente, ya validada.

Son clases inmutables: quien las recibe (el motor, el container) no tiene que
volver a comprobar nada, porque solo las crea `validacion.validar`. El formato
del archivo del que salen está en specs/arquitectura-modular.md.
"""
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

_VACIO: Mapping[str, Any] = MappingProxyType({})


@dataclass(frozen=True)
class PerfilModelo:
    """Un modelo con nombre. Los de respaldo usan el modelo que el .env define para cada uno."""
    nombre: str
    proveedor: str
    modelo: str
    respaldo: tuple[str, ...] = ()


@dataclass(frozen=True)
class PerfilClasificador:
    """El que decide el tema y la intención, en una versión fija."""
    proveedor: str
    modelo: str


@dataclass(frozen=True)
class Pieza:
    """Una pieza del catálogo con sus parámetros ya comprobados."""
    nombre: str
    parametros: Mapping[str, Any] = field(default_factory=lambda: _VACIO)


@dataclass(frozen=True)
class PrimeraVuelta:
    """Qué herramientas se declaran en la primera vuelta; desde la segunda van todas las disponibles, o las de la
    primera y las de `despues`, si la trae.
    Se eligen por parecido con la pregunta (`mas_parecidas`) o por sus temas (`por_tema`), o son siempre las
    mismas (`solo`): una de las tres."""
    mas_parecidas: int | None  # None con `por_tema` o `solo`, o si las trae el enrutador (solo en por_defecto.py)
    siempre: tuple[str, ...] = ()
    con_sesion: tuple[str, ...] = ()
    si_pide_excel: tuple[str, ...] = ()
    por_tema: Mapping[str, tuple[str, ...]] | None = None  # tema → su paquete; trae todos los temas
    solo: tuple[str, ...] | None = None  # las únicas de la primera vuelta, sea cual sea la pregunta
    despues: tuple[str, ...] | None = None  # las que se agregan desde la segunda; None: todas


@dataclass(frozen=True)
class DescripcionCorta:
    """El texto con el que se le declara una herramienta al modelo en vez del suyo. En `parametros`,
    solo los que cambian; uno vacío se declara sin descripción."""
    descripcion: str
    parametros: Mapping[str, str] = field(default_factory=lambda: _VACIO)


@dataclass(frozen=True)
class Herramientas:
    disponibles: tuple[str, ...] | None  # None: todas las que haya registradas
    primera_vuelta: PrimeraVuelta | None = None  # None: todas las disponibles desde el principio
    archivo_descripciones: str | None = None  # el de herramientas/ con las descripciones cortas
    descripciones: Mapping[str, DescripcionCorta] | None = None  # None: se declaran las originales


@dataclass(frozen=True)
class BloquePrompt:
    """Una parte del prompt que va en la primera vuelta solo si hace falta: si se ofrece alguna de
    `con_herramientas` o, con `al_pedir_excel`, si la persona pide el Excel. Trae una de las dos."""
    nombre: str
    fragmento: str
    texto: str
    con_herramientas: tuple[str, ...] = ()
    al_pedir_excel: bool = False


@dataclass(frozen=True)
class PromptPorPregunta:
    """El prompt de un agente por partes. Con `activo` en False va completo en todas las preguntas."""
    activo: bool
    base: str  # los fragmentos de `prompt`, ya unidos: van siempre y primero
    bloques: tuple[BloquePrompt, ...]


@dataclass(frozen=True)
class Agente:
    """`modelo` es env_texto, env_imagenes o el nombre de un perfil. Un agente de
    texto trae `prompt` (sus fragmentos ya unidos); uno de imágenes, `instrucciones`
    (nombre → texto), de las que cada llamada usa solo la que pide su entrada.
    Con `prompt_por_pregunta`, `prompt` y `fragmentos` son los completos: la base y todos los bloques."""
    nombre: str
    modelo: str
    fragmentos: tuple[str, ...] = ()
    prompt: str = ""
    instrucciones: Mapping[str, str] = field(default_factory=lambda: _VACIO)
    herramientas: Herramientas | None = None  # None: sin herramientas
    antes: tuple[Pieza, ...] = ()
    ajustes: tuple[Pieza, ...] = ()  # cambian lo que el modelo recibe de cada herramienta
    max_vueltas: int | None = None
    max_caracteres: int | None = None
    max_lineas: int | None = None
    no_repetir_consultas: bool = False  # una consulta idéntica se ejecuta una sola vez por pregunta
    cierre_obligado: bool = False       # en la última vuelta responde, sin poder pedir herramientas
    exigir_registro: bool = False       # un reintento si contesta un registro sin llamar a su herramienta
    prompt_por_pregunta: PromptPorPregunta | None = None  # None: `prompt` en todas las vueltas
    consultas_a_la_vez: int | None = None  # tope de las de una misma vuelta; None: una por una


@dataclass(frozen=True)
class VariosAgentes:
    """Los agentes que trabajan a la vez en una pregunta mixta y el que une lo que encuentran."""
    agentes: Mapping[str, str]  # tema → agente
    union: str
    max_agentes: int
    segundos_por_agente: int
    diccionario: Mapping[str, Any]  # los parámetros de la búsqueda previa, común a todos


@dataclass(frozen=True)
class Ruta:
    """Adónde va un mensaje: a un agente, a varios a la vez o a una respuesta fija; solo uno de los tres."""
    nombre: str
    agente: str | None = None
    respuesta: str | None = None
    varios: VariosAgentes | None = None

    @property
    def agentes(self) -> tuple[str, ...]:
        """Todos los que pueden trabajar en ella; el de unión, al final."""
        if self.varios:
            return (*dict.fromkeys(self.varios.agentes.values()), self.varios.union)
        return (self.agente,) if self.agente else ()


@dataclass(frozen=True)
class Entrada:
    """Un punto por el que llega algo al asistente. Solo `texto` puede traer `rutas`
    en vez de `agente`; `instruccion` solo la traen las entradas de imágenes."""
    nombre: str
    agente: str | None = None
    instruccion: str | None = None
    rutas: Mapping[str, Ruta] = field(default_factory=lambda: _VACIO)
    pasos: tuple[Pieza, ...] = ()
    salida: tuple[Pieza, ...] = ()
    despues: tuple[Pieza, ...] = ()
    en_segundo_plano: tuple[Pieza, ...] = ()

    @property
    def agentes(self) -> tuple[str, ...]:
        """Los que la atienden, por cualquiera de sus rutas y sin repetir."""
        if self.agente:
            return (self.agente,)
        return tuple(dict.fromkeys(a for ruta in self.rutas.values() for a in ruta.agentes))


@dataclass(frozen=True)
class Arquitectura:
    nombre: str
    descripcion: str
    entradas: Mapping[str, Entrada]
    agentes: Mapping[str, Agente]
    modelos: Mapping[str, PerfilModelo] = field(default_factory=lambda: _VACIO)
    respuestas: Mapping[str, str] = field(default_factory=lambda: _VACIO)
    clasificador: PerfilClasificador | None = None  # None: ningún paso clasifica


class ErrorArquitectura(ValueError):
    """La arquitectura no se puede usar. `errores` trae todos los problemas
    encontrados, no solo el primero, y ninguno muestra valores con aspecto de llave."""

    def __init__(self, archivo: str, errores: list[str]) -> None:
        self.archivo = archivo
        self.errores = tuple(errores)
        cuantos = "1 error" if len(errores) == 1 else f"{len(errores)} errores"
        super().__init__(f"La arquitectura «{archivo}» no es válida ({cuantos}):\n"
                         + "\n".join(f"- {e}" for e in errores))
