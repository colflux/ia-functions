"""Terminar siempre con una respuesta: `no_repetir_consultas` y `cierre_obligado` de un agente.

Sin red, base de datos ni modelos: el modelo es un doble y, en los proveedores, el HTTP es simulado y
las llaves están vacías."""

import json
import time

import httpx
import pytest
import requests
import test_motor_arquitectura as motor
import test_orquestador_caracterizacion as car
import test_varios_agentes as varios

from app.adapters.llm.anthropic import AnthropicProvider
from app.adapters.llm.cerebras import CerebrasProvider
from app.adapters.llm.failover import SATURADO, FailoverProvider
from app.adapters.llm.gemini import GeminiProvider
from app.adapters.llm.groq import GroqProvider
from app.adapters.llm.ollama import OllamaProvider
from app.adapters.llm.registro_consumo import LLMConConsumo
from app.config import settings
from app.domain.models import Message, ModelReply, ToolCall, ToolSpec
from app.domain.ports.llm_provider import LLMProvider, ProveedorNoDisponible
from app.domain.services.piezas.cierre import (
    INDICACION_CIERRE, NOTA_REPETIDA, NOTA_SIN_MAS_BUSQUEDAS, es_respuesta, quitar_argumentos,
)
from evaluacion.medicion import LLMDeParte, LLMMedido, observar_rechazos

dice, pide = car.dice, car.pide
SIN_FUENTES = "No pude completar la consulta con las herramientas disponibles."
CON_FUENTES = "Encontré información relacionada, pero no alcancé a armar la respuesta."
FUENTE = {"source": "informe.pdf", "content": "El sitio 105", "score": 0.9}


# ── dobles y ayudas ────────────────────────────────────────────────────────

class Modelo:
    """Contesta con su guion; `cierre` es lo que contesta cuando ya no puede pedir herramientas."""

    def __init__(self, *guion, cierre=None):
        self.guion, self.cierre, self.llamadas = list(guion), cierre, []

    def converse(self, messages, tools, system=None, **opciones):
        self.llamadas.append({"mensajes": list(messages), "herramientas": [t.name for t in tools], "prompt": system,
                              "opciones": opciones})
        if opciones.get("solo_texto") and self.cierre is not None:
            return self.cierre
        paso = self.guion.pop(0) if len(self.guion) > 1 else self.guion[0]
        return paso() if callable(paso) else paso


def pedir_otra():
    """Un modelo que siempre pide algo distinto: nunca repite y nunca termina."""
    numeros = iter(range(1000))
    return lambda: pide(("listar_sitios", {"municipio": f"M{next(numeros)}"}))


def con(vueltas=3, **opciones):
    """El agente general sin búsqueda previa en el diccionario: solo se ejecuta lo que pide el modelo."""
    return motor.definir(lambda d: d["agentes"]["general"].update({"max_vueltas": vueltas, "antes": [], **opciones}))


def preguntar(modelo, definicion, resultados=None, texto="háblame del sitio 105"):
    orquestador, herramientas, conversaciones = motor.armar(definicion, modelo, resultados)
    return orquestador.respond(texto, "ana"), herramientas.llamadas, conversaciones


def recibidos(modelo) -> list[dict]:
    """Los resultados de herramienta que vio el modelo en su última llamada."""
    return [m.tool_result for m in modelo.llamadas[-1]["mensajes"] if m.role == "tool"]


# ── sin las opciones, el bot de hoy ────────────────────────────────────────

def test_sin_las_opciones_se_repite_y_el_modelo_recibe_las_mismas_llamadas():
    modelo = Modelo(pide(("listar_sitios", {})))
    respuesta, ejecutadas, _ = preguntar(modelo, con(vueltas=4))
    assert respuesta["answer"].startswith(SIN_FUENTES)
    assert len(ejecutadas) == len(modelo.llamadas) == 4
    assert all(ll["opciones"] == {} and INDICACION_CIERRE not in ll["prompt"] for ll in modelo.llamadas)


