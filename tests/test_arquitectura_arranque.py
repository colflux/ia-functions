"""La variable ARQUITECTURA, el modelo de cada agente y la validación al arrancar.

Con dobles: proveedores falsos en PROVEEDORES_LLM, repositorios en memoria y una carpeta de
arquitecturas temporal. Sin red, sin Postgres y sin proveedores reales.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
from functools import lru_cache, partial
from pathlib import Path
from unittest.mock import MagicMock

import pytest

pytest.importorskip("psycopg")
pytest.importorskip("fastapi")
pytest.importorskip("pydantic_settings")

from app import main  # noqa: E402
from app.adapters.arquitectura import cargador  # noqa: E402
from app.bootstrap import container as c  # noqa: E402
from app.config import Settings, settings  # noqa: E402
from app.domain.models import Consumo, ModelReply  # noqa: E402
from app.domain.ports.clasificador_intencion import Clasificacion  # noqa: E402
from app.domain.services.piezas.turno import ElegirRuta  # noqa: E402
from app.domain.services.tool_registry import ToolRegistry  # noqa: E402

# Con aspecto de llave, para comprobar que no aparece en ningún lado. No son reales.
LLAVES = {"cerebras_api_key": "csk-" + "falsa1234" * 3, "groq_api_key": "gsk_" + "falsa5678" * 3,
          "gemini_api_key": "AIza" + "Falsa9012" * 3}
LLAVE_JEV = "clave-falsa-" + "jev0123" * 4
_CACHES = ("_cargar", "get_llm_perfil", "get_llm_provider", "get_clasificador", "get_orchestrator")

DOS_PERFILES = """\
modelos:
  principal: { proveedor: cerebras, modelo: modelo-a, respaldo: [groq] }
  liviano:   { proveedor: gemini, modelo: modelo-b }
