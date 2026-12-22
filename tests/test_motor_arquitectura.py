"""El motor del chat ejecuta la entrada `texto` de una arquitectura (specs/arquitectura-modular.md).

Sin red, base de datos ni modelos: todo son dobles. Las definiciones de prueba parten de
actual.yaml y pasan por la misma validación que un archivo, así que lo que se cambia aquí es lo que
podría cambiar quien edite un YAML. El paso que elige la ruta es de prueba; los de verdad están en
test_piezas_intencion.py."""

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
import test_orquestador_caracterizacion as car
import yaml

from app.adapters.arquitectura.cargador import CARPETA, cargar_arquitectura
from app.domain.arquitectura import catalogo
from app.domain.arquitectura.por_defecto import arquitectura_por_defecto
from app.domain.arquitectura.definicion import Herramientas, Pieza, PrimeraVuelta
from app.domain.arquitectura.validacion import validar
from app.domain.models import Message, ModelReply, PendingConfirmation, ToolCall, ToolSpec
from app.domain.ports.clasificador_intencion import Clasificacion, ClasificadorIntencion
from app.domain.services import piezas
from app.domain.services.agent_orchestrator import SYSTEM_PROMPT, AgentOrchestrator
from app.domain.services.bienvenida import BIENVENIDA, COMO_DESCARGAR, COMO_SUBIR
from app.domain.services.contexto import autorizacion_actual
from app.domain.services.piezas.diccionario_previo import DiccionarioPrevio
from app.domain.services.piezas.frase_diccionario import FraseDiccionario
from app.domain.services.piezas.intencion import ClasificarIntencion
from app.domain.services.piezas.oferta_excel import OFERTA_EXCEL, OfertaExcel, acepta_excel
from app.domain.services.piezas.respuestas_fijas import RespuestasFijas
from app.domain.services.piezas.respuestas_fijas_cortas import (
    BIENVENIDA_CORTA, COMO_SUBIR_CORTA, RespuestasFijasCortas,
)
from app.domain.services.piezas.seleccion_herramientas import SeleccionHerramientas
from app.domain.services.piezas.sin_tablas_ni_citas import SinTablasNiCitas
from app.domain.services.piezas.texto_plano import TextoPlano
from app.domain.services.piezas.turno import ElegirRuta, PasoEntrada, Responder, Turno
from app.domain.services.tool_registry import ToolRegistry
from app.domain.services.tool_router import ToolRouter

FUERA = "Solo puedo ayudarte con COLFLUX."
FRAGMENTOS = {r.stem: r.read_text(encoding="utf-8") for r in (CARPETA / "prompts").glob("*.txt")}
FRAGMENTOS |= {"datos": "Prompt de datos.", "proyecto": "Prompt del proyecto."}


# ── dobles y ayudas ────────────────────────────────────────────────────────

class Modelo:
    """Contesta con su guion; sin guion, siempre lo mismo. Anota qué recibió."""

    def __init__(self, *guion, siempre: ModelReply | None = None):
        self.guion, self.siempre, self.llamadas = list(guion), siempre, []

    def converse(self, messages, tools, system=None):
        self.llamadas.append({"mensajes": list(messages), "herramientas": [t.name for t in tools], "prompt": system})
        return self.siempre or self.guion.pop(0)


class EnrutadorEnOrden:
    """Las primeras `cuantas`, para ver la cantidad que pide la definición."""

    def elegir(self, pregunta, tools, cuantas=None):
        return tools[:cuantas]


dice, pide = car.dice, car.pide


def definir(cambiar=lambda datos: None):
    datos = yaml.safe_load((CARPETA / "actual.yaml").read_text(encoding="utf-8"))
    cambiar(datos)
    return validar(datos, "prueba.yaml", FRAGMENTOS)


def armar(definicion, modelo, resultados=None, conversaciones=None, **opciones):
    herramientas = car._Herramientas(resultados or {})
    conversaciones = conversaciones or car._Conversaciones([], None)
    motor = AgentOrchestrator(modelo, ToolRegistry([herramientas]), conversaciones, definicion=definicion, **opciones)
    return motor, herramientas, conversaciones


class PorPalabra(PasoEntrada):
    def __init__(self, palabras):
        self._palabras = palabras

    def decidir(self, turno):
        return next((ElegirRuta(ruta) for palabra, ruta in self._palabras.items() if palabra in turno.texto), None)