# ── no repetir consultas ───────────────────────────────────────────────────

def test_una_consulta_identica_se_ejecuta_una_sola_vez():
    modelo = Modelo(pide(("consultar_mediciones", {"gas": "CH4", "sitio_id": 105})),
                    pide(("consultar_mediciones", {"sitio_id": 105, "gas": "CH4"})),  # la misma, en otro orden
                    dice("Listo."))
    respuesta, ejecutadas, conversaciones = preguntar(modelo, con(no_repetir_consultas=True),
                                                      {"consultar_mediciones": {"total": 3}})
    assert [e["nombre"] for e in ejecutadas] == ["consultar_mediciones"]
    assert recibidos(modelo) == [{"total": 3}, {"nota": NOTA_REPETIDA}]
    assert respuesta["answer"].startswith("Listo.")
    assert conversaciones.turnos[0]["herramientas"] == ["consultar_mediciones"]


def test_cada_llamada_repetida_recibe_su_propio_resultado():
    """Un proveedor rechaza una conversación con una llamada sin contestar."""
    modelo = Modelo(pide(("listar_sitios", {}), ("listar_sitios", {})), dice("Listo."))
    _, ejecutadas, _ = preguntar(modelo, con(no_repetir_consultas=True))
    mensajes = modelo.llamadas[-1]["mensajes"]
    pedidas = [c.id for m in mensajes for c in m.tool_calls]
    assert len(ejecutadas) == 1 and len(set(pedidas)) == 2
    assert [m.tool_call_id for m in mensajes if m.role == "tool"] == pedidas


@pytest.mark.parametrize("otra", [("consultar_mediciones", {"gas": "CO2"}),
                                  ("consultar_mediciones", {"gas": "CH4", "exportar": True}),
                                  ("consultar_datos_campo", {"gas": "CH4"})])
def test_con_otros_argumentos_u_otra_herramienta_se_ejecuta(otra):
    modelo = Modelo(pide(("consultar_mediciones", {"gas": "CH4"})), pide(otra), dice("Listo."))
    _, ejecutadas, _ = preguntar(modelo, con(no_repetir_consultas=True))
    assert [(e["nombre"], e["argumentos"]) for e in ejecutadas] == [("consultar_mediciones", {"gas": "CH4"}), otra]


def test_en_otra_pregunta_la_misma_consulta_se_ejecuta_otra_vez():
    modelo = Modelo(pide(("listar_sitios", {})), dice("Uno."), pide(("listar_sitios", {})), dice("Dos."))
    orquestador, herramientas, _ = motor.armar(con(no_repetir_consultas=True), modelo)
    orquestador.respond("háblame del sitio 105", "ana")
    orquestador.respond("háblame del sitio 105", "ana")
    assert len(herramientas.llamadas) == 2


def test_la_consulta_encadenada_tampoco_se_repite():
    """La que pide otra herramienta (consultar_tambien) cuenta en los dos sentidos."""
    archivos = ("consultar_archivos_subidos", {"texto": "105"})
    sin_datos = {"sin_datos": True, "consultar_tambien": {"herramienta": archivos[0], "argumentos": archivos[1]}}
    for guion in ((pide(("consultar_mediciones", {})), pide(archivos)),
                  (pide(archivos), pide(("consultar_mediciones", {})))):
        modelo = Modelo(*guion, dice("Listo."))
        _, ejecutadas, _ = preguntar(modelo, con(no_repetir_consultas=True), {"consultar_mediciones": sin_datos})
        assert sorted(e["nombre"] for e in ejecutadas) == ["consultar_archivos_subidos", "consultar_mediciones"]


