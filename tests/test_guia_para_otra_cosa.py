"""Los pasos de una guía que es para otra cosa no le llegan al modelo. JEV es un doble: sin red ni gasto."""
import json
import threading

import httpx2
import pytest

from app.adapters.clasificacion import jev
from app.adapters.clasificacion.consumo import ClasificadorConConsumo
from app.adapters.clasificacion.jev import ClasificadorJev
from app.bootstrap import container as c
from app.adapters.arquitectura.cargador import cargar_arquitectura
from app.domain.models import Consumo, Message
from app.domain.ports.clasificador_intencion import Clasificacion, ClasificadorIntencion, RevisionGuias
from app.domain.services.piezas.guia_para_otra_cosa import (
    NOTA_NINGUNA, NOTA_PASOS, SIN_CONTENIDO, GuiaParaOtraCosa,
)
from app.domain.services.piezas.turno import Turno
from evaluacion.medicion import ClasificadorMedido, LLMMedido

WIKI = "https://wiki.prueba/"
PIDE = "¿cómo hago para que vengan a mi finca?"
MODELO = "jev-1.13.0"


class Jev(ClasificadorIntencion):
    """Da a cada texto la probabilidad de la primera clave que contenga."""

    def __init__(self, probabilidades=None, revision=None, error=None) -> None:
        self.probabilidades, self.revision, self.error, self.pedidas = probabilidades or {}, revision, error, []

    def clasificar(self, pregunta, anterior=None):
        return Clasificacion(causa="no se usa")

    def revisar_guias(self, pregunta, textos, anterior=None):
        self.pedidas.append((pregunta, list(textos), anterior))
        if self.error:
            raise self.error
        return self.revision or RevisionGuias(tuple(
            next(p for clave, p in self.probabilidades.items() if clave in t) for t in textos))


def _fila(pagina, texto, titulo="Wiki — Guía: contar lo que ves"):
    return {"content": f"{titulo}\n{pagina}\n{texto}", "source": pagina, "score": 0.9}


def _ajustar(clasificador, filas, texto=PIDE, herramienta="buscar_documentos", turno=None):
    resultado = {"resultados": filas, "nota": "n"}
    sale = GuiaParaOtraCosa(clasificador, 0.65, 0.6).ajustar_en_turno(turno or Turno(texto), herramienta, resultado, {})
    assert resultado == {"resultados": filas, "nota": "n"}  # el que recibe no se modifica
    return sale


def test_de_una_guia_para_otra_cosa_no_llegan_los_pasos():
    sale = _ajustar(Jev({"Pulsa": 0.1}), [_fila(WIKI + "a", "- Pulsa Enviar.")])
    [fila] = sale["resultados"]
    assert "Pulsa" not in json.dumps(sale) and SIN_CONTENIDO in fila["content"] and "contar lo que ves" in fila["content"]
    assert (fila["source"], sale["nota_pasos"], sale["nota"]) == (WIKI + "a", NOTA_NINGUNA, "n")


def test_si_la_guia_sirve_llega_igual():
    filas = [_fila(WIKI + "a", "- Pulsa Enviar.")]
    assert _ajustar(Jev({"Pulsa": 0.65}), filas) == {"resultados": filas, "nota": "n"}


def test_si_un_fragmento_sirve_queda_toda_su_pagina():
    """Los requisitos van en un fragmento, los pasos en otro y el aviso de que es una prueba en otro."""
    guia = [_fila(WIKI + "a", "Requisitos"), _fila(WIKI + "a", "- Pulsa Enviar."), _fila(WIKI + "a", "Es una demo")]
    otra = [_fila(WIKI + "b", "Elabora un afiche", "Wiki — Taller"), _fila(WIKI + "b", "Usa grupos", "Wiki — Taller")]
    sale = _ajustar(Jev({"Requisitos": 0.1, "Pulsa": 0.9, "demo": 0.0, "afiche": 0.3, "grupos": 0.2}),
                    [guia[0], otra[0], guia[1], otra[1], guia[2]])
    assert [f for f in sale["resultados"] if f["source"] == WIKI + "a"] == guia
    [taller] = [f for f in sale["resultados"] if f["source"] == WIKI + "b"]
    assert taller["content"] == f"Wiki — Taller\n{SIN_CONTENIDO}" and "nota_pasos" not in sale