@pytest.fixture
def por_palabra(monkeypatch):
    """Un paso de entrada de prueba, dado de alta como cualquier pieza: catálogo y motor."""
    palabras = {"medicion": "datos", "receta": "fuera", "perdida": "no_existe"}
    monkeypatch.setitem(catalogo.PIEZAS, "por_palabra", catalogo.DefPieza("texto", "pasos", {}))
    monkeypatch.setitem(piezas.CONSTRUCTORES, "por_palabra", lambda servicios: PorPalabra(palabras))


def dos_agentes(datos):
    datos["respuestas"] = {"fuera_de_tema": FUERA}
    texto = datos["entradas"]["texto"]
    del texto["agente"]
    texto["pasos"] = ["respuestas_fijas", "por_palabra"]
    texto["rutas"] = {"datos": {"agente": "datos"}, "fuera": {"respuesta": "fuera_de_tema"},
                      "por_defecto": {"agente": "proyecto"}}
    del datos["agentes"]["general"]
    datos["agentes"]["datos"] = {
        "modelo": "env_texto", "prompt": ["datos"], "max_vueltas": 3,
        "herramientas": {"disponibles": ["listar_sitios", "consultar_mediciones"]}}
    datos["agentes"]["proyecto"] = {
        "modelo": "env_texto", "prompt": ["proyecto"], "max_vueltas": 3,
        "herramientas": {"disponibles": ["buscar_documentos"]}}


# ── es el bot de hoy ───────────────────────────────────────────────────────

@pytest.mark.parametrize("nombre", car.ESCENARIOS)
def test_actual_yaml_cumple_los_dorados(nombre, monkeypatch):
    """La caracterización corre sin definición; aquí, la misma con el archivo actual.yaml."""
    class Enrutador(car._Enrutador):
        def elegir(self, pregunta, tools, cuantas):
            assert cuantas == 3
            return super().elegir(pregunta, tools)

    monkeypatch.setattr(car, "_Enrutador", Enrutador)
    monkeypatch.setattr(car, "AgentOrchestrator",
                        lambda *a, **k: AgentOrchestrator(*a, **k, definicion=cargar_arquitectura("actual")))
    obtenido = json.dumps(car.ejecutar(car.ESCENARIOS[nombre]), ensure_ascii=False, indent=1) + "\n"
    assert obtenido == (car.DORADOS / f"{nombre}.json").read_text(encoding="utf-8")


def test_sin_definicion_es_la_entrada_de_texto_de_actual():
    hoy, actual = arquitectura_por_defecto(SYSTEM_PROMPT), cargar_arquitectura("actual")
    general = hoy.agentes["general"]
    primera = general.herramientas.primera_vuelta
    assert primera.mas_parecidas is None  # la pone el enrutador del constructor
    con_tres = replace(general, herramientas=Herramientas(None, replace(primera, mas_parecidas=3)))
    assert con_tres == actual.agentes["general"]
    assert hoy.entradas["texto"] == actual.entradas["texto"]
    assert hoy.nombre == actual.nombre


def test_el_prompt_vive_en_un_solo_lugar():
    assert SYSTEM_PROMPT == cargar_arquitectura("actual").agentes["general"].prompt
    raiz = CARPETA.parent
    assert not [r for r in raiz.rglob("*.py") if SYSTEM_PROMPT[:40] in r.read_text(encoding="utf-8")]


def test_el_motor_tiene_todas_las_piezas_de_texto_del_catalogo():
    assert set(piezas.CONSTRUCTORES) == {n for n, p in catalogo.PIEZAS.items() if p.entrada == "texto"}


def test_pieza_que_el_motor_no_tiene():
    with pytest.raises(ValueError, match="no tiene la pieza «clasificador»"):
        piezas.construir([Pieza("clasificador")], piezas.Servicios(ToolRegistry([])))


# ── cada pieza ─────────────────────────────────────────────────────────────

def test_pieza_respuestas_fijas():
    assert RespuestasFijas().decidir(Turno("hola")) == Responder(BIENVENIDA)
    assert RespuestasFijas().decidir(Turno("¿cuánto CH4 hay en el 105?")) is None
    assert isinstance(RespuestasFijas().decidir(Turno("descárgalos")), Responder)
    assert RespuestasFijas().decidir(Turno("descárgalos", acepta_excel=True)) is None


