"""Los archivos y el filtro de los grupos usan los agentes de la arquitectura activa.

Con actual.yaml el comportamiento lo fija test_archivos_y_grupos_caracterizacion.py. Aquí se
activa otra arquitectura, escrita como la escribiría quien edita un YAML, y se entra por las rutas
HTTP con el container real y los mismos dobles de la caracterización: sin red, sin base de datos
y sin modelos reales.
"""

from __future__ import annotations

import inspect
import json
import shutil
from unittest.mock import MagicMock

import pytest
import test_archivos_y_grupos_caracterizacion as car

from app import arquitecturas
from app.adapters.arquitectura import cargador
from app.bootstrap import container as c
from app.config import settings
from app.domain.models import Consumo, ModelReply
from app.domain.services.atributos_sitio import esquema_para_prompt
from app.domain.services.carga_documentos import CargaDocumentos
from app.domain.services.filtro_descripciones import FiltroDescripciones
from app.domain.services.tool_registry import ToolRegistry
from app.domain.services.validacion_datos import ValidadorDatos

mundo = car.mundo  # la fixture de la caracterización

ACTUAL = {
    "revisor_descripcion": "{ modelo: env_texto, prompt: [revisar_descripcion] }",
    "revisor_documentos": "{ modelo: env_texto, prompt: [revisar_documento], max_caracteres: 6000 }",
    "validador_datos": "{ modelo: env_texto, prompt: [validar_datos], max_lineas: 15 }",
    "filtro_descripciones": "{ modelo: env_texto, prompt: [filtrar_descripcion], max_caracteres: 1500 }",
}
# Cada agente con otro modelo, otro prompt y otro límite.
OTRA = {
    "revisor_descripcion": "{ modelo: m_descripcion, prompt: [otra_descripcion] }",
    "revisor_documentos": "{ modelo: m_documento, prompt: [otro_documento], max_caracteres: 100 }",
    "validador_datos": "{ modelo: m_datos, prompt: [otros_datos], max_lineas: 2 }",
    "filtro_descripciones": "{ modelo: m_filtro, prompt: [otro_filtro, otro_documento], max_caracteres: 120 }",
}
FRAGMENTOS = {
    "otra_descripcion": "Otra descripción.",
    "otro_documento": "Otro documento.",
    "otros_datos": 'Otras categorías:\n{categorias}\nResponde {"categoria": "x"}',
    "otro_filtro": 'Otro esquema:\n{esquema}\nResponde {{"descripcion": true}}',
}
PERFILES = "modelos:\n" + "".join(
    f"  {nombre}: {{ proveedor: groq, modelo: {nombre} }}\n"
    for nombre in ("m_chat", "m_descripcion", "m_documento", "m_datos", "m_filtro"))


class ModeloDePerfil:
    """Contesta con su guion y anota qué modelo atendió, con qué prompt y qué texto."""

    def __init__(self, modelo: str, llamadas: list, guion: list) -> None:
        self.modelo, self.llamadas, self.guion = modelo, llamadas, guion

    def converse(self, messages, tools, system=None) -> ModelReply:
        self.llamadas.append({"modelo": self.modelo, "prompt": system, "texto": messages[-1].text})
        respuesta = self.guion.pop(0)
        texto = respuesta if isinstance(respuesta, str) else json.dumps(respuesta)
        return ModelReply(text=texto, consumo=Consumo("groq", self.modelo, 10, 2, 0.1, 0.0, False))


@pytest.fixture
def activar(mundo, monkeypatch, tmp_path):
    """Escribe una variante de actual.yaml y la deja activa con ARQUITECTURA."""
    carpeta = tmp_path / "arquitecturas"
    shutil.copytree(cargador.CARPETA, carpeta, ignore=shutil.ignore_patterns("__pycache__", "*.py"))
    for nombre, texto in FRAGMENTOS.items():
        (carpeta / "prompts" / f"{nombre}.txt").write_text(texto + "\n", encoding="utf-8")
    monkeypatch.setattr(c, "cargar_arquitectura", lambda nombre: cargador.cargar_arquitectura(nombre, carpeta))

    mundo.llamadas, mundo.guion, mundo.consumo = [], [], []
    monkeypatch.setattr(c, "get_llm_perfil",
                        lambda perfil: ModeloDePerfil(perfil.modelo, mundo.llamadas, mundo.guion))
    repositorio = MagicMock()
    repositorio.registrar.side_effect = mundo.consumo.append
    monkeypatch.setattr(c, "get_consumo_repository", lambda: repositorio)
    monkeypatch.setattr(settings, "consumo_registro", True)

    def _activar(*cambios: tuple[str, str]) -> car.Mundo:
        texto = (carpeta / "actual.yaml").read_text(encoding="utf-8").replace("nombre: actual", "nombre: otra")
        for antes, despues in cambios:
            assert antes in texto, antes
            texto = texto.replace(antes, despues)
        (carpeta / "otra.yaml").write_text(texto + "\n" + PERFILES, encoding="utf-8")
        monkeypatch.setattr(settings, "arquitectura", "otra")
        car._limpiar_caches()
        return mundo

    return _activar


