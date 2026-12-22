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
    """Qué herramientas se declaran en la primera vuelta; desde la segunda van todas las disponibles."""
    mas_parecidas: int | None  # None: las que traiga el enrutador (solo en por_defecto.py; el YAML la exige)
    siempre: tuple[str, ...] = ()
    con_sesion: tuple[str, ...] = ()
    si_pide_excel: tuple[str, ...] = ()


@dataclass(frozen=True)
class Herramientas:
    disponibles: tuple[str, ...] | None  # None: todas las que haya registradas
    primera_vuelta: PrimeraVuelta | None = None  # None: todas las disponibles desde el principio


@dataclass(frozen=True)
class Agente:
    """`modelo` es env_texto, env_imagenes o el nombre de un perfil. Un agente de
    texto trae `prompt` (sus fragmentos ya unidos); uno de imágenes, `instrucciones`
    (nombre → texto), de las que cada llamada usa solo la que pide su entrada."""
    nombre: str
    modelo: str
    fragmentos: tuple[str, ...] = ()
    prompt: str = ""
    instrucciones: Mapping[str, str] = field(default_factory=lambda: _VACIO)
    herramientas: Herramientas | None = None  # None: sin herramientas
    antes: tuple[Pieza, ...] = ()
    max_vueltas: int | None = None
    max_caracteres: int | None = None
    max_lineas: int | None = None


@dataclass(frozen=True)
class Ruta:
    """Adónde va un mensaje: a un agente o a una respuesta fija, nunca a los dos."""
    nombre: str
    agente: str | None = None
    respuesta: str | None = None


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