"""


@pytest.fixture(autouse=True)
def entorno(monkeypatch):
    for campo, valor in {**LLAVES, "anthropic_api_key": "", "arquitectura": "actual", "llm_provider": "groq",
                         "llm_respaldo": "", "consumo_registro": True, "mcp_servers": ""}.items():
        monkeypatch.setattr(settings, campo, valor)

    def limpiar():
        for nombre in _CACHES:
            funcion = getattr(c, nombre)
            if hasattr(funcion, "cache_clear"):
                funcion.cache_clear()

    limpiar()
    yield
    limpiar()


@pytest.fixture
def llamadas(monkeypatch):
    """Sustituye los proveedores por dobles que anotan (proveedor, modelo)."""
    anotadas: list[tuple[str, str]] = []

    class Falso:
        def __init__(self, nombre, modelo=None):
            self.nombre, self.modelo = nombre, modelo or f"{nombre}-del-env"

        def converse(self, messages, tools, system=None):
            anotadas.append((self.nombre, self.modelo))
            return ModelReply(text="listo", consumo=Consumo(self.nombre, self.modelo, 10, 2, 0.1, 0.0, False))

    monkeypatch.setattr(c, "PROVEEDORES_LLM", {n: partial(Falso, n) for n in c.PROVEEDORES_LLM})
    return anotadas


@pytest.fixture
def consumo(monkeypatch):
    repo = MagicMock()
    monkeypatch.setattr(c, "get_consumo_repository", lambda: repo)
    return repo


@pytest.fixture
def carpeta(tmp_path, monkeypatch):
    """Una copia de app/arquitecturas donde escribir variantes de actual.yaml."""
    destino = tmp_path / "arquitecturas"
    shutil.copytree(cargador.CARPETA, destino, ignore=shutil.ignore_patterns("__pycache__", "*.py"))
    monkeypatch.setattr(c, "CARPETA", destino)
    monkeypatch.setattr(c, "cargar_arquitectura", lambda nombre: cargador.cargar_arquitectura(nombre, destino))
    monkeypatch.setattr(c, "arquitecturas_disponibles", lambda: cargador.arquitecturas_disponibles(destino))
    return destino


def variante(carpeta, nombre, *cambios, modelos=""):
    texto = (carpeta / "actual.yaml").read_text(encoding="utf-8").replace("nombre: actual", f"nombre: {nombre}")
    for antes, despues in cambios:
        assert antes in texto
        texto = texto.replace(antes, despues)
    (carpeta / f"{nombre}.yaml").write_text(texto + modelos, encoding="utf-8")


def dos_agentes(carpeta):
    variante(carpeta, "dos",
             ("    agente: general\n", "    rutas:\n      datos: { agente: general }\n"
                                       "      por_defecto: { agente: proyecto }\n"),
             ("  general:\n    modelo: env_texto", "  proyecto: { modelo: liviano, prompt: [general], max_vueltas: 3 }\n"
                                                 "  general:\n    modelo: principal"),
             modelos=DOS_PERFILES)


@pytest.fixture
def sin_base(monkeypatch):
    base = MagicMock()
    monkeypatch.setattr(main, "init_schema", base.init_schema)
    monkeypatch.setattr(main, "get_rag_service", base.get_rag_service)
    base.get_rag_service.return_value.reindexar_pendientes.return_value = 0
    return base


def test_sin_variable_es_actual(monkeypatch):
    monkeypatch.delenv("ARQUITECTURA", raising=False)
    assert Settings(_env_file=None).arquitectura == "actual"
    monkeypatch.setattr(settings, "arquitectura", "")
    assert c.get_arquitectura().nombre == "actual"


def test_arranque_de_actual_sin_llaves_ni_llamadas(monkeypatch, llamadas, sin_base, caplog):
    for campo in (*LLAVES, "anthropic_api_key"):
        monkeypatch.setattr(settings, campo, "")
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        main.on_startup()
    assert llamadas == [] and sin_base.init_schema.called
    assert f"sha256={c.huella_arquitectura(c.get_arquitectura())}" in caplog.text
    assert f"agente general | modelo env_texto: groq/{settings.groq_model}" in caplog.text
    assert f"agente imagenes | modelo env_imagenes: gemini/{settings.image_model}" in caplog.text


def test_recalcular_vectores_no_demora_el_arranque(sin_base):
    """El chat atiende mientras se recalculan: pueden ser minutos tras cambiar de modelo."""
    seguir, llamado = threading.Event(), threading.Event()

    def recalcular():
        llamado.set()
        assert seguir.wait(10)
        return 3

    sin_base.get_rag_service.return_value.reindexar_pendientes.side_effect = recalcular
    main.on_startup()  # vuelve aunque no haya terminado
    assert llamado.wait(10)
    seguir.set()


def test_si_falla_el_recalculo_el_servicio_sigue_y_lo_dice(caplog):
    rag = MagicMock()
    rag.reindexar_pendientes.side_effect = RuntimeError("sin memoria")
    with caplog.at_level(logging.ERROR, logger="uvicorn.error"):
        main._reindexar(rag)
    assert "no salen en la búsqueda por significado" in caplog.text


@pytest.mark.parametrize("nombre, cambio, esperado", [
    ("no-existe", None, "no existe"),
    ("rota", ("max_vueltas: 7", "max_vueltas: 70"), "agentes.general.max_vueltas"),
])
def test_arranque_invalido_no_toca_la_base(monkeypatch, carpeta, sin_base, nombre, cambio, esperado):
    if cambio:
        variante(carpeta, nombre, cambio)
    monkeypatch.setattr(settings, "arquitectura", nombre)
    with pytest.raises(RuntimeError) as error:
        main.on_startup()
    mensaje = str(error.value)
    assert f"arquitecturas/{nombre}.yaml" in mensaje and esperado in mensaje
    assert "arquitecturas disponibles: actual" in mensaje
    assert sin_base.mock_calls == []


def test_cada_agente_usa_su_perfil_y_anota_su_consumo(monkeypatch, carpeta, llamadas, consumo):
    dos_agentes(carpeta)
    repo_chat = MagicMock()
    repo_chat.recent_messages.return_value = []
    monkeypatch.setattr(c, "get_conversation_repository", lambda: repo_chat)
    monkeypatch.setattr(c, "get_embedding_provider", MagicMock())
    monkeypatch.setattr(c, "PgVectorStore", MagicMock())
    monkeypatch.setattr(c, "get_descargas", MagicMock())
    orquestador = c.armar_orquestador(ToolRegistry([]), arquitectura="dos")
    orquestador._pasos = ()

    orquestador.respond("cuéntame del proyecto", "u")
    paso = MagicMock()
    paso.decidir.return_value = ElegirRuta("datos")
    orquestador._pasos = (paso,)
    # diccionario_previo consulta una herramienta que este registro vacío no tiene.
    orquestador.respond("cuéntame de los datos", "u")

    assert llamadas == [("gemini", "modelo-b"), ("cerebras", "modelo-a")]
    filas = [a.args[0] for a in consumo.registrar.call_args_list]
    assert [(f.componente, f.modelo) for f in filas] == [("agente:proyecto", "modelo-b"),
                                                         ("orquestador", "modelo-a")]


def test_componentes_de_actual(llamadas, consumo):
    definicion = c.get_arquitectura()
    assert {n: c.llm_de_agente(definicion, n).componente for n, a in definicion.agentes.items() if a.prompt} == {
        "general": "orquestador", "revisor_descripcion": "carga_documentos",
        "revisor_documentos": "carga_documentos", "validador_datos": "validacion_datos",
        "filtro_descripciones": "filtro_descripciones"}


def test_la_evaluacion_puede_sustituir_los_perfiles(monkeypatch, carpeta, consumo):
    dos_agentes(carpeta)
    medidor = MagicMock()
    monkeypatch.setattr(c, "get_llm_perfil", lambda perfil: medidor)
    c.llm_de_agente(c.get_arquitectura("dos"), "proyecto").converse([], [])
    medidor.converse.assert_called_once()


def test_falta_la_llave_principal(monkeypatch, carpeta, llamadas, sin_base):
    dos_agentes(carpeta)
    monkeypatch.setattr(settings, "arquitectura", "dos")
    monkeypatch.setattr(settings, "gemini_api_key", "  ")
    with pytest.raises(RuntimeError) as error:
        main.on_startup()
    assert "GEMINI_API_KEY" in str(error.value) and "arquitecturas/dos.yaml" in str(error.value)
    assert not any(llave in str(error.value) for llave in LLAVES.values())
    assert sin_base.mock_calls == [] and llamadas == []


def test_falta_la_llave_de_un_respaldo(monkeypatch, carpeta, llamadas, sin_base, caplog):
    dos_agentes(carpeta)
    monkeypatch.setattr(settings, "arquitectura", "dos")
    monkeypatch.setattr(settings, "groq_api_key", "")
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        main.on_startup()
    assert "se omite el respaldo groq: falta GROQ_API_KEY" in caplog.text
    perfil = c.get_arquitectura().modelos["principal"]
    assert len(c.get_llm_perfil(perfil)._proveedores) == 1
    assert llamadas == []


def test_ninguna_llave_en_el_log(monkeypatch, carpeta, llamadas, sin_base, caplog):
    dos_agentes(carpeta)
    monkeypatch.setattr(settings, "arquitectura", "dos")
    monkeypatch.setattr(settings, "image_model", LLAVES["gemini_api_key"])  # una llave mal puesta
    with caplog.at_level(logging.DEBUG):
        main.on_startup()
    assert "agente proyecto | modelo liviano: gemini/modelo-b" in caplog.text
    assert not any(llave in caplog.text for llave in LLAVES.values())


# ── el clasificador ────────────────────────────────────────────────────────

@pytest.fixture
def jev_creados(monkeypatch):
    """Sustituye ClasificadorJev por un doble y anota con qué se creó."""
    creados = []

    class Falso:
        def __init__(self, api_key, modelo):
            creados.append((api_key, modelo))

        def clasificar(self, pregunta, anterior=None):
            return Clasificacion(0.9, {"datos": 0.1}, consumo=Consumo("typesafe", "jev-1.13.0", 10, 1, 0.1, 0.0, False))

    monkeypatch.setattr(c, "ClasificadorJev", Falso)
    monkeypatch.setattr(settings, "typesafe_api_key", LLAVE_JEV)
    return creados


def con_filtro(carpeta):
    variante(carpeta, "filtro",
             ("    pasos: [respuestas_fijas]\n    agente: general\n",
              "    pasos: [respuestas_fijas, filtro_tema: { umbral: 0.2 }]\n    rutas:\n"
              "      fuera: { respuesta: fuera }\n      por_defecto: { agente: general }\n"),
             modelos="respuestas: { fuera: Solo COLFLUX. }\nclasificador: { proveedor: jev, modelo: jev-1.13.0 }\n")


@pytest.fixture
def para_armar(monkeypatch):
    repo = MagicMock()
    repo.recent_messages.return_value = []
    monkeypatch.setattr(c, "get_conversation_repository", lambda: repo)
    for nombre in ("get_embedding_provider", "PgVectorStore", "get_descargas"):
        monkeypatch.setattr(c, nombre, MagicMock())


def test_actual_no_crea_el_clasificador_ni_pide_su_llave(monkeypatch, jev_creados, para_armar, llamadas, consumo,
                                                         sin_base):
    monkeypatch.setattr(settings, "typesafe_api_key", "")
    main.on_startup()
    c.armar_orquestador(ToolRegistry([]))
    assert jev_creados == [] and c.clasificador_de(c.get_arquitectura()) is None


@pytest.mark.parametrize("llave", ["", "  ", "COMPLETAR"])
def test_sin_la_llave_del_clasificador_no_arranca(monkeypatch, carpeta, jev_creados, llamadas, sin_base, llave):
    con_filtro(carpeta)
    monkeypatch.setattr(settings, "arquitectura", "filtro")
    monkeypatch.setattr(settings, "typesafe_api_key", llave)
    with pytest.raises(RuntimeError) as error:
        main.on_startup()
    assert "clasificador: falta TYPESAFE_API_KEY" in str(error.value) and "arquitecturas/filtro.yaml" in str(error.value)
    assert "COMPLETAR" not in str(error.value)
    assert jev_creados == [] and sin_base.mock_calls == []
    with pytest.raises(ValueError, match="Falta TYPESAFE_API_KEY"):  # la evaluación no pasa por el arranque
        c.clasificador_de(c.get_arquitectura())


def test_sin_las_rutas_del_paso_no_arranca(monkeypatch, carpeta, jev_creados, sin_base):
    con_filtro(carpeta)
    ruta = carpeta / "filtro.yaml"
    ruta.write_text(ruta.read_text(encoding="utf-8").replace("      fuera: { respuesta: fuera }\n", ""),
                    encoding="utf-8")
    monkeypatch.setattr(settings, "arquitectura", "filtro")
    with pytest.raises(RuntimeError, match="«filtro_tema» necesita rutas que faltan: fuera"):
        main.on_startup()
    assert jev_creados == [] and sin_base.mock_calls == []


def test_arranque_y_chat_con_clasificador(monkeypatch, carpeta, jev_creados, para_armar, llamadas, consumo, sin_base,
                                          caplog):
    con_filtro(carpeta)
    monkeypatch.setattr(settings, "arquitectura", "filtro")
    with caplog.at_level(logging.DEBUG):
        main.on_startup()
        orquestador = c.armar_orquestador(ToolRegistry([]))
        orquestador.respond("cuéntame del proyecto", "u")
    assert jev_creados == [(LLAVE_JEV, "jev-1.13.0")]  # uno para todo el servicio
    assert [a.args[0].componente for a in consumo.registrar.call_args_list] == ["clasificador", "orquestador"]
    assert "ARQUITECTURA filtro | clasificador jev: jev-1.13.0" in caplog.text and LLAVE_JEV not in caplog.text


@pytest.mark.parametrize("estado,es_del_tema,respuesta,componentes", [
    (200, 0.02, "Solo COLFLUX.", ["clasificador"]),
    (200, 0.9, "listo", ["clasificador", "orquestador"]),
    (503, 0.02, "listo", ["clasificador", "orquestador"]),
], ids=["fuera", "del tema", "JEV caído"])
def test_con_el_cliente_de_verdad_y_http_simulado(monkeypatch, carpeta, para_armar, llamadas, consumo, estado,
                                                  es_del_tema, respuesta, componentes):
    httpx2 = pytest.importorskip("httpx2")
    con_filtro(carpeta)
    monkeypatch.setattr(settings, "typesafe_api_key", LLAVE_JEV)
    peticiones = []

    def enviar(self, peticion, **_):
        peticiones.append(peticion)
        probabilidades = {"es_del_tema": es_del_tema, "datos": 0.1, "documentos": 0.1, "campo": 0.1, "carga": 0.1}
        return httpx2.Response(estado, request=peticion, json={
            "model": "jev-1.13.0", "usage": {"input_tokens": 10, "output_tokens": 5},
            "answers": {n: {"type": "noul", "noul": p} for n, p in probabilidades.items()}})

    monkeypatch.setattr(httpx2.Client, "send", enviar)
    orquestador = c.armar_orquestador(ToolRegistry([]), arquitectura="filtro")
    assert orquestador.respond("receta de ajiaco", "u")["answer"] == respuesta
    assert len(peticiones) == 1
    assert [a.args[0].componente for a in consumo.registrar.call_args_list] == componentes


def test_la_huella_incluye_los_textos_del_clasificador_solo_si_se_usa(carpeta):
    con_filtro(carpeta)
    definiciones = [c.get_arquitectura(n) for n in ("actual", "filtro")]
    antes = [c.huella_arquitectura(d) for d in definiciones]
    texto = carpeta / "prompts" / "clasificador" / "datos.txt"
    texto.write_text(texto.read_text(encoding="utf-8") + "cambio", encoding="utf-8")
    despues = [c.huella_arquitectura(d) for d in definiciones]
    assert antes[0] == despues[0] and antes[1] != despues[1]


def test_servidor_mcp_caido(monkeypatch, sin_base, caplog):
    def caido(url):
        raise ConnectionError(f"no se pudo conectar a {url}")

    monkeypatch.setattr(c, "McpToolProvider", caido)
    monkeypatch.setattr(settings, "mcp_servers", "datos=http://127.0.0.1:1/mcp")
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        main.on_startup()
        c.avisar_mcp_caidos().join(10)
    assert "MCP el servidor «datos» no responde (ConnectionError)" in caplog.text
    assert sin_base.init_schema.called


def test_la_huella_cambia_con_el_yaml_y_con_cada_fragmento(carpeta):
    definicion = c.get_arquitectura("actual")
    usados = {f for a in definicion.agentes.values() for f in (*a.fragmentos, *a.instrucciones)}
    textos = {archivo.stem: archivo for archivo in (carpeta / "prompts").glob("*.txt")}
    ajenos = textos.keys() - usados
    assert usados and usados <= textos.keys() and "base" in ajenos

    def cambiar(archivo):
        archivo.write_text(archivo.read_text(encoding="utf-8") + "\n# cambio\n", encoding="utf-8")
        return c.huella_arquitectura(definicion)

    original = c.huella_arquitectura(definicion)
    for nombre in sorted(ajenos):  # lo que esta arquitectura no usa no cambia su huella
        assert cambiar(textos[nombre]) == original, nombre
    vistas = {original}
    for archivo in (carpeta / "actual.yaml", *(textos[nombre] for nombre in sorted(usados))):
        huella = cambiar(archivo)
        assert huella not in vistas, archivo.name
        vistas.add(huella)


def test_la_huella_cambia_con_cada_bloque_y_con_la_opcion(carpeta):
    variante(carpeta, "bloques",
             ("    pasos: [respuestas_fijas]\n    agente: general\n",
              "    pasos: [respuestas_fijas, detectar_temas: { umbral: 0.2, umbral_carga: 0.35 }]\n    rutas:\n"
              "      carga: { agente: general }\n      por_defecto: { agente: general }\n"),
             ("    prompt: [general]\n",
              "    prompt: [general_base]\n    prompt_por_pregunta:\n      activo: true\n      bloques:\n"
              "        registro: { fragmento: general_registro, con_herramientas: [registrar_medicion] }\n"
              "        excel: { fragmento: general_excel, al_pedir_excel: true }\n"),
             modelos="clasificador: { proveedor: jev, modelo: jev-1.13.0 }\n")
    archivo, prompts = carpeta / "bloques.yaml", carpeta / "prompts"

    def huella():
        c._cargar.cache_clear()
        return c.huella_arquitectura(c.get_arquitectura("bloques"))

    vistas = [huella()]
    for nombre in ("general_base", "general_registro", "general_excel"):
        texto = prompts / f"{nombre}.txt"
        texto.write_text(texto.read_text(encoding="utf-8").replace("la", "una", 1), encoding="utf-8")
        vistas.append(huella())
    archivo.write_text(archivo.read_text(encoding="utf-8").replace("activo: true", "activo: false"), encoding="utf-8")
    vistas.append(huella())
    assert len(set(vistas)) == 5
    ajeno = prompts / "general_archivos_y_grupos.txt"  # ningún bloque lo usa
    ajeno.write_text("otro texto", encoding="utf-8")
    assert huella() == vistas[-1]


def test_arranque_por_el_ciclo_de_la_aplicacion(monkeypatch, sin_base, caplog):
    """Como lo hace uvicorn: el arranque corre dentro de un bucle de eventos."""
    from fastapi.testclient import TestClient

    async def responde(self):
        return []

    monkeypatch.setattr(c.McpToolProvider, "_fetch_tools", responde)
    monkeypatch.setattr(settings, "mcp_servers", "datos=http://127.0.0.1:1/mcp")
    avisar, hilos = c.avisar_mcp_caidos, []
    monkeypatch.setattr(main, "avisar_mcp_caidos", lambda: hilos.append(avisar()))
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        with TestClient(main.app):
            hilos[0].join(10)
    assert "no responde" not in caplog.text and sin_base.init_schema.called

    sin_base.reset_mock()
    monkeypatch.setattr(settings, "arquitectura", "no-existe")
    with pytest.raises(RuntimeError, match="no-existe.yaml"):
        with TestClient(main.app):
            pass
    assert sin_base.mock_calls == []


# Un proceso aparte: lo que se mide es cuánto tarda Python en cerrarse.
_AVISO_EN_PROCESO = """\
import logging, sys, time, types
from unittest.mock import MagicMock

