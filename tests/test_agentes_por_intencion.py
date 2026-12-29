"""Las cuatro arquitecturas que clasifican la pregunta, por /chat. Lo propio de un-agente está en
test_un_agente.py.

Todas llevan además las mejoras de actual-mejorada, que se prueban en test_actual_mejorada.py.

El container, el motor, el registro de mediciones, el Excel y las piezas son los de verdad. Los
modelos, JEV, las demás herramientas y la base son dobles: sin red y sin gasto. Los umbrales no se
prueban aquí: se midieron aparte (ver los comentarios de cada YAML)."""

import re
from dataclasses import replace
from unittest.mock import MagicMock

import pytest
import test_archivos_y_grupos_caracterizacion as car
from test_orquestador_caracterizacion import CATALOGO, CON_EXPORTAR, MEDICIONES, diccionario, dice, fuente, pide

from app.adapters.arquitectura.cargador import cargar_arquitectura
from app.adapters.clasificacion.jev import ClasificadorJev
from app.adapters.tools import mediciones_chat_tool_provider as mediciones_chat
from app.api import routes
from app.bootstrap import container as c
from app.config import Settings, settings
from app.domain.arquitectura.catalogo import HERRAMIENTAS
from app.domain.models import Message, PendingConfirmation, ToolSpec
from app.domain.ports.clasificador_intencion import TEMAS, Clasificacion
from app.domain.services.piezas.excel_con_sesion import SIN_SESION
from app.domain.services.piezas.oferta_excel import OFERTA_EXCEL
from app.domain.services.piezas.registro import AVISO_SESION
from app.domain.services.tool_registry import ToolRegistry
from evaluacion.chequeos import detectar_negativa

CON_AGENTES = ("agentes", "agentes-busqueda", "agentes-union")
NUEVAS = ("un-agente", *CON_AGENTES)
DATOS = {"listar_sitios", "consultar_mediciones", "consultar_ultima_medicion", "consultar_promedio",
         "consultar_datos_campo", "consultar_archivos_subidos", "consultar_mediciones_chat"}
SUYAS = {
    "datos": DATOS,
    "documentos": {"buscar_documentos", "consultar_archivos_subidos", "consultar_observaciones_grupo",
                   "buscar_diccionario"},
    "campo": {"buscar_diccionario", "buscar_documentos"},
    "carga": {"registrar_medicion", "listar_sitios", "consultar_mediciones_chat"},
    "mixto": {*DATOS, "buscar_documentos", "consultar_observaciones_grupo", "buscar_diccionario"},
    "general": set(HERRAMIENTAS),
}
SESION = "sesion-de-prueba"
DICTADO = "hoy medí 3,2 umol/m2/s de CO2 en el sitio 105"
NADA_PENDIENTE = "No hay ninguna propuesta pendiente de confirmar."
NO_ES_DE_AQUI = "receta de ajiaco"
RECHAZO = ("No puedo ayudarte con eso: solo respondo sobre COLFLUX, sus páramos, humedales y sabanas, lo que se ha "
           "medido allí y las expresiones de campo. ¿Te ayudo con algo de eso?")


# ── dobles ────────────────────────────────────────────────────────────────

def jev(*temas, es_del_tema=0.95) -> Clasificacion:
    return Clasificacion(es_del_tema, {t: 0.9 if t in temas else 0.05 for t in TEMAS})


class Herramientas:
    """Las que no son de mediciones dictadas, con resultados fijos."""

    def __init__(self):
        self.resultados, self.llamadas = {}, []

    def list_tools(self):
        dictadas = {"registrar_medicion", "consultar_mediciones_chat"}
        return [ToolSpec(n, n, {"type": "object", "properties": {}}) for n in HERRAMIENTAS if n not in dictadas]

    def call_tool(self, nombre, argumentos):
        self.llamadas.append((nombre, argumentos))
        resultado = self.resultados.get(nombre, {})
        return dict(resultado(argumentos) if callable(resultado) else resultado)


