"""Las piezas con las que el motor ejecuta la entrada de texto de una arquitectura.

Cada nombre es el del catálogo (app/domain/arquitectura/catalogo.py). Agregar una pieza es
escribirla en su archivo, declararla allá y sumarla aquí a CONSTRUCTORES.

Las de fotos están en revisar_imagen.py, relacionar_imagen.py y fotos_de_grupo.py, y las arma el container.
"""
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Any

from app.domain.arquitectura.catalogo import PASO_TEMAS
from app.domain.arquitectura.definicion import Pieza
from app.domain.ports.clasificador_intencion import ClasificadorIntencion
from app.domain.ports.user_directory import UserDirectory
from app.domain.services.piezas.avisos_de_lugar import AvisosDeLugar
from app.domain.services.piezas.diccionario_previo import DiccionarioPrevio
from app.domain.services.piezas.documentos_previos import DocumentosPrevios
from app.domain.services.piezas.documentos_relevantes import DocumentosRelevantes
from app.domain.services.piezas.excel_con_sesion import ExcelConSesion
from app.domain.services.piezas.frase_diccionario import FraseDiccionario
from app.domain.services.piezas.intencion import ClasificarIntencion, DetectarTemas, FiltroTema
from app.domain.services.piezas.lugar_consultado import LugarConsultado
from app.domain.services.piezas.oferta_excel import OfertaExcel
from app.domain.services.piezas.registro import (
    ConfirmoConPropuesta, DictadoConSesion, SeguimientoDeRegistro, UnidadCompleta,
)
from app.domain.services.piezas.respuestas_fijas import RespuestasFijas
from app.domain.services.piezas.respuestas_fijas_cortas import RespuestasFijasCortas
from app.domain.services.piezas.resultados_compactos import ResultadosCompactos
from app.domain.services.piezas.sin_tablas_ni_citas import SinTablasNiCitas
from app.domain.services.piezas.texto_plano import TextoPlano
from app.domain.services.tool_registry import ToolRegistry


@dataclass(frozen=True)
class Servicios:
    """Lo que una pieza puede necesitar además de sus parámetros."""
    tools: ToolRegistry
    reglas: Any = None
    clasificador: ClasificadorIntencion | None = None
    usuarios: UserDirectory | None = None
    exige_texto: bool = False  # lo pone `construir`: un mensaje sin letras ni números no se clasifica


CONSTRUCTORES: dict[str, Callable[..., Any]] = {
    "respuestas_fijas": lambda servicios: RespuestasFijas(),
    "respuestas_fijas_cortas": lambda servicios: RespuestasFijasCortas(),
    "dictado_con_sesion": lambda servicios: DictadoConSesion(),
    "filtro_tema": lambda servicios, umbral: FiltroTema(servicios.clasificador, umbral, servicios.exige_texto),
    "clasificar_intencion": lambda servicios, umbral: ClasificarIntencion(servicios.clasificador, umbral),
    PASO_TEMAS: lambda servicios, **umbrales: DetectarTemas(servicios.clasificador, **umbrales),
    "diccionario_previo": lambda servicios, **parametros: DiccionarioPrevio(servicios.tools, **parametros),
    "documentos_previos": lambda servicios, **parametros: DocumentosPrevios(servicios.tools, **parametros),
    "documentos_relevantes": lambda servicios, **parametros: DocumentosRelevantes(**parametros),
    "seguimiento_de_registro": lambda servicios: SeguimientoDeRegistro(),
    "unidad_completa": lambda servicios: UnidadCompleta(),
    "avisos_de_lugar": lambda servicios, **parametros: AvisosDeLugar(**parametros),
    "lugar_consultado": lambda servicios, **parametros: LugarConsultado(servicios.tools, **parametros),
    "resultados_compactos": lambda servicios, **parametros: ResultadosCompactos(**parametros),
    "texto_plano": lambda servicios: TextoPlano(),
    "sin_tablas_ni_citas": lambda servicios: SinTablasNiCitas(),
    "frase_diccionario": lambda servicios: FraseDiccionario(servicios.reglas),
    "confirmo_con_propuesta": lambda servicios: ConfirmoConPropuesta(),
    "oferta_excel": lambda servicios: OfertaExcel(),
    "excel_con_sesion": lambda servicios, **parametros: ExcelConSesion(servicios.usuarios, **parametros),
}


def construir(piezas: Iterable[Pieza], servicios: Servicios) -> tuple[Any, ...]:
    """Las piezas listas para ejecutar, en el orden de la definición."""
    piezas, listas = tuple(piezas), []
    if any(pieza.nombre == PASO_TEMAS for pieza in piezas):
        servicios = replace(servicios, exige_texto=True)  # vale para todos los pasos de esa entrada
    for pieza in piezas:
        if pieza.nombre not in CONSTRUCTORES:
            raise ValueError(f"El motor no tiene la pieza «{pieza.nombre}»; tiene: {', '.join(CONSTRUCTORES)}")
        listas.append(CONSTRUCTORES[pieza.nombre](servicios, **pieza.parametros))
    return tuple(listas)