def test_pieza_respuestas_fijas_cortas_contesta_en_los_mismos_casos():
    cortas = {BIENVENIDA: BIENVENIDA_CORTA, COMO_SUBIR: COMO_SUBIR_CORTA, COMO_DESCARGAR: COMO_DESCARGAR}
    vistas = set()
    for turno in (Turno("hola"), Turno("¿qué puedes hacer?"), Turno("quiero subir unas fotos"), Turno("descárgalos"),
                  Turno("descárgalos", acepta_excel=True), Turno("¿cuánto CH4 hay en el 105?"), Turno("")):
        larga, corta = RespuestasFijas().decidir(turno), RespuestasFijasCortas().decidir(turno)
        assert corta == (larga and Responder(cortas[larga.texto])), turno.texto
        vistas.add(larga and larga.texto)
    assert vistas == {None, *cortas}


def specs(*nombres):
    return [ToolSpec(n, "", {}) for n in nombres]


def test_pieza_seleccion_disponibles():
    registradas = specs("listar_sitios", "guardar_medicion", "buscar_documentos")
    nombres = lambda definidas: [t.name for t in SeleccionHerramientas(definidas).disponibles(registradas)]
    assert nombres(None) == []
    assert nombres(Herramientas(None)) == ["listar_sitios", "buscar_documentos"]
    assert nombres(Herramientas(("buscar_documentos", "consultar_promedio"))) == ["buscar_documentos"]
    assert nombres(Herramientas(("guardar_medicion",))) == []


@pytest.mark.parametrize("turno,esperadas", [
    (Turno("algo"), ["a", "b", "fija"]),
    (Turno("algo", con_sesion=True), ["a", "b", "fija", "sesion"]),
    (Turno("en Excel"), ["a", "b", "fija", "excel"]),
    (Turno("sí", acepta_excel=True), ["a", "b", "fija", "excel"]),
])
def test_pieza_seleccion_primera_vuelta(turno, esperadas):
    turno.disponibles = specs("a", "b", "c", "excel", "sesion", "fija")
    primera = PrimeraVuelta(2, siempre=("fija", "a"), con_sesion=("sesion",), si_pide_excel=("excel",))
    elegidas = SeleccionHerramientas(Herramientas(None, primera), EnrutadorEnOrden()).primera_vuelta(turno)
    assert [t.name for t in elegidas] == esperadas
    assert SeleccionHerramientas(Herramientas(None), EnrutadorEnOrden()).primera_vuelta(turno) == turno.disponibles


def _previo(texto, parecido=0.86, maximo=2, disponibles=("buscar_diccionario",)):
    terminos = car.diccionario(("diccionario-1 Hervidero", 0.9), ("diccionario-2 Olor a huevo podrido", 0.5),
                               ("diccionario-3 Turba", 0.88))
    herramientas = car._Herramientas({"buscar_diccionario": terminos})
    turno = Turno(texto, disponibles=specs(*disponibles))
    DiccionarioPrevio(ToolRegistry([herramientas]), parecido, maximo).preparar(turno)
    return turno, herramientas


def test_pieza_diccionario_previo():
    turno, _ = _previo("algo que hierve")
    assert [f["source"] for f in turno.fuentes] == ["diccionario-1 Hervidero", "diccionario-3 Turba"]
    assert turno.herramientas_usadas == ["buscar_diccionario"]
    assert [m.role for m in turno.mensajes] == ["assistant", "tool"]
    assert len(_previo("algo", maximo=1)[0].fuentes) == 1
    assert len(_previo("algo", parecido=0.4, maximo=5)[0].fuentes) == 3
    assert not _previo("algo", parecido=0.95)[0].mensajes
    nombrado, _ = _previo("huele a huevo podrido, olor fuerte", parecido=0.95)
    assert [f["source"] for f in nombrado.fuentes] == ["diccionario-2 Olor a huevo podrido"]
    sin_ella, herramientas = _previo("algo", disponibles=("listar_sitios",))
    assert not sin_ella.mensajes and not herramientas.llamadas


def test_pieza_texto_plano():
    assert TextoPlano().aplicar(Turno(""), "## Título\n**uno** y *dos*, 2 * 3") == "Título\nuno y dos, 2 * 3"


