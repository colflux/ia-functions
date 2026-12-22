"""Medición del clasificador con dobles: sin red, sin llave real y sin gasto."""

from __future__ import annotations

import json
import random
import shutil
from pathlib import Path

import pytest
import test_orquestador_caracterizacion as car
import yaml

from app.adapters.arquitectura.cargador import CARPETA, cargar_arquitectura
from app.config import settings
from app.domain.models import Consumo, Message, ModelReply
from app.domain.ports.clasificador_intencion import TEMAS, Clasificacion, ClasificadorIntencion
from app.domain.services.agent_orchestrator import AgentOrchestrator
from app.domain.services.piezas.turno import Rastro
from app.domain.services.tool_registry import ToolRegistry
from evaluacion import medir_intencion as m

PRECIOS = '{"jev-1.13.0": [2.0, 10.0]}'


def _esperados() -> dict[str, frozenset]:
    casos = [*m.casos_propios(m.AJUSTE), *m.casos_propios(m.COMPROBACION), *m.casos_banco()]
    return {c.texto: c.temas for c in casos}


class Doble(ClasificadorIntencion):
    """Contesta lo esperado: 0,9 a los temas y al «es del tema», 0,1 a lo demás. ``fallan``: cuántas
    llamadas responden «no disponible» antes de empezar a contestar."""

    def __init__(self, fallan: int = 0, causa: str = "tiempo agotado") -> None:
        self.llamadas: list[str] = []
        self.fallan, self.causa = fallan, causa
        self.esperados = _esperados()

    def clasificar(self, pregunta, anterior=None):
        self.llamadas.append(pregunta)
        consumo = Consumo(modelo="jev-1.13.0", tokens_entrada=1000, tokens_salida=10, latencia_s=0.2)
        if len(self.llamadas) <= self.fallan:
            return Clasificacion(causa=self.causa, consumo=consumo)
        temas = self.esperados[pregunta]
        if temas is None:
            temas = {"datos", "documentos"}
        return Clasificacion(es_del_tema=0.9 if temas else 0.1,
                             temas={t: 0.9 if t in temas else 0.1 for t in TEMAS}, consumo=consumo)


@pytest.fixture(autouse=True)
def llave_falsa(monkeypatch):
    monkeypatch.setattr(settings, "typesafe_api_key", "clave-falsa-0123456789")
    monkeypatch.setattr(settings, "precios_llm", {})


def _correr(salida: Path, doble: Doble | None, *opciones) -> int:
    def crear(llave, modelo):
        assert doble is not None, "no debía crear el clasificador"
        return doble
    return m.main(["--salida", str(salida), "--pausa", "0", *opciones], crear=crear)


def _informe(salida: Path) -> dict:
    return json.loads((salida / "informe.json").read_text(encoding="utf-8"))


def _distintas(*nombres) -> int:
    textos = m._textos_clasificador()
    return len({m.clave(c, "jev-1.13.0", textos) for n in nombres for c in m.casos_propios(n)})


# ── sin gasto por accidente ni dos veces ───────────────────────────────────

def test_sin_la_opcion_no_llama_y_dice_cuantas_y_cuanto(tmp_path, capsys):
    assert _correr(tmp_path, None, "--precios", PRECIOS) == 0
    salida = capsys.readouterr().out
    assert f"llamadas por hacer: {_distintas(m.AJUSTE, m.COMPROBACION)}." in salida
    assert "costo USD 0." in salida and "No se llamó a nadie" in salida
    assert list(tmp_path.iterdir()) == []


def test_sin_precio_no_inventa_un_costo(tmp_path, capsys):
    assert _correr(tmp_path, None) == 0
    assert "sin precio" in capsys.readouterr().out


