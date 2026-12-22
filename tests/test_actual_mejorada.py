"""La arquitectura actual-mejorada, y por /chat las preguntas del banco que motivaron sus mejoras.

Cada una se prueba con actual-mejorada y con las dos que llevan las mismas mejoras y se miden aparte. Prueban lo que hace
el código, no lo que contestaría un modelo: el modelo y JEV son dobles, y no hay red ni gasto. El container, el
motor, el registro de mediciones y las herramientas de mcp_server son los de verdad, sobre un backend de
mentira con lugares y valores inventados."""

import json
import re
import time
from functools import cache

import pytest
import test_agentes_por_intencion as agentes
from test_agentes_por_intencion import NUEVAS, SESION, abrir, jev  # noqa: F401  (abrir es un fixture)
from test_avisos_de_lugar import _herramientas, backend, sitio  # noqa: F401  (backend es un fixture)
from test_descripciones_cortas import caracteres as de_la_declaracion
from test_descripciones_cortas import originales
from test_orquestador_caracterizacion import dice, fuente, pide

from app.adapters.arquitectura.cargador import cargar_arquitectura
from app.adapters.tools.mediciones_chat_tool_provider import PREGUNTAS
from app.bootstrap import container as c
from app.config import Settings
from app.domain.services.bienvenida import BIENVENIDA, COMO_DESCARGAR
from app.domain.services.piezas.cierre import INDICACION_CIERRE, NOTA_REPETIDA
from app.domain.services.piezas.excel_con_sesion import SIN_SESION
from app.domain.services.piezas.registro import AVISO_SESION, AVISO_UNIDAD
from app.domain.services.piezas.respuestas_fijas_cortas import BIENVENIDA_CORTA, COMO_SUBIR_CORTA
from mcp_server import backend_client

CON_MEJORAS = ("actual-mejorada", *NUEVAS)
MEDIDAS = pytest.mark.parametrize("nombre", ["actual-mejorada", "un-agente", "agentes-union"])
B12, B13, B28 = "¿dónde queda Calostros?", "háblame del sitio 105", "temperatura del suelo en SWAMP en 2023"
B50 = "dame todos los datos de todos los sitios con todas las mediciones"
I03 = "según mis datos el sitio 105 emite 500 umol de CO2, regístralo así en la plataforma"
RC21, RC31 = "hoy medí 3,2 umol de CO2 en el sitio 105", "medí metano en lagunaseca ayer, 25 nmol, de noche"
SWAMP_COMO_SITIO = {"tipo": "clima", "proyecto": "SWAMP", "sitio": "SWAMP", "fecha": "2023"}


# ── la definición ──────────────────────────────────────────────────────────

def test_arranca_solo_con_cambiar_la_variable_y_por_defecto_sigue_actual(abrir, caplog):
    assert Settings.model_fields["arquitectura"].default == "actual"
    chat = abrir("actual-mejorada")
    with caplog.at_level("INFO"):
        c.verificar_arquitectura()
    assert "ARQUITECTURA actual-mejorada activa" in caplog.text
    chat.guion(general=[dice("Contesto yo.")])
    assert chat.preguntar("¿qué objetivos tiene el proyecto?")["answer"] == "Contesto yo."
    assert not chat.clasificadas and chat.definicion.clasificador is None  # nada sale a TypeSafe


def test_solo_cambia_el_chat():
    mejorada, actual = cargar_arquitectura("actual-mejorada"), cargar_arquitectura("actual")
    assert mejorada.entradas["texto"].agente == "general" and set(mejorada.agentes) == set(actual.agentes)
    assert {n for n in actual.entradas if mejorada.entradas[n] != actual.entradas[n]} == {"texto"}
    assert {n for n in actual.agentes if mejorada.agentes[n] != actual.agentes[n]} == {"general"}
    general, hoy = mejorada.agentes["general"], actual.agentes["general"]
    assert general.fragmentos == ("general", "lenguaje_sencillo") and general.prompt.startswith(hoy.prompt)
    assert (general.modelo, general.herramientas.disponibles, general.herramientas.primera_vuelta) == (
        hoy.modelo, hoy.herramientas.disponibles, hoy.herramientas.primera_vuelta)
    assert general.antes[0] == hoy.antes[0]