def test_pieza_sin_tablas_ni_citas():
    texto = "Hay dos【source: a.pdf】 .\n| Gas | Valor |\n|---|---|\n| CH4 | 2 |"
    assert SinTablasNiCitas().aplicar(Turno(""), texto) == "Hay dos.\nGas — Valor\nCH4 — 2"


def test_pieza_frase_diccionario():
    reglas = car._Reglas({("CH4", "umol", 2.0): car._regla("“Olor a huevo” / Azufre")})
    pieza, resultado = FraseDiccionario(reglas), {"mayor_por_unidad": {"umol": {"valor": 2.0}}}
    turno = Turno("")
    assert pieza.aplicar(turno, "Hay 2.") == "Hay 2."
    pieza.al_usar_herramienta(turno, "consultar_mediciones", {"gas": "CH4"}, resultado)
    assert pieza.aplicar(turno, "Hay 2.").startswith("Hay 2.\n\nSegún el diccionario de campo")
    assert "no la repitas" in resultado["diccionario_de_campo"] and len(turno.fuentes) == 1
    ya = Turno("", herramientas_usadas=["buscar_diccionario"])
    pieza.al_usar_herramienta(ya, "consultar_mediciones", {"gas": "CH4"}, dict(resultado))
    assert ya.frase_diccionario is None


@pytest.mark.parametrize("texto,ruta", [
    # «Reporte» es también un sustantivo: piden datos, y los números son fechas, sitios o rangos.
    ("reporte de metano enero 2024", "datos"),
    ("reporte de co2 entre 2022 y 2023", "datos"),
    ("reporte n2o ultimos 3 meses", "datos"),
    ("reporte de metano sitios 3 y 4", "datos"),
    ("reporte de metano semana 3", "datos"),
    ("reporte de metano mayor a 5 umol/m2/s", "datos"),
    ("repórteme el metano del 3 enero", "datos"),
    ("registre metano 2024 sitios 3, 4 y 5", "datos"),
    # Un valor con su unidad sí es un dictado, aunque parezca un año o siga a una lista de sitios.
    ("reporte metano 5 umol/m2/s en el sitio 3", "carga"),
    ("repórtalo: metano 0,8 g/m2/h en el punto 4", "carga"),
    ("quiero reportar 12 nmol de N2O del 3 de marzo de 2024", "carga"),
    ("anota 2000 umol de CO2 en el sitio 105", "carga"),
    ("anota metano en los sitios 3 y 4, 25 umol", "carga"),
    ("anota metano en el sitio 105, 3 umol", "carga"),
])
def test_pieza_intencion_un_reporte_no_es_un_dictado_si_no_trae_el_valor(texto, ruta):
    """Lo que no es evidente lo decide el clasificador, que aquí siempre dice «datos»."""
    class Clasificador(ClasificadorIntencion):
        def clasificar(self, pregunta, anterior=None):
            return Clasificacion(0.95, {"datos": 0.9})
    turno = Turno(texto)
    assert ClasificarIntencion(Clasificador(), 0.6).decidir(turno) == ElegirRuta(ruta)
    assert (turno.clasificacion is None) == (ruta == "carga")


def test_pieza_oferta_excel():
    pieza, turno = OfertaExcel(), Turno("")
    assert pieza.aplicar(turno, "Hay dos. ¿Lo quieres en Excel?") == "Hay dos."
    pieza.al_usar_herramienta(turno, "consultar_mediciones", {}, {"sin_datos": True})
    pieza.al_usar_herramienta(turno, "listar_sitios", {}, {"sitios": [1]})
    assert not turno.hubo_datos
    pieza.al_usar_herramienta(turno, "consultar_mediciones", {}, {"total": 1})
    assert pieza.aplicar(turno, "Hay dos.") == f"Hay dos.\n\n{OFERTA_EXCEL}"
    turno.hojas_excel.append({})
    assert pieza.aplicar(turno, "Va tu Excel.") == "Va tu Excel."


def test_aceptar_el_excel_solo_tras_la_oferta():
    assert acepta_excel("sí, dale", car.CON_OFERTA)
    assert not acepta_excel("no", car.CON_OFERTA) and not acepta_excel("sí", [Message("assistant", "Hola")])


# ── cambiar la definición cambia el comportamiento ─────────────────────────

