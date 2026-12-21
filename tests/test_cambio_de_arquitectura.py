"""La promesa del motor: otra arquitectura funciona cambiando solo el archivo.

Las mismas peticiones (una pregunta a /chat, un documento y una imagen a /documentos, una foto y un
texto a /grupos/mensajes) se mandan con actual.yaml y con las dos definiciones de
tests/arquitecturas_ejemplo/, sin tocar app/ entre una y otra. Se entra por las rutas HTTP con el
container real y los dobles de la caracterización: sin red, sin base de datos y sin modelos reales.

El paso que elige la ruta en «por-intencion» es de esta prueba: se registra aquí, en el catálogo y en
el motor, como cualquier pieza.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import test_archivos_y_grupos_caracterizacion as car

from app.adapters.arquitectura import cargador
from app.api import routes
from app.bootstrap import container as c
from app.config import settings
from app.domain.arquitectura import catalogo
from app.domain.arquitectura.definicion import ErrorArquitectura
from app.domain.arquitectura.prompts import rellenar
from app.domain.models import ModelReply, ToolCall, ToolSpec
from app.domain.services import piezas
from app.domain.services.atributos_sitio import esquema_para_prompt
from app.domain.services.piezas.turno import ElegirRuta, PasoEntrada
from app.domain.services.tool_registry import ToolRegistry

EJEMPLOS = Path(__file__).resolve().parent / "arquitecturas_ejemplo"
NOMBRES = ("un-agente-breve", "por-intencion")
TODAS = ("actual", *NOMBRES)

PREGUNTA = "¿Cuánto CH4 hay en el sitio 105?"
HERRAMIENTAS = ("listar_sitios", "consultar_mediciones", "consultar_datos_campo", "consultar_promedio",
                "buscar_documentos", "buscar_diccionario")


class RutaDePrueba(PasoEntrada):
    def decidir(self, turno):
        if "CH4" in turno.texto:
            return ElegirRuta("datos")
        return ElegirRuta("fuera") if "receta" in turno.texto else None


class Modelo:
    """El modelo de texto `nombre`: contesta con el guion común y anota qué recibió. Con
    `insistir`, pide una herramienta en cada llamada, para contar las vueltas."""

    def __init__(self, nombre: str, mundo) -> None:
        self.nombre, self.mundo = nombre, mundo

    def converse(self, messages, tools, system=None) -> ModelReply:
        self.mundo.llamadas.append({"modelo": self.nombre, "prompt": system, "texto": messages[-1].text,
                                    "herramientas": [t.name for t in tools]})
        if self.mundo.insistir:
            return ModelReply(tool_calls=[ToolCall("listar_sitios", {})])
        respuesta = self.mundo.guion.pop(0)
        return ModelReply(text=respuesta if isinstance(respuesta, str) else car.json.dumps(respuesta))


class Herramientas(car.HerramientasFalsas):
    def list_tools(self):
        return [ToolSpec(nombre, nombre, {"type": "object", "properties": {}}) for nombre in HERRAMIENTAS]

    def call_tool(self, nombre, argumentos):
        if "gas" in argumentos:  # la relación de una imagen con las mediciones
            return super().call_tool(nombre, argumentos)
        return {"sin_datos": True}


@pytest.fixture(autouse=True)
def paso_de_prueba(monkeypatch):
    monkeypatch.setitem(catalogo.PIEZAS, "ruta_de_prueba", catalogo.DefPieza("texto", "pasos", {}))
    monkeypatch.setitem(piezas.CONSTRUCTORES, "ruta_de_prueba", lambda servicios: RutaDePrueba())


@pytest.fixture
def carpeta(tmp_path):
    """Las arquitecturas de la app con los ejemplos al lado, como si alguien los hubiera copiado."""
    destino = tmp_path / "arquitecturas"
    shutil.copytree(cargador.CARPETA, destino, ignore=shutil.ignore_patterns("__pycache__", "*.py"))
    for archivo in [*EJEMPLOS.glob("*.yaml"), *EJEMPLOS.glob("prompts/*.txt")]:
        copia = destino / archivo.relative_to(EJEMPLOS)
        assert not copia.exists(), f"un ejemplo no puede pisar {copia.name}"
        shutil.copy(archivo, copia)
    return destino


@pytest.fixture
def levantar(monkeypatch, tmp_path, carpeta):
    """Arranca de cero el servicio de dobles con ARQUITECTURA=`nombre`, le pasa `usar(mundo)` y lo
    apaga. Entre una arquitectura y otra solo cambia ese nombre."""
    def _levantar(nombre: str, usar):
        with monkeypatch.context() as parche:
            m = car.Mundo(parche, tmp_path)
            m.llamadas, m.guion, m.insistir = [], [], False
            parche.setattr(c, "cargar_arquitectura", lambda n: cargador.cargar_arquitectura(n, carpeta))
            parche.setattr(settings, "arquitectura", nombre)
            del_env = Modelo("env_texto", m)
            parche.setattr(c, "get_llm_provider", lambda: del_env)
            parche.setattr(c, "get_llm_perfil", lambda perfil: Modelo(perfil.modelo, m))
            registro = ToolRegistry([Herramientas(m.registro)])
            parche.setattr(c, "get_tool_registry", lambda: registro)
            conversaciones = MagicMock()
            conversaciones.recent_messages.return_value = []
            embeddings = MagicMock()
            embeddings.embed.side_effect = lambda textos, tipo: [[1.0, 0.0] for _ in textos]
            parche.setattr(c, "get_conversation_repository", lambda: conversaciones)
            parche.setattr(c, "get_embedding_provider", lambda: embeddings)
            parche.setattr(c, "PgVectorStore", MagicMock())
            parche.setattr(routes, "get_asignador_conversaciones",
                           lambda: MagicMock(**{"asignar.return_value": None}))
            car._limpiar_caches()
            try:
                return usar(m)
            finally:
                car._limpiar_caches()

    return _levantar


def preguntar(m, texto: str = PREGUNTA) -> dict:
    return m.pedir("POST", "/chat", json={"message": texto, "usuario": "persona-de-prueba"})


def mandar_todo(m) -> dict:
    """Las cinco peticiones, cada una con lo que recibió el modelo que la atendió."""
    visto = {}

    def anotar(clave, pedir, guion=(), gemini=()):
        m.guion[:], m.http.gemini = list(guion), list(gemini)
        texto, imagen = len(m.llamadas), len(m.registro.gemini)
        pedir()
        assert not m.guion and not m.http.gemini, f"{clave}: quedaron respuestas sin usar"
        respuesta = m.registro.respuestas[-1]
        assert respuesta["codigo"] == 200, respuesta
        visto[clave] = {
            "texto": m.llamadas[texto:],
            "imagen": [(g["modelo"], g["mensajes"][0]["partes"][0]["texto"]) for g in m.registro.gemini[imagen:]],
            "respuesta": car._normalizar(respuesta["cuerpo"]),
        }

    con_detalle = c.get_arquitectura().entradas["foto_de_grupo"].en_segundo_plano
    anotar("chat", lambda: preguntar(m), guion=["Respuesta de prueba."])
    anotar("documento", lambda: m.subir("informe.txt", car.TEXTO, car.INFORME), guion=[car.VEREDICTO])
    anotar("imagen", lambda: car._foto_web(m, car.REVISION), gemini=[car.REVISION])
    anotar("foto_de_grupo", lambda: car._foto_grupo(m),
           gemini=[car.OBSERVACION, car.DETALLE] if con_detalle else [car.OBSERVACION])
    anotar("texto_de_grupo", lambda: m.mensaje("texto", texto=car.FRASE), guion=[car.ES_DESCRIPCION])
    return visto


def instrucciones(definicion, agente: str) -> dict:
    return definicion.agentes[agente].instrucciones


# ── el chat ───────────────────────────────────────────────────────────────

def test_la_misma_pregunta_cambia_de_prompt_herramientas_y_agente(levantar, carpeta):
    llamadas = {n: levantar(n, mandar_todo)["chat"]["texto"] for n in TODAS}
    definiciones = {n: cargador.cargar_arquitectura(n, carpeta) for n in TODAS}
    (actual,), (breve,), (datos,) = (llamadas[n] for n in TODAS)

    assert actual["prompt"] == definiciones["actual"].agentes["general"].prompt
    assert breve["prompt"] == "Prompt breve de ejemplo: contesta en una frase."
    assert datos["prompt"] == "Eres el asistente de COLFLUX (ejemplo).\n\nAtiendes preguntas sobre mediciones."
    # actual: tres por parecido más las fijas; los ejemplos, solo las de su agente.
    assert "listar_sitios" in actual["herramientas"] and len(actual["herramientas"]) >= 3
    assert breve["herramientas"] == ["listar_sitios", "buscar_documentos"]
    assert datos["herramientas"] == ["listar_sitios", "consultar_mediciones"]
    assert [x["modelo"] for x in (actual, breve, datos)] == ["env_texto", "env_texto", "datos-de-ejemplo"]


def test_las_rutas_llevan_a_otro_agente_o_a_una_respuesta_fija(levantar):
    def usar(m):
        m.guion[:] = ["Sobre el proyecto."]
        preguntar(m, "cuéntame del proyecto en general")
        fuera = preguntar(m, "dame una receta de arepas")
        return m.llamadas, fuera

    llamadas, fuera = levantar("por-intencion", usar)
    (proyecto,) = llamadas  # la respuesta fija no llamó al modelo
    assert proyecto["prompt"].endswith("Atiendes preguntas sobre el proyecto.")
    assert proyecto["herramientas"] == ["buscar_documentos"] and proyecto["modelo"] == "env_texto"
    assert fuera["answer"] == "Solo puedo ayudarte con COLFLUX, sus ecosistemas y sus datos."


@pytest.mark.parametrize("nombre, vueltas", [("actual", 7), ("un-agente-breve", 2), ("por-intencion", 4)])
def test_las_vueltas_son_las_del_yaml(levantar, nombre, vueltas):
    def usar(m):
        m.insistir = True
        preguntar(m)
        return len(m.llamadas)

    assert levantar(nombre, usar) == vueltas


def test_el_orden_de_salida_es_el_del_yaml(levantar, carpeta):
    for nombre in NOMBRES + ("actual",):
        esperada = [p.nombre for p in cargador.cargar_arquitectura(nombre, carpeta).entradas["texto"].salida]
        armadas = levantar(nombre, lambda m: [type(p).__name__ for p in c.get_orchestrator()._salida])
        assert [a.lower() for a in armadas] == [e.replace("_", "") for e in esperada]


# ── documentos, imágenes y grupos ─────────────────────────────────────────

def test_cada_entrada_usa_el_modelo_y_la_instruccion_de_su_yaml(levantar, carpeta):
    visto = {n: levantar(n, mandar_todo) for n in TODAS}
    definiciones = {n: cargador.cargar_arquitectura(n, carpeta) for n in TODAS}
    esquema = esquema_para_prompt()
    modelos_de_texto = {
        "actual": ("env_texto", "env_texto"),
        "un-agente-breve": ("texto-de-ejemplo", "texto-de-ejemplo"),
        "por-intencion": ("env_texto", "env_texto"),
    }
    # (modelo de la web, modelo de los grupos). DEL_ENV es el IMAGE_MODEL de la caracterización.
    del_env = "modelo-de-imagen-de-prueba"
    modelos_de_imagen = {
        "actual": (del_env, del_env),
        "un-agente-breve": ("gemini-de-ejemplo", "gemini-de-ejemplo"),
        "por-intencion": (del_env, "gemini-grupos-de-ejemplo"),
    }

    for nombre in TODAS:
        d, v = definiciones[nombre], visto[nombre]
        (documento,), (filtro,) = v["documento"]["texto"], v["texto_de_grupo"]["texto"]
        assert (documento["modelo"], filtro["modelo"]) == modelos_de_texto[nombre], nombre
        assert documento["prompt"] == d.agentes["revisor_documentos"].prompt
        assert filtro["prompt"] == rellenar("texto_de_grupo", d.agentes["filtro_descripciones"].prompt,
                                            esquema=esquema)

        web, grupos = modelos_de_imagen[nombre]
        entrada_web, entrada_grupo = d.entradas["imagen"], d.entradas["foto_de_grupo"]
        ((modelo, texto),) = v["imagen"]["imagen"]
        assert modelo == web, nombre
        assert texto == rellenar("imagen", instrucciones(d, entrada_web.agente)[entrada_web.instruccion],
                                 descripcion=car.IMAGEN)
        assert [m for m, _ in v["foto_de_grupo"]["imagen"]] == [grupos] * len(v["foto_de_grupo"]["imagen"])
        assert v["foto_de_grupo"]["imagen"][0][1] == rellenar(
            "foto_de_grupo", instrucciones(d, entrada_grupo.agente)[entrada_grupo.instruccion], esquema=esquema)

    # Y de verdad son otros: lo escrito en los ejemplos no es lo de hoy.
    otra = visto["por-intencion"]
    assert otra["documento"]["texto"][0]["prompt"].startswith("Revisión de documentos de ejemplo.")
    assert otra["texto_de_grupo"]["texto"][0]["prompt"].startswith("Filtro de ejemplo.")
    assert otra["imagen"]["imagen"][0][1].startswith("Revisión de imagen de ejemplo")
    assert otra["foto_de_grupo"]["imagen"][0][1].startswith("Observación de ejemplo.")
    # Sin detallar_foto en el archivo, no hay segunda llamada.
    assert [len(visto[n]["foto_de_grupo"]["imagen"]) for n in TODAS] == [2, 2, 1]


def test_las_respuestas_tienen_los_mismos_campos_con_las_tres(levantar):
    visto = {n: levantar(n, mandar_todo) for n in TODAS}
    campos = {n: {clave: sorted(paso["respuesta"]) for clave, paso in v.items()} for n, v in visto.items()}
    assert campos["un-agente-breve"] == campos["actual"] == campos["por-intencion"]
    assert campos["actual"]["chat"] == ["answer", "descargas", "herramientas", "pendiente_de_confirmacion", "sources"]
    assert "aceptado" in campos["actual"]["documento"] and "guardado" in campos["actual"]["foto_de_grupo"]


def test_volver_a_actual_da_lo_mismo_que_al_principio(levantar):
    antes = levantar("actual", mandar_todo)
    for nombre in NOMBRES:
        assert levantar(nombre, mandar_todo) != antes
    assert levantar("actual", mandar_todo) == antes


# ── los ejemplos no van a producción ──────────────────────────────────────

@pytest.mark.parametrize("nombre", NOMBRES)
def test_un_ejemplo_no_se_puede_elegir_en_el_servicio(nombre, monkeypatch):
    assert not (cargador.CARPETA / f"{nombre}.yaml").exists()
    assert nombre not in cargador.arquitecturas_disponibles()
    for pedido in (nombre, f"../../tests/arquitecturas_ejemplo/{nombre}", str(EJEMPLOS / nombre)):
        with pytest.raises(ErrorArquitectura):
            cargador.cargar_arquitectura(pedido)
    monkeypatch.setattr(settings, "arquitectura", nombre)
    car._limpiar_caches()
    with pytest.raises(RuntimeError, match="no existe; arquitecturas disponibles: actual"):
        c.verificar_arquitectura()


def test_la_imagen_de_produccion_no_lleva_los_ejemplos():
    dockerfile = (cargador.CARPETA.parents[1] / "Dockerfile").read_text(encoding="utf-8")
    assert [x.split()[1] for x in dockerfile.splitlines() if x.startswith("COPY ")] == [
        "requirements.txt", "app", "mcp_server"]