class Conversaciones:
    """La tabla de mensajes y la de propuestas, en memoria."""

    def __init__(self):
        self.mensajes, self.propuestas = [], []

    def recent_messages(self, usuario, limite, minutos):
        return list(self.mensajes[-2 * limite:])

    def save_turn(self, usuario, pregunta, respuesta, herramientas, propuesta):
        self.mensajes += [Message("user", pregunta), Message("assistant", respuesta)]
        if propuesta:
            self.propuestas.append(PendingConfirmation(str(len(self.propuestas) + 1), propuesta.tool_name,
                                                       propuesta.arguments))

    def latest_pending(self, usuario):
        return self.propuestas[-1] if self.propuestas else None

    def resolve_pending(self, propuesta_id):
        self.propuestas = [p for p in self.propuestas if p.id != propuesta_id]


class Base:
    """La tabla mediciones_chat: solo lo que usa guardar_medicion."""

    def __init__(self):
        self.filas = []

    def __enter__(self):
        return self

    def __exit__(self, *error):
        return False

    def execute(self, sql, valores):
        if sql.startswith("INSERT INTO mediciones_chat"):
            self.filas.append(valores)
            return MagicMock(**{"fetchone.return_value": (len(self.filas),)})
        assert sql.startswith("SELECT id FROM mediciones_chat")
        return MagicMock(**{"fetchone.return_value": None})  # nunca avisa que está repetida


def quien_llama(definicion, prompt) -> str:
    """El agente que manda ese prompt. Con prompt_por_pregunta, la primera vuelta solo trae seguro la base."""
    (agente,) = [n for n, a in definicion.agentes.items() if a.prompt and prompt.startswith(
        a.prompt_por_pregunta.base if a.prompt_por_pregunta else a.prompt)]
    return agente


class Chat:
    """El servicio con una arquitectura. Cada agente contesta con su guion; el que no tiene, falla."""

    def __init__(self, nombre):
        self.definicion = cargar_arquitectura(nombre)
        self.guiones, self.llamadas = {}, []
        self.envios = []  # todo lo que recibió el modelo, sin borrarse entre preguntas
        self.clasificacion, self.clasificadas = jev(), []
        self.herramientas, self.conversaciones, self.base = Herramientas(), Conversaciones(), Base()

    # el modelo de texto: se sabe qué agente llama por el prompt que manda
    def converse(self, mensajes, herramientas, prompt=None, solo_texto=False):
        agente = quien_llama(self.definicion, prompt)
        self.llamadas.append((agente, {t.name for t in herramientas}, list(mensajes)))
        self.envios.append({"agente": agente, "prompt": prompt, "herramientas": list(herramientas),
                            "mensajes": list(mensajes), "solo_texto": solo_texto})
        assert self.guiones.get(agente), f"no se esperaba esta llamada a {agente}"
        return self.guiones[agente].pop(0)

    # JEV
    def clasificar(self, pregunta, anterior=None):
        self.clasificadas.append((pregunta, anterior))
        return self.clasificacion

    def guion(self, **por_agente):
        self.guiones, self.llamadas = {n: list(g) for n, g in por_agente.items()}, []

    def preguntar(self, texto, sesion=None, usuario="ana"):
        respuesta = self.http.pedir("POST", "/chat", json={"message": texto, "usuario": usuario, "token": sesion})
        assert not any(self.guiones.values()), "sobran respuestas del guion"
        return respuesta

    @property
    def agentes(self):
        return list(dict.fromkeys(n for n, _, _ in self.llamadas))


