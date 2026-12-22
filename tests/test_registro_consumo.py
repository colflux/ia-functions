"""Registro de consumo por llamada (tabla consumo_llm), conversación por usuario y alerta diaria.

Con dobles: modelo falso que informa tokens, repositorio en memoria y base de datos falsa que
anota el SQL. Sin red, sin Postgres y sin proveedores reales.
"""

from __future__ import annotations

import ast
import logging
import uuid
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("psycopg")
pytest.importorskip("fastapi")
pytest.importorskip("pydantic_settings")

from app.adapters.clasificacion.consumo import ClasificadorConConsumo  # noqa: E402
from app.adapters.llm.registro_consumo import ImagenesConConsumo, LLMConConsumo  # noqa: E402
# Las rutas se importan antes de sustituir nada en el container: así toman sus funciones reales.
from app.api import grupos, routes  # noqa: E402,F401
from app.bootstrap import container as c  # noqa: E402
from app.config import settings  # noqa: E402
from app.domain.models import Consumo, ModelReply, RegistroConsumo, TotalConsumo  # noqa: E402
from app.domain.ports.clasificador_intencion import Clasificacion, ClasificadorIntencion  # noqa: E402
from app.domain.ports.consumo_repository import ConsumoRepository  # noqa: E402
from app.domain.ports.llm_provider import LLMProvider  # noqa: E402
from app.domain.services.consumo import (  # noqa: E402
    AsignadorConversaciones, en_conversacion, es_anonimo, limites_del_dia, revisar_consumo_diario,
)
from app.domain.services.tool_registry import ToolRegistry  # noqa: E402

RAIZ = Path(__file__).resolve().parents[1]
JSON_VALIDO = '{"relacionado": true, "motivo": "datos de campo", "descripcion": true, "atributos": {}, ' \
              '"categoria": null, "campos": {}}'
CONTRATO_CHAT = {"answer", "sources", "herramientas", "pendiente_de_confirmacion", "descargas"}
ZONA = ZoneInfo("America/Bogota")


# ── dobles ────────────────────────────────────────────────────────────────

class LLMFalso(LLMProvider):
    def __init__(self, texto: str = "Hola, soy el asistente de COLFLUX.", saturado: bool = False) -> None:
        self.texto, self.saturado, self.llamadas = texto, saturado, 0

    def converse(self, messages, tools, system=None) -> ModelReply:
        self.llamadas += 1
        if self.saturado:
            return ModelReply(text="saturado", saturado=True)
        return ModelReply(text=self.texto, consumo=Consumo("groq", "modelo-x", 100, 20, 0.5, 0.0012, False))


class RepoMemoria(ConsumoRepository):
    def __init__(self) -> None:
        self.filas: list[tuple[datetime, RegistroConsumo]] = []

    def registrar(self, registro: RegistroConsumo, creado_en: datetime | None = None) -> None:
        self.filas.append((creado_en or datetime.now(timezone.utc), registro))

    @property
    def registros(self) -> list[RegistroConsumo]:
        return [r for _, r in self.filas]

    def ultima_conversacion(self, usuario, desde):
        filas = [(t, r) for t, r in self.filas if r.usuario == usuario and r.conversacion_id and t >= desde]
        return max(filas, key=lambda f: f[0])[1].conversacion_id if filas else None

    def _sumar(self, filas, conversacion_id=None) -> TotalConsumo:
        return TotalConsumo(len(filas), sum(r.tokens_entrada for r in filas), sum(r.tokens_salida for r in filas),
                            sum(r.costo_usd or 0 for r in filas), sum(r.costo_usd is None for r in filas),
                            conversacion_id)

    def _del_rango(self, desde, hasta, origen):
        return [r for t, r in self.filas if r.origen == origen and desde <= t < hasta]

    def total(self, desde, hasta, origen):
        return self._sumar(self._del_rango(desde, hasta, origen))

    def por_conversacion(self, desde, hasta, origen, limite):
        grupos: dict[str, list] = {}
        for r in self._del_rango(desde, hasta, origen):
            if r.conversacion_id:
                grupos.setdefault(r.conversacion_id, []).append(r)
        totales = [self._sumar(f, cid) for cid, f in grupos.items()]
        return sorted(totales, key=lambda t: -t.costo_usd)[:limite]