@pytest.mark.parametrize("parecido,veces", [(0.95, 1), (0.5, 2)])
def test_lo_que_entrego_la_busqueda_previa_cuenta_y_lo_que_no_entrego_no(parecido, veces):
    pregunta = "algo burbujea"
    previa = [{"diccionario_previo": {"parecido_minimo": 0.86, "max_terminos": 2}}]
    modelo = Modelo(pide(("buscar_diccionario", {"texto": pregunta})), dice("Listo."))
    _, ejecutadas, _ = preguntar(modelo, con(no_repetir_consultas=True, antes=previa),
                                 {"buscar_diccionario": car.diccionario(("diccionario-1 Hervidero", parecido))}, pregunta)
    assert [e["nombre"] for e in ejecutadas] == ["buscar_diccionario"] * veces


def test_una_nota_de_repetida_no_ofrece_excel():
    modelo = Modelo(pide(("consultar_mediciones", {})), pide(("consultar_mediciones", {})), dice("No hay."))
    respuesta, _, _ = preguntar(modelo, con(no_repetir_consultas=True), {"consultar_mediciones": {"sin_datos": True}})
    assert respuesta["answer"] == "No hay."


# ── el cierre ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("vueltas", [2, 7])
def test_quien_siempre_pide_herramientas_responde_en_la_ultima_vuelta(vueltas):
    modelo = Modelo(pedir_otra(), cierre=dice("El sitio 105 queda en Guasca. No encontré mediciones."))
    respuesta, ejecutadas, _ = preguntar(modelo, con(vueltas, cierre_obligado=True))
    assert respuesta["answer"] == "El sitio 105 queda en Guasca. No encontré mediciones."
    assert len(modelo.llamadas) == vueltas and len(ejecutadas) == vueltas - 1
    *antes, ultima = modelo.llamadas
    assert all(ll["opciones"] == {} and INDICACION_CIERRE not in ll["prompt"] for ll in antes)
    assert ultima["opciones"] == {"solo_texto": True}
    assert ultima["prompt"] == f"{antes[0]['prompt']}\n\n{INDICACION_CIERRE}"
    assert ultima["herramientas"] == list(car.CATALOGO)  # siguen declaradas


def test_quien_termina_antes_no_llega_al_cierre():
    modelo = Modelo(pide(("listar_sitios", {})), dice("Listo."))
    respuesta, _, _ = preguntar(modelo, con(7, cierre_obligado=True))
    assert respuesta["answer"] == "Listo."
    assert [ll["opciones"] for ll in modelo.llamadas] == [{}, {}]


def test_si_ni_asi_responde_sale_el_respaldo_sin_ejecutar_lo_que_pidio():
    """Lo que haría un proveedor que no puede prohibir las herramientas."""
    anuncio = ModelReply(text="Voy a consultar el sitio.", tool_calls=[ToolCall("listar_sitios", {"n": 1})])
    modelo = Modelo(pedir_otra(), cierre=anuncio)
    respuesta, ejecutadas, _ = preguntar(modelo, con(3, cierre_obligado=True))
    assert respuesta["answer"].startswith(SIN_FUENTES)
    assert len(modelo.llamadas) == 3 and len(ejecutadas) == 2


def test_si_el_servicio_esta_saturado_se_dice_eso():
    modelo = Modelo(pedir_otra(), cierre=ModelReply(text=SATURADO, saturado=True))
    assert preguntar(modelo, con(cierre_obligado=True))[0]["answer"] == SATURADO