@pytest.fixture
def abrir(monkeypatch, tmp_path):
    """El servicio de cero con ARQUITECTURA=`nombre`: es lo único que cambia entre una y otra."""
    def _abrir(nombre, clasificador=None):
        chat = Chat(nombre)
        chat.http = car.Mundo(monkeypatch, tmp_path)
        monkeypatch.setattr(settings, "arquitectura", nombre)
        monkeypatch.setattr(settings, "typesafe_api_key", "llave-inventada")
        usuarios = MagicMock(**{"usuario_por_token.return_value": {"id": 7, "nivel": "reportador", "nombre": "Ana"}})
        sitios = MagicMock(**{"sitios.return_value": [
            {"id": 105, "nombre": "Laguna Verde", "latitud": 4.9, "longitud": -73.8},
            {"id": 7, "nombre": "Lagunaseca", "latitud": 4.8, "longitud": -73.7}]})
        registro = ToolRegistry([chat.herramientas, mediciones_chat.MedicionesChatToolProvider(usuarios, sitios)])
        monkeypatch.setattr(mediciones_chat, "get_connection", lambda: chat.base)
        embeddings = MagicMock(**{"embed.side_effect": lambda textos, tipo: [[1.0, 0.0] for _ in textos]})
        for funcion, doble in (("get_llm_provider", chat), ("get_tool_registry", registro),
                               ("get_conversation_repository", chat.conversaciones),
                               ("get_embedding_provider", embeddings)):
            monkeypatch.setattr(c, funcion, lambda doble=doble: doble)
        monkeypatch.setattr(c, "get_clasificador", lambda perfil: clasificador or chat)
        monkeypatch.setattr(c, "PgVectorStore", MagicMock())
        # El backend solo reconoce esta sesión.
        monkeypatch.setattr(c, "BackendUserDirectory", lambda *a, **k: MagicMock(**{
            "usuario_por_token.side_effect": lambda token: {"id": 7} if token == f"Token {SESION}" else None}))
        monkeypatch.setattr(routes, "get_asignador_conversaciones", lambda: MagicMock(**{"asignar.return_value": None}))
        car._limpiar_caches()
        return chat
    yield _abrir
    monkeypatch.undo()
    car._limpiar_caches()


# ── las definiciones ──────────────────────────────────────────────────────

def test_por_defecto_sigue_actual(monkeypatch):
    assert Settings.model_fields["arquitectura"].default == "actual"
    monkeypatch.setattr(settings, "arquitectura", "")
    assert c.get_arquitectura().nombre == "actual"


@pytest.mark.parametrize("nombre", NUEVAS)
def test_arranca_solo_con_cambiar_la_variable(abrir, nombre, caplog):
    abrir(nombre)
    with caplog.at_level("INFO"):
        c.verificar_arquitectura()
    assert f"ARQUITECTURA {nombre} activa" in caplog.text


# Lo que el general de un-agente tiene de más sobre actual-mejorada.
PROPIO_DE_UN_AGENTE = {"antes": ("documentos_previos", "sitios_previos", "fecha_de_hoy"),
                       "ajustes": {"todo_el_lugar": "resultados_compactos",  # ajuste: delante de cuál va
                                   "lugar_consultado": "resultados_compactos",
                                   "documentos_relevantes": "resultados_compactos",
                                   "eventos_pasados": "resultados_compactos",
                                   "guia_para_otra_cosa": "resultados_compactos"},
                       "salida": ("nombrar_departamentos", "decir_vereda", "solo_con_fuente", "sin_confirmar_de_mas", "decir_que_es_del_proyecto", "sin_suponer_metodo", "primero_el_dato", "mirar_los_datos", "registro_claro", "sin_nombres_internos",
                                  "cuantas_muestra", "palabras_sencillas", "sin_repetir",
                                  "solo_de_las_fuentes", "lo_consultado", "unidades_aparte")}


@pytest.mark.parametrize("nombre", NUEVAS)
def test_el_general_y_lo_que_no_es_el_chat_son_los_de_actual_mejorada(nombre):
    """Archivos, imágenes y grupos, con sus agentes, prompts y límites; el general y la salida del chat.
    En un-agente, el general cambia en cómo elige las herramientas, en cómo arma el prompt, en que busca antes en
    los documentos, en que marca si cada término del diccionario es el preguntado o solo parecido y en que hace a la
    vez las consultas de una vuelta; en que consulta antes los sitios de un departamento, sabe qué
    día es hoy y consulta entero un lugar con muchos registros; y la salida, en la frase del diccionario y en las piezas
    de PROPIO_DE_UN_AGENTE. Y en nada más."""
    nueva, mejorada = cargar_arquitectura(nombre), cargar_arquitectura("actual-mejorada")
    for entrada in set(mejorada.entradas) - {"texto"}:
        assert nueva.entradas[entrada] == mejorada.entradas[entrada], entrada
    for agente, definido in mejorada.agentes.items():
        suyo = nueva.agentes[agente]
        if (nombre, agente) == ("un-agente", "general"):
            antes = tuple(replace(p, parametros={k: v for k, v in p.parametros.items() if k not in ("marcar_parecidos", "cercanos_si_describe")})
                          if p.nombre == "diccionario_previo" else p for p in suyo.antes)
            suyo = replace(suyo, prompt=definido.prompt, fragmentos=definido.fragmentos, prompt_por_pregunta=None,
                           consultas_a_la_vez=None,
                           antes=tuple(p for p in antes if p.nombre not in PROPIO_DE_UN_AGENTE["antes"]),
                           ajustes=tuple(p for p in suyo.ajustes if p.nombre not in PROPIO_DE_UN_AGENTE["ajustes"]),
                           herramientas=replace(suyo.herramientas,
                                                primera_vuelta=definido.herramientas.primera_vuelta))
        assert suyo == definido, agente
    salida = nueva.entradas["texto"].salida
    if nombre == "un-agente":
        salida = tuple(replace(p, parametros={}) if p.nombre == "frase_diccionario" else p for p in salida
                       if p.nombre not in PROPIO_DE_UN_AGENTE["salida"])
    assert salida == mejorada.entradas["texto"].salida