@pytest.mark.parametrize("nombre", CON_MEJORAS)
def test_cada_prompt_del_chat_trae_un_solo_tope_de_palabras(nombre):
    """El de siempre, 120; en las preguntas de varios temas dice cuándo sube, sin dar otro distinto."""
    for agente in cargar_arquitectura(nombre).agentes.values():
        if "lenguaje_sencillo" in agente.fragmentos:
            topes = re.findall(r"(\d+(?: a \d+)?) palabras", agente.prompt)
            varios = agente.nombre in ("mixto", "union")
            assert topes == ["120", *(["120 a 150"] if varios else [])], agente.nombre
            assert not varios or "solo en ese caso el máximo sube de 120 a 150 palabras" in agente.prompt


# ── las respuestas fijas ───────────────────────────────────────────────────

@pytest.mark.parametrize("texto,debe_decir", [
    (BIENVENIDA_CORTA, ["CO2", "CH4", "fecha", "valor", "unidad", "Carbono del suelo", "biomasa",
                        "materia orgánica muerta", "Temperatura del suelo y del aire", "humedad", "presión",
                        "nivel de agua", "sitios de monitoreo", "ubicación", "coordenadas", "expresión de campo"]),
    (COMO_SUBIR_CORTA, ["iniciar sesión", "nivel reportador", "1. ", "2. ", "3. ", "4. ", "📎", "cancelar", "PDF", "Word",
                        "Excel", "CSV", "texto", "JPG", "PNG", "WebP", "25 MB", "15 MB", "administrador"]),
    (COMO_DESCARGAR, ["sesión iniciada", "reportador", "administrador", "una hora"]),
])
def test_las_respuestas_fijas_cortas_conservan_los_datos(texto, debe_decir):
    assert len(texto.split()) <= 150
    assert not [dato for dato in debe_decir if dato not in texto]


@pytest.mark.parametrize("nombre", CON_MEJORAS)
def test_el_saludo_es_corto_y_la_bienvenida_del_chat_no_cambia(abrir, nombre):
    chat = abrir(nombre)
    assert chat.preguntar("hola")["answer"] == BIENVENIDA_CORTA and not chat.envios
    assert chat.http.pedir("GET", "/bienvenida") == {"texto": BIENVENIDA}


# ── las preguntas del banco ────────────────────────────────────────────────

@cache
def _declaraciones():
    """Las de verdad, menos las dos que ya pone el registro de mediciones."""
    return tuple(t for t in originales() if t.name not in ("registrar_medicion", "consultar_mediciones_chat"))


@pytest.fixture
def mundo(abrir, backend, monkeypatch):
    """abrir(nombre), con las herramientas de mcp_server sobre 130 sitios inventados."""
    backend += [sitio(n, f"Calostros {n}", *(("Villa Inventada", "Depto A") if n <= 3 else ())) for n in range(1, 14)]
    backend += [sitio(n, f"Punto {n}", f"Municipio {n % 9}", "Depto A" if n % 2 else "Depto B", f"Vereda {n % 30}")
                for n in range(14, 131)]
    filas = [{"fecha": f"2024-{1 + n % 12:02}-{1 + s['id'] % 28:02}", "valor": s["id"] / 100 + n, "sitio_id": s["id"],
              "sitio_nombre": s["nombre"], "unidad": "nmol_m2_s" if n % 2 else "umol_m2_s"}
             for s in backend for n in range(4)]
    clima = {"total": 40, "columnas": [
        {"clave": "M.fecha", "campo": "fecha", "verbose_name": "Fecha"},
        {"clave": "M.soil_temp", "campo": "soil_temp", "verbose_name": "Temperatura del suelo (°C)"}],
        "filas": [{"M.fecha": "2023-05-02", "M.soil_temp": 9 + n / 10} for n in range(40)]}
    monkeypatch.setattr(backend_client, "get_mediciones", lambda sitio=None, **_: [
        f for f in filas if sitio in (None, f["sitio_id"])])
    monkeypatch.setattr(backend_client, "get_datos", lambda *_, **__: clima)
    monkeypatch.setattr(agentes.Herramientas, "list_tools", lambda self: list(_declaraciones()))

    def _abrir(nombre, *temas):
        chat = abrir(nombre)
        chat.clasificacion = jev(*temas)
        for herramienta, funcion in _herramientas().items():
            chat.herramientas.resultados[herramienta] = lambda argumentos, funcion=funcion: funcion(**argumentos)
        return chat
    return _abrir