ESCRITAS = {
    "vacía": "",
    "solo espacios": " \n ",
    "etiqueta": '<tool_call>{"name": "listar_sitios", "arguments": {}}</tool_call>',
    "canal de gpt-oss": '<|channel|>commentary to=functions.listar_sitios <|message|>{"municipio":"Guasca"}',
    "función con nombre": '<function=listar_sitios>{"municipio": "Guasca"}</function>',
    "invoke": '<invoke name="listar_sitios"><parameter name="municipio">Guasca</parameter></invoke>',
    "marca de Mistral": '[TOOL_CALLS] [{"name": "listar_sitios"}]',
    "json": '{"name": "listar_sitios", "arguments": {"municipio": "Guasca"}}',
    "json cortado": '{"tool": "listar_sitios", "parameters": {"municipio": "Gua',
    "json con una herramienta inventada": '```json\n{"name": "ver_sitio", "arguments": {"id": 105}}\n```',
    "json de openai": '{"tool_calls": [{"function": {"name": "listar_sitios"}}]}',
    "solo los argumentos": '```json\n{"municipio": "Guasca"}\n```',
    "código": 'listar_sitios(municipio="Guasca")',
    "código de Gemini": "```tool_code\nprint(default_api.listar_sitios(municipio='Guasca'))\n```",
    "nombre y argumentos": 'consultar_mediciones {"gas": "CH4"}',
    "dentro de una frase": 'Voy a revisar el sitio con `listar_sitios(municipio="Guasca")` y te cuento.',
    "guion escapado": 'listar\\_sitios(municipio="Guasca")',
    "acción": 'Action: listar_sitios\nAction Input: {"municipio": "Guasca"}',
    "la que solo corre tras confirmo": 'guardar_medicion({"valor": 3})',
}
SITIOS = [ToolSpec("listar_sitios", "", {"type": "object", "properties": {"municipio": {"type": "string"}}})]


@pytest.mark.parametrize("caso", ESCRITAS)
def test_una_llamada_escrita_o_vacia_no_es_una_respuesta(caso):
    assert not es_respuesta(dice(ESCRITAS[caso]), SITIOS)


@pytest.mark.parametrize("caso", [c for c in ESCRITAS if c != "solo los argumentos"])  # las del doble no declaran
@pytest.mark.parametrize("fuentes,respaldo", [([], SIN_FUENTES), ([FUENTE], CON_FUENTES)])
def test_la_persona_recibe_el_respaldo_y_nunca_ese_texto(caso, fuentes, respaldo, caplog):
    modelo = Modelo(pedir_otra(), cierre=dice(ESCRITAS[caso]))
    respuesta, _, conversaciones = preguntar(modelo, con(cierre_obligado=True), {"listar_sitios": {"sources": fuentes}})
    assert respuesta["answer"].startswith(respaldo)
    assert conversaciones.turnos[0]["respuesta"] == respuesta["answer"]
    assert "Guasca" not in respuesta["answer"] + caplog.text


def test_tampoco_llega_si_la_escribe_antes_de_la_ultima_vuelta():
    respuesta, _, _ = preguntar(Modelo(dice(ESCRITAS["código"])), con(cierre_obligado=True))
    assert respuesta["answer"].startswith(SIN_FUENTES)


@pytest.mark.parametrize("texto", [
    "El sitio 105 (Guasca) tiene 12 mediciones de CH4. No encontré datos de CO2.",
    "Según el diccionario de campo, «hervidero» es agua que burbujea (fuente: diccionario-9).",
    "La herramienta de mediciones no trajo datos {ninguno} para ese sitio.",
    "El promedio es 3,2 nmol/m2/s [informe 2, p. 4] y va de <1 a >5.",
    "Name: sitio 105. Function: humedal.",
    varios.hallazgos(fuente='consultar_mediciones(gas="CH4")').text,
    f"```json\n{varios.hallazgos(falta=['CO2']).text}\n```",
])
def test_una_respuesta_de_verdad_si_pasa(texto):
    assert es_respuesta(dice(texto), SITIOS)


# ── después de buscar en los documentos antes de preguntar ─────────────────

HALLADO = {"buscar_documentos": {"resultados": [FUENTE], "sources": [FUENTE]}}
OTRA = ("consultar_mediciones", {"gas": "CH4"})


def buscar(texto):
    return "buscar_documentos", {"texto": texto}


def con_previa(despues=1, **opciones):
    """El general con búsqueda previa; `despues` None es sin límite, como en agentes-union."""
    limite = {} if despues is None else {"busquedas_despues": despues}
    previa = [{"documentos_previos": {"parecido_minimo": 0.8, "max_fragmentos": 4, **limite}}]
    return con(**{"vueltas": 5, "no_repetir_consultas": True, "cierre_obligado": True, **opciones}, antes=previa)


