"""Las descripciones cortas de las herramientas (app/arquitecturas/herramientas/cortas.yaml).

Las declaraciones se arman con los proveedores de verdad y el servidor MCP en el mismo proceso, sin
red: así se comprueba el archivo contra los esquemas que el modelo recibe en producción."""

import asyncio
import copy
import json
import logging
import shutil
from unittest.mock import MagicMock

import pytest
import test_orquestador_caracterizacion as car
import yaml

pytest.importorskip("mcp")

from app.adapters.arquitectura.cargador import CARPETA, cargar_arquitectura
from app.adapters.tools.archivos_subidos_tool_provider import ArchivosSubidosToolProvider
from app.adapters.tools.mediciones_chat_tool_provider import MedicionesChatToolProvider
from app.adapters.tools.observaciones_grupo_tool_provider import ObservacionesGrupoToolProvider
from app.adapters.tools.rag_tool_provider import RagToolProvider
from app.domain.arquitectura import catalogo
from app.domain.arquitectura.definicion import ErrorArquitectura, Herramientas
from app.domain.models import ToolSpec
from app.domain.services.agent_orchestrator import AgentOrchestrator
from app.domain.services.piezas.declaraciones import declarar
from app.domain.services.tool_registry import ToolRegistry
from app.adapters.tools.mcp_tool_provider import McpToolProvider
from app.domain.services.tool_router import ToolRouter
from mcp_server.__main__ import app as servidor_mcp

ARCHIVO = CARPETA / "herramientas" / "cortas.yaml"


def originales() -> list[ToolSpec]:
    doble = MagicMock()
    locales = (RagToolProvider(doble, 1, 0), ArchivosSubidosToolProvider(doble),
               MedicionesChatToolProvider(doble, doble), ObservacionesGrupoToolProvider(doble))
    remotas = [ToolSpec(t.name, t.description or "", t.inputSchema) for t in asyncio.run(servidor_mcp.list_tools())
               if t.name not in McpToolProvider.ocultas]
    return [spec for p in locales for spec in p.list_tools()] + remotas


def pedir_cortas(datos):
    datos["agentes"]["general"]["herramientas"]["descripciones"] = "cortas"


def definir(cambiar, carpeta=CARPETA):
    """actual.yaml cambiado, validado por el mismo camino que un archivo."""
    datos = yaml.safe_load((carpeta / "actual.yaml").read_text(encoding="utf-8"))
    cambiar(datos)
    (carpeta / "actual.yaml").write_text(yaml.safe_dump(datos, allow_unicode=True), encoding="utf-8")
    return cargar_arquitectura("actual", carpeta)


@pytest.fixture
def copia(tmp_path):
    destino = tmp_path / "arquitecturas"
    shutil.copytree(CARPETA, destino, ignore=shutil.ignore_patterns("__pycache__", "*.py"))
    return destino


@pytest.fixture
def con_cortas(copia):
    return definir(pedir_cortas, copia).agentes["general"].herramientas


def caracteres(tool: ToolSpec) -> int:
    """Los de la declaración tal como viaja a un proveedor compatible con OpenAI."""
    return len(json.dumps({"type": "function", "function": {
        "name": tool.name, "description": tool.description, "parameters": tool.parameters}}, ensure_ascii=False))


def forma(esquema):
    """Lo que no puede cambiar de un esquema: todo menos textos, títulos y valores por defecto."""
    if isinstance(esquema, dict):
        return {k: ({n: forma(v) for n, v in valor.items()} if k == "properties" else forma(valor))
                for k, valor in esquema.items() if k not in ("title", "description", "default")}
    return [forma(v) for v in esquema] if isinstance(esquema, list) else esquema


def test_el_archivo_describe_exactamente_las_herramientas_del_catalogo():
    datos = yaml.safe_load(ARCHIVO.read_text(encoding="utf-8"))
    assert set(datos) == set(catalogo.HERRAMIENTAS) == {t.name for t in originales()}
    for tool in originales():
        sobran = set(datos[tool.name].get("parametros", {})) - set(tool.parameters.get("properties", {}))
        assert not sobran, (tool.name, sobran)


def test_sin_la_clave_van_las_originales():
    definidas = cargar_arquitectura("actual").agentes["general"].herramientas
    assert definidas.descripciones is None
    tools = originales()
    assert declarar(tools, definidas) is tools


def test_las_cortas_ahorran_al_menos_el_35_por_ciento(con_cortas, caplog):
    antes = originales()
    despues = declarar(antes, con_cortas)
    for a, d in zip(antes, despues):
        print(f"| {a.name} | {caracteres(a)} | {caracteres(d)} | {1 - caracteres(d) / caracteres(a):.0%} |")
    total, corto = sum(map(caracteres, antes)), sum(map(caracteres, despues))
    print(f"| total | {total} | {corto} | {1 - corto / total:.0%} |")
    assert corto <= 0.65 * total
    assert not caplog.records