@pytest.mark.parametrize("vueltas", [1, 4])
def test_cambiar_el_maximo_de_vueltas(vueltas):
    modelo = Modelo(siempre=pide(("listar_sitios", {})))
    motor, _, _ = armar(definir(lambda d: d["agentes"]["general"].update(max_vueltas=vueltas)), modelo)
    assert motor.respond("compara los humedales", "ana")["answer"].startswith("No pude completar")
    assert len(modelo.llamadas) == vueltas


@pytest.mark.parametrize("parecido,usado", [(0.9, []), (0.7, ["buscar_diccionario"])])
def test_cambiar_el_umbral_del_diccionario(parecido, usado):
    def cambiar(d):
        d["agentes"]["general"]["antes"] = [
            {"diccionario_previo": {"parecido_minimo": parecido, "max_terminos": 2}}]
    motor, _, _ = armar(definir(cambiar), Modelo(dice("Listo.")),
                        {"buscar_diccionario": car.diccionario(("diccionario-1 Hervidero", 0.8))})
    assert motor.respond("algo burbujea", "ana")["tools_used"] == usado


def test_cambiar_el_orden_y_las_piezas_de_la_salida():
    def responder(salida):
        modelo = Modelo(pide(("consultar_mediciones", {"gas": "CH4"})), dice("**Hay 2.**"))
        reglas = car._Reglas({("CH4", "umol", 2.0): car._regla("Olor")})
        motor, _, _ = armar(definir(lambda d: d["entradas"]["texto"].update(salida=salida)), modelo,
                            {"consultar_mediciones": {"mayor_por_unidad": {"umol": {"valor": 2.0}}}}, reglas=reglas)
        respuesta = motor.respond("flujos de CH4", "ana")["answer"]
        return respuesta, modelo.llamadas[1]["mensajes"][-1].tool_result

    hoy, dato = responder(["texto_plano", "sin_tablas_ni_citas", "frase_diccionario", "oferta_excel"])
    assert hoy.startswith("Hay 2.") and hoy.index("Según el diccionario") < hoy.index(OFERTA_EXCEL)
    assert "diccionario_de_campo" in dato
    alreves, _ = responder(["oferta_excel", "frase_diccionario", "texto_plano"])
    assert alreves.index(OFERTA_EXCEL) < alreves.index("Según el diccionario")
    # Sin la pieza tampoco se le anuncia al modelo una frase que nadie va a agregar.
    nada, dato = responder([])
    assert nada == "**Hay 2.**" and "diccionario_de_campo" not in dato


def test_cambiar_la_cantidad_de_herramientas():
    def declaradas(n):
        def cambiar(d):
            d["agentes"]["general"]["herramientas"]["primera_vuelta"] = {"mas_parecidas": n}
        modelo = Modelo(dice("Listo."))
        armar(definir(cambiar), modelo, router=ToolRouter(Embeddings()))[0].respond("algo", "ana")
        return modelo.llamadas[0]["herramientas"]
    assert [len(declaradas(n)) for n in (1, 5, 30)] == [1, 5, len(car.CATALOGO)]


class Embeddings:
    def embed(self, textos, kind="passage"):
        return [[1.0, float(len(t))] for t in textos]


def test_el_enrutador_sin_cantidad_usa_la_del_constructor():
    herramientas = specs(*"abcdef")
    router = ToolRouter(Embeddings(), 4)
    assert len(router.elegir("x", herramientas)) == 4 and len(router.elegir("x", herramientas, 2)) == 2


# ── rutas, agentes y modelos ───────────────────────────────────────────────

def test_cada_ruta_usa_solo_lo_de_su_agente(por_palabra):
    comun, de_datos = Modelo(dice("Del proyecto.")), Modelo(dice("De datos."))
    motor, _, _ = armar(definir(dos_agentes), comun, modelos={"datos": de_datos})

    assert motor.respond("una medicion", "ana")["answer"] == "De datos."
    assert not comun.llamadas
    assert (de_datos.llamadas[0]["prompt"], de_datos.llamadas[0]["herramientas"]) == (
        "Prompt de datos.", ["listar_sitios", "consultar_mediciones"])

    assert motor.respond("los objetivos", "ana")["answer"] == "Del proyecto."
    assert len(de_datos.llamadas) == 1
    assert (comun.llamadas[0]["prompt"], comun.llamadas[0]["herramientas"]) == (
        "Prompt del proyecto.", ["buscar_documentos"])