def insistir():
    numeros = iter(range(1000))
    return lambda: pide(buscar(f"con otras palabras {next(numeros)}"))


def ejecutar(modelo, definicion, resultados=HALLADO):
    respuesta, ejecutadas, _ = preguntar(modelo, definicion, resultados, texto="los objetivos")
    return respuesta, [e["argumentos"].get("texto", e["nombre"]) for e in ejecutadas]


@pytest.mark.parametrize("resultados", [HALLADO, {}], ids=["encontró", "no encontró"])
@pytest.mark.parametrize("despues,llamadas", [(None, 5), (0, 2), (1, 3), (2, 4)])
def test_quien_solo_insiste_en_buscar_responde_pronto(despues, llamadas, resultados):
    """Sin el límite se gastaban las cinco vueltas buscando lo mismo con otras palabras."""
    modelo = Modelo(insistir(), cierre=dice("Listo."))
    respuesta, ejecutadas = ejecutar(modelo, con_previa(despues), resultados)
    assert respuesta["answer"] == "Listo." and len(modelo.llamadas) == llamadas
    assert len(ejecutadas) == 1 + (4 if despues is None else despues)
    assert modelo.llamadas[-1]["opciones"] == {"solo_texto": True}
    assert "buscar_documentos" in modelo.llamadas[-1]["herramientas"]


def test_repetir_la_misma_pregunta_tampoco_alarga():
    modelo = Modelo(pide(buscar("los objetivos")), pide(buscar("las metas")), cierre=dice("Listo."))
    respuesta, ejecutadas = ejecutar(modelo, con_previa())
    assert ejecutadas == ["los objetivos", "las metas"]
    assert respuesta["answer"] == "Listo." and len(modelo.llamadas) == 3


@pytest.mark.parametrize("a_la_vez", [{}, {"consultas_a_la_vez": 4}])
def test_de_varias_busquedas_en_una_vuelta_solo_corre_la_primera(a_la_vez):
    modelo = Modelo(pide(buscar("uno"), OTRA, buscar("dos"), buscar("tres")), dice("Listo."))
    _, ejecutadas = ejecutar(modelo, con_previa(**a_la_vez))
    assert sorted(ejecutadas) == ["consultar_mediciones", "los objetivos", "uno"]
    assert [r.get("nota") for r in recibidos(modelo)[-2:]] == [NOTA_SIN_MAS_BUSQUEDAS] * 2
    mensajes = modelo.llamadas[-1]["mensajes"]
    assert [m.tool_call_id for m in mensajes if m.role == "tool"] == [c.id for m in mensajes for c in m.tool_calls]


def test_repetir_una_que_no_se_ejecuto_no_dice_que_ya_tiene_el_resultado():
    modelo = Modelo(pide(buscar("uno"), buscar("dos")), pide(buscar("dos"), OTRA), dice("Listo."))
    ejecutar(modelo, con_previa())
    assert [r.get("nota") for r in recibidos(modelo)][-3:] == [NOTA_SIN_MAS_BUSQUEDAS, NOTA_SIN_MAS_BUSQUEDAS, None]


def test_las_demas_herramientas_no_tienen_ese_limite():
    otras = [("listar_sitios", {"municipio": f"M{n}"}) for n in range(3)]
    modelo = Modelo(pide(buscar("uno"), otras[0]), pide(buscar("dos"), otras[1]), pide(otras[2]), dice("Listo."))
    _, ejecutadas = ejecutar(modelo, con_previa())
    assert ejecutadas == ["los objetivos", "uno", *["listar_sitios"] * 3]
    assert [ll["opciones"] for ll in modelo.llamadas] == [{}] * 4  # pidió algo más: no toca cerrar