falso = types.ModuleType("sentence_transformers")
falso.SentenceTransformer = MagicMock()
sys.modules["sentence_transformers"] = falso

from app.bootstrap import container as c

logging.basicConfig(level=logging.WARNING, format="%(name)s|%(message)s")
c.settings.mcp_servers = sys.argv[1]
c.ESPERA_AVISO_MCP_S = 2
hilo = c.avisar_mcp_caidos()
if sys.argv[2] == "esperar":
    hilo.join(20)
else:
    time.sleep(1)  # que alcance a conectarse antes de cerrar
"""


@pytest.fixture
def servidor_mudo():
    """Acepta las conexiones y no contesta nunca."""
    escucha = socket.create_server(("127.0.0.1", 0))
    abiertas = []

    def aceptar():
        with contextlib.suppress(OSError):
            while True:
                abiertas.append(escucha.accept()[0])

    threading.Thread(target=aceptar, daemon=True).start()
    yield f"http://127.0.0.1:{escucha.getsockname()[1]}/mcp", abiertas
    for conexion in (escucha, *abiertas):
        conexion.close()


def avisar_en_proceso(tmp_path, servidores, modo):
    """Desde una carpeta vacía, para no leer ningún .env."""
    entorno = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    return subprocess.run([sys.executable, "-c", _AVISO_EN_PROCESO, servidores, modo], cwd=tmp_path,
                          env=entorno, capture_output=True, text=True, timeout=30)


def test_un_servidor_mcp_mudo_no_demora_el_cierre(tmp_path, servidor_mudo):
    url, abiertas = servidor_mudo
    proceso = avisar_en_proceso(tmp_path, f"mudo={url}", "cerrar")
    assert proceso.returncode == 0, proceso.stderr
    assert abiertas


def test_se_avisa_del_servidor_mudo_y_del_apagado(tmp_path, servidor_mudo):
    with socket.create_server(("127.0.0.1", 0)) as libre:
        apagado = f"http://127.0.0.1:{libre.getsockname()[1]}/mcp"
    proceso = avisar_en_proceso(tmp_path, f"mudo={servidor_mudo[0]},apagado={apagado}", "esperar")
    assert proceso.returncode == 0, proceso.stderr
    avisos = [linea for linea in proceso.stderr.splitlines() if linea.startswith("uvicorn.error|MCP ")]
    assert any("«mudo» no responde (TimeoutError)" in linea for linea in avisos), proceso.stderr
    assert any("«apagado» no responde" in linea for linea in avisos), proceso.stderr
    assert not any("127.0.0.1" in linea for linea in avisos)