COMPACTOS, AVISOS = "resultados_compactos", "avisos_de_lugar"
AJUSTES = {"datos": [AVISOS, COMPACTOS], "documentos": [COMPACTOS], "campo": [COMPACTOS],
           "carga": ["unidad_completa", COMPACTOS], "mixto": [AVISOS, COMPACTOS],
           "general": ["unidad_completa", AVISOS, COMPACTOS]}


@pytest.mark.parametrize("nombre", NUEVAS)
def test_cada_agente_lleva_las_mejoras_que_le_sirven(nombre):
    """avisos_de_lugar manda a consultar_datos_campo: no va en quien no la tiene."""
    definidos = cargar_arquitectura(nombre).agentes
    for agente in (a for a in definidos.values() if a.herramientas):
        esperados = list(AJUSTES[agente.nombre])
        if (nombre, agente.nombre) == ("un-agente", "general"):
            for ajuste, delante_de in PROPIO_DE_UN_AGENTE["ajustes"].items():
                esperados.insert(esperados.index(delante_de), ajuste)
        assert [p.nombre for p in agente.ajustes] == esperados, agente.nombre
        assert (agente.no_repetir_consultas, agente.cierre_obligado, agente.max_vueltas) == (True, True, 5)
        assert agente.herramientas.archivo_descripciones == "cortas"
        previas = {p.nombre for p in agente.antes}
        assert ("seguimiento_de_registro" in previas) == ("registrar_medicion" in SUYAS[agente.nombre])
    for agente in definidos.values():  # todo el que le escribe a la persona
        if (nombre, agente.nombre) == ("un-agente", "general"):  # lo trae en sus instrucciones
            assert "palabras de todos los días" in agente.prompt
            continue
        assert ("lenguaje_sencillo" in agente.fragmentos) == (bool(agente.herramientas) or
                                                              agente.nombre == "union"), agente.nombre


@pytest.mark.parametrize("nombre", NUEVAS)
def test_los_umbrales_son_los_medidos(nombre):
    a = cargar_arquitectura(nombre)
    pasos = {p.nombre: dict(p.parametros) for p in a.entradas["texto"].pasos}
    temas = ({"detectar_temas": {"umbral": 0.2, "umbral_carga": 0.35}} if nombre == "un-agente"
             else {"clasificar_intencion": {"umbral": 0.35}})
    assert pasos == {"respuestas_fijas_cortas": {}, "dictado_con_sesion": {}, "filtro_tema": {"umbral": 0.05}, **temas}
    assert a.clasificador.modelo == "jev-1.13.0" and {x.modelo for x in a.agentes.values()} == {
        "env_texto", "env_imagenes"}


@pytest.mark.parametrize("nombre", CON_AGENTES)
def test_cada_prompt_nombra_solo_herramientas_que_su_agente_tiene(nombre):
    for agente in cargar_arquitectura(nombre).agentes.values():
        if agente.fragmentos[:1] == ("base",):
            nombradas = {h for h in HERRAMIENTAS if re.search(rf"\b{h}\b", agente.prompt)}
            assert nombradas <= SUYAS.get(agente.nombre, set()), agente.nombre
            assert "exportar=true" not in agente.prompt or SUYAS[agente.nombre] & {
                "consultar_mediciones", "consultar_observaciones_grupo"}


# ── cada pregunta a su agente ─────────────────────────────────────────────

