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
from app.domain.services.piezas.cuantas_muestra import CuantasMuestra
from app.domain.services.piezas.decir_que_es_del_proyecto import DecirQueEsDelProyecto
from app.domain.services.piezas.decir_vereda import DecirVereda
from app.domain.services.piezas.diccionario_previo import DiccionarioPrevio
from app.domain.services.piezas.documentos_previos import DocumentosPrevios
from app.domain.services.piezas.documentos_relevantes import DocumentosRelevantes
from app.domain.services.piezas.excel_con_sesion import ExcelConSesion
from app.domain.services.piezas.fecha_de_hoy import EventosPasados, FechaDeHoy
from app.domain.services.piezas.frase_diccionario import FraseDiccionario
from app.domain.services.piezas.guia_para_otra_cosa import GuiaParaOtraCosa
from app.domain.services.piezas.intencion import ClasificarIntencion, DetectarTemas, FiltroTema
from app.domain.services.piezas.lo_consultado import LoConsultado
from app.domain.services.piezas.lugar_consultado import LugarConsultado
from app.domain.services.piezas.mirar_los_datos import MirarLosDatos
from app.domain.services.piezas.nombrar_departamentos import NombrarDepartamentos
from app.domain.services.piezas.oferta_excel import OfertaExcel
from app.domain.services.piezas.palabras_sencillas import PalabrasSencillas
from app.domain.services.piezas.primero_el_dato import PrimeroElDato
from app.domain.services.piezas.registro import (
    ConfirmoConPropuesta, DictadoConSesion, SeguimientoDeRegistro, UnidadCompleta,
)
from app.domain.services.piezas.registro_claro import RegistroClaro
from app.domain.services.piezas.respuestas_fijas import RespuestasFijas
from app.domain.services.piezas.respuestas_fijas_cortas import RespuestasFijasCortas
from app.domain.services.piezas.resultados_compactos import ResultadosCompactos
from app.domain.services.piezas.sin_nombres_internos import SinNombresInternos
from app.domain.services.piezas.sin_repetir import SinRepetir
from app.domain.services.piezas.sin_confirmar_de_mas import SinConfirmarDeMas
from app.domain.services.piezas.sin_suponer_metodo import SinSuponerMetodo
from app.domain.services.piezas.solo_con_fuente import SoloConFuente
from app.domain.services.piezas.solo_de_las_fuentes import SoloDeLasFuentes
from app.domain.services.piezas.sin_tablas_ni_citas import SinTablasNiCitas
from app.domain.services.piezas.sitios_previos import SitiosPrevios
from app.domain.services.piezas.texto_plano import TextoPlano
from app.domain.services.piezas.todo_el_lugar import TodoElLugar
from app.domain.services.piezas.unidades_aparte import UnidadesAparte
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
    "sitios_previos": lambda servicios: SitiosPrevios(servicios.tools),
    "nombrar_departamentos": lambda servicios: NombrarDepartamentos(),
    "decir_vereda": lambda servicios: DecirVereda(),
    "fecha_de_hoy": lambda servicios: FechaDeHoy(),
    "guia_para_otra_cosa": lambda servicios, **parametros: GuiaParaOtraCosa(servicios.clasificador, **parametros),
    "eventos_pasados": lambda servicios: EventosPasados(),
    "seguimiento_de_registro": lambda servicios: SeguimientoDeRegistro(),
    "unidad_completa": lambda servicios: UnidadCompleta(),
    "avisos_de_lugar": lambda servicios, **parametros: AvisosDeLugar(**parametros),
    "lugar_consultado": lambda servicios, **parametros: LugarConsultado(servicios.tools, **parametros),
    "todo_el_lugar": lambda servicios, **parametros: TodoElLugar(servicios.tools, **parametros),
    "resultados_compactos": lambda servicios, **parametros: ResultadosCompactos(**parametros),
    "texto_plano": lambda servicios: TextoPlano(),
    "sin_tablas_ni_citas": lambda servicios: SinTablasNiCitas(),
    "registro_claro": lambda servicios: RegistroClaro(),
    "sin_nombres_internos": lambda servicios: SinNombresInternos(),
    "sin_repetir": lambda servicios: SinRepetir(),
    "sin_confirmar_de_mas": lambda servicios: SinConfirmarDeMas(),
    "decir_que_es_del_proyecto": lambda servicios: DecirQueEsDelProyecto(),
    "sin_suponer_metodo": lambda servicios: SinSuponerMetodo(),
    "primero_el_dato": lambda servicios: PrimeroElDato(),
    "mirar_los_datos": lambda servicios, umbral: MirarLosDatos(umbral),
    "solo_con_fuente": lambda servicios: SoloConFuente(),
    "solo_de_las_fuentes": lambda servicios, **parametros: SoloDeLasFuentes(**parametros),
    "lo_consultado": lambda servicios: LoConsultado(),
    "unidades_aparte": lambda servicios: UnidadesAparte(),
    "cuantas_muestra": lambda servicios: CuantasMuestra(),
    "palabras_sencillas": lambda servicios: PalabrasSencillas(),
    "frase_diccionario": lambda servicios, **parametros: FraseDiccionario(servicios.reglas, **parametros),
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