def test_si_en_ese_cierre_escribe_una_llamada_sale_el_respaldo():
    modelo = Modelo(insistir(), cierre=dice(ESCRITAS["código"]))
    respuesta, _ = ejecutar(modelo, con_previa(cierre_obligado=False))
    assert respuesta["answer"].startswith(CON_FUENTES) and len(modelo.llamadas) == 3


def test_el_limite_es_de_cada_pregunta():
    modelo = Modelo(pide(buscar("uno")), dice("Listo."), pide(buscar("dos")), dice("Listo."))
    orquestador, herramientas, _ = motor.armar(con_previa(), modelo, HALLADO)
    for _ in range(2):
        orquestador.respond("los objetivos", "ana")
    assert [ll["argumentos"]["texto"] for ll in herramientas.llamadas] == ["los objetivos", "uno", "los objetivos", "dos"]


# ── dentro de los agentes de una mixta ─────────────────────────────────────

def _con_opciones(datos):
    for nombre in varios.SUYAS:
        datos["agentes"][nombre].update(no_repetir_consultas=True, cierre_obligado=True)


def test_en_una_mixta_cada_agente_no_repite_y_cierra_con_sus_hallazgos():
    datos = Modelo(pide(("consultar_mediciones", {"gas": "CH4"})), cierre=varios.hallazgos("CH4: 3 nmol"))
    documentos = Modelo(pide(("buscar_documentos", {"texto": "humedal"})), varios.hallazgos("Un informe"))
    caso = varios.Caso(definicion=varios.definir(cambiar=_con_opciones), datos=datos, documentos=documentos,
                       union=varios.Modelo(dice("Hay metano y un informe.")))
    respuesta = caso.preguntar()
    assert respuesta["answer"].startswith("Hay metano y un informe.") and caso.rastro.fallaron == ()
    assert [ll["opciones"] for ll in datos.llamadas] == [{}, {}, {"solo_texto": True}]
    assert datos.llamadas[-1]["prompt"].endswith(INDICACION_CIERRE) and '{"hallazgos"' in datos.llamadas[-1]["prompt"]
    ejecutadas = [ll["nombre"] for ll in caso.herramientas.llamadas]
    assert ejecutadas.count("consultar_mediciones") == ejecutadas.count("buscar_documentos") == 1
    assert "CH4: 3 nmol" in json.dumps(caso.recibio_la_union(), ensure_ascii=False)


def test_en_una_mixta_una_llamada_escrita_no_llega_a_la_union():
    datos = Modelo(pide(("consultar_mediciones", {"gas": "CH4"})), cierre=dice(ESCRITAS["código"]))
    documentos = Modelo(varios.hallazgos("Un informe"))
    caso = varios.Caso(definicion=varios.definir(cambiar=_con_opciones), datos=datos, documentos=documentos,
                       union=varios.Modelo(dice("Hay un informe.")))
    respuesta = caso.preguntar()
    assert "no pude consultar los sitios y las mediciones" in respuesta["answer"]
    assert "listar_sitios" not in json.dumps(caso.recibio_la_union()) + respuesta["answer"]
    assert caso.rastro.fallaron == ("datos",)


# ── la opción llega a cada proveedor ───────────────────────────────────────

MENSAJES = [Message(role="user", text="hola"),
            Message(role="assistant", tool_calls=[ToolCall("listar_sitios", {}, "c1")]),
            Message(role="tool", tool_call_id="c1", tool_name="listar_sitios", tool_result={"total": 1})]
DE_OPENAI = {"id": "x", "object": "chat.completion", "created": 1, "model": "m", "choices": [
    {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "listo"}}]}
DE_ANTHROPIC = {"id": "x", "type": "message", "role": "assistant", "model": "m", "stop_reason": "end_turn",
                "stop_sequence": None, "content": [{"type": "text", "text": "listo"}],
                "usage": {"input_tokens": 1, "output_tokens": 1}}