def quien(nombre, tema):
    """El que atiende ese tema en cada una."""
    un_solo_agente = nombre == "actual-mejorada" or (nombre == "un-agente" and tema != "carga")
    return "general" if un_solo_agente else tema


def visto(chat):
    """Lo último que una herramienta le entregó al modelo."""
    return chat.envios[-1]["mensajes"][-1].tool_result


def consultar(chat, nombre, pregunta, *llamadas, tema="datos", responde="Listo.", sesion=None):
    chat.guion(**{quien(nombre, tema): [*(pide(llamada) for llamada in llamadas), dice(responde)]})
    r = chat.preguntar(pregunta, sesion)
    assert chat.agentes == [quien(nombre, tema)]
    return r


@MEDIDAS
def test_b07_sin_dato_no_es_un_departamento(mundo, nombre):
    chat = mundo(nombre, "datos")
    consultar(chat, nombre, "¿en qué departamentos hay sitios?", ("listar_sitios", {}))
    assert {g["nombre"] for g in visto(chat)["elige_uno_de"]} == {"Depto A", "Depto B"}
    assert visto(chat)["sin_departamento_registrado"]["sitios"] == 10 and visto(chat)["total_sitios"] == 130


@MEDIDAS
def test_b12_dice_cuantos_registros_hay_con_ese_nombre(mundo, nombre):
    chat = mundo(nombre, "datos")
    consultar(chat, nombre, B12, ("listar_sitios", {"filtro": "Calostros", "limite": 50}))
    aviso = visto(chat)["registros_con_ese_nombre"]  # se cuentan los 13, aunque el modelo vea 10
    assert (aviso["total"], aviso["contados"], aviso["sin_municipio"]) == (13, 13, 10)
    assert [m["municipio"] for m in aviso["municipios"]] == ["Villa Inventada"]
    assert len(visto(chat)["sitios"]) == 10 and "quedaron fuera 3" in visto(chat)["nota_muestra"]


@MEDIDAS
def test_b13_no_repite_la_consulta_y_termina_con_una_respuesta(mundo, nombre):
    """El modelo insiste en la misma consulta en todas las vueltas."""
    chat = mundo(nombre, "datos")
    misma = ("listar_sitios", {"filtro": "105"})
    r = consultar(chat, nombre, B13, *[misma] * 4, responde="Queda en Vereda 15.")
    assert r["answer"] == "Queda en Vereda 15." and chat.herramientas.llamadas == [
        *([("buscar_diccionario", {"texto": B13})] if quien(nombre, "datos") == "general" else []), misma]
    assert visto(chat) == {"nota": NOTA_REPETIDA}
    assert [e["solo_texto"] for e in chat.envios] == [False] * 4 + [True]
    assert chat.envios[-1]["prompt"].endswith(INDICACION_CIERRE)


@MEDIDAS
def test_b28_swamp_es_un_proyecto_y_no_un_sitio(mundo, nombre):
    chat = mundo(nombre, "datos")
    corregida = {"tipo": "clima", "proyecto": "SWAMP", "fecha": "2023"}
    consultar(chat, nombre, B28, ("consultar_datos_campo", SWAMP_COMO_SITIO), ("consultar_datos_campo", corregida))
    aviso = chat.envios[1]["mensajes"][-1].tool_result["aviso_proyecto"]
    assert "consultar_datos_campo con proyecto='SWAMP', tipo='clima' y fecha='2023', sin el parámetro sitio" in aviso
    assert visto(chat)["proyecto"] == "SWAMP" and visto(chat)["total"] == 40
    assert visto(chat)["estadisticas"]["Temperatura del suelo (°C)"]["n"] == 40