def test_el_agente_usa_su_modelo_y_sus_herramientas_en_todas_las_vueltas(por_palabra):
    de_datos = Modelo(pide(("listar_sitios", {})), pide(("consultar_mediciones", {})), dice("Listo."))
    comun = Modelo()
    motor, _, _ = armar(definir(dos_agentes), comun, modelos={"datos": de_datos})
    assert motor.respond("una medicion", "ana")["answer"].startswith("Listo.")
    assert not comun.llamadas
    assert [c["herramientas"] for c in de_datos.llamadas] == [["listar_sitios", "consultar_mediciones"]] * 3
    assert {c["prompt"] for c in de_datos.llamadas} == {"Prompt de datos."}


def test_ruta_a_respuesta_fija_no_llama_al_modelo_y_guarda_el_turno(por_palabra):
    modelo = Modelo()
    motor, herramientas, conversaciones = armar(definir(dos_agentes), modelo)
    assert motor.respond("una receta", "ana") == {"answer": FUERA, "sources": [], "tools_used": [],
                                                  "pending_confirmation": None}
    assert not modelo.llamadas and not herramientas.llamadas
    assert conversaciones.turnos == [{"usuario": "ana", "pregunta": "una receta", "respuesta": FUERA,
                                      "herramientas": [], "pendiente": None}]


def test_un_paso_que_responde_termina_antes_de_elegir_ruta(por_palabra):
    modelo = Modelo()
    assert armar(definir(dos_agentes), modelo)[0].respond("hola", "ana")["answer"] == BIENVENIDA
    assert not modelo.llamadas


def test_el_log_dice_arquitectura_ruta_y_agente_sin_textos_de_la_persona(por_palabra, caplog):
    motor, _, _ = armar(definir(dos_agentes), Modelo(dice("A."), dice("B.")))
    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        for pregunta in ("medicion secreta", "receta secreta", "perdida secreta", "hola"):
            motor.respond(pregunta, "persona-7")
    lineas = [r.getMessage() for r in caplog.records]
    assert "ARQUITECTURA actual | ruta=datos | agente=datos" in lineas
    assert "ARQUITECTURA actual | ruta=fuera | agente=ninguno" in lineas
    # Una ruta que no existe no deja a la persona sin respuesta.
    assert "ARQUITECTURA actual | ruta=por_defecto | agente=proyecto" in lineas
    assert any("eligió una ruta que no existe" in linea for linea in lineas)
    assert not [linea for linea in lineas if "secreta" in linea or "persona-7" in linea or "no_existe" in linea]


def test_prompt_inyectado_solo_con_un_agente(por_palabra):
    with pytest.raises(ValueError, match=r"lleva a 2 agentes \(datos, proyecto\)"):
        armar(definir(dos_agentes), Modelo(), system_prompt="Otro")

    def un_agente_y_una_respuesta(d):
        dos_agentes(d)
        d["entradas"]["texto"]["rutas"]["por_defecto"] = {"agente": "datos"}
        del d["agentes"]["proyecto"]
    modelo = Modelo(dice("Listo."))
    armar(definir(un_agente_y_una_respuesta), modelo, system_prompt="Otro")[0].respond("algo", "ana")
    assert modelo.llamadas[0]["prompt"] == "Otro"


# ── un agente solo ejecuta lo suyo ─────────────────────────────────────────

def test_herramienta_fuera_de_la_lista_no_se_ejecuta(por_palabra):
    encadena = {"sitios": [], "consultar_tambien": {"herramienta": "consultar_archivos_subidos", "argumentos": {}}}
    modelo = Modelo(pide(("buscar_documentos", {"texto": "x"}), ("listar_sitios", {})), dice("Listo."))
    motor, herramientas, _ = armar(definir(dos_agentes), modelo, {"listar_sitios": encadena})
    salida = motor.respond("una medicion", "ana")
    assert [c["nombre"] for c in herramientas.llamadas] == ["listar_sitios"] == salida["tools_used"]
    resultados = [m.tool_result for m in modelo.llamadas[1]["mensajes"] if m.role == "tool"]
    assert resultados == [{"error": "Herramienta no disponible: buscar_documentos"}, {"sitios": []}]


class ConOcultaEnLaLista(car._Herramientas):
    """Un proveedor que por error también publica la que solo se ejecuta tras «confirmo»."""

    def list_tools(self):
        return [*super().list_tools(), ToolSpec("guardar_medicion", "", {})]