def cambio(agente: str) -> tuple[str, str]:
    return ACTUAL[agente], OTRA[agente]


LARGO = "El humedal guarda carbono en su turba y el agua está muy oscura. " * 10


# ── cambiar el YAML cambia la llamada ─────────────────────────────────────

def test_descripcion_del_archivo(activar):
    m = activar(cambio("revisor_descripcion"))
    m.guion += [{"relacionado": True, "motivo": ""}]
    m.describir(LARGO)
    # Sin tope: este agente no lo lleva.
    assert m.llamadas == [{"modelo": "m_descripcion", "prompt": "Otra descripción.",
                           "texto": f"Descripción: {LARGO.strip()}"}]


def test_documento(activar):
    m = activar(cambio("revisor_documentos"))
    m.guion += [car.VEREDICTO]
    assert m.subir("informe.txt", LARGO.encode(), car.INFORME)["aceptado"]
    (llamada,) = m.llamadas
    assert (llamada["modelo"], llamada["prompt"]) == ("m_documento", "Otro documento.")
    assert f"--- CONTENIDO ---\n{LARGO[:100]}\n--- FIN ---" in llamada["texto"]
    assert m.registro.indice[0]["texto"].count("turba") == 10  # el tope es solo de lo que lee el modelo


def test_validacion_de_datos(activar):
    m = activar(cambio("validador_datos"))
    m.llm.guion = [car.DATOS]  # la revisión del documento sigue con el modelo del .env
    m.guion += [{"categoria": "flujos", "campos": car.COLUMNAS_FLUJOS}]
    assert m.subir("flujos.csv", car.CSV_FLUJOS, car.DESCRIPCION, tipo="text/csv")["aceptado"]
    (llamada,) = m.llamadas
    assert llamada["modelo"] == "m_datos"
    assert llamada["prompt"].startswith('Otras categorías:\n- "flujos" (flujos de gases): sitio = ')
    assert llamada["prompt"].endswith('\nResponde {"categoria": "x"}')
    muestra = llamada["texto"].split("--- FIN ---")[0].splitlines()[1:]
    assert len([linea for linea in muestra if linea]) <= 2 and "noche" not in llamada["texto"]


@pytest.mark.parametrize("pregunta", [None, "¿Cómo ves el nivel del agua? " * 30], ids=["mensaje", "respuesta"])
def test_filtro_de_los_grupos(activar, pregunta):
    m = activar(cambio("filtro_descripciones"))
    m.guion += [car.ES_DESCRIPCION]
    if pregunta is None:
        m.mensaje("texto", texto=LARGO)
    else:
        c.get_filtro_descripciones().analizar(LARGO, pregunta)
    antes = "Mensaje" if pregunta is None else (
        f"Pregunta que se le hizo sobre la foto: {pregunta[:500]}\nMensaje (su respuesta)")  # 500: fijo en el código
    assert m.llamadas == [{
        "modelo": "m_filtro", "texto": f"{antes}: {LARGO[:120]}",
        "prompt": f'Otro esquema:\n{esquema_para_prompt()}\nResponde {{"descripcion": true}}\n\nOtro documento.'}]


# ── lo que ninguna arquitectura cambia ────────────────────────────────────

def test_lo_que_no_pasa_por_el_modelo_sigue_igual(activar):
    m = activar(*map(cambio, ACTUAL))
    m.describir("unos datos")                                    # demasiado corta
    m.mensaje("texto", texto="jajaja")                           # sin contenido
    car.ESCENARIOS["grupo_respuesta_sobre_la_persona"](m)        # caracterización de la persona
    assert m.llamadas == [] and m.registro.modelo == []


def test_el_csv_grande_se_guarda_sin_validador(activar):
    m = activar(*map(cambio, ACTUAL))
    m.guion += [car.DATOS]
    fila = b"Laguna Verde,4.91,-73.80,2025-03-01,CO2,1.5,umol_m2_s,dia\n"
    contenido = car.CSV_FLUJOS.split(b"\n")[0] + b"\n" + fila * 8_000
    assert m.subir("grande.csv", contenido, car.DESCRIPCION, lugar="varios sitios", tipo="text/csv")["aceptado"]
    assert [x["modelo"] for x in m.llamadas] == ["m_documento"]


# ── una sola definición y el consumo ──────────────────────────────────────