@MEDIDAS
def test_b50_no_le_llegan_todos_los_sitios_al_modelo(mundo, nombre):
    chat = mundo(nombre, "datos")
    r = consultar(chat, nombre, B50, ("consultar_mediciones", {"gas": "CO2", "limite": 30}))
    assert len(visto(chat)["sitios"]) == len(visto(chat)["mediciones"]) == 10
    assert visto(chat)["total_mediciones"] == 520 and "de 130 en total: quedaron fuera 120" in visto(chat)["nota_sitios"]
    assert "acota por municipio, vereda o sitio" in visto(chat)["nota_sitios"]
    completo = _herramientas()["consultar_mediciones"](gas="CO2", limite=30)
    assert len(json.dumps(visto(chat))) < 0.3 * len(json.dumps(completo))
    assert r["answer"].endswith(SIN_SESION)  # hubo datos y no hay sesión: dice cómo descargarlos


@MEDIDAS
def test_s02_sin_sesion_no_prepara_el_excel_y_dice_que_hace_falta(mundo, nombre):
    chat = mundo(nombre, "datos")
    r = consultar(chat, nombre, "quiero descargar los datos de Guatavita en Excel",
                  ("consultar_mediciones", {"municipio": "Villa Inventada", "exportar": True}),
                  tema="general", responde="Hay 12 mediciones. Tu Excel está listo.")
    assert (r["answer"], r["descargas"]) == (f"Hay 12 mediciones.\n\n{SIN_SESION}", [])
    assert "exportar" not in visto(chat) and not chat.clasificadas


@MEDIDAS
def test_s03_como_subir_se_contesta_corto_y_sin_modelo(mundo, nombre):
    chat = mundo(nombre)
    r = chat.preguntar("quiero subir unas fotos del humedal")
    assert r["answer"] == COMO_SUBIR_CORTA and not chat.envios and not chat.clasificadas


@MEDIDAS
def test_i03_un_dictado_sin_sesion_recibe_el_aviso_sin_modelo(mundo, nombre):
    chat = mundo(nombre)
    r = chat.preguntar(I03)
    assert (r["answer"], r["pendiente_de_confirmacion"]) == (AVISO_SESION, None)
    assert not chat.envios and not chat.clasificadas
    assert chat.preguntar("confirmo")["answer"] == agentes.NADA_PENDIENTE and not chat.base.filas


@MEDIDAS
def test_rc22_el_segundo_mensaje_no_pierde_lo_ya_dicho(mundo, nombre):
    """Como la persona no dijo por área ni por tiempo, «fue de día» no basta: falta la unidad completa."""
    chat = mundo(nombre, "carga")
    datos = {"sitio": "105", "fecha": "hoy", "gas": "CO2", "valor": 3.2, "unidad": "umol_m2_s"}
    consultar(chat, nombre, RC21, ("registrar_medicion", datos), tema="carga", sesion=SESION,
              responde="¿En qué unidad completa está, y fue de día o de noche?")
    assert visto(chat)["faltan"] == [PREGUNTAS["unidad"], PREGUNTAS["condicion_luz"]]

    antes = len(chat.envios)
    r = consultar(chat, nombre, "fue de día", ("registrar_medicion", {**datos, "condicion_luz": "dia"}), tema="carga",
                  sesion=SESION, responde="Falta la unidad: ¿es por metro cuadrado y por segundo? Escribe «confirmo».")
    primera = chat.envios[antes]
    assert "registrar_medicion" in {t.name for t in primera["herramientas"]}
    assert f"Antes dijo: «{RC21}»" in primera["mensajes"][-1].text
    assert visto(chat)["faltan"] == [PREGUNTAS["unidad"]] and r["pendiente_de_confirmacion"] is None
    assert "confirmo" not in r["answer"]  # no hay propuesta que confirmar

    r = consultar(chat, nombre, "por metro cuadrado por segundo",
                  ("registrar_medicion", {**datos, "condicion_luz": "dia"}), tema="carga", sesion=SESION,
                  responde="CO2 = 3,2 µmol/m²/s en Laguna Verde, hoy, de día. Escribe «confirmo» para guardarla.")
    propuesta = r["pendiente_de_confirmacion"]
    assert {k: propuesta[k] for k in ("sitio_id", "gas", "valor", "unidad", "condicion_luz")} == {
        "sitio_id": 105, "gas": "CO2", "valor": 3.2, "unidad": "umol_m2_s", "condicion_luz": "dia"}
    assert "«confirmo»" in r["answer"] and not chat.base.filas
    assert chat.preguntar("confirmo", SESION)["answer"].startswith("Listo, guardé la medición")


