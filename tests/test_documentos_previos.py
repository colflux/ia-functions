"""La pieza «documentos_previos»: qué recibe el modelo antes de su primera respuesta.

Sin red ni modelos: el modelo y la búsqueda son dobles; las herramientas de RAG son las de verdad."""

import json
import re
import shutil

import pytest
import test_orquestador_caracterizacion as car
import yaml

from app.adapters.arquitectura.cargador import CARPETA, cargar_arquitectura
from app.adapters.tools.rag_tool_provider import RagToolProvider
from app.domain.models import ModelReply, RetrievedChunk, ToolCall, ToolSpec
from app.domain.services.agent_orchestrator import AgentOrchestrator
from app.domain.services.piezas.documentos_previos import NOTA as NOTA_FRAGMENTOS
from app.domain.services.piezas.documentos_previos import DocumentosPrevios
from app.domain.services.piezas.documentos_relevantes import DocumentosRelevantes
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


# ── el tope de caracteres ──────────────────────────────────────────────────

TOPE = 3500
FRASE = "La turba «viva» guarda 3.5 veces más carbono que el suelo seco. "


def _filas(*largos, desde=0.9):
    return [{"source": f"{n}.pdf", "content": (f"Parte {n}. " + FRASE * 200)[:largo], "score": desde - n / 100}
            for n, largo in enumerate(largos)]


def _preparar(filas, archivos=None, ajustes=(), texto=PREGUNTA, **opciones):
    """El turno después de la pieza, con lo que devuelven la búsqueda y la lista de archivos."""
    class Herramientas:
        def call_tool(self, name, arguments):
            if name == "consultar_archivos_subidos":
                return {"archivos": archivos, "sources": [{"source": "lista", "content": "", "score": 1.0}]}
            tambien = {"herramienta": "consultar_archivos_subidos", "argumentos": {"solo_lista": True}}
            return {"resultados": [dict(f) for f in filas], "sources": [dict(f) for f in filas],
                    **({"consultar_tambien": tambien} if archivos is not None else {})}

    turno = Turno(texto, ajustes=tuple(ajustes), disponibles=[
        ToolSpec(n, "", {}) for n in ("buscar_documentos", "consultar_archivos_subidos")])
    opciones = {"parecido_minimo": 0.8, "max_fragmentos": 4, "max_caracteres": TOPE, **opciones}
    DocumentosPrevios(Herramientas(), **opciones).preparar(turno)
    return turno


def _entregados(turno):
    return {m.tool_name: m.tool_result for m in turno.mensajes if m.role == "tool"}


def _caracteres(turno):
    """Lo que leerá el modelo, como lo escriben los proveedores."""
    return sum(len(json.dumps(r, ensure_ascii=False)) for r in _entregados(turno).values())


@pytest.mark.parametrize("largos,quedan", [
    ((500, 500, 500, 500), 4), ((900, 900, 900, 900), 3), ((1400, 1400, 900), 2), ((3000, 900), 1), ((9000, 100), 1)])
def test_lo_que_entrega_nunca_pasa_del_tope(largos, quedan):
    filas = _filas(*largos)
    assert sum(largos) <= 2000 or _caracteres(_preparar(filas, max_caracteres=None)) > TOPE - 600
    turno = _preparar(filas)
    assert _caracteres(turno) <= TOPE
    entregados = _entregados(turno)["buscar_documentos"]["resultados"]
    assert [f["source"] for f in entregados] == [f"{n}.pdf" for n in range(quedan)]  # se van los menos parecidos
    assert [f["source"] for f in turno.fuentes] == [f"{n}.pdf" for n in range(quedan)]  # y no se citan


def test_si_el_primero_solo_ya_se_pasa_se_corta_en_un_fin_de_frase():
    turno = _preparar(_filas(9000))
    (unico,) = _entregados(turno)["buscar_documentos"]["resultados"]
    assert TOPE - 200 < _caracteres(turno) <= TOPE
    assert unico["content"].endswith("que el suelo seco.")  # y no en el punto de «3.5»


@pytest.mark.parametrize("contenido", ["palabra " * 1000, "\n\"" * 4000, "x" * 9000])
def test_un_texto_sin_frases_tampoco_pasa_del_tope(contenido):
    turno = _preparar([{"source": "a.pdf", "content": contenido, "score": 0.9}])
    assert _caracteres(turno) <= TOPE and _entregados(turno)["buscar_documentos"]["resultados"]


@pytest.mark.parametrize("cuantos,va", [(5, True), (200, False)])
def test_la_lista_de_archivos_cuenta_en_el_tope(cuantos, va):
    """Si ocupa más de la mitad no va, y el modelo sabe que la puede pedir."""
    turno = _preparar(_filas(900, 900, 900), archivos=[{"archivo": f"entrevista {n}.pdf"} for n in range(cuantos)],
                      texto="entrevistas")
    entregados = _entregados(turno)
    assert _caracteres(turno) <= TOPE and ("consultar_archivos_subidos" in entregados) == va
    assert ("consultar_archivos_subidos no cabe" in entregados["buscar_documentos"]["nota"]) != va
    assert ("lista" in [f["source"] for f in turno.fuentes]) == va


def test_sin_tope_se_entrega_todo_como_antes():
    turno = _preparar(_filas(*[1400] * 4), max_caracteres=None)
    assert _caracteres(turno) > TOPE and len(turno.fuentes) == 4
    assert _entregados(turno)["buscar_documentos"]["nota"] == NOTA_FRAGMENTOS and turno.limite_busquedas is None


def test_respeta_documentos_relevantes_y_no_cita_lo_que_descarta():
    filas = _filas(500, 500, 500)
    filas[2]["score"] = 0.81  # a más de 0,04 del mejor
    turno = _preparar(filas, ajustes=[DocumentosRelevantes(max_fragmentos=4, margen=0.04)])
    assert [f["source"] for f in _entregados(turno)["buscar_documentos"]["resultados"]] == ["0.pdf", "1.pdf"]
    assert [f["source"] for f in turno.fuentes] == ["0.pdf", "1.pdf"]


def test_sin_resultados_tambien_llega_la_lista_de_archivos():
    """«entrevistas» puede preguntar qué hay: decir que no está sería falso."""
    turno = _preparar([], archivos=[{"archivo": "entrevista.pdf"}], texto="entrevistas", busquedas_despues=1)
    assert list(_entregados(turno)) == ["buscar_documentos", "consultar_archivos_subidos"]
    assert not re.search("no cabe", _entregados(turno)["buscar_documentos"]["nota"])