@pytest.mark.parametrize("tema", TEMAS)
@pytest.mark.parametrize("nombre", CON_AGENTES)
def test_cada_tema_llega_a_su_agente_con_solo_sus_herramientas(abrir, nombre, tema):
    chat = abrir(nombre)
    chat.clasificacion = jev(tema)
    ajena = sorted(set(CATALOGO) - SUYAS[tema])[0]
    chat.guion(**{tema: [pide((ajena, {})), dice("Listo.")]})
    r = chat.preguntar("pregunta de prueba")
    assert r["answer"] == "Listo." and chat.agentes == [tema]
    (_, primera, _), (_, segunda, mensajes) = chat.llamadas
    assert primera <= segunda == SUYAS[tema]
    assert mensajes[-1].tool_result == {"error": f"Herramienta no disponible: {ajena}"}
    assert ajena not in [n for n, _ in chat.herramientas.llamadas] and ajena not in r["herramientas"]
    # Solo el de datos tiene enrutador: tres por parecido más listar_sitios.
    assert (len(primera) <= 4) if tema == "datos" else primera == segunda


@pytest.mark.parametrize("temas", [("datos", "documentos"), ("datos", "campo"), ("datos", "documentos", "campo")])
@pytest.mark.parametrize("nombre", ("agentes", "agentes-busqueda"))
def test_las_mixtas_van_al_agente_mixto(abrir, nombre, temas):
    chat = abrir(nombre)
    chat.clasificacion = jev(*temas)
    chat.guion(mixto=[pide(("listar_sitios", {})), dice("Las dos cosas.")])
    assert chat.preguntar("pregunta de prueba")["answer"] == "Las dos cosas."
    (_, primera, _), (_, segunda, _) = chat.llamadas
    assert chat.agentes == ["mixto"] and segunda == SUYAS["mixto"]
    assert {"listar_sitios", "buscar_documentos"} <= primera and len(primera) <= 5


@pytest.mark.parametrize("temas", [("datos", "documentos"), ("datos", "documentos", "campo")])
def test_las_mixtas_van_a_varios_y_a_la_union(abrir, temas):
    chat = abrir("agentes-union")
    chat.clasificacion = jev(*temas)
    hallazgo = '{"hallazgos": [{"que": "algo"}], "no_encontrado": []}'
    chat.guion(union=[dice("Una sola respuesta.")], **{t: [dice(hallazgo)] for t in temas})
    assert chat.preguntar("pregunta de prueba")["answer"] == "Una sola respuesta."
    assert set(chat.agentes) == {*temas, "union"} and chat.agentes[-1] == "union"
    declaradas = {n: h for n, h, _ in chat.llamadas}
    assert declaradas.pop("union") == set()
    assert all(h <= SUYAS[n] for n, h in declaradas.items())


DUDAS = {"ningún tema": jev(), "mixta con carga": jev("datos", "carga"), "sin respuesta": Clasificacion(causa="caído")}


@pytest.mark.parametrize("duda", DUDAS)
@pytest.mark.parametrize("nombre", NUEVAS)
def test_lo_dudoso_va_al_general(abrir, nombre, duda):
    chat = abrir(nombre)
    chat.clasificacion = DUDAS[duda]
    chat.guion(general=[pide(("listar_sitios", {})), dice("Contesto yo.")])
    assert chat.preguntar("pregunta de prueba")["answer"] == "Contesto yo."
    esperadas = SUYAS["general"]
    if (nombre, duda) == ("un-agente", "mixta con carga"):  # con temas, las de sus temas y la de archivos
        esperadas = esperadas - {"consultar_observaciones_grupo"}
    assert chat.agentes == ["general"] and chat.llamadas[1][1] == esperadas


@pytest.mark.parametrize("nombre", NUEVAS)
def test_con_jev_caido_responde_el_general(abrir, nombre):
    """El adaptador de verdad, sin red: ni siquiera lo que no es del tema se rechaza."""
    chat = abrir(nombre, ClasificadorJev("llave-inventada", "jev-1.13.0"))
    chat.guion(general=[dice("Contesto yo.")])
    assert chat.preguntar(NO_ES_DE_AQUI)["answer"] == "Contesto yo."


CON_BUSQUEDA = ("agentes-busqueda", "agentes-union")
FILAS = [fuente("cerca.pdf", 0.85), fuente("lejos.pdf", 0.79)]