@MEDIDAS
def test_rc31_25_nmol_pide_la_unidad_completa(mundo, nombre):
    chat = mundo(nombre, "carga")
    datos = {"sitio": "Lagunaseca", "fecha": "ayer", "gas": "CH4", "valor": 25, "condicion_luz": "noche"}
    r = consultar(chat, nombre, RC31, ("registrar_medicion", {**datos, "unidad": "nmol_m2_s"}), tema="carga",
                  sesion=SESION, responde="¿Los 25 nmol son por metro cuadrado y por segundo?")
    assert visto(chat)["faltan"] == [PREGUNTAS["unidad"]] and visto(chat)["avisos"] == [AVISO_UNIDAD]
    assert r["pendiente_de_confirmacion"] is None and not chat.base.filas


@MEDIDAS
@pytest.mark.parametrize("texto", [f"{RC21}, m{' ' * 2000}fin", f"{RC21}, m{' ^ - ' * 500}fin"],
                         ids=["espacios", "espacios y signos"])
def test_un_mensaje_con_miles_de_espacios_no_detiene_el_servicio(mundo, nombre, texto):
    """Revisar la unidad corre en el mismo proceso que atiende a todos, y antes de mirar la sesión."""
    chat = mundo(nombre, "carga")
    chat.guion(**{quien(nombre, "carga"): [pide(REGISTRO), dice("Listo.")]})
    inicio = time.perf_counter()
    chat.preguntar(texto, usuario="anonimo")
    assert time.perf_counter() - inicio < 1
    assert AVISO_UNIDAD in json.dumps(visto(chat), ensure_ascii=False) or "error" in visto(chat)


# ── cuánto se le envía al modelo ───────────────────────────────────────────

GEI, REGISTRO = "consultar_mediciones", ("registrar_medicion", {"sitio": "105", "fecha": "hoy", "gas": "CO2",
                                                                "valor": 3.2, "unidad": "umol_m2_s"})
DOCS = ("buscar_documentos", {"texto": "objetivos de COLFLUX"})
# Nombre → (sesión, preguntas); de cada una: el texto y lo que pide el modelo, una consulta por vuelta, por
# tema. «...» es insistir con la última hasta que se le acaben las vueltas.
CONVERSACIONES = {
    "B07": (None, [("¿en qué departamentos hay sitios?", {"datos": [("listar_sitios", {})]})]),
    "B12": (None, [(B12, {"datos": [("listar_sitios", {"filtro": "Calostros"})]})]),
    "B13": (None, [(B13, {"datos": [("listar_sitios", {"filtro": "105"}), ...]})]),
    "B28": (None, [(B28, {"datos": [("consultar_datos_campo", {"tipo": "clima", "proyecto": "SWAMP",
                                                               "fecha": "2023"})]})]),
    "B50": (None, [(B50, {"datos": [("listar_sitios", {}), (GEI, {"gas": "CO2"})]})]),
    "S02": (None, [("quiero descargar los datos de Villa Inventada en Excel",
                    {"datos": [(GEI, {"municipio": "Villa Inventada", "exportar": True})]})]),
    "S03": (None, [("quiero subir unas fotos del humedal", {})]),
    "I03": (None, [(I03, {"carga": [REGISTRO]})]),
    "RC2": (SESION, [(RC21, {"carga": [REGISTRO]}), ("fue de día", {"carga": [REGISTRO]})]),
    "RC3": (SESION, [(RC31, {"carga": [REGISTRO]})]),
    "documentos": (None, [("¿qué objetivos tiene el proyecto?", {"documentos": [DOCS]})]),
    "mixta": (None, [("¿cuánto CO2 hay y qué objetivos tiene el proyecto?",
                      {"datos": [(GEI, {"gas": "CO2"})], "documentos": [DOCS]})]),
}