def test_no_paga_dos_veces_y_recalcula_sin_llamar(tmp_path, capsys):
    primero = Doble()
    assert _correr(tmp_path, primero, "--llamar") == 0
    assert len(primero.llamadas) == _distintas(m.AJUSTE, m.COMPROBACION)
    umbrales = _informe(tmp_path)["umbrales"]

    assert _correr(tmp_path, None, "--llamar") == 0
    assert _correr(tmp_path, None) == 0
    assert _informe(tmp_path)["umbrales"] == umbrales
    assert "llamadas por hacer: 0." in capsys.readouterr().out


def test_las_fallidas_se_repiten_y_una_linea_cortada_no_estorba(tmp_path):
    assert _correr(tmp_path, Doble(fallan=2), "--llamar", "--solo-ajuste") == 0
    conjunto = _informe(tmp_path)["conjuntos"][m.AJUSTE]
    assert conjunto["sin_respuesta"] == 2 and conjunto["uso"]["fallidas"] == 2
    assert conjunto["metas"] == {"rechazos_falsos": None, "agente_equivocado": None}
    with (tmp_path / m.ARCHIVO_RESPUESTAS).open("a") as f:
        f.write('{"clave": "cort')

    segundo = Doble()
    assert _correr(tmp_path, segundo, "--llamar", "--solo-ajuste") == 0
    assert len(segundo.llamadas) == 2
    conjunto = _informe(tmp_path)["conjuntos"][m.AJUSTE]
    assert conjunto["sin_respuesta"] == 0
    # Lo pagado cuenta todas las llamadas, también las que fallaron.
    assert conjunto["uso"]["llamadas"] == _distintas(m.AJUSTE) + 2


def test_cambiar_una_descripcion_vuelve_a_pedir(tmp_path, monkeypatch, capsys):
    assert _correr(tmp_path, Doble(), "--llamar", "--solo-ajuste") == 0
    textos = m._textos_clasificador()
    monkeypatch.setattr(m, "_textos_clasificador", lambda: [*textos[:-1], textos[-1] + " otra"])
    capsys.readouterr()
    assert _correr(tmp_path, None, "--solo-ajuste") == 0
    assert f"llamadas por hacer: {_distintas(m.AJUSTE)}." in capsys.readouterr().out


@pytest.mark.parametrize("causa, llamadas", [("HTTP 401", 1), ("tiempo agotado", m.MAX_FALLAS_SEGUIDAS)])
def test_se_detiene_ante_las_fallas(tmp_path, causa, llamadas):
    doble = Doble(fallan=10**6, causa=causa)
    assert _correr(tmp_path, doble, "--llamar") == 2
    assert len(doble.llamadas) == llamadas


