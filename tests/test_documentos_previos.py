"""La pieza «documentos_previos»: qué recibe el modelo antes de su primera respuesta.

Sin red ni modelos: el modelo y la búsqueda son dobles; las herramientas de RAG son las de verdad."""

import shutil

import pytest
import test_orquestador_caracterizacion as car
import yaml

from app.adapters.arquitectura.cargador import CARPETA, cargar_arquitectura
from app.adapters.tools.rag_tool_provider import RagToolProvider
from app.domain.models import ModelReply, RetrievedChunk, ToolCall, ToolSpec
from app.domain.services.agent_orchestrator import AgentOrchestrator
from app.domain.services.piezas.documentos_previos import DocumentosPrevios
from app.domain.services.piezas.turno import Turno
from app.domain.services.tool_registry import ToolRegistry

DOCUMENTOS = {"parecido_minimo": 0.8, "max_fragmentos": 2}
DICCIONARIO = {"parecido_minimo": 0.86, "max_terminos": 2}
PREVIOS = [{"documentos_previos": DOCUMENTOS}]
PREGUNTA = "qué dicen las entrevistas sobre la turba"
ACTA = RetrievedChunk("acta.pdf", "La turba guarda carbono.", 0.91)
INFORME = RetrievedChunk("informe.pdf", "La turba se secó.", 0.85)
NOTA = RetrievedChunk("nota.pdf", "La turba arde.", 0.82)
LEJANO = RetrievedChunk("otro.pdf", "Nada que ver.", 0.5)
TERMINO = RetrievedChunk("diccionario-3 turba desnuda", "Suelo sin vegetación.", 0.95)


class _Rag:
    def __init__(self, documentos=(), diccionario=()):
        self.colecciones = {"documents": documentos, "dictionary": diccionario}

    def retrieve(self, question, top_k, min_score, collection="documents"):
        filas = self.colecciones[collection]
        if isinstance(filas, Exception):
            raise filas
        return [f for f in filas if f.score >= min_score][:top_k]


class _Archivos:
    def list_tools(self):
        return [t for t in car._Herramientas({}).list_tools() if t.name == "consultar_archivos_subidos"]

    def call_tool(self, name, arguments):
        return {"archivos": ["acta.pdf"]}


@pytest.fixture
def armar(tmp_path):
    def _armar(rag, antes, respuestas=(ModelReply(text="listo"),)):
        datos = yaml.safe_load((CARPETA / "actual.yaml").read_text(encoding="utf-8"))
        datos["agentes"]["general"]["antes"] = antes
        destino = tmp_path / f"arq{len(list(tmp_path.iterdir()))}"
        shutil.copytree(CARPETA, destino, ignore=shutil.ignore_patterns("__pycache__", "*.py"))
        (destino / "actual.yaml").write_text(yaml.safe_dump(datos, allow_unicode=True), encoding="utf-8")
        modelo = car._Modelo(respuestas)
        conversaciones = car._Conversaciones([], None)
        herramientas = ToolRegistry([RagToolProvider(rag, top_k=5, min_score=0.3), _Archivos()])
        motor = AgentOrchestrator(modelo, herramientas, conversaciones,
                                  definicion=cargar_arquitectura("actual", destino))
        motor.modelo, motor.conversaciones = modelo, conversaciones
        return motor
    return _armar


def _resultados(llamada):
    return [(m["tool_name"], m["tool_result"]) for m in llamada["mensajes"] if m["role"] == "tool"]


def test_el_modelo_recibe_los_fragmentos_antes_de_responder(armar):
    motor = armar(_Rag([ACTA, INFORME, NOTA, LEJANO]), PREVIOS)
    salida = motor.respond(PREGUNTA, "ana")
    primera = motor.modelo.llamadas[0]
    [(nombre, resultado)] = _resultados(primera)
    assert nombre == "buscar_documentos"
    assert [r["source"] for r in resultado["resultados"]] == ["acta.pdf", "informe.pdf"]  # mínimo y tope
    assert "sources" not in resultado
    assert "buscar_documentos" in primera["herramientas"]
    assert [s["source"] for s in salida["sources"]] == ["acta.pdf", "informe.pdf"]
    assert salida["tools_used"] == ["buscar_documentos"]