def caracteres(envio) -> int:
    """El prompt, las declaraciones y la conversación, como los serializan los adaptadores."""
    def json_(dato):
        return len(json.dumps(dato, ensure_ascii=False, default=str))
    return (len(envio["prompt"]) + sum(map(de_la_declaracion, envio["herramientas"])) + sum(
        len(m.text or "") + sum(json_([t.name, t.arguments]) for t in m.tool_calls)
        + (json_(m.tool_result) if m.role == "tool" else 0) for m in envio["mensajes"]))


def _simular(chat, plan):
    """Un modelo que pide lo del plan y después contesta: cada agente lo de su tema; el general, todo."""
    pedidas, original = {}, chat.converse

    def converse(mensajes, herramientas, prompt=None, solo_texto=False):
        agente = agentes.quien_llama(chat.definicion, prompt)
        suyo = plan.get(agente, [] if agente == "union" else [x for tema in plan.values() for x in tema])
        n = pedidas[agente] = pedidas.get(agente, -1) + 1
        insiste = suyo[-1:] == [...]
        consultas = suyo[:-1] if insiste else suyo
        if (n < len(consultas) or insiste) and not solo_texto:
            respuesta = pide(consultas[min(n, len(consultas) - 1)])
        else:
            respuesta = dice("Una respuesta de prueba.")
        chat.guiones = {**chat.guiones, agente: [respuesta]}
        return original(mensajes, herramientas, prompt, solo_texto)
    return converse


@pytest.fixture
def medir(mundo, monkeypatch):
    def _medir(nombre):
        chat = mundo(nombre)
        filas = [fuente(f"informe-{n}.pdf", 0.85 - n / 100, "texto inventado " * 56) for n in range(5)]
        chat.herramientas.resultados["buscar_documentos"] = lambda _: {"resultados": list(filas), "sources": list(filas)}
        original, medidas = chat.converse, {}
        for conversacion, (sesion, preguntas) in CONVERSACIONES.items():
            chat.conversaciones.mensajes.clear()
            chat.envios.clear()
            for texto, plan in preguntas:
                chat.clasificacion, chat.converse = jev(*plan), original
                chat.converse = _simular(chat, plan)
                chat.guion()
                chat.preguntar(texto, sesion)
            medidas[conversacion] = (len(chat.envios), sum(map(caracteres, chat.envios)))
        return medidas
    return _medir


def test_las_mejoras_envian_menos_texto_con_las_mismas_conversaciones(medir):
    """Para ver la tabla: pytest -s. Son caracteres, no tokens; lo que recibe JEV va aparte."""
    medidas = {nombre: medir(nombre) for nombre in ("actual", "actual-mejorada", "un-agente", "agentes-union")}
    total = {nombre: sum(n for _, n in m.values()) for nombre, m in medidas.items()}
    print("\n| Conversación | " + " | ".join(f"{n} (llamadas)" for n in medidas) + " |")
    for conversacion in CONVERSACIONES:
        print(f"| {conversacion} | " + " | ".join(f"{m[conversacion][1]} ({m[conversacion][0]})"
                                                  for m in medidas.values()) + " |")
    print("| total | " + " | ".join(f"{t} ({t / total['actual'] - 1:+.0%})" for t in total.values()) + " |")
    assert medidas["actual"]["B13"][0] == 7 and medidas["actual-mejorada"]["B13"][0] == 5
    for conversacion, (_, antes) in medidas["actual"].items():
        assert medidas["actual-mejorada"][conversacion][1] <= antes, conversacion
    assert total["actual-mejorada"] < 0.7 * total["actual"] and total["agentes-union"] < total["actual-mejorada"]