@pytest.fixture
def enviado(monkeypatch):
    """El cuerpo de cada petición que saldría hacia un proveedor."""
    cuerpos = []
    for nombre in ("groq", "cerebras", "gemini", "anthropic"):
        monkeypatch.setattr(settings, f"{nombre}_api_key", "clave-falsa")

    def send(self, peticion, **_):
        cuerpos.append(json.loads(peticion.content))
        return httpx.Response(200, json=DE_ANTHROPIC if "anthropic" in str(peticion.url) else DE_OPENAI,
                              request=peticion)

    def post(url, json, timeout):
        cuerpos.append(json)
        respuesta = requests.Response()
        respuesta.status_code, respuesta._content = 200, b'{"message": {"content": "listo"}}'
        return respuesta

    monkeypatch.setattr(httpx.Client, "send", send)
    monkeypatch.setattr(requests, "post", post)
    return cuerpos


@pytest.mark.parametrize("clase,hoy,cierre", [
    (GroqProvider, "auto", "none"), (CerebrasProvider, "auto", "none"), (GeminiProvider, "auto", "none"),
    (AnthropicProvider, None, {"type": "none"}),
    (OllamaProvider, None, None),  # su API no lo admite: la petición no cambia
])
def test_cada_proveedor_prohibe_las_herramientas_sin_dejar_de_declararlas(enviado, clase, hoy, cierre):
    assert clase().converse(MENSAJES, SITIOS, "s").text == "listo"
    assert clase().converse(MENSAJES, SITIOS, "s", solo_texto=True).text == "listo"
    normal, ultimo = enviado
    assert normal.get("tool_choice") == hoy and ultimo.get("tool_choice") == cierre
    assert len(ultimo["tools"]) == 1
    assert {k: v for k, v in normal.items() if k != "tool_choice"} == {
        k: v for k, v in ultimo.items() if k != "tool_choice"}


@pytest.mark.parametrize("clase", [GroqProvider, AnthropicProvider])
def test_sin_herramientas_no_se_envia_tool_choice(enviado, clase):
    clase().converse(MENSAJES[:1], [], "s", solo_texto=True)
    assert "tool_choice" not in enviado[0] and "tools" not in enviado[0]


class Agotado(LLMProvider):
    def converse(self, messages, tools, system=None, solo_texto=False):
        raise ProveedorNoDisponible("groq: HTTP 429", 1)


class Repo:
    def __init__(self):
        self.filas = []

    def registrar(self, fila):
        self.filas.append(fila)


@pytest.mark.parametrize("opciones,esperado", [({}, "auto"), ({"solo_texto": True}, "none")])
def test_la_opcion_atraviesa_el_registro_la_evaluacion_y_el_respaldo(enviado, opciones, esperado):
    """Como se arman de verdad: agente de la evaluación → medidor → registro → respaldo → proveedor."""
    cadena, repo = FailoverProvider([Agotado(), CerebrasProvider()]), Repo()
    medido = LLMMedido(LLMConConsumo(cadena, "orquestador", repo, "evaluacion"))
    observar_rechazos(cadena, medido)
    for llm in (LLMDeParte(medido, "agente:general"),
                LLMDeParte(medido.canal(cadena, "cerebras", "m"), "agente:datos")):
        assert llm.converse(MENSAJES, SITIOS, "s", **opciones).text == "listo"
    assert [c["tool_choice"] for c in enviado] == [esperado, esperado]
    assert len(repo.filas) == 1 and len(medido.tomar()) == 2


# ── un JSON de argumentos suelto no llega a la persona: el resto de la respuesta sí ────

ARGS = '{"gas": "CH4"}'
RESTO = "El sitio 105 tiene 12 mediciones de CH4."
CONSULTAR = [ToolSpec("consultar_mediciones", "", {"type": "object", "properties": {"gas": {"type": "string"}}})]