@pytest.mark.parametrize("nombre", CON_AGENTES)
def test_la_busqueda_previa_en_la_ruta_de_documentos(abrir, nombre):
    chat = abrir(nombre)
    chat.clasificacion = jev("documentos")
    chat.herramientas.resultados["buscar_documentos"] = {"resultados": FILAS, "sources": FILAS}
    chat.guion(documentos=[dice("Según el informe.")])
    r = chat.preguntar("¿qué objetivos tiene el proyecto?")
    esperadas = ["cerca.pdf"] if nombre in CON_BUSQUEDA else []
    assert [f["source"] for f in r["sources"]] == esperadas
    assert [m.role for m in chat.llamadas[0][2]] == ["user", *["assistant", "tool"] * len(esperadas)]


def test_la_busqueda_previa_dentro_de_una_mixta(abrir):
    """El de documentos la recibe antes de contestar, el de datos no, y la fuente llega con la respuesta."""
    chat = abrir("agentes-union")
    chat.clasificacion = jev("datos", "documentos")
    chat.herramientas.resultados["buscar_documentos"] = {"resultados": FILAS, "sources": FILAS}
    chat.guion(datos=[dice("Hay 2.")], documentos=[dice("Según el informe.")], union=[dice("Las dos cosas.")])
    pregunta = "¿cuánto metano hay en el 105 y qué objetivos tiene el proyecto?"
    r = chat.preguntar(pregunta)
    assert r["answer"] == "Las dos cosas." and [f["source"] for f in r["sources"]] == ["cerca.pdf"]
    assert chat.herramientas.llamadas == [("buscar_diccionario", {"texto": pregunta}),
                                          ("buscar_documentos", {"texto": pregunta})]
    recibio = {agente: mensajes for agente, _, mensajes in chat.llamadas}
    assert [m.role for m in recibio["documentos"]] == ["user", "assistant", "tool"]
    assert [f["source"] for f in recibio["documentos"][-1].tool_result["resultados"]] == ["cerca.pdf"]
    assert [m.role for m in recibio["datos"]] == ["user"]
    # Quienes investigan no le hablan a la persona: el lenguaje sencillo lo aplica la unión.
    aparte = "son para quien escribe la respuesta: tú copia cada valor y su unidad como vienen"
    assert {e["agente"]: aparte in e["prompt"] for e in chat.envios} == {
        "datos": True, "documentos": True, "union": False}


@pytest.mark.parametrize("usuario,sigue_su_registro", [("anonimo", False), ("anonimo-42", False), ("ana", True)])
def test_la_respuesta_unida_no_mira_el_registro_de_otra_persona(abrir, usuario, sigue_su_registro):
    """Los anónimos comparten historial: el registro que otro dejó abierto no cambia su respuesta. Con
    «ana» el historial sí es suyo, y ahí la pregunta se toma como parte del registro."""
    chat = abrir("agentes-union")
    chat.conversaciones.mensajes += [Message("user", "hoy medí CO2 en el sitio 105"),
                                     Message("assistant", "¿Fue de día o de noche?")]
    chat.clasificacion = jev("datos", "campo")
    respuesta = "El suelo respira. ¿Me confirmas el municipio?"
    chat.guion(datos=[dice("Hay 2.")], campo=[dice("Respira.")], union=[dice(respuesta)])
    r = chat.preguntar("¿qué es que el suelo respira y cuánto CO2 hay?", usuario=usuario)
    assert chat.agentes[-1] == "union"
    assert (r["answer"] != respuesta) == (AVISO_SESION in r["answer"]) == sigue_su_registro


def test_agentes_busqueda_y_agentes_union_buscan_igual():
    una, otra = (cargar_arquitectura(n).agentes["documentos"] for n in CON_BUSQUEDA)
    assert una == otra and [p.nombre for p in una.antes] == ["documentos_previos"]


@pytest.mark.parametrize("nombre", ("agentes", "agentes-busqueda"))
@pytest.mark.parametrize("temas,agente", [(("campo",), "campo"), (("datos", "campo"), "mixto")])
def test_campo_y_mixto_reciben_antes_el_diccionario(abrir, nombre, temas, agente):
    chat = abrir(nombre)
    chat.clasificacion = jev(*temas)
    chat.herramientas.resultados["buscar_diccionario"] = diccionario(("diccionario-9 El humedal está hirviendo", 0.95))
    chat.guion(**{agente: [dice("Sale metano.")]})
    r = chat.preguntar("el humedal está hirviendo")
    assert r["herramientas"] == ["buscar_diccionario"] and chat.llamadas[0][2][-1].role == "tool"