def test_no_cambian_nombres_tipos_obligatorios_ni_valores(con_cortas):
    antes = originales()
    guardadas = copy.deepcopy(antes)
    despues = declarar(antes, con_cortas)
    assert [t.name for t in despues] == [t.name for t in antes]
    assert [forma(t.parameters) for t in despues] == [forma(t.parameters) for t in antes]
    assert antes == guardadas  # las originales las comparten todas las preguntas
    assert '"title"' not in json.dumps([t.parameters for t in despues])
    por_nombre = {t.name: t.parameters["properties"] for t in despues}
    assert por_nombre["consultar_mediciones"]["gas"]["default"] == "CO2"
    assert "description" not in por_nombre["buscar_documentos"]["texto"]


def test_sin_descripcion_corta_va_la_original_con_aviso(copia, caplog):
    datos = yaml.safe_load(ARCHIVO.read_text(encoding="utf-8"))
    del datos["listar_sitios"]
    (copia / "herramientas" / "cortas.yaml").write_text(yaml.safe_dump(datos, allow_unicode=True), encoding="utf-8")
    definidas = definir(pedir_cortas, copia).agentes["general"].herramientas
    tools = originales()
    with caplog.at_level(logging.WARNING):
        declaradas = {t.name: t for t in declarar(tools, definidas)}
    assert declaradas["listar_sitios"] == next(t for t in tools if t.name == "listar_sitios")
    assert [r for r in caplog.records if "listar_sitios sin descripción corta" in r.getMessage()]


class Embeddings:
    """Vectores según las letras del texto; anota lo que se comparó."""

    def __init__(self):
        self.pasajes = []

    def embed(self, textos, tipo):
        if tipo == "passage":
            self.pasajes += textos
        return [[t.lower().count(letra) + 1 for letra in "aeioumcs"] for t in textos]


class Proveedor:
    ocultas = ["guardar_medicion"]

    def list_tools(self):
        return originales()

    def call_tool(self, name, arguments):
        return {}


@pytest.mark.parametrize("pregunta", ["¿cuánto CO2 hay en Calostros?", "¿qué es COLFLUX?", "el humedal hierve"])
def test_el_enrutador_elige_lo_mismo_y_el_modelo_recibe_las_cortas(copia, pregunta):
    declaradas, comparadas = [], []
    for cambiar in (lambda datos: None, pedir_cortas):
        definicion = definir(cambiar, copia)
        embeddings, recibidas = Embeddings(), []

        class Modelo:
            def converse(self, messages, tools, system=None):
                recibidas.append(tools)
                return car.dice("listo")

        AgentOrchestrator(Modelo(), ToolRegistry([Proveedor()]), car._Conversaciones([], None),
                          ToolRouter(embeddings), definicion=definicion).respond(pregunta, "persona")
        declaradas.append(recibidas[0])
        comparadas.append(embeddings.pasajes)
    largas, breves = declaradas
    assert [t.name for t in largas] == [t.name for t in breves]
    assert comparadas[0] == comparadas[1]
    assert breves == declarar(largas, definicion.agentes["general"].herramientas)
    assert sum(map(caracteres, breves)) < sum(map(caracteres, largas))


@pytest.mark.parametrize("contenido, error", [
    ("listar_sitio: {descripcion: x}", "herramienta desconocida"),
    ("listar_sitios: {}", "descripcion"),
    ("listar_sitios: {descripcion: x, parametros: {filtro: 3}}", "debe ser un nombre con un texto"),
    ("listar_sitios: !!python/name:os.system", "etiqueta de YAML no permitida"),
    ("listar_sitios: &a {descripcion: x}\nbuscar_documentos: *a", "alias"),
    ("# gsk_" + "a1B2" * 12, "llave de proveedor"),
])
def test_un_archivo_malo_no_se_usa(copia, contenido, error):
    (copia / "herramientas" / "cortas.yaml").write_text(contenido, encoding="utf-8")
    with pytest.raises(ErrorArquitectura, match=error):
        definir(pedir_cortas, copia)


def test_un_archivo_malo_que_nadie_pide_no_estorba(copia):
    (copia / "herramientas" / "cortas.yaml").write_text("[", encoding="utf-8")
    assert cargar_arquitectura("actual", copia)


@pytest.mark.parametrize("nombre", ["no_existe", "../actual"])
def test_solo_se_pueden_pedir_archivos_de_la_carpeta(copia, nombre):
    def cambiar(datos):
        datos["agentes"]["general"]["herramientas"]["descripciones"] = nombre

    with pytest.raises(ErrorArquitectura, match="no existe el archivo de descripciones"):
        definir(cambiar, copia)


def test_un_enlace_que_sale_de_la_carpeta_no_se_lee(copia, tmp_path):
    fuera = tmp_path / "fuera.yaml"
    fuera.write_text("listar_sitios: {descripcion: x}", encoding="utf-8")
    enlace = copia / "herramientas" / "cortas.yaml"
    enlace.unlink()
    enlace.symlink_to(fuera)
    with pytest.raises(ErrorArquitectura, match="no existe el archivo de descripciones"):
        definir(pedir_cortas, copia)