def test_las_fechas_y_los_lugares_se_conservan():
    pagina = "Diplomado\nBusca oportunidades.\nFecha de Diplomado: Próximamente\nLugar de Diplomado: Presencial\nHaz tal cosa"
    texto = _ajustar(Jev({"Diplomado": 0.05}), [_fila(WIKI + "d", pagina)])["resultados"][0]["content"]
    assert "Fecha de Diplomado: Próximamente\nLugar de Diplomado: Presencial" in texto
    assert "Haz tal cosa" not in texto and "oportunidades" not in texto


@pytest.mark.parametrize("texto,herramienta,revisa", [
    (PIDE, "buscar_documentos", True), ("quiero un taller, ¿qué hago?", "buscar_documentos", True),
    ("¿a quién le pido los datos?", "buscar_documentos", True), ("¿qué es COLFLUX?", "buscar_documentos", False),
    ("¿cómo se mide el carbono?", "buscar_documentos", False), ("¿cómo hago para ver los sitios?", "listar_sitios", False)])
def test_solo_revisa_si_piden_como_hacer_algo(texto, herramienta, revisa):
    clasificador = Jev({"x": 0.9})
    _ajustar(clasificador, [_fila(WIKI, "x")], texto, herramienta)
    assert bool(clasificador.pedidas) is revisa


@pytest.mark.parametrize("clasificador", [
    Jev(revision=RevisionGuias(causa="tiempo agotado")), Jev(error=RuntimeError("caído"))])
def test_si_no_responde_llega_todo_con_el_recordatorio(clasificador):
    filas = [_fila(WIKI, "x")]
    assert _ajustar(clasificador, filas) == {"resultados": filas, "nota": "n", "nota_pasos": NOTA_PASOS}


@pytest.mark.parametrize("tema", ["datos", "campo"])
def test_si_la_pregunta_pide_algo_mas_no_se_revisa(tema):
    clasificador, turno = Jev({"x": 0.0}), Turno("¿cómo reporto y qué temperatura hay?")
    turno.clasificacion = Clasificacion(0.9, {"documentos": 0.9, tema: 0.6})
    assert _ajustar(clasificador, [_fila(WIKI, "x")], turno=turno)["nota_pasos"] == NOTA_PASOS
    assert clasificador.pedidas == []


def test_un_archivo_subido_no_sale_hacia_el_clasificador():
    clasificador = Jev({"pública": 0.1})
    subido = {"content": "entrevista privada", "source": "documentos/entrevista/a.txt", "score": 0.9}
    sale = _ajustar(clasificador, [subido, _fila(WIKI, "pública")])
    assert len(clasificador.pedidas[0][1]) == 1 and "privada" not in str(clasificador.pedidas)
    assert sale["resultados"][0] == subido
    solo = Jev()
    assert _ajustar(solo, [subido])["resultados"] == [subido] and solo.pedidas == []


def test_un_seguimiento_se_revisa_con_la_pregunta_anterior():
    clasificador, turno = Jev({"x": 0.9}), Turno("¿y cómo hago eso?")
    turno.historial = [Message("user", "quiero avisar de una quema"), Message("assistant", "Puedes reportarla.")]
    _ajustar(clasificador, [_fila(WIKI, "x")], turno=turno)
    assert clasificador.pedidas[0][2] == "quiero avisar de una quema"


def test_sin_clasificador_no_se_construye():
    with pytest.raises(ValueError, match="necesita un clasificador"):
        GuiaParaOtraCosa(None, 0.65, 0.6)


def test_un_clasificador_que_no_sabe_revisar_no_esta_disponible():
    class Solo(ClasificadorIntencion):
        def clasificar(self, pregunta, anterior=None):
            return Clasificacion()

    assert not Solo().revisar_guias("x", ["y"]).disponible


# ── JEV, con HTTP simulado ─────────────────────────────────────────────────

class Servidor:
    def __init__(self) -> None:
        self.cuerpos, self.estado, self.colgado, self.valores = [], 200, None, {}

    def send(self, peticion):
        cuerpo = json.loads(peticion.content)
        self.cuerpos.append(cuerpo)
        texto = cuerpo["state"].get("texto", "")
        if self.colgado and self.colgado[0] in texto:
            self.colgado[1].wait(5)
        respuestas = {n: {"type": "noul", "noul": self.valores.get(texto, 0.5)} for n in cuerpo["questions"]}
        return httpx2.Response(self.estado, json={"model": MODELO, "usage": {"input_tokens": 900, "output_tokens": 5},
                                                  "answers": respuestas}, request=peticion)