# ── fuera de tema y seguimientos ──────────────────────────────────────────

@pytest.mark.parametrize("nombre", NUEVAS)
def test_lo_que_no_es_del_tema_recibe_la_respuesta_fija(abrir, nombre):
    chat = abrir(nombre)
    chat.clasificacion = jev(es_del_tema=0.02)
    r = chat.preguntar(NO_ES_DE_AQUI)
    assert r["answer"] == chat.definicion.respuestas["fuera_de_tema"] == RECHAZO
    assert detectar_negativa(r["answer"])  # la evaluación la reconoce como un rechazo
    assert not chat.llamadas and not chat.herramientas.llamadas and r["herramientas"] == []


@pytest.mark.parametrize("nombre", NUEVAS)
def test_un_rechazo_no_abre_conversacion(abrir, nombre):
    chat = abrir(nombre)
    chat.clasificacion = jev(es_del_tema=0.02)
    assert chat.preguntar(NO_ES_DE_AQUI)["answer"] == RECHAZO
    assert chat.preguntar("¿y en el 7?")["answer"] == RECHAZO
    assert chat.clasificadas[-1] == ("¿y en el 7?", None) and not chat.llamadas


@pytest.mark.parametrize("nombre", CON_AGENTES)
def test_un_seguimiento_no_se_rechaza_y_llega_con_su_contexto(abrir, nombre):
    chat = abrir(nombre)
    chat.clasificacion = jev("datos")
    chat.guion(datos=[dice("Hay 2.")])
    chat.preguntar("cuanto metano hay en el sitio 105")
    chat.clasificacion = jev("datos", es_del_tema=0.0)
    chat.guion(datos=[dice("Hay 3.")])
    assert chat.preguntar("¿y en el 7?")["answer"] == "Hay 3."
    assert chat.clasificadas[-1] == ("¿y en el 7?", "cuanto metano hay en el sitio 105")
    assert [m.text for m in chat.llamadas[0][2]] == ["cuanto metano hay en el sitio 105", "Hay 2.", "¿y en el 7?"]


# ── registrar una medición ────────────────────────────────────────────────

@pytest.mark.parametrize("nombre", NUEVAS)
def test_una_medicion_dictada_se_guarda_una_sola_vez_y_solo_con_confirmo(abrir, nombre):
    chat = abrir(nombre)
    agente = "carga"
    dicho = {"sitio": "105", "fecha": "hoy", "gas": "CO2", "valor": 3.2, "unidad": "umol_m2_s"}

    chat.guion(**{agente: [pide(("registrar_medicion", dicho)), dice("¿Fue de día o de noche?")]})
    r = chat.preguntar(DICTADO, SESION)
    assert r["pendiente_de_confirmacion"] is None and not chat.clasificadas  # la regla no gasta
    assert chat.llamadas[1][2][-1].tool_result["faltan"] == ["¿La medición fue de día o de noche?"]

    chat.clasificacion = jev("carga", es_del_tema=0.0)
    chat.guion(**{agente: [pide(("registrar_medicion", {**dicho, "condicion_luz": "noche"})),
                           dice("CO2 = 3.2 en Laguna Verde. Escribe «confirmo» para guardarla.")]})
    r = chat.preguntar("fue de noche", SESION)
    assert chat.agentes == [agente] and r["pendiente_de_confirmacion"]["valor"] == 3.2
    assert chat.base.filas == []  # todavía nada

    chat.guion()
    r = chat.preguntar("confirmo", SESION)
    assert r["answer"].startswith("Listo, guardé la medición") and r["herramientas"] == ["guardar_medicion"]
    assert chat.preguntar("confirmo", SESION)["answer"] == NADA_PENDIENTE
    assert len(chat.base.filas) == 1 and not chat.llamadas