@pytest.fixture
def con_argumentos(monkeypatch):
    """Las herramientas del doble, pero con sus parámetros: sin ellos no se reconoce un JSON de argumentos."""
    def list_tools(self):
        return [ToolSpec(n, f"Herramienta {n}", {"type": "object", "properties": (
            {"gas": {"type": "string"}} if n == "consultar_mediciones" else {})}) for n in car.CATALOGO]
    monkeypatch.setattr(car._Herramientas, "list_tools", list_tools)


@pytest.mark.parametrize("texto,esperado", [
    (f"{ARGS}\n{RESTO}", RESTO),
    (f"{RESTO}\n{ARGS}", RESTO),
    (f"El sitio 105\n{ARGS}\ntiene 12 mediciones de CH4.", "El sitio 105\n\ntiene 12 mediciones de CH4."),
    (f"El sitio 105\n```json\n{ARGS}\n```\ntiene 12 mediciones de CH4.",
     "El sitio 105\ntiene 12 mediciones de CH4."),
    (f"```json\n{ARGS}\n```\n{RESTO}", RESTO),
    (f"{RESTO}\n\n```json\n{ARGS}\n```", RESTO),
])
def test_un_json_de_argumentos_no_llega_y_el_resto_se_conserva(texto, esperado):
    assert quitar_argumentos(texto, CONSULTAR) == esperado


@pytest.mark.parametrize("texto", [
    "{" * 32000, "{}" * 16000, "a {" * 10000, "{\n" * 16000, '{"gas":\n' * 4000, "\n" * 16000 + "{x}\n" * 4000,
], ids=["llaves", "vacios", "frase", "lineas", "anidadas", "saltos"])
def test_un_texto_largo_con_llaves_se_revisa_pronto(texto):
    antes = time.perf_counter()
    assert quitar_argumentos(texto, CONSULTAR) is texto
    assert time.perf_counter() - antes < 0.2


def test_en_la_respuesta_entregada_el_json_sale_y_el_resto_queda(con_argumentos):
    respuesta, _, _ = preguntar(Modelo(dice(f"{ARGS}\n{RESTO}")), con())
    assert respuesta["answer"] == RESTO


@pytest.mark.parametrize("texto", [
    'Tu dato va como {"gas": "CH4"} en la consulta.',              # en medio de una frase: un ejemplo
    '```json\n{"dato": 1, "unidad": "nmol"}\n```',                 # claves que no son de ninguna herramienta
    '{"gas": "CH4", "otro": 2}\nlo demás',                         # una clave que no es de la herramienta
    'Ojo con las llaves {} y las comillas "CH4".',
    '{}\nRespuesta normal.',
    'Nombre: "Guasca", municipio: {nivel: 2}.',
    'El sitio 105 tiene datos. Pide {"gas": "CH4"}',          # al final de una frase, sin nada después
    'Pide {"gas": "CH4"}\nlo demás',                          # al final de una frase, con líneas después
    'Mira la consulta:\nUsa {"gas": "CH4"}\nlisto',           # al final de una línea con texto antes
    'Respuesta: {"gas": "CH4"}',
])
def test_una_respuesta_normal_con_llaves_o_comillas_no_cambia(texto, con_argumentos):
    assert quitar_argumentos(texto, CONSULTAR) is texto
    respuesta, _, _ = preguntar(Modelo(dice(texto)), con())
    assert respuesta["answer"] == texto


def test_si_solo_habia_json_sale_el_aviso_de_hoy(con_argumentos):
    respuesta, _, conversaciones = preguntar(Modelo(dice(f"```json\n{ARGS}\n```")), con(cierre_obligado=True))
    assert respuesta["answer"].startswith(SIN_FUENTES)
    assert ARGS not in respuesta["answer"]
    assert conversaciones.turnos[0]["respuesta"] == respuesta["answer"]


def test_si_solo_habia_json_y_no_es_cierre_sale_el_aviso_de_hoy(con_argumentos):
    respuesta, _, _ = preguntar(Modelo(dice(ARGS)), con(), {})
    assert respuesta["answer"].startswith(SIN_FUENTES)
    assert ARGS not in respuesta["answer"]