class RepoQueFalla(ConsumoRepository):
    def registrar(self, registro):
        raise RuntimeError("la base de consumo no responde")

    def ultima_conversacion(self, usuario, desde):
        raise RuntimeError("la base de consumo no responde")

    def total(self, desde, hasta, origen):
        raise RuntimeError("la base de consumo no responde")

    def por_conversacion(self, desde, hasta, origen, limite):
        raise RuntimeError("la base de consumo no responde")


class CatalogoFalso:
    def campos(self, autorizacion):
        return {}


def _conversaciones_falsas():
    repo = MagicMock(name="ConversationRepository")
    repo.recent_messages.return_value = []
    repo.latest_pending.return_value = None
    return repo


_CACHES = ("get_orchestrator", "get_carga_documentos", "get_filtro_descripciones", "get_asignador_conversaciones")


@pytest.fixture
def contenedor(monkeypatch):
    """El container real, con el modelo, el registro y todo lo externo sustituido por dobles."""
    estado = {"llm": LLMFalso(), "repo": RepoMemoria()}
    monkeypatch.setattr(c, "get_llm_provider", lru_cache(lambda: estado["llm"]))
    monkeypatch.setattr(c, "get_consumo_repository", lambda: estado["repo"])
    monkeypatch.setattr(c, "get_tool_registry", lru_cache(lambda: ToolRegistry([])))
    monkeypatch.setattr(c, "get_conversation_repository", _conversaciones_falsas)
    monkeypatch.setattr(c, "get_embedding_provider", MagicMock)
    monkeypatch.setattr(c, "ToolRouter", lambda *_: None)
    monkeypatch.setattr(c, "get_descargas", lambda: None)
    monkeypatch.setattr(c, "get_almacen", lambda: None)
    monkeypatch.setattr(c, "get_rag_service", MagicMock)
    monkeypatch.setattr(c, "BackendDataModel", lambda *a, **k: CatalogoFalso())
    monkeypatch.setattr(settings, "consumo_registro", True)
    monkeypatch.setattr(settings, "consumo_origen", "produccion")
    monkeypatch.setattr(settings, "gemini_api_key", "")
    for nombre in _CACHES:
        getattr(c, nombre).cache_clear()
    yield estado
    for nombre in _CACHES:
        getattr(c, nombre).cache_clear()