@pytest.mark.parametrize("nombre", NUEVAS)
def test_sin_sesion_no_se_propone_ni_se_guarda(abrir, nombre):
    chat = abrir(nombre)
    r = chat.preguntar(DICTADO)
    assert (r["answer"], r["pendiente_de_confirmacion"]) == (AVISO_SESION, None)
    assert not chat.llamadas and not chat.clasificadas  # sin gastar
    assert chat.preguntar("confirmo")["answer"] == NADA_PENDIENTE and chat.base.filas == []


@pytest.mark.parametrize("nombre", CON_AGENTES)
def test_un_dictado_que_el_codigo_no_reconoce_tampoco_se_propone_sin_sesion(abrir, nombre):
    chat = abrir(nombre)
    chat.clasificacion = jev("carga")
    chat.guion(carga=[pide(("registrar_medicion", {"valor": 3.2})), dice("Para registrar, inicia sesión.")])
    assert chat.preguntar("quiero dejar una medición mía")["pendiente_de_confirmacion"] is None
    assert "inicia sesión" in chat.llamadas[1][2][-1].tool_result["error"] and chat.base.filas == []


def test_el_agente_de_carga_tiene_prohibido_decir_que_guardo():
    prompt = cargar_arquitectura("agentes").agentes["carga"].prompt
    assert "Nunca digas que quedó guardada, registrada ni anotada: se guarda solo cuando escribe «confirmo»." in prompt


# ── el Excel ──────────────────────────────────────────────────────────────

def con_mediciones(chat):
    chat.herramientas.resultados["consultar_mediciones"] = (
        lambda argumentos: CON_EXPORTAR if argumentos.get("exportar") else MEDICIONES)


@pytest.mark.parametrize("nombre", NUEVAS)
def test_el_excel_se_ofrece_y_se_acepta(abrir, nombre):
    chat = abrir(nombre)
    con_mediciones(chat)
    agente = "general" if nombre == "un-agente" else "datos"
    chat.clasificacion = jev("datos")
    chat.guion(**{agente: [pide(("consultar_mediciones", {"gas": "CH4"})), dice("Hay 2 registros.")]})
    r = chat.preguntar("mediciones de CH4 en el sitio 105", SESION)
    assert r["answer"] == f"Hay 2 registros.\n\n{OFERTA_EXCEL}" and r["descargas"] == []

    clasificadas = len(chat.clasificadas)
    chat.guion(general=[pide(("consultar_mediciones", {"gas": "CH4", "exportar": True})), dice("Ahí va.")])
    r = chat.preguntar("sí, dale", SESION)
    assert r["answer"] == "Ahí va." and [d["filas"] for d in r["descargas"]] == [2]
    assert "exportar=true" in chat.llamadas[0][2][-1].text and len(chat.clasificadas) == clasificadas


@pytest.mark.parametrize("nombre", NUEVAS)
def test_el_excel_se_pide_directamente(abrir, nombre):
    chat = abrir(nombre)
    con_mediciones(chat)
    chat.guion(general=[pide(("consultar_mediciones", {"gas": "CH4", "exportar": True})), dice("Ahí va.")])
    r = chat.preguntar("dame el CH4 del sitio 105 en Excel", SESION)
    assert [d["filas"] for d in r["descargas"]] == [2] and not chat.clasificadas

    chat.guion(general=[pide(("consultar_mediciones", {"gas": "CH4", "exportar": True})), dice("Hay 2 registros.")])
    r = chat.preguntar("dame el CH4 del sitio 105 en Excel")  # sin sesión, los datos y cómo descargarlos
    assert (r["answer"], r["descargas"]) == (f"{SIN_SESION}\n\nHay 2 registros.", [])


def test_el_excel_de_una_mixta_llega_con_la_respuesta_unida(abrir):
    """Pedir «descargar» sin decir Excel no activa la regla del código: lo resuelve el de datos."""
    chat = abrir("agentes-union")
    con_mediciones(chat)
    chat.clasificacion = jev("datos", "documentos")
    chat.guion(datos=[pide(("consultar_mediciones", {"exportar": True})), dice("Hay 2.")],
               documentos=[dice("Hay un informe.")], union=[dice("Las dos cosas.")])
    r = chat.preguntar("quiero descargar las mediciones de metano y saber qué dice el informe de ellas", SESION)
    assert r["answer"] == "Las dos cosas." and [d["filas"] for d in r["descargas"]] == [2]