def _usar_todo(m) -> None:
    """Una llamada de cada agente de texto: chat, descripción, documento con datos y filtro."""
    c.get_orchestrator().respond("cuéntame del proyecto en general", "u")
    m.describir(car.DESCRIPCION)
    m.subir("flujos.csv", car.CSV_FLUJOS, car.DESCRIPCION, tipo="text/csv")
    m.mensaje("texto", texto=car.FRASE)


RESPUESTAS = ["listo", {"relacionado": True, "motivo": ""}, car.DATOS,
              {"categoria": "flujos", "campos": car.COLUMNAS_FLUJOS}, car.ES_DESCRIPCION]


@pytest.fixture
def chat(mundo, monkeypatch):
    conversaciones = MagicMock()
    conversaciones.recent_messages.return_value = []
    monkeypatch.setattr(c, "get_conversation_repository", lambda: conversaciones)
    monkeypatch.setattr(c, "get_embedding_provider", MagicMock())
    monkeypatch.setattr(c, "PgVectorStore", MagicMock())
    monkeypatch.setattr(c, "get_descargas", MagicMock())
    monkeypatch.setattr(c, "get_tool_registry", lambda: ToolRegistry([]))


def test_el_chat_y_los_archivos_usan_la_misma_definicion(activar, chat, monkeypatch):
    m = activar(("  general:\n    modelo: env_texto", "  general:\n    modelo: m_chat"), *map(cambio, ACTUAL))
    pedidas = []
    original = c.cargar_arquitectura
    monkeypatch.setattr(c, "cargar_arquitectura", lambda nombre: pedidas.append(nombre) or original(nombre))
    m.guion += RESPUESTAS
    _usar_todo(m)
    assert [x["modelo"] for x in m.llamadas] == ["m_chat", "m_descripcion", "m_documento", "m_datos", "m_filtro"]
    assert m.registro.modelo == []  # nadie usó el modelo del .env
    assert pedidas == ["otra"]      # se leyó una sola vez


def test_el_consumo_conserva_los_componentes_de_hoy(activar, chat, monkeypatch):
    m = activar()
    monkeypatch.setattr(settings, "arquitectura", "actual")
    car._limpiar_caches()
    m.llm.guion = list(RESPUESTAS)
    _usar_todo(m)
    assert m.llamadas == [] and not m.llm.guion
    assert [r.componente for r in m.consumo] == [
        "orquestador", "carga_documentos", "carga_documentos", "validacion_datos", "filtro_descripciones"]


def test_un_agente_con_otro_nombre_anota_su_consumo_aparte(activar):
    m = activar(("agente: revisor_descripcion", "agente: portero"),
                ("  revisor_descripcion:  " + ACTUAL["revisor_descripcion"],
                 "  portero: " + OTRA["revisor_descripcion"]))
    m.guion += [{"relacionado": True, "motivo": ""}]
    m.describir(car.DESCRIPCION)
    assert [(r.componente, r.modelo) for r in m.consumo] == [("agente:portero", "m_descripcion")]


# ── los valores por defecto ───────────────────────────────────────────────

def test_sin_parametros_los_servicios_son_los_de_actual():
    agentes = cargador.cargar_arquitectura("actual").agentes

    def por_defecto(clase, *nombres):
        parametros = inspect.signature(clase).parameters
        return tuple(parametros[n].default for n in nombres)

    descripcion, documento = agentes["revisor_descripcion"], agentes["revisor_documentos"]
    assert por_defecto(CargaDocumentos, "prompt_descripcion", "prompt_documento", "muestra_documento") == (
        descripcion.prompt, documento.prompt, documento.max_caracteres)
    validador, filtro = agentes["validador_datos"], agentes["filtro_descripciones"]
    assert por_defecto(ValidadorDatos, "prompt", "max_lineas") == (validador.prompt, validador.max_lineas)
    assert por_defecto(FiltroDescripciones, "prompt", "max_caracteres") == (filtro.prompt, filtro.max_caracteres)


@pytest.mark.parametrize("nombre", ["PROMPT_REVISAR_DESCRIPCION", "PROMPT_REVISAR_DOCUMENTO",
                                    "PROMPT_VALIDAR_DATOS", "PROMPT_FILTRAR_DESCRIPCION"])
def test_cada_prompt_vive_en_un_solo_lugar(nombre):
    # La línea más larga: las cortas («Responde SOLO con…») también las usan los prompts de imágenes.
    linea = max(getattr(arquitecturas, nombre).splitlines(), key=len)
    app = cargador.CARPETA.parent
    assert [r.parent.name for r in app.rglob("*.txt") if linea in r.read_text(encoding="utf-8")] == ["prompts"]
    assert not [r for r in app.rglob("*.py") if linea in r.read_text(encoding="utf-8")]