@pytest.mark.parametrize("proveedor", [car._Herramientas, ConOcultaEnLaLista])
def test_las_ocultas_no_se_declaran_ni_las_ejecuta_el_modelo(proveedor):
    encadena = {"consultar_tambien": {"herramienta": "guardar_medicion", "argumentos": car.PROPUESTA}}
    modelo = Modelo(pide(("guardar_medicion", car.PROPUESTA), ("listar_sitios", {})), dice("Listo."))
    herramientas = proveedor({"listar_sitios": encadena})
    AgentOrchestrator(modelo, ToolRegistry([herramientas]), car._Conversaciones([], None),
                      definicion=definir()).respond("guárdala ya", "ana")
    assert "guardar_medicion" not in [c["nombre"] for c in herramientas.llamadas]
    assert all("guardar_medicion" not in c["herramientas"] for c in modelo.llamadas)


# ── lo fijo ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("cual", ["actual", "dos_agentes"])
def test_confirmo_funciona_igual_con_cualquier_arquitectura(cual, por_palabra):
    definicion = definir(dos_agentes) if cual == "dos_agentes" else definir()
    pendiente = PendingConfirmation("prop-1", "guardar_medicion", car.PROPUESTA)
    modelo, conversaciones = Modelo(), car._Conversaciones([], pendiente)
    motor, herramientas, _ = armar(definicion, modelo, {"guardar_medicion": {"mensaje": "Medición guardada."}},
                                   conversaciones)
    assert motor.respond("Confirmo.", "ana", car.SESION) == {
        "answer": "Medición guardada.", "sources": [], "tools_used": ["guardar_medicion"],
        "pending_confirmation": None}
    assert herramientas.llamadas == [{"nombre": "guardar_medicion", "argumentos": car.PROPUESTA,
                                      "sesion": car.SESION}]
    assert conversaciones.resueltas == ["prop-1"] and not modelo.llamadas


def test_preguntas_simultaneas_no_se_mezclan(por_palabra):
    """Dos personas a la vez, por rutas distintas. La barrera las obliga a coincidir en cada
    llamada al modelo: si algo de una pregunta viviera en el orquestador, la otra lo pisaría."""
    barrera = threading.Barrier(2, timeout=10)

    class ModeloSimultaneo:
        def __init__(self, herramienta):
            self.herramienta, self.vistas = herramienta, []

        def converse(self, messages, tools, system=None):
            barrera.wait()
            self.vistas.append((messages[0].text, system, tuple(t.name for t in tools), autorizacion_actual.get()))
            if len(messages) == 1:
                return pide((self.herramienta, {"de": messages[0].text}))
            return dice(f"Para {messages[0].text}")

    de_datos, comun = ModeloSimultaneo("consultar_mediciones"), ModeloSimultaneo("buscar_documentos")
    motor, herramientas, conversaciones = armar(definir(dos_agentes), comun, modelos={"datos": de_datos})
    vueltas = 10
    with ThreadPoolExecutor(2) as hilos:
        for i in range(vueltas):
            ana = hilos.submit(motor.respond, f"medicion {i}", "ana", "Token ana")
            leo = hilos.submit(motor.respond, f"objetivos {i}", "leo", None)
            assert ana.result()["tools_used"] == ["consultar_mediciones"]
            assert ana.result()["answer"].startswith(f"Para medicion {i}")
            assert (leo.result()["answer"], leo.result()["tools_used"]) == (f"Para objetivos {i}",
                                                                          ["buscar_documentos"])
    assert set(de_datos.vistas) == {(f"medicion {i}", "Prompt de datos.", ("listar_sitios", "consultar_mediciones"),
                                     "Token ana") for i in range(vueltas)}
    assert set(comun.vistas) == {(f"objetivos {i}", "Prompt del proyecto.", ("buscar_documentos",), None)
                                 for i in range(vueltas)}
    sesiones = {(c["nombre"], c["argumentos"]["de"].split()[0], c["sesion"]) for c in herramientas.llamadas}
    assert sesiones == {("consultar_mediciones", "medicion", "Token ana"), ("buscar_documentos", "objetivos", None)}
    assert {(t["usuario"], t["pregunta"].split()[0]) for t in conversaciones.turnos} == {
        ("ana", "medicion"), ("leo", "objetivos")}