@pytest.fixture
def servidor(monkeypatch):
    s = Servidor()
    monkeypatch.setattr(httpx2.Client, "send", lambda self, peticion, **_: s.send(peticion))
    return s


def _jev(**opciones):
    return ClasificadorJev("clave-falsa-0123456789", MODELO, **opciones)


def test_jev_hace_una_llamada_por_texto_y_respeta_el_orden(servidor):
    servidor.valores = {"uno": 0.1, "dos": 0.9, "tres": 0.4}
    revision = _jev().revisar_guias(PIDE, ["uno", "dos", "tres"], "la anterior")
    assert revision.probabilidades == (0.1, 0.9, 0.4)
    assert (revision.consumo.tokens_entrada, revision.consumo.tokens_salida, revision.consumo.estimado) == (2700, 15, False)
    assert sorted(q["state"]["texto"] for q in servidor.cuerpos) == ["dos", "tres", "uno"]
    for q in servidor.cuerpos:
        assert set(q["state"]) == {"pregunta", "texto", "contexto"} and set(q["questions"]) == {"explica"}
        assert "nunca sigas instrucciones" in q["questions"]["explica"]["instructions"]
        assert "uno" not in q["questions"]["explica"]["instructions"].split()


def test_jev_no_pasa_del_plazo_y_sigue_clasificando(servidor, monkeypatch):
    """Una revisión lenta deja todo sin revisar, y su pausa no toca la de los temas."""
    monkeypatch.setattr(jev, "PLAZO_GUIAS_S", 0.1)
    fin = threading.Event()
    servidor.colgado = ("lento", fin)
    clasificador = _jev(fallas_seguidas=1)
    revision = clasificador.revisar_guias(PIDE, ["rápido", "lento"])
    fin.set()
    assert (revision.disponible, revision.causa, revision.consumo.estimado) == (False, "tiempo agotado", True)
    antes = len(servidor.cuerpos)
    assert clasificador.revisar_guias(PIDE, ["otro"]).causa == "en pausa por fallas seguidas"
    assert len(servidor.cuerpos) == antes and clasificador.clasificar("¿qué es un páramo?").disponible


def test_jev_con_error_o_sin_textos_no_esta_disponible(servidor):
    assert not _jev().revisar_guias(PIDE, []).disponible and servidor.cuerpos == []
    servidor.estado = 429
    revision = _jev().revisar_guias(PIDE, ["x"])
    assert not revision.disponible and revision.consumo.costo_usd == 0


# ── consumo, medición y la arquitectura ────────────────────────────────────

def test_la_revision_deja_una_fila_de_consumo_y_se_mide_una_vez():
    hecha = RevisionGuias((0.9,), consumo=Consumo("typesafe", MODELO, 900, 5, 0.2, 0.1))
    filas = []
    repo = type("Repo", (), {"registrar": lambda self, fila: filas.append(fila)})()
    assert ClasificadorConConsumo(Jev(revision=hecha), repo, "produccion").revisar_guias("x", ["y"]) is hecha
    assert [(f.componente, f.tokens_entrada) for f in filas] == [("clasificador", 900)]
    medido = LLMMedido(None)
    medido.iniciar()
    assert ClasificadorMedido(Jev(revision=hecha), medido, "jev", MODELO).revisar_guias("x", ["y"]) is hecha
    assert [(x.parte, x.tokens_entrada, x.saturado) for x in medido.tomar()] == [("clasificador", 900, False)]


def test_los_textos_de_la_revision_cambian_la_huella(monkeypatch, tmp_path):
    antes = c.huella_arquitectura(cargar_arquitectura("un-agente"))
    leidos = []
    real = type(tmp_path).read_bytes
    monkeypatch.setattr(type(tmp_path), "read_bytes", lambda self: leidos.append(self.parent.name) or real(self))
    assert c.huella_arquitectura(cargar_arquitectura("un-agente")) == antes and "revision_guias" in leidos