def test_sin_llave_no_crea_el_clasificador(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(settings, "typesafe_api_key", "COMPLETAR")
    assert _correr(tmp_path, None, "--llamar") == 2
    assert "TYPESAFE_API_KEY" in capsys.readouterr().err


def test_no_deja_resultados_donde_git_los_ve(capsys):
    dentro = m.CARPETA_PREGUNTAS / "salida"
    assert _correr(dentro, None, "--llamar") == 2
    assert not dentro.exists() and "público" in capsys.readouterr().err
    assert m.SALIDA_POR_DEFECTO.parent.name == "resultados"


# ── regla y umbrales ───────────────────────────────────────────────────────

def _r(es=0.9, **temas):
    return {"es_del_tema": es, "temas": {t: temas.get(t, 0.0) for t in TEMAS}}


@pytest.mark.parametrize("respuesta, seguimiento, ruta", [
    (_r(es=0.1, datos=0.9), False, "fuera"),
    (_r(es=0.1, datos=0.9), True, "datos"),
    (_r(datos=0.9, campo=0.9), False, "mixta"),
    (_r(datos=0.9, carga=0.9), False, "general"),
    (_r(), False, "general"),
])
def test_decidir(respuesta, seguimiento, ruta):
    assert m.decidir(respuesta, seguimiento, 0.3, 0.5)[0] == ruta


def test_los_umbrales_separan_y_rechazar_exige_mas_margen():
    casos = [m.Caso("d", "d", frozenset({"datos"})), m.Caso("f", "f", frozenset())]
    respuestas = [_r(es=0.8, datos=0.7, campo=0.4), _r(es=0.2, documentos=0.3)]
    filtro, intencion = m.proponer_umbrales(casos, respuestas)
    assert 0.2 < filtro <= min(0.5, 1 - intencion)
    assert 0.4 < intencion <= 0.7


def test_los_umbrales_salen_solo_de_ajuste(tmp_path, monkeypatch):
    vistos = []
    real = m.proponer_umbrales
    monkeypatch.setattr(m, "proponer_umbrales", lambda c, r: vistos.append(c) or real(c, r))
    assert _correr(tmp_path, Doble(), "--llamar", "--banco") == 0
    assert [c.id for c in vistos[-1]] == [c.id for c in m.casos_propios(m.AJUSTE)]


def test_cifras_fallas_y_metas(tmp_path, capsys):
    class ConErrores(Doble):
        def clasificar(self, pregunta, anterior=None):
            r = super().clasificar(pregunta, anterior)
            temas = self.esperados[pregunta]
            if temas == {"campo"}:  # en «comprobacion», todo campo se va a datos
                if pregunta in mal:
                    return Clasificacion(es_del_tema=0.9, temas={t: 0.9 if t == "datos" else 0.1 for t in TEMAS},
                                         consumo=r.consumo)
            return r

    comprobacion = m.casos_propios(m.COMPROBACION)
    mal = {c.texto for c in comprobacion if c.temas == {"campo"}}
    assert _correr(tmp_path, ConErrores(), "--llamar", "--banco", "--precios", PRECIOS) == 0
    conjuntos = _informe(tmp_path)["conjuntos"]

    c = conjuntos[m.COMPROBACION]
    validas = sum(not x.fuera for x in comprobacion)
    assert c["cifras"]["agente_equivocado"] == [len(mal), validas]
    assert c["cifras"]["rechazos_falsos"] == [0, validas]
    assert c["cifras"]["fuera_detectadas"] == [len(comprobacion) - validas] * 2
    assert c["cifras"]["mixtas_detectadas"] == [sum(x.mixta for x in comprobacion)] * 2
    assert c["metas"] == {"rechazos_falsos": True, "agente_equivocado": False}
    assert {f["id"] for f in c["fallas"]["agente_equivocado"]} == {x.id for x in comprobacion if x.texto in mal}
    assert conjuntos[m.AJUSTE]["metas"] == {"rechazos_falsos": True, "agente_equivocado": True}
    assert "metas" not in conjuntos[m.BANCO] and conjuntos[m.BANCO]["casos"] == len(m.casos_banco())
    assert c["uso"]["costo_usd"] == pytest.approx(len(comprobacion) * (1000 * 2 + 10 * 10) / 1e6)
    assert (c["uso"]["espera_mediana_s"], c["uso"]["espera_p95_s"]) == (0.2, 0.2)
    texto = capsys.readouterr().out
    assert "NO SE CUMPLE" in texto and "esperado campo, fue a datos" in texto


def test_con_el_adaptador_real_y_http_simulado(tmp_path, monkeypatch):
    httpx2 = pytest.importorskip("httpx2")
    peticiones = []

    def send(cliente, peticion, **_):
        peticiones.append(peticion)
        respuestas = {n: {"type": "noul", "noul": 0.9 if n in ("es_del_tema", "datos") else 0.1}
                      for n in ("es_del_tema", *TEMAS)}
        return httpx2.Response(200, request=peticion, json={
            "model": "jev-1.13.0", "usage": {"input_tokens": 900, "output_tokens": 5}, "answers": respuestas})

    monkeypatch.setattr(httpx2.Client, "send", send)
    assert m.main(["--salida", str(tmp_path), "--pausa", "0", "--solo-ajuste", "--llamar"]) == 0
    assert len(peticiones) == _distintas(m.AJUSTE)
    assert "clave-falsa" not in "".join(p.read_text(encoding="utf-8") for p in tmp_path.iterdir())


# ── la misma decisión que el motor ─────────────────────────────────────────

# Estas las resuelve el código antes de mirar los umbrales: el motor no clasifica y ``decidir``, que mide a
# JEV, sí lo hace. Es la única diferencia y es a propósito.
SIN_CLASIFICAR = {
    "dictado": {"A-CAR01", "A-CAR12", "C-CAR01", "C-CAR10"},    # a «carga» por una regla
    "excel": {"A-SEG11", "C-DAT12"},                            # al general, que arma el archivo
    "texto fijo": {"A-DOC07", "C-MIX19", "C-FUE06"},            # saludos y demás: ni siquiera hay ruta
}
RUTA_SIN_CLASIFICAR = {"dictado": "carga", "excel": "por_defecto", "texto fijo": None}


class _Guion(ClasificadorIntencion):
    respuesta: Clasificacion

    def clasificar(self, pregunta, anterior=None):
        return self.respuesta


class _Modelo:
    def converse(self, messages, tools, system=None):
        return ModelReply(text="respuesta")


@pytest.mark.parametrize("filtro,intencion", [(None, None), (0.2, 0.6), (0.5, 0.5)])
def test_decide_la_misma_ruta_que_los_pasos_del_motor(tmp_path, filtro, intencion):
    """Con las preguntas propias y respuestas simuladas, muchas justo en el umbral. ``None``: los
    umbrales con que quedó ``agentes.yaml``."""
    carpeta = tmp_path / "arquitecturas"
    shutil.copytree(CARPETA, carpeta, ignore=shutil.ignore_patterns("*.py", "__pycache__"))
    datos = yaml.safe_load((carpeta / "agentes.yaml").read_text(encoding="utf-8"))
    pasos = {k: v for p in datos["entradas"]["texto"]["pasos"] if isinstance(p, dict) for k, v in p.items()}
    if filtro is None:
        filtro, intencion = pasos["filtro_tema"]["umbral"], pasos["clasificar_intencion"]["umbral"]
    pasos["filtro_tema"]["umbral"], pasos["clasificar_intencion"]["umbral"] = filtro, intencion
    (carpeta / "agentes.yaml").write_text(yaml.safe_dump(datos, allow_unicode=True), encoding="utf-8")

    guion, azar = _Guion(), random.Random(7)
    conversaciones = car._Conversaciones([], None)
    motor = AgentOrchestrator(_Modelo(), ToolRegistry([car._Herramientas({})]), conversaciones,
                              definicion=cargar_arquitectura("agentes", carpeta), clasificador=guion)

    def cerca(umbral: float) -> float:
        return azar.choice([0.0, umbral - 0.001, umbral, umbral + 0.001, 1.0])

    por_codigo = {i: motivo for motivo, ids in SIN_CLASIFICAR.items() for i in ids}
    vistas = set()
    for caso in [*m.casos_propios(m.AJUSTE), *m.casos_propios(m.COMPROBACION)]:
        conversaciones.historial = ([Message("user", caso.anterior), Message("assistant", "Listo.")]
                                    if caso.anterior else [])
        for _ in range(4):
            fila = {"es_del_tema": cerca(filtro), "temas": {t: cerca(intencion) for t in TEMAS}}
            guion.respuesta = Clasificacion(fila["es_del_tema"], fila["temas"])
            rastro = Rastro()
            motor.respond(caso.texto, "ana", rastro=rastro)
            if caso.id in por_codigo:
                assert (rastro.ruta, rastro.clasificada) == (RUTA_SIN_CLASIFICAR[por_codigo[caso.id]], False), caso.id
                continue
            ruta, si = m.decidir(fila, caso.anterior is not None, filtro, intencion)
            vistas.add(ruta)
            assert rastro.ruta == ("por_defecto" if ruta == "general" else ruta), (caso.id, fila)
            if ruta != "fuera":  # a la que no es del tema el motor ya no le mira los temas
                assert set(rastro.temas) == si, (caso.id, fila)
    assert vistas == {*TEMAS, "mixta", "general", "fuera"}