def test_el_texto_de_los_documentos_no_entra_al_prompt(armar):
    con = armar(_Rag([ACTA]), PREVIOS)
    sin = armar(_Rag([ACTA]), [])
    con.respond(PREGUNTA, "ana")
    sin.respond(PREGUNTA, "ana")
    assert con.modelo.llamadas[0]["prompt_sha256"] == sin.modelo.llamadas[0]["prompt_sha256"]


def test_si_el_modelo_vuelve_a_buscar_no_se_repite(armar):
    pide = ModelReply(tool_calls=[ToolCall("buscar_documentos", {"texto": PREGUNTA})])
    salida = armar(_Rag([ACTA]), PREVIOS, (pide, ModelReply(text="listo"))).respond(PREGUNTA, "ana")
    assert [s["source"] for s in salida["sources"]] == ["acta.pdf"]
    assert salida["tools_used"] == ["buscar_documentos"]


@pytest.mark.parametrize("documentos", [[], [LEJANO], RuntimeError("base caída")])
def test_sin_resultados_o_caida_es_como_sin_la_pieza(armar, documentos):
    con = armar(_Rag(documentos), PREVIOS)
    sin = armar(_Rag(documentos), [])
    assert con.respond(PREGUNTA, "ana") == sin.respond(PREGUNTA, "ana")
    assert con.modelo.llamadas == sin.modelo.llamadas
    assert con.conversaciones.turnos == sin.conversaciones.turnos


def test_en_una_pregunta_corta_entrega_tambien_la_lista_de_archivos(armar):
    motor = armar(_Rag([ACTA]), PREVIOS)
    salida = motor.respond("entrevistas", "ana")
    assert [n for n, _ in _resultados(motor.modelo.llamadas[0])] == ["buscar_documentos", "consultar_archivos_subidos"]
    assert salida["tools_used"] == ["buscar_documentos", "consultar_archivos_subidos"]


def test_la_consulta_adicional_puede_venir_sin_argumentos(armar, monkeypatch):
    pedidas, busca = [], RagToolProvider.call_tool

    def sin_argumentos(self, name, arguments):
        return {**busca(self, name, arguments), "consultar_tambien": {"herramienta": "consultar_archivos_subidos"}}

    def anota(self, name, arguments):
        pedidas.append((name, arguments))
        return {"archivos": ["acta.pdf"]}

    monkeypatch.setattr(RagToolProvider, "call_tool", sin_argumentos)
    monkeypatch.setattr(_Archivos, "call_tool", anota)
    motor = armar(_Rag([ACTA]), PREVIOS)
    salida = motor.respond(PREGUNTA, "ana")
    assert pedidas == [("consultar_archivos_subidos", {})]
    assert salida["tools_used"] == ["buscar_documentos", "consultar_archivos_subidos"]
    assert _resultados(motor.modelo.llamadas[0])[1] == ("consultar_archivos_subidos", {"archivos": ["acta.pdf"]})


def test_un_turno_detenido_no_hace_la_consulta_adicional():
    turno = Turno("entrevistas", disponibles=[ToolSpec(n, "", {}) for n in ("buscar_documentos",
                                                                            "consultar_archivos_subidos")])
    pedidas = []

    class Herramientas:
        def call_tool(self, name, arguments):
            pedidas.append(name)
            turno.detenido = True  # el plazo venció mientras buscaba
            return {"resultados": [{"source": "acta.pdf", "content": "x", "score": 0.9}],
                    "consultar_tambien": {"herramienta": "consultar_archivos_subidos", "argumentos": {}}}

    DocumentosPrevios(Herramientas(), **DOCUMENTOS).preparar(turno)
    assert pedidas == ["buscar_documentos"]


def test_junto_a_diccionario_previo(armar):
    motor = armar(_Rag([ACTA], [TERMINO]), [{"diccionario_previo": DICCIONARIO}, *PREVIOS])
    salida = motor.respond("qué es la turba desnuda", "ana")
    primera = motor.modelo.llamadas[0]
    assert [n for n, _ in _resultados(primera)] == ["buscar_diccionario", "buscar_documentos"]
    assert {"buscar_diccionario", "buscar_documentos"} <= set(primera["herramientas"])
    assert salida["tools_used"] == ["buscar_diccionario", "buscar_documentos"]
    assert [s["source"] for s in salida["sources"]] == [TERMINO.source, "acta.pdf"]