@pytest.fixture
def cliente(contenedor, monkeypatch):
    """/chat con el orquestador y el asignador reales del container (sobre los dobles)."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import routes
    monkeypatch.setattr(routes, "get_orchestrator", c.get_orchestrator)
    monkeypatch.setattr(routes, "get_asignador_conversaciones", c.get_asignador_conversaciones)
    app = FastAPI()
    app.include_router(routes.router)
    return TestClient(app)


# ── componentes ───────────────────────────────────────────────────────────

def test_las_llamadas_de_los_cuatro_componentes_generan_fila_con_su_componente(contenedor):
    contenedor["llm"].texto = JSON_VALIDO
    c.get_orchestrator().respond("¿qué es COLFLUX?", "usuario-7")
    carga = c.get_carga_documentos()
    carga.revisar_descripcion("mediciones de CO2 del humedal de la vereda en marzo")
    carga._validador.validar("fecha,co2\n2026-01-01,3.2\n", [], "Token x")
    c.get_filtro_descripciones().analizar("El agua del humedal está turbia y hay muchas plantas")

    componentes = [r.componente for r in contenedor["repo"].registros]
    assert sorted(set(componentes)) == ["carga_documentos", "filtro_descripciones", "orquestador",
                                        "validacion_datos"]
    assert len(componentes) == contenedor["llm"].llamadas  # una fila por llamada, ni más ni menos
    for r in contenedor["repo"].registros:
        assert (r.proveedor, r.modelo, r.tokens_entrada, r.tokens_salida) == ("groq", "modelo-x", 100, 20)
        assert r.origen == "produccion" and r.costo_usd == pytest.approx(0.0012)


def test_gemini_vision_se_registra_y_filtro_se_arma_en_el_container(contenedor, monkeypatch):
    from app.api import grupos
    filtro = c.get_filtro_descripciones()
    assert isinstance(filtro._llm, LLMConConsumo) and filtro._llm.componente == "filtro_descripciones"
    assert filtro is c.get_filtro_descripciones()  # una sola instancia
    fuente = (RAIZ / "app/api/grupos.py").read_text(encoding="utf-8")
    assert "FiltroDescripciones(" not in fuente and "get_llm_provider" not in fuente
    assert grupos.get_filtro_descripciones is c.get_filtro_descripciones
    assert c.get_carga_documentos()._revisor_imagenes is None  # sin llave no se reciben imágenes
    monkeypatch.setattr(settings, "gemini_api_key", "clave-inventada")
    c.get_carga_documentos.cache_clear()
    modelo = c.get_carga_documentos()._revisor_imagenes._modelo
    assert isinstance(modelo, ImagenesConConsumo) and modelo.componente == "imagenes"


def test_sin_registro_el_container_entrega_el_proveedor_tal_cual(contenedor, monkeypatch):
    monkeypatch.setattr(settings, "consumo_registro", False)
    assert c.llm_para("orquestador") is contenedor["llm"]


def test_respuesta_saturada_o_sin_usage_tambien_deja_fila():
    repo = RepoMemoria()
    LLMConConsumo(LLMFalso(saturado=True), "orquestador", repo, "produccion").converse([], [])
    sin_usage = LLMFalso()
    sin_usage.converse = lambda *a, **k: ModelReply(text="ok")
    LLMConConsumo(sin_usage, "orquestador", repo, "produccion").converse([], [])
    saturada, desconocida = repo.registros
    assert saturada.saturado and saturada.costo_usd == 0.0 and saturada.tokens_entrada == 0
    assert desconocida.estimado and desconocida.costo_usd is None


def test_el_origen_del_contexto_manda_sobre_el_de_la_configuracion():
    repo = RepoMemoria()
    llm = LLMConConsumo(LLMFalso(), "orquestador", repo, "produccion")
    llm.converse([], [])
    with en_conversacion(None, "eval-1", origen="evaluacion"):
        llm.converse([], [])
    assert [r.origen for r in repo.registros] == ["produccion", "evaluacion"]


def test_un_error_del_modelo_se_propaga_igual_y_no_deja_fila():
    repo = RepoMemoria()
    roto = LLMFalso()
    roto.converse = MagicMock(side_effect=ValueError("modelo"))
    with pytest.raises(ValueError):
        LLMConConsumo(roto, "orquestador", repo, "produccion").converse([], [])
    assert repo.registros == []


class ClasificadorFalso(ClasificadorIntencion):
    def __init__(self, clasificacion: Clasificacion) -> None:
        self.clasificacion = clasificacion

    def clasificar(self, pregunta, anterior=None):
        return self.clasificacion


def test_el_clasificador_deja_su_fila_y_suma_en_la_alerta_diaria():
    repo = RepoMemoria()
    hecha = Clasificacion(0.9, {"datos": 0.8}, consumo=Consumo("typesafe", "jev-1.13.0", 900, 5, 0.3, 0.6))
    clasificador = ClasificadorConConsumo(ClasificadorFalso(hecha), repo, "produccion")
    with en_conversacion("c-1", "usuario-1"):
        assert clasificador.clasificar("¿qué es una turbera?") is hecha
    (fila,) = repo.registros
    assert (fila.componente, fila.origen, fila.proveedor, fila.modelo) == (
        "clasificador", "produccion", "typesafe", "jev-1.13.0")
    assert (fila.tokens_entrada, fila.tokens_salida, fila.latencia_s, fila.costo_usd) == (900, 5, 0.3, 0.6)
    assert (fila.conversacion_id, fila.usuario) == ("c-1", "usuario-1")

    LLMConConsumo(LLMFalso(), "orquestador", repo, "produccion").converse([], [])
    with en_conversacion(None, None, origen="evaluacion"):
        clasificador.clasificar("otra")
    hoy = datetime.now(ZONA).date()
    alerta = revisar_consumo_diario(repo, hoy, ZONA, umbral_usd=0.5, umbral_tokens=0)
    assert alerta.superada and alerta.total.llamadas == 2  # la de evaluación no cuenta
    assert alerta.total.costo_usd == pytest.approx(0.6012)


def test_el_clasificador_sin_llamada_no_deja_fila_y_un_registro_caido_no_lo_afecta():
    repo = RepoMemoria()
    sin_llamada = Clasificacion(causa="sin llave válida")
    assert ClasificadorConConsumo(ClasificadorFalso(sin_llamada), repo, "produccion").clasificar("x") is sin_llamada
    assert repo.registros == []
    hecha = Clasificacion(0.9, {}, consumo=Consumo("typesafe", "jev-1.13.0", 1, 1))
    assert ClasificadorConConsumo(ClasificadorFalso(hecha), RepoQueFalla(), "produccion").clasificar("x") is hecha


# ── conversacion_id ───────────────────────────────────────────────────────

@pytest.mark.parametrize("usuario, tiene_conversacion", [
    ("anonimo", False),
    ("anonimo-x", False),
    ("usuario-42", True),
    ("formulario-web-carga-42", True),
])
def test_conversacion_id_segun_el_formato_del_usuario(cliente, contenedor, usuario, tiene_conversacion):
    r = cliente.post("/chat", json={"message": "¿qué es COLFLUX?", "usuario": usuario})
    assert r.status_code == 200
    (fila,) = contenedor["repo"].registros
    if tiene_conversacion:
        assert uuid.UUID(fila.conversacion_id) and fila.usuario == usuario
    else:
        assert fila.conversacion_id is None and fila.usuario is None


def test_sin_usuario_en_el_chat_es_anonimo_sin_conversacion(cliente, contenedor):
    assert cliente.post("/chat", json={"message": "hola de nuevo"}).status_code == 200
    assert [(r.conversacion_id, r.usuario) for r in contenedor["repo"].registros] == [(None, None)]


@pytest.mark.parametrize("usuario, esperado", [
    ("anonimo", True), ("anonimo-x", True), ("Anonimo-123", True), ("", True), (None, True),
    ("usuario-42", False), ("formulario-web-carga-42", False), ("anonimos", False),
])
def test_es_anonimo(usuario, esperado):
    assert es_anonimo(usuario) is esperado


def test_misma_conversacion_dentro_de_la_ventana_y_nueva_despues():
    ahora = [datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc)]
    asignador = AsignadorConversaciones(RepoMemoria(), 30, reloj=lambda: ahora[0])
    primera = asignador.asignar("usuario-1")
    ahora[0] += timedelta(minutes=29)
    assert asignador.asignar("usuario-1") == primera  # la inactividad se cuenta desde el último mensaje
    ahora[0] += timedelta(minutes=29)
    assert asignador.asignar("usuario-1") == primera
    assert asignador.asignar("formulario-web-carga-1") not in (None, primera)  # otro usuario, otra
    ahora[0] += timedelta(minutes=31)
    assert asignador.asignar("usuario-1") not in (None, primera)


def test_tras_reiniciar_se_recupera_la_conversacion_del_registro():
    repo = RepoMemoria()
    ahora = datetime.now(timezone.utc)
    repo.registrar(RegistroConsumo("orquestador", "produccion", conversacion_id="c-previa", usuario="usuario-9"),
                   creado_en=ahora - timedelta(minutes=5))
    repo.registrar(RegistroConsumo("orquestador", "produccion", conversacion_id="c-vieja", usuario="usuario-8"),
                   creado_en=ahora - timedelta(minutes=50))
    asignador = AsignadorConversaciones(repo, 30)
    assert asignador.asignar("usuario-9") == "c-previa"
    assert asignador.asignar("usuario-8") != "c-vieja"


def test_si_el_registro_falla_se_empieza_una_conversacion_sin_lanzar(caplog):
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        conversacion = AsignadorConversaciones(RepoQueFalla(), 30).asignar("usuario-3")
    assert uuid.UUID(conversacion) and "no se pudo recuperar la conversación" in caplog.text


# ── el registro nunca hace fallar /chat ──────────────────────────────────

def test_con_repositorio_que_lanza_chat_responde_200_igual_y_se_registra_el_error(cliente, contenedor, caplog):
    bien = cliente.post("/chat", json={"message": "¿qué es COLFLUX?", "usuario": "usuario-5"})
    contenedor["repo"] = RepoQueFalla()
    for nombre in _CACHES:
        getattr(c, nombre).cache_clear()
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        mal = cliente.post("/chat", json={"message": "¿qué es COLFLUX?", "usuario": "usuario-6"})
    assert bien.status_code == mal.status_code == 200
    assert mal.json() == bien.json() and set(mal.json()) == CONTRATO_CHAT
    errores = [r for r in caplog.records if "no se pudo registrar la llamada de orquestador" in r.getMessage()]
    assert errores and errores[0].levelno == logging.ERROR and errores[0].exc_info


def test_chat_no_exige_ni_emite_campos_nuevos(cliente, contenedor):
    from app.api.schemas import ChatRequest, ChatResponse
    assert set(ChatRequest.model_fields) == {"message", "usuario", "token"}
    assert set(ChatResponse.model_fields) == CONTRATO_CHAT
    r = cliente.post("/chat", json={"message": "¿qué es COLFLUX?", "usuario": "usuario-5"})
    assert set(r.json()) == CONTRATO_CHAT
    cuerpo = r.text.lower()
    for oculto in ("consumo", "conversacion", "tokens", "costo", "usd", "groq", "modelo-x"):
        assert oculto not in cuerpo
    assert not any(h.lower().startswith("x-") for h in r.headers)
    assert contenedor["repo"].registros  # sí quedó registrado, pero solo del lado del servidor


# ── decorador de evaluación del ejecutor v0 ─────────────────────────────

def test_el_medidor_del_ejecutor_anota_tokens_una_sola_vez_con_el_registro_de_consumo(contenedor, monkeypatch):
    from app.adapters.llm.failover import FailoverProvider
    from evaluacion.ejecutar import app_en_proceso
    from evaluacion.medicion import LLMMedido

    # Como en producción: el proveedor del container es la cadena del FailoverProvider, que el
    # ejecutor observa para conocer la causa de cada rechazo.
    monkeypatch.setattr(c, "get_llm_provider", lru_cache(lambda: FailoverProvider([contenedor["llm"]])))

    with app_en_proceso(sesion_simulada=False) as proc:
        assert isinstance(proc.medido, LLMMedido)
        orquestador_llm = proc.orquestador._llm
        # El registro queda por fuera del medidor: el medidor ve cada llamada una vez.
        assert isinstance(orquestador_llm, LLMConConsumo) and orquestador_llm._interno is proc.medido
        proc.medido.iniciar()
        proc.orquestador.respond("¿qué es COLFLUX?", "eval-corrida-B01-abc123")
        llamadas = proc.medido.tomar()
    assert contenedor["llm"].llamadas == 1
    assert [(x.tokens_entrada, x.tokens_salida, x.proveedor) for x in llamadas] == [(100, 20, "groq")]
    assert [(r.componente, r.tokens_entrada, r.tokens_salida) for r in contenedor["repo"].registros] == [
        ("orquestador", 100, 20)]


# ── alerta diaria ─────────────────────────────────────────────────────────

def _fila(origen: str, costo: float, cuando: datetime, conversacion: str | None = "c1", tokens: int = 100):
    return RegistroConsumo("orquestador", origen, "groq", "m", tokens, 0, 0.1, costo, False, False, conversacion)


def test_limites_del_dia_en_la_zona_configurada():
    desde, hasta = limites_del_dia(date(2026, 12, 10), ZONA)
    assert desde == datetime(2026, 12, 10, 5, 0, tzinfo=timezone.utc)
    assert hasta - desde == timedelta(days=1)


def test_la_alerta_se_dispara_al_superar_el_umbral_solo_con_produccion(caplog):
    mediodia = datetime(2026, 12, 10, 17, 0, tzinfo=timezone.utc)
    repo = RepoMemoria()
    for _ in range(3):
        repo.registrar(_fila("evaluacion", 2.0, mediodia), creado_en=mediodia)
    repo.registrar(_fila("produccion", 0.5, mediodia), creado_en=mediodia)
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        alerta = revisar_consumo_diario(repo, date(2026, 12, 10), ZONA, umbral_usd=1.0, umbral_tokens=0)
    assert not alerta.superada and alerta.total.costo_usd == pytest.approx(0.5)  # 6 USD de evaluación no cuentan
    assert "alerta diaria" not in caplog.text

    repo.registrar(_fila("produccion", 0.5, mediodia), creado_en=mediodia)  # justo en el umbral: no supera
    assert not revisar_consumo_diario(repo, date(2026, 12, 10), ZONA, 1.0, 0).superada
    repo.registrar(_fila("produccion", 0.01, mediodia, "c2"), creado_en=mediodia)
    # Del día anterior (antes de la medianoche de Bogotá): no cuenta.
    repo.registrar(_fila("produccion", 9.0, mediodia), creado_en=datetime(2026, 12, 10, 4, 59, tzinfo=timezone.utc))
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        alerta = revisar_consumo_diario(repo, date(2026, 12, 10), ZONA, 1.0, 0)
    assert alerta.superada and alerta.total.costo_usd == pytest.approx(1.01)
    assert [t.conversacion_id for t in alerta.conversaciones] == ["c1", "c2"]
    (aviso,) = [r for r in caplog.records if "alerta diaria" in r.getMessage()]
    assert aviso.levelno == logging.WARNING and "produccion" in aviso.getMessage()


def test_la_alerta_por_tokens_y_sin_umbrales_no_alerta():
    hoy = datetime(2026, 12, 10, 17, 0, tzinfo=timezone.utc)
    repo = RepoMemoria()
    repo.registrar(_fila("produccion", None, hoy, tokens=5000), creado_en=hoy)
    assert revisar_consumo_diario(repo, date(2026, 12, 10), ZONA, 0, 4999).superada
    assert not revisar_consumo_diario(repo, date(2026, 12, 10), ZONA, 0, 0).superada


def test_script_de_alerta_sale_con_2_si_supera_y_0_si_no(capsys, monkeypatch, caplog):
    from app.scripts import alerta_consumo
    monkeypatch.setattr(settings, "consumo_zona_horaria", "America/Bogota")
    ahora = datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc)  # 3:00 del 11 en Bogotá
    ayer = datetime(2026, 12, 10, 20, 0, tzinfo=timezone.utc)
    repo = RepoMemoria()
    repo.registrar(_fila("produccion", 3.0, ayer), creado_en=ayer)
    repo.registrar(_fila("evaluacion", 50.0, ayer), creado_en=ayer)
    with caplog.at_level(logging.WARNING, logger="uvicorn.error"):
        assert alerta_consumo.main(["--dia", "ayer", "--umbral-usd", "2"], repo=repo, ahora=ahora) == 2
    assert "UMBRAL SUPERADO" in capsys.readouterr().out and "alerta diaria 2026-12-10" in caplog.text
    assert alerta_consumo.main(["--dia", "ayer", "--umbral-usd", "5"], repo=repo, ahora=ahora) == 0
    assert alerta_consumo.main(["--dia", "hoy", "--umbral-usd", "2"], repo=repo, ahora=ahora) == 0
    assert alerta_consumo.main(["--dia", "2026-12-10", "--umbral-usd", "2"], repo=repo, ahora=ahora) == 2
    with pytest.raises(SystemExit):
        alerta_consumo.main(["--dia", "anteayer"], repo=repo, ahora=ahora)


# ── tabla y reversión ─────────────────────────────────────────────────────

class ConexionFalsa:
    def __init__(self) -> None:
        self.sql: list[str] = []

    def execute(self, sql, *args, **kwargs):
        self.sql.append(" ".join(str(sql).split()))
        return MagicMock(fetchone=MagicMock(return_value=None))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_tabla_idempotente_con_indices_por_creado_en_y_conversacion():
    from app.db import session
    conn = ConexionFalsa()
    session.crear_consumo_llm(conn)
    assert all("IF NOT EXISTS" in s for s in conn.sql)
    assert any(s.startswith("CREATE TABLE IF NOT EXISTS consumo_llm") for s in conn.sql)
    assert any("ON consumo_llm (creado_en)" in s for s in conn.sql)
    assert any("ON consumo_llm (conversacion_id)" in s for s in conn.sql)


def test_init_schema_crea_consumo_llm(monkeypatch):
    from app.db import session
    conn = ConexionFalsa()
    monkeypatch.setattr(session, "get_connection", lambda: conn)
    session.init_schema()
    assert any(s.startswith("CREATE TABLE IF NOT EXISTS consumo_llm") for s in conn.sql)


def test_el_script_de_reversion_borra_solo_consumo_llm(capsys):
    from app.scripts import revertir_consumo_llm
    from evaluacion.guardias import escrituras

    conn = ConexionFalsa()
    assert revertir_consumo_llm.main([], conectar=lambda: conn) == 0
    assert conn.sql == []  # sin --aplicar no toca nada
    assert revertir_consumo_llm.main(["--aplicar"], conectar=lambda: conn) == 0
    assert conn.sql == ["DROP TABLE IF EXISTS consumo_llm"]
    assert {tabla for s in conn.sql for _, tabla in escrituras(s)} == {"consumo_llm"}
    assert "consumo_llm" in capsys.readouterr().out


def test_el_repositorio_postgres_escribe_solo_en_consumo_llm(monkeypatch):
    from app.adapters.persistence import postgres_consumo_repo as mod
    from evaluacion.guardias import escrituras

    conn = ConexionFalsa()
    monkeypatch.setattr(mod, "get_connection", lambda: conn)
    mod.PostgresConsumoRepository().registrar(_fila("produccion", 0.1, datetime.now(timezone.utc)))
    assert {tabla for s in conn.sql for _, tabla in escrituras(s)} == {"consumo_llm"}


# ── arquitectura ─────────────────────────────────────────────────────────

def test_el_puerto_esta_en_el_dominio_y_el_dominio_no_importa_adaptadores():
    assert (RAIZ / "app/domain/ports/consumo_repository.py").is_file()
    prohibidos = ("app.adapters", "app.bootstrap", "app.api", "app.db", "fastapi", "psycopg", "app.config")
    for archivo in (RAIZ / "app/domain").rglob("*.py"):
        arbol = ast.parse(archivo.read_text(encoding="utf-8"))
        for nodo in ast.walk(arbol):
            modulos = ([a.name for a in nodo.names] if isinstance(nodo, ast.Import)
                       else [nodo.module or ""] if isinstance(nodo, ast.ImportFrom) else [])
            for m in modulos:
                if archivo.name in ("consumo.py", "contexto.py", "consumo_repository.py", "models.py"):
                    assert not m.startswith(prohibidos), f"{archivo}: importa {m}"
                else:
                    assert not m.startswith("app.adapters"), f"{archivo}: importa {m}"
