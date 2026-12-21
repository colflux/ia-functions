"""Caracterización del AgentOrchestrator: fija lo que hace HOY, parezca o no correcto.

Cada escenario usa dobles con guion y deja en ``tests/dorados/orquestador/<escenario>.json`` todo lo
que el orquestador hace hacia fuera: cada llamada al modelo (mensajes completos, herramientas
declaradas y sha256 del prompt), la salida de ``respond``, el turno guardado y las llamadas a sus
colaboradores. Solo se normalizan los ids de ToolCall, que son aleatorios.

El orquestador se construye solo por su interfaz pública (constructor y ``respond``), para que estas
pruebas sigan valiendo cuando cambie por dentro.

Si el comportamiento cambia A PROPÓSITO: ``pytest tests/test_orquestador_caracterizacion.py
--regenerar-dorados`` y se revisa el diff de los dorados.
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

import pytest

from app.domain.models import Message, ModelReply, PendingConfirmation, ToolCall, ToolSpec
from app.domain.services.agent_orchestrator import AgentOrchestrator
from app.domain.services.contexto import autorizacion_actual
from app.domain.services.reglas_diccionario import Regla
from app.domain.services.tool_registry import ToolRegistry

DORADOS = Path(__file__).parent / "dorados" / "orquestador"
SESION = "Token sesion-de-prueba"
# Literal a propósito: es el texto que el chat guardó en el historial, no la constante de hoy.
OFERTA = "¿Quieres descargar estos datos en Excel o agregar otros (otro gas, otras fechas u otros sitios)?"

CATALOGO = ("buscar_documentos", "buscar_diccionario", "listar_sitios", "consultar_mediciones",
            "consultar_datos_campo", "consultar_ultima_medicion", "consultar_mediciones_chat",
            "consultar_observaciones_grupo", "consultar_archivos_subidos", "registrar_medicion")


@dataclass
class Escenario:
    pregunta: str
    respuestas: list[ModelReply] = field(default_factory=list)  # el guion del modelo, en orden
    resultados: dict[str, object] = field(default_factory=dict)  # herramienta → dict, o lista: uno por llamada
    elegidas: list[str] | None = field(default_factory=lambda: ["buscar_documentos"])  # None: sin enrutador
    historial: list[Message] = field(default_factory=list)
    pendiente: PendingConfirmation | None = None
    sesion: str | None = None
    reglas: dict[tuple, Regla] | None = None  # (gas, unidad, valor) → regla; None: sin reglas
    excel: object = None  # lo que devuelve guardar(), o una excepción
    sin_descargas: bool = False
    system_prompt: str | None = None


class _Modelo:
    def __init__(self, respuestas):
        self.respuestas, self.ids, self.llamadas = list(respuestas), {}, []

    def converse(self, messages, tools, system=None):
        self.llamadas.append({
            "mensajes": [_mensaje(m, self.ids) for m in messages],
            "herramientas": [t.name for t in tools],
            "prompt_sha256": hashlib.sha256((system or "").encode()).hexdigest(),
        })
        assert self.respuestas, "el orquestador llamó al modelo más veces de las que prevé el guion"
        return self.respuestas.pop(0)


class _Herramientas:
    """ToolProvider con resultados fijos; el ToolRegistry es el de verdad."""
    ocultas = ["guardar_medicion"]

    def __init__(self, resultados):
        self.resultados, self.llamadas = copy.deepcopy(resultados), []

    def list_tools(self):
        return [ToolSpec(n, f"Herramienta {n}", {"type": "object", "properties": {}}) for n in CATALOGO]

    def call_tool(self, name, arguments):
        self.llamadas.append({"nombre": name, "argumentos": copy.deepcopy(arguments),
                              "sesion": autorizacion_actual.get()})
        resultado = self.resultados.get(name, {})
        if isinstance(resultado, list):
            resultado = resultado.pop(0)
        return copy.deepcopy(resultado)  # el orquestador le quita claves


class _Enrutador:
    def __init__(self, elegidas):
        self.elegidas, self.llamadas = elegidas, []

    def elegir(self, pregunta, tools):
        self.llamadas.append({"pregunta": pregunta, "herramientas": [t.name for t in tools]})
        return [t for n in self.elegidas for t in tools if t.name == n]


class _Conversaciones:
    def __init__(self, historial, pendiente):
        self.historial, self.pendiente = historial, pendiente
        self.consultas, self.turnos, self.resueltas = [], [], []

    def recent_messages(self, external_user_id, limit, minutes):
        self.consultas.append(["recent_messages", external_user_id, limit, minutes])
        return list(self.historial)

    def save_turn(self, external_user_id, question, answer, tools_used, pending):
        self.turnos.append({"usuario": external_user_id, "pregunta": question, "respuesta": answer,
                            "herramientas": list(tools_used), "pendiente": asdict(pending) if pending else None})

    def latest_pending(self, external_user_id):
        self.consultas.append(["latest_pending", external_user_id])
        return self.pendiente

    def resolve_pending(self, pending_id):
        self.resueltas.append(pending_id)


class _Reglas:
    def __init__(self, tabla):
        self.tabla, self.llamadas = tabla, []

    def evaluar(self, gas, unidad, valor):
        self.llamadas.append([gas, unidad, valor])
        return self.tabla.get((gas, unidad, valor))


class _Descargas:
    def __init__(self, resultado):
        self.resultado, self.llamadas = resultado, []

    def guardar(self, hojas):
        self.llamadas.append(copy.deepcopy(hojas))
        if isinstance(self.resultado, Exception):
            raise self.resultado
        return copy.deepcopy(self.resultado)


def _mensaje(m: Message, ids: dict[str, str]) -> dict:
    def estable(i):
        return None if i is None else ids.setdefault(i, f"llamada-{len(ids) + 1}")

    d = asdict(m)  # copia: el orquestador sigue agregando a la misma lista
    for llamada in d["tool_calls"]:
        llamada["id"] = estable(llamada["id"])
    d["tool_call_id"] = estable(d["tool_call_id"])
    return d


def ejecutar(e: Escenario) -> dict:
    modelo = _Modelo(e.respuestas)
    herramientas = _Herramientas(e.resultados)
    conversaciones = _Conversaciones(e.historial, e.pendiente)
    enrutador = None if e.elegidas is None else _Enrutador(e.elegidas)
    reglas = None if e.reglas is None else _Reglas(e.reglas)
    descargas = None if e.sin_descargas else _Descargas(e.excel)
    opciones = {} if e.system_prompt is None else {"system_prompt": e.system_prompt}
    agente = AgentOrchestrator(modelo, ToolRegistry([herramientas]), conversaciones, router=enrutador,
                               reglas=reglas, descargas=descargas, **opciones)

    salida = agente.respond(e.pregunta, "ana", e.sesion)

    assert autorizacion_actual.get() is None, "la sesión quedó puesta después de responder"
    assert not modelo.respuestas, "sobran respuestas del guion: el orquestador llamó menos al modelo"
    return {
        "entrada": {"pregunta": e.pregunta, "usuario": "ana", "sesion": e.sesion},
        "modelo": modelo.llamadas,
        "salida": salida,
        "turnos_guardados": conversaciones.turnos,
        "herramientas": herramientas.llamadas,
        "conversaciones": conversaciones.consultas,
        "propuestas_resueltas": conversaciones.resueltas,
        "enrutador": enrutador.llamadas if enrutador else None,
        "reglas": reglas.llamadas if reglas else None,
        "descargas": descargas.llamadas if descargas else None,
    }


# ── escenarios ────────────────────────────────────────────────────────────

def dice(texto: str) -> ModelReply:
    return ModelReply(text=texto)


def pide(*llamadas: tuple[str, dict], texto: str = "") -> ModelReply:
    return ModelReply(text=texto, tool_calls=[ToolCall(n, a) for n, a in llamadas])


def fuente(nombre: str, score: float = 0.5, contenido: str | None = None) -> dict:
    return {"source": nombre, "content": contenido or f"contenido de {nombre}", "score": score}


def diccionario(*terminos: tuple[str, float]) -> dict:
    filas = [{"source": n, "content": f"definición de {n}", "score": s} for n, s in terminos]
    return {"resultados": filas, "sources": [dict(f) for f in filas]}


def turno(rol: str, texto: str) -> Message:
    return Message(role=rol, text=texto)


DOCS = {"resultados": [{"texto": "El páramo almacena carbono."}], "sources": [fuente("informe.pdf", 0.8)]}
MEDICIONES = {"total": 2, "muestra": [{"valor": 1.5, "unidad": "umol_m2_s"}], "sources": [fuente("plataforma", 1.0)]}
CON_EXPORTAR = {**MEDICIONES, "exportar": {"titulo": "CH4 sitio 105", "filas": [{"valor": 1.5}, {"valor": 2.0}]}}
ARCHIVO_EXCEL = {"archivo": "descargas/2026-01-01-0000.xlsx", "nombre": "colflux-datos.xlsx", "filas": 2,
                 "hojas": ["CH4 sitio 105"]}
CON_OFERTA = [turno("user", "mediciones de CH4"), turno("assistant", f"Hay 2 registros.\n\n{OFERTA}")]
CONSULTA_CH4 = ("consultar_mediciones", {"gas": "CH4", "sitio": "105"})
PROPUESTA = {"sitio": "105", "gas": "CH4", "valor": 0.2, "unidad": "umol_m2_s"}
GUARDAR = PendingConfirmation(id="prop-1", tool_name="guardar_medicion", arguments=PROPUESTA)


def _regla(termino_campo: str) -> Regla:
    return Regla(termino=termino_campo, fuente=f"diccionario-7 {termino_campo}", contenido="Regla cuantitativa: …",
                 gas="CH4", nivel="MUY ALTO", umbrales={})


def _tope(resultado: dict) -> Escenario:
    return Escenario(
        "cuéntame todo sobre los humedales",
        respuestas=[pide(("buscar_documentos", {"texto": f"humedales {i}"})) for i in range(7)],
        resultados={"buscar_documentos": resultado})


ESCENARIOS: dict[str, Escenario] = {
    # respuestas fijas: sin modelo ni herramientas
    "saludo": Escenario("  ¡Hola!  "),
    "fija_subir": Escenario("¿cómo puedo subir un archivo?"),
    "fija_descargar": Escenario("¿dónde lo descargo?"),

    # el bucle
    "una_herramienta": Escenario(
        "¿cuánto carbono guarda el páramo?",
        respuestas=[pide(("buscar_documentos", {"texto": "carbono páramo"}), texto="Voy a buscar."),
                    dice("Guarda mucho carbono, según informe.pdf.")],
        resultados={"buscar_documentos": DOCS}),
    "varias_vueltas": Escenario(
        "compara CH4 entre sitios del humedal",
        elegidas=["consultar_mediciones", "buscar_documentos"],
        respuestas=[pide(("listar_sitios", {"filtro": "humedal"})),
                    pide(CONSULTA_CH4, ("herramienta_inventada", {"x": 1})),
                    pide(("buscar_documentos", {"texto": "CH4"})),
                    dice("El sitio 105 tiene más CH4.")],
        resultados={"listar_sitios": {"sitios": [{"id": "105"}]}, "consultar_mediciones": MEDICIONES,
                    "buscar_documentos": DOCS}),
    "tope_vueltas_con_fuentes": _tope(DOCS),
    "tope_vueltas_sin_fuentes": _tope({"resultados": []}),
    "sin_enrutador": Escenario("¿qué hay del carbono?", elegidas=None, respuestas=[dice("Mucho.")]),
    "listar_sitios_ya_elegida": Escenario(
        "¿dónde queda Calostros?", elegidas=["listar_sitios", "buscar_documentos"],
        respuestas=[dice("En Guasca.")]),

    # diccionario consultado antes de preguntar al modelo
    "diccionario_previo_parecido": Escenario(
        "el humedal está hirviendo hoy",
        respuestas=[dice("Significa que burbujea.")],
        resultados={"buscar_diccionario": diccionario(
            ("diccionario-4 Lejano", 0.859),
            ("diccionario-2 Burbujeo", 0.86),
            ("diccionario-1 El humedal está hirviendo", 0.95),
            ("diccionario-3 Tercero que no cabe", 0.9))}),
    "diccionario_previo_nombre": Escenario(
        "en la finca huele a huevo podrido",
        respuestas=[dice("Ese olor se asocia a CH4.")],
        resultados={"buscar_diccionario": diccionario(("diccionario-5 “Olor a huevo podrido”", 0.4))}),
    "diccionario_previo_definicion": Escenario(
        "¿Qué es un páramo?",
        respuestas=[dice("Un ecosistema de alta montaña.")],
        resultados={"buscar_diccionario": diccionario(("diccionario-6 Turbera / Páramo", 0.3))}),
    "diccionario_sin_coincidencia": Escenario(
        "mediciones del páramo de Guerrero",
        respuestas=[dice("No hay mediciones.")],
        resultados={"buscar_diccionario": diccionario(("diccionario-6 Páramo", 0.85))}),

    # frase de regla del diccionario sobre el dato devuelto
    "regla_en_mediciones": Escenario(
        "flujos de CH4 en el sitio 105",
        respuestas=[pide(CONSULTA_CH4), pide(CONSULTA_CH4), dice("El máximo fue 2 umol.")],
        resultados={"consultar_mediciones": {"mayor_por_unidad": {"g_m2_h": {"valor": 0.1},
                                                                  "umol_m2_s": {"valor": 2.0}}}},
        reglas={("CH4", "umol_m2_s", 2.0): _regla("“Olor a huevo podrido” / Azufre")}),
    "regla_en_ultima_medicion": Escenario(
        "última medición de CH4 en el 105",
        respuestas=[pide(("consultar_ultima_medicion", {"variable": "CH4"})), dice("La última fue 0.5 umol.")],
        resultados={"consultar_ultima_medicion": {"ultima": {"valor": 0.5, "unidad": "umol_m2_s"}}},
        reglas={("CH4", "umol_m2_s", 0.5): _regla("Suelo que respira fuerte")}),
    "regla_omitida_si_ya_hay_diccionario": Escenario(
        "¿qué es el humedal hirviendo?",
        respuestas=[pide(CONSULTA_CH4), dice("Burbujeo.")],
        resultados={"buscar_diccionario": diccionario(("diccionario-1 Humedal hirviendo", 0.99)),
                    "consultar_mediciones": {"mayor_por_unidad": {"umol_m2_s": {"valor": 2.0}}}},
        reglas={("CH4", "umol_m2_s", 2.0): _regla("Huevo podrido")}),

    # consultas que una herramienta pide hacer además de la suya
    "consulta_encadenada": Escenario(
        "datos de CH4 en la vereda",
        respuestas=[pide(("consultar_mediciones", {"gas": "CH4"}), ("consultar_datos_campo", {"tipo": "clima"}),
                         ("listar_sitios", {})),
                    dice("Solo hay archivos subidos.")],
        resultados={
            "consultar_mediciones": {"sin_datos": True, "consultar_tambien": {
                "herramienta": "consultar_archivos_subidos", "argumentos": {"texto": "CH4"}}},
            "consultar_datos_campo": {"sin_datos": True, "consultar_tambien": {
                "herramienta": "consultar_archivos_subidos", "argumentos": {"texto": "CH4"}}},
            "listar_sitios": {"consultar_tambien": {"herramienta": "no_existe"}},
            "consultar_archivos_subidos": {"archivos": ["a.csv"], "sources": [fuente("a.csv", 0.7)]}}),

    # Excel
    "excel_oferta": Escenario(
        "mediciones de CH4 en el 105",
        respuestas=[pide(CONSULTA_CH4), dice("Hay 2 registros. ¿Quieres que te los pase a Excel?\nDime.")],
        resultados={"consultar_mediciones": MEDICIONES}),
    "excel_sin_datos_no_se_ofrece": Escenario(
        "mediciones de CH4 en el 999",
        respuestas=[pide(CONSULTA_CH4), dice("No hay datos. Puedo darte un Excel.")],
        resultados={"consultar_mediciones": {"sin_datos": True}}),
    "excel_aceptado": Escenario(
        "sí, descárgalos", historial=CON_OFERTA, excel=ARCHIVO_EXCEL,
        respuestas=[pide(("consultar_mediciones", {"gas": "CH4", "exportar": True})),
                    dice("Listo, ahí va tu Excel.")],
        resultados={"consultar_mediciones": CON_EXPORTAR}),
    "excel_rechazado": Escenario("no, gracias", historial=CON_OFERTA, respuestas=[dice("Vale.")]),
    "excel_fallo_al_generar": Escenario(
        "dame las mediciones de CH4 en Excel", excel=RuntimeError("sin bucket"),
        respuestas=[pide(CONSULTA_CH4), dice("Aquí está el Excel.")],
        resultados={"consultar_mediciones": CON_EXPORTAR}),
    "excel_sin_almacen": Escenario(
        "exporta las mediciones de CH4", sin_descargas=True,
        respuestas=[pide(CONSULTA_CH4), dice("Aquí va.")],
        resultados={"consultar_mediciones": CON_EXPORTAR}),
    "pide_excel": Escenario("pásame eso en xlsx", excel=ARCHIVO_EXCEL, respuestas=[dice("¿De qué sitio?")]),

    # sesión
    "sin_sesion": Escenario("datos del grupo Guatavita", respuestas=[dice("No tengo acceso.")]),
    "con_sesion": Escenario(
        "datos del grupo Guatavita", sesion=SESION,
        respuestas=[pide(("consultar_observaciones_grupo", {"grupo": "Guatavita"})), dice("Hay 3 fotos.")],
        resultados={"consultar_observaciones_grupo": {"fotos": 3}}),

    # escritura con confirmación
    "propuesta_pendiente": Escenario(
        "hoy medí 0.2 de CH4 en el 105", sesion=SESION,
        respuestas=[pide(("registrar_medicion", PROPUESTA)), dice("Escribe «confirmo» para guardarla.")],
        resultados={"registrar_medicion": {"resumen": "CH4 0.2", "pending_confirmation": PROPUESTA,
                                           "confirmar_con": "guardar_medicion"}}),
    "confirmo_con_propuesta": Escenario(
        "Sí, confirmo.", pendiente=GUARDAR, sesion=SESION,
        resultados={"guardar_medicion": {"mensaje": "Medición guardada."}}),
    "confirmo_con_error": Escenario(
        "confirmo", pendiente=GUARDAR, resultados={"guardar_medicion": {"error": "Inicia sesión."}}),
    "confirmo_sin_propuesta": Escenario("confirmo"),
    "confirmo_herramienta_inexistente": Escenario(
        "CONFIRMAR!", pendiente=PendingConfirmation("prop-2", "herramienta_retirada", {"a": 1})),

    # historial, fuentes, forma de la respuesta y prompt
    "historial_recortado": Escenario(
        "¿y en el otro sitio?",
        historial=[turno("user", "a" * 10), turno("assistant", "b" * 3000), turno("user", "c" * 1000),
                   turno("assistant", "d" * 2000)],  # los tres últimos suman justo 6000
        respuestas=[dice("También.")]),
    "historial_un_solo_mensaje_enorme": Escenario(
        "sigue", historial=[turno("user", "antes"), turno("assistant", "x" * 7000)], respuestas=[dice("Sigo.")]),
    "fuentes_repetidas": Escenario(
        "fuentes sobre turba",
        respuestas=[pide(("buscar_documentos", {"texto": "turba"}), ("buscar_documentos", {"texto": "turba 2"})),
                    dice("Ahí están.")],
        resultados={"buscar_documentos": [
            {"sources": [fuente("a.pdf", 0.4, "x" * 80 + "uno"), fuente("b.pdf", 0.6)]},
            {"sources": [fuente("a.pdf", 0.9, "x" * 80 + "dos"), fuente("b.pdf", 0.2), fuente("c.pdf", 0.7)]}]}),
    "limpieza_de_formato": Escenario(
        "resume los datos",
        respuestas=[dice("## Resumen\n**Sitio 105**: *alto* 【source: a.pdf】 .\n\n| Gas | Valor |\n|---|:--:|\n"
                         "| CH4 | 2 |\n| CO2 |  |\nEl valor 2 * 3 queda igual.")]),
    "respuesta_vacia_sin_herramientas": Escenario("mmm", respuestas=[dice("")]),
    "prompt_inyectado": Escenario(
        "¿qué es COLFLUX?", system_prompt="Eres un asistente de prueba.", respuestas=[dice("Un proyecto.")]),
}


@pytest.mark.parametrize("nombre", ESCENARIOS)
def test_el_orquestador_hace_lo_mismo_que_en_el_dorado(nombre, request):
    obtenido = json.dumps(ejecutar(ESCENARIOS[nombre]), ensure_ascii=False, indent=1) + "\n"
    archivo = DORADOS / f"{nombre}.json"
    if request.config.getoption("--regenerar-dorados"):
        DORADOS.mkdir(parents=True, exist_ok=True)
        archivo.write_text(obtenido, encoding="utf-8")
        pytest.skip(f"dorado regenerado, sin comparar: {archivo.name}")
    assert archivo.is_file(), f"falta el dorado {archivo.name}; genéralo con --regenerar-dorados y revísalo"
    # Como texto y no como objetos: el orden de las claves también le llega al modelo.
    assert obtenido == archivo.read_text(encoding="utf-8")


def test_no_sobran_dorados():
    assert sorted(a.stem for a in DORADOS.glob("*.json")) == sorted(ESCENARIOS)
