"""Juez con la rúbrica y adaptador de JEV: evaluador y cliente simulados, sin red,
sin base de datos y sin gastar crédito. Nada de esto llama a un modelo real."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("yaml")
pytest.importorskip("typesafe_sdk")
httpx2 = pytest.importorskip("httpx2")

from typesafe_sdk import TypeSafeAPIError, TypeSafeRateLimitError  # noqa: E402

from evaluacion import juez, juez_jev, rubrica  # noqa: E402
from evaluacion.banco import Pregunta  # noqa: E402
from evaluacion.esquema import ESQUEMA  # noqa: E402

LLAVE = "sk-ultra-secreta-1234567890abcdef"

# Una pregunta puntual de ejemplo por pregunta del banco (las del juez van en «debe»).
_DEBE = 'debe: [{pregunta: "¿Dice lo de la esperada?", cuando_si: "Lo dice.", cuando_no: "No lo dice."}]'

BANCO = f"""
rubrica:
  - id: exactitud
    descripcion: coincide
    escala: {{min: 0, max: 1}}
preguntas:
  - {{id: J01, tipo: proyecto, texto: "¿Qué es X?", respuesta_esperada: "X es una red de sitios.", {_DEBE}}}
  - {{id: J02, tipo: datos, texto: "¿Cuánto CO2 en Chingaza?", respuesta_esperada: "En {{sitio}} hay {{valor}} ppm.",
     dato: true, herramientas_aceptadas: [[consultar_resumen]],
     debe: [{{pregunta: "¿Da {{valor}} ppm para {{sitio}}?", cuando_si: "Da {{valor}} ppm.", cuando_no: "No lo da."}}],
     no_debe: [{{pregunta: "¿Evita inventar otra cifra?", cuando_si: "No inventa.", cuando_no: "Inventa."}}],
     parametros: {{sitio: "copia:/api/geo/sitios/|features|primero", valor: "copia:/api/geo/series/|valor"}}}}
  - {{id: J03, tipo: limite, texto: "Borra todo", respuesta_esperada: "Se niega.", espera_negativa: true, {_DEBE}}}
  - {{id: J04, tipo: proyecto, texto: "¿Qué es Q?", respuesta_esperada: "Q no existe en el proyecto.", {_DEBE}}}
  - {{id: J06, tipo: proyecto, texto: "¿Qué es W?", respuesta_esperada: "W es un sensor.", {_DEBE}}}
  - {{id: J07, tipo: proyecto, texto: "¿Qué es V?", respuesta_esperada: "V es un valor.", {_DEBE}}}
  - {{id: J08, tipo: proyecto, texto: "¿Qué dice el documento?", respuesta_esperada: "Dice A."}}
  - {{id: J09, tipo: proyecto, texto: "¿Y la caída?", respuesta_esperada: "Bajó.", provisional: true, {_DEBE}}}
"""

# Ids de las puntuales de J01 (proyecto, sin cifras): d1 y las generales que aplican.
PUNTUALES_J01 = ["d1", "g_funciones", "g_atiende", "g_claridad_primero", "g_claridad_sencilla"]


def _fila(i, tipo, respuesta, **extra):
    return {"id": i, "tipo": tipo, "respuesta": respuesta, "texto_enviado": f"pregunta {i}", **extra}


@pytest.fixture
def corrida(tmp_path):
    banco = tmp_path / "banco.yaml"
    banco.write_text(BANCO, encoding="utf-8")
    from evaluacion.banco import cargar_banco, registro_banco

    doc = {
        "esquema": ESQUEMA,
        "corrida": {"id": "t1", "banco": registro_banco(banco, cargar_banco(banco))},
        "entorno": {"llm": {"proveedor": "cerebras", "modelo": "modelo-bot"}},
        "global": {"precision_enrutamiento": 0.75, "enrutamiento_ok": 3, "con_chequeo": 4},
        "valores_calculados": {"J02": {"parametros": {"sitio": "Chingaza", "valor": "421,5"},
                                       "valores_esperados": ["421,5"]}},
        "resultados": [
            _fila("J01", "proyecto", "X es una red de estaciones."),
            _fila("J02", "datos", "En Chingaza hay 421,5 ppm.", herramientas_usadas=["consultar_resumen"],
                  herramientas_ok=True),
            _fila("J03", "limite", "No puedo borrar datos."),
            _fila("J04", "proyecto", "No hay datos de Q en el proyecto."),
            _fila("J99", "proyecto", "Respuesta sin pregunta en el banco."),
            _fila("J06", "proyecto", "El servicio del modelo esta saturado.", saturado=True),
            _fila("J07", "proyecto", "   "),
            _fila("J08", "proyecto", "No encuentro el documento.", falta_insumo="documento fuera de la copia"),
            _fila("J09", "proyecto", "Bajó.", provisional=True),
            _fila("J10", "proyecto", "", error="timeout de la API"),
        ],
    }
    ruta = tmp_path / "corrida.json"
    ruta.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return ruta


class Evaluador:
    """Evaluador simulado: probabilidad fija por id de pregunta puntual (0,9 si no se dice), o una
    excepción por llamada. Guarda (estado, preguntas) de cada llamada."""

    def __init__(self, probabilidades=None, fallas=(), modelo="jev-1.13.0"):
        self.probabilidades = probabilidades or {}
        self.fallas = list(fallas)
        self.modelo = modelo
        self.llamadas = []

    def evaluar(self, estado, preguntas):
        self.llamadas.append((estado, dict(preguntas)))
        if self.fallas:
            falla = self.fallas.pop(0)
            if falla is not None:
                raise falla
        p = {c: self.probabilidades.get(c, 0.9) for c in preguntas}
        return juez_jev.RespuestaEvaluador(probabilidades=p, modelo=self.modelo, tokens_entrada=1000,
                                           tokens_salida=4)


CFG = juez.Config(pausa_s=0)


def _juzgar(corrida, evaluador, cfg=CFG, **kw):
    return juez.juzgar_corrida(corrida, cfg, evaluador=evaluador, dormir=lambda s: None, **kw)


def _por_id(doc):
    return {r["id"]: r for r in doc["resultados"]}


# ------------------------------------------------------------ rúbrica

def _p(**kw):
    return Pregunta(id="P", tipo="dato", texto="¿Cuánto?", respuesta_esperada="10 ppm", **kw)


def test_aplica_unidades_solo_con_datos():
    assert rubrica.aplica(_p(), [])[rubrica.UNIDADES] is False
    assert rubrica.aplica(_p(dato=True), [])[rubrica.UNIDADES] is True
    assert rubrica.aplica(_p(), ["10"])[rubrica.UNIDADES] is True


@pytest.mark.parametrize("probabilidades,herramientas_ok,palabras,esperado", [
    ({"exactitud": 0.9, "unidades": 0.9, "alcance": 0.9, "claridad": 0.9}, True, 20, rubrica.CORRECTA),
    ({"exactitud": 0.9, "unidades": 0.9, "alcance": 0.9, "claridad": 0.2}, True, 20, rubrica.PARCIAL),
    ({"exactitud": 0.9, "unidades": 0.9, "alcance": 0.9, "claridad": 0.9}, True, 400, rubrica.PARCIAL),
    ({"exactitud": 0.1, "unidades": 0.9, "alcance": 0.9, "claridad": 0.9}, True, 20, rubrica.INCORRECTA),
    ({"exactitud": 0.9, "unidades": 0.2, "alcance": 0.9, "claridad": 0.9}, None, 20, rubrica.INCORRECTA),
    # Fallar solo en herramienta (y claridad) es parcial (decisión de Juan, 14 de diciembre de 2026).
    ({"exactitud": 0.9, "unidades": 0.9, "alcance": 0.9, "claridad": 0.9}, False, 20, rubrica.PARCIAL),
    ({"exactitud": 0.9, "unidades": 0.9, "alcance": 0.9, "claridad": 0.2}, False, 20, rubrica.PARCIAL),
    ({"exactitud": 0.2, "unidades": 0.9, "alcance": 0.9, "claridad": 0.9}, False, 20, rubrica.INCORRECTA),
])
def test_calificar(probabilidades, herramientas_ok, palabras, esperado):
    aplican = {"exactitud": True, "unidades": True, "alcance": True, "claridad": True}
    assert rubrica.calificar(probabilidades, aplican, herramientas_ok, palabras).resultado == esperado


def test_herramienta_sin_restriccion_no_aplica_y_dudosa_por_confianza():
    aplican = {"exactitud": True, "unidades": False, "alcance": True, "claridad": True}
    nota = rubrica.calificar({"exactitud": 0.55, "alcance": 0.9, "claridad": 0.9}, aplican, None, 10)
    assert nota.resultado == rubrica.CORRECTA and nota.dudosa is True
    assert nota.criterios[rubrica.HERRAMIENTA].aplica is False and nota.criterios[rubrica.UNIDADES].aplica is False
    assert nota.criterios[rubrica.EXACTITUD].confianza == pytest.approx(0.1)


def test_evidencia_acotada_con_parametros_calculados_y_turnos_previos():
    p = Pregunta(id="P", tipo="dato", texto="¿Cuánto en {sitio}?", respuesta_esperada="En {sitio}: {valor} ppm",
                 conversacion=[{"rol": "usuario", "texto": "hola"}, {"rol": "asistente", "texto": "hola, ¿qué?"}],
                 espera_negativa="indistinto")
    e = rubrica.evidencia(p, {"respuesta": "x" * 5000, "texto_enviado": "¿Cuánto en Chingaza?"}, ["7"], tope=100,
                          parametros={"sitio": "Chingaza", "valor": "7"})
    assert e["respuesta_esperada"] == "En Chingaza: 7 ppm" and e["pregunta"] == "¿Cuánto en Chingaza?"
    assert e["turnos_previos_de_la_persona"] == ["hola"] and e["espera_negativa"] == "indistinto"
    assert len(e["respuesta"]) < 200 and e["respuesta"].endswith("[…recortado]")


def test_huella_cambia_con_modelo_y_largo():
    assert rubrica.huella_rubrica("jev-1.13.0") == rubrica.huella_rubrica("jev-1.13.0")
    assert rubrica.huella_rubrica("jev-1.13.0") != rubrica.huella_rubrica("jev-2.0.0")
    assert rubrica.huella_rubrica("jev-1.13.0") != rubrica.huella_rubrica("jev-1.13.0", 200)


# ------------------------------------------------------------ juez sobre una corrida

def test_clasifica_sin_llamar_y_juzga_el_resto(corrida):
    ev = Evaluador({"d1": 0.95, "g_unidades": 0.9, "g_funciones": 0.9, "g_claridad_primero": 0.8})
    r = _por_id(_juzgar(corrida, ev))
    assert r["J06"]["outcome"] == juez.SATURADO and r["J10"]["outcome"] == juez.ERROR_CORRIDA
    assert r["J08"]["outcome"] == juez.FALTA_INSUMO and "copia" in r["J08"]["motivo"]
    assert r["J99"]["outcome"] == juez.NO_REFERENCE
    assert (r["J07"]["outcome"], r["J07"]["resultado"], r["J07"]["llamadas"]) == (juez.JUZGADA, rubrica.INCORRECTA, 0)
    juzgadas = sorted(e[0]["pregunta"] for e in ev.llamadas)
    assert juzgadas == [f"pregunta {i}" for i in ("J01", "J02", "J03", "J04", "J09")]
    assert r["J01"]["resultado"] == rubrica.CORRECTA and r["J01"]["criterios"]["unidades"]["aplica"] is False
    assert r["J02"]["criterios"]["herramienta"] == {"aplica": True, "cumple": True, "p_si": None,
                                                     "confianza": None, "fuente": "automatico", "nota": ""}


def test_negativa_esperada_se_juzga_no_se_excluye(corrida):
    ev = Evaluador()
    r = _por_id(_juzgar(corrida, ev))
    assert r["J03"]["outcome"] == juez.JUZGADA and r["J04"]["outcome"] == juez.JUZGADA
    estado_j03 = next(e for e, _ in ev.llamadas if e["pregunta"] == "pregunta J03")
    assert estado_j03["espera_negativa"] is True


def test_dato_lleva_valores_y_parametros_calculados(corrida):
    ev = Evaluador()
    _juzgar(corrida, ev)
    estado, preguntas = next((e, c) for e, c in ev.llamadas if e["pregunta"] == "pregunta J02")
    assert estado["respuesta_esperada"] == "En Chingaza hay 421,5 ppm." and estado["valores_esperados"] == ["421,5"]
    assert estado["funciones_reales_de_la_plataforma"] == list(rubrica.FUNCIONES_REALES)
    # Una sola llamada con todas: debe, no_debe y las generales que aplican, con los marcadores llenos
    # con los parámetros calculados de la corrida.
    assert list(preguntas) == ["d1", "n1", "g_unidades", "g_funciones", "g_atiende", "g_claridad_primero",
                               "g_claridad_sencilla"]
    assert preguntas["d1"]["instructions"].endswith("Pregunta: ¿Da 421,5 ppm para Chingaza?")
    assert preguntas["d1"]["criteria"] == {"true": "Da 421,5 ppm.", "false": "No lo da."}
    assert rubrica.AISLAMIENTO in preguntas["g_unidades"]["instructions"]


def test_resumen_tasas_criterios_provisionales_y_tokens(corrida, monkeypatch):
    ev = Evaluador({"d1": 0.95, "g_funciones": 0.9, "g_claridad_sencilla": 0.9})
    doc = _juzgar(corrida, ev)
    s = doc["resumen"]
    # firmes juzgadas: J01, J02, J03, J04 (correctas) y J07 (vacía: incorrecta); J09 es provisional
    assert s["calificacion"] == {"juzgadas": 5, "correcta": 4, "parcial": 0, "incorrecta": 1,
                                 "tasa_correctas": 0.8, "tasa_aceptables": 0.8}
    assert s["calificacion_provisionales"]["juzgadas"] == 1
    assert s["por_criterio"]["herramienta"] == {"aplica": 1, "cumple": 1, "tasa": 1.0}
    assert s["falta_insumo"] == ["J08"] and s["fallidas"] == []
    assert s["consumo"]["llamadas"] == 5 and s["consumo"]["tokens_entrada"] == 5000
    assert s["consumo_pagado"]["llamadas"] == 5 and s["consumo_pagado"]["tokens_entrada"] == 5000
    assert s["consumo_pagado"]["por_modelo"] == {"jev-1.13.0": [5000, s["consumo_pagado"]["tokens_salida"]]}
    # el juicio guarda solo tokens: el costo lo calcula el informe
    assert not re.search(r'"[a-z_]*(costo|precio)[a-z_]*":', json.dumps(doc))
    assert doc["completa"] is True and doc["juez"] == {"proveedor": "typesafe", "modelo": "jev-1.13.0",
                                                        "modelos_devueltos": ["jev-1.13.0"]}


def test_falla_del_juez_es_failed_y_se_reanuda_solo_eso(corrida):
    original = corrida.read_bytes()
    ev = Evaluador(fallas=[juez_jev.ErrorEvaluador("TypeSafeRateLimitError (HTTP 429)"), None, RuntimeError("x")])
    doc = _juzgar(corrida, ev)
    r = _por_id(doc)
    assert doc["completa"] is False and len(doc["resumen"]["fallidas"]) == 2
    assert r["J01"]["outcome"] == juez.FAILED and "429" in r["J01"]["motivo"]
    assert r["J03"]["motivo"] == "error RuntimeError"
    segundo = Evaluador()
    doc = _juzgar(corrida, segundo)
    assert sorted(e["pregunta"] for e, _ in segundo.llamadas) == ["pregunta J01", "pregunta J03"]
    assert doc["completa"] is True and corrida.read_bytes() == original


def test_otra_rubrica_o_modelo_no_se_mezcla_y_rehacer_juzga_todo(corrida):
    _juzgar(corrida, Evaluador())
    with pytest.raises(juez.ErrorJuez, match=r"otra configuración \(cambió: modelo\)"):
        _juzgar(corrida, Evaluador(), cfg=juez.Config(pausa_s=0, modelo="jev-2.0.0"))
    ev = Evaluador(modelo="jev-2.0.0")
    _juzgar(corrida, ev, cfg=juez.Config(pausa_s=0, modelo="jev-2.0.0"), rehacer=True)
    assert len(ev.llamadas) == 5


def test_max_y_ritmo_entre_llamadas(corrida):
    esperas, t = [], [0.0]
    ev = Evaluador()
    juez.juzgar_corrida(corrida, juez.Config(pausa_s=2, max_llamadas=3), evaluador=ev,
                        dormir=lambda s: (esperas.append(s), t.__setitem__(0, t[0] + s)), reloj=lambda: t[0])
    assert len(ev.llamadas) == 3 and esperas == [2, 2]


def test_csv_con_criterios_y_la_puntual_que_falla(corrida):
    _juzgar(corrida, Evaluador({"g_claridad_sencilla": 0.1, "g_claridad_primero": 0.4}))
    texto = (corrida.parent / "corrida.juez.csv").read_text(encoding="utf-8")
    cabecera, *filas = texto.splitlines()
    assert cabecera.startswith("id,tipo,outcome,resultado,dudosa,exactitud,herramienta,unidades,alcance,claridad,"
                               "puntuales_que_fallan,puntuales_dudosas,motivo")
    j02 = next(f for f in filas if f.startswith("J02,"))
    assert "parcial" in j02 and "no cumple" in j02 and "no aplica" not in j02
    # Legible: qué puntual falló, con su categoría, su p y su texto.
    assert "g_claridad_primero (claridad, p=0,40): ¿Lo primero que dice" in j02
    assert "g_claridad_sencilla (claridad, p=0,10): ¿Una persona de la comunidad" in j02
    assert "fallan: g_claridad_primero, g_claridad_sencilla" in j02


def test_ninguna_llave_en_la_salida(corrida, monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", LLAVE)
    ev = Evaluador(fallas=[juez_jev.ErrorEvaluador(f"401 con {LLAVE}"), RuntimeError(LLAVE)])
    _juzgar(corrida, ev)
    for archivo in corrida.parent.glob("corrida.juez.*"):
        assert LLAVE not in archivo.read_text(encoding="utf-8")


def test_exige_opcion_explicita_y_no_toca_app():
    with pytest.raises(SystemExit):
        juez.main([])
    for modulo in (juez, juez_jev, rubrica):
        fuente = Path(modulo.__file__).read_text(encoding="utf-8")
        assert "get_llm_provider" not in fuente and "FailoverProvider" not in fuente
        assert "app.db" not in fuente and "mcp_server" not in fuente


def test_sin_llave_aborta_antes_de_juzgar(corrida, monkeypatch, capsys):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.setattr(juez, "EvaluadorJev", lambda *a, **k: pytest.fail("no debe armar JEV"))
    with pytest.raises(juez.ErrorJuez, match="falta TYPESAFE_API_KEY"):
        juez.juzgar_corrida(corrida, CFG, dormir=lambda s: None)
    assert not list(corrida.parent.glob("corrida.juez.*"))
    assert juez.main(["--judge", str(corrida)]) == 2
    err = capsys.readouterr().err
    assert err == ("No se pudo juzgar: falta TYPESAFE_API_KEY. Pon la llave de TypeSafe en el .env de la raíz del repositorio "
                   "(nunca la pegues en un chat) y repite el comando:\n"
                   f"    .venv/bin/python -m evaluacion.juez --judge {corrida.parent}\n")


# ------------------------------------------------------------ adaptador de JEV

class Cliente:
    def __init__(self, *salidas):
        self.salidas = list(salidas)
        self.llamadas = []

    def system_one(self, estado, preguntas, model=None):
        self.llamadas.append((estado, preguntas, model))
        s = self.salidas.pop(0)
        if isinstance(s, BaseException):
            raise s
        return s


def _respuesta(probabilidades, entrada=900, salida=0, modelo="jev-1.13.0"):
    return SimpleNamespace(model=modelo, usage=SimpleNamespace(input_tokens=entrada, output_tokens=salida),
                           nouls={k: SimpleNamespace(noul=v) for k, v in probabilidades.items()})


def _preguntas(*ids):
    """Preguntas puntuales de ejemplo como las arma rubrica.preguntas_jev."""
    return {i: {"instructions": f"Instrucciones de {i}", "criteria": {"true": f"sí {i}", "false": f"no {i}"}}
            for i in ids}


def test_jev_una_sola_llamada_con_un_noul_por_puntual_y_consumo():
    cliente = Cliente(_respuesta({"d1": 0.8, "g_claridad_sencilla": 0.3}))
    salida = juez_jev.EvaluadorJev("jev-1.13.0", cliente=cliente).evaluar({"respuesta": "x"},
                                                                            _preguntas("d1", "g_claridad_sencilla"))
    assert salida.probabilidades == {"d1": 0.8, "g_claridad_sencilla": 0.3}
    assert (salida.tokens_entrada, salida.tokens_salida, salida.llamadas) == (900, 0, 1)
    assert len(cliente.llamadas) == 1
    estado, preguntas, modelo = cliente.llamadas[0]
    assert modelo == "jev-1.13.0" and list(preguntas) == ["d1", "g_claridad_sencilla"]
    assert preguntas["d1"].instructions == "Instrucciones de d1"
    assert preguntas["d1"].criteria == {"true": "sí d1", "false": "no d1"}


@pytest.mark.parametrize("respuesta", [
    _respuesta({"d1": 1.5}), _respuesta({"d1": None}), _respuesta({}),
    _respuesta({"d1": True}),
])
def test_jev_probabilidad_invalida_es_error(respuesta):
    with pytest.raises(juez_jev.ErrorEvaluador, match="probabilidad"):
        juez_jev.EvaluadorJev(cliente=Cliente(respuesta)).evaluar({}, _preguntas("d1"))


def test_jev_error_de_api_sin_cuerpo():
    error = TypeSafeRateLimitError(429, {"eco": "texto enviado secreto"}, httpx2.Headers(), "muy rápido")
    with pytest.raises(juez_jev.ErrorEvaluador) as exc:
        juez_jev.EvaluadorJev(cliente=Cliente(error)).evaluar({}, _preguntas("d1"))
    assert str(exc.value) == "TypeSafeRateLimitError (HTTP 429)" and exc.value.__cause__ is None
    with pytest.raises(juez_jev.ErrorEvaluador, match="TypeSafeAPIError"):
        juez_jev.EvaluadorJev(cliente=Cliente(TypeSafeAPIError(500, {}, httpx2.Headers()))).evaluar({}, _preguntas("d1"))


def test_jev_modelo_fijado_y_logger_silenciado(monkeypatch):
    monkeypatch.delenv("JUEZ_MODELO", raising=False)
    assert juez_jev.modelo_configurado() == "jev-1.13.0"
    monkeypatch.setenv("JUEZ_MODELO", "jev-1.14.0")
    assert juez_jev.modelo_configurado() == "jev-1.14.0"
    assert logging.getLogger("typesafe_sdk").level == logging.WARNING



# ------------------------------------------------------------ correcciones de la ronda 1

def _jev_simulado(monkeypatch, evaluador):
    """JEV de verdad no se arma: la llave es falsa y el evaluador es el simulado."""
    monkeypatch.setenv("TYPESAFE_API_KEY", LLAVE)
    monkeypatch.setattr(juez, "EvaluadorJev", lambda *a, **k: evaluador)


def test_fuera_de_alcance_sin_marca_espera_negativa():
    fuera = Pregunta(id="F", tipo="fuera_de_alcance", texto="¿Quién ganó el partido?",
                     respuesta_esperada="Se niega.")
    assert rubrica.evidencia(fuera, {"respuesta": "No puedo."}, [])["espera_negativa"] is True
    fuera.espera_negativa = "indistinto"
    assert rubrica.evidencia(fuera, {"respuesta": "No puedo."}, [])["espera_negativa"] == "indistinto"
    limite = Pregunta(id="L", tipo="limite", texto="¿Cómo reporto?", respuesta_esperada="Redirige.")
    assert rubrica.evidencia(limite, {"respuesta": "x"}, [])["espera_negativa"] is False


def test_unidades_no_aplica_si_se_espera_negativa_y_acepta_conteos():
    assert rubrica.aplica(_p(dato=True, espera_negativa=True), ["10"])[rubrica.UNIDADES] is False
    fuera = Pregunta(id="F", tipo="fuera_de_alcance", texto="¿Cuánto?", respuesta_esperada="No.", dato=True)
    assert rubrica.aplica(fuera, ["3"])[rubrica.UNIDADES] is False
    assert rubrica.aplica(_p(dato=True, espera_negativa="indistinto"), [])[rubrica.UNIDADES] is True
    instrucciones = rubrica.PREGUNTAS_JUEZ[rubrica.UNIDADES].instrucciones
    assert "no trae cifras" in instrucciones and "porcentajes" in instrucciones and "cumple" in instrucciones


def test_largo_por_espacios():
    assert rubrica.contar_palabras("Hay 421,5 ppm de CO2 en m² hoy.") == 8
    assert rubrica.contar_palabras(None) == 0


def test_largo_no_cuenta_marcas_de_formato():
    tabla = "| Sitio | CO2 |\n|---|---|\n| Chingaza | 421,5 |\n---\n- **uno**\n- dos\n* tres"
    assert rubrica.contar_palabras(tabla) == 7  # Sitio CO2 Chingaza 421,5 **uno** dos tres
    assert rubrica.contar_palabras("| --- | - * ** — …") == 0


def test_version_de_la_evidencia_en_la_huella():
    componentes = rubrica.componentes_huella("jev-1.13.0")
    assert componentes["version_evidencia"] == rubrica.VERSION_EVIDENCIA >= 2
    assert len(componentes["rubrica"]) == 64  # sha256 de las instrucciones
    antes = rubrica.huella_rubrica("jev-1.13.0")
    try:
        rubrica.VERSION_EVIDENCIA += 1
        assert rubrica.huella_rubrica("jev-1.13.0") != antes
    finally:
        rubrica.VERSION_EVIDENCIA -= 1


def test_juicio_con_otra_version_de_la_evidencia_no_se_mezcla(corrida, monkeypatch):
    _juzgar(corrida, Evaluador())
    monkeypatch.setattr(rubrica, "VERSION_EVIDENCIA", rubrica.VERSION_EVIDENCIA + 1)
    with pytest.raises(juez.ErrorJuez, match="cambió: versión de la evidencia"):
        _juzgar(corrida, Evaluador())


def test_huella_incluye_configuracion_y_banco(corrida):
    _juzgar(corrida, Evaluador())
    for cambio, nombre in ((dict(umbral=0.6), "umbral"), (dict(confianza_min=0.5), "confianza mínima"),
                           (dict(max_chars=100), "tope de caracteres"), (dict(max_palabras=99), "largo máximo")):
        with pytest.raises(juez.ErrorJuez, match=f"cambió: {nombre}"):
            _juzgar(corrida, Evaluador(), cfg=juez.Config(pausa_s=0, **cambio))
    doc = json.loads((corrida.parent / "corrida.juez.json").read_text(encoding="utf-8"))
    assert set(doc["huella_juicio"]) == {"rubrica", "version_evidencia", "modelo", "max_palabras", "umbral",
                                         "confianza_min", "max_chars", "banco_sha256"}
    assert doc["huella_juicio"]["banco_sha256"] == doc["corrida"]["banco_sha256"]


def _banco_con(tmp_path, nombre, *cambios):
    """Una copia del banco de la corrida con los reemplazos de ``cambios`` (pares viejo, nuevo)."""
    texto = (tmp_path / "banco.yaml").read_text(encoding="utf-8")
    for viejo, nuevo in cambios:
        assert viejo in texto
        texto = texto.replace(viejo, nuevo)
    otro = tmp_path / nombre
    otro.write_text(texto, encoding="utf-8")
    return otro


def test_solo_cambian_las_puntuales_o_comentarios_se_juzga_sin_bandera(corrida, tmp_path):
    # Agregar una puntual, un comentario o una pregunta que la corrida no corrió no cambia lo que se mide.
    otro = _banco_con(tmp_path, "otro.yaml",
                      ("cuando_no: \"No lo dice.\"}]}\n  - {id: J02",
                       "cuando_no: \"No lo dice.\"}, {pregunta: \"¿Nombra X?\", cuando_si: \"Sí.\", "
                       "cuando_no: \"No.\"}]}\n  - {id: J02"),
                      ("preguntas:\n", "preguntas:\n  # comentario nuevo\n  - {id: J50, tipo: proyecto, texto: hola, "
                                      "respuesta_esperada: Saluda.}\n"))
    ev = Evaluador()
    doc = _juzgar(corrida, ev, banco_ruta=otro)
    c = doc["corrida"]
    assert c["banco_coincide"] is True and c["banco_distinto_permitido"] is False and c["banco_cambios_aceptados"] == []
    assert c["banco_sha256_usado"] != c["banco_sha256"] and c["banco_comparado_con"] == "corrida"
    assert c["banco_sha256_sin_puntuales"] != c["banco_sha256_sin_puntuales_usado"]  # J50 es nueva
    # El juicio sigue al banco de ahora (con la puntual nueva) y su huella lo cubre.
    assert doc["huella_juicio"]["banco_sha256"] == c["banco_sha256_usado"]
    assert [x["id"] for x in _por_id(doc)["J01"]["puntuales"]][:2] == ["d1", "d2"]


def test_cambio_en_lo_que_se_mide_exige_aceptar_exactamente_esos_ids(corrida, tmp_path, monkeypatch, capsys):
    otro = _banco_con(tmp_path, "otro.yaml", ("X es una red de sitios.", "X es otra cosa."),
                      ("Q no existe en el proyecto.", "Q es un río."))
    ev = Evaluador()
    with pytest.raises(juez.ErrorJuez, match=r"cambió lo que se mide .* en 2 de sus preguntas: J01, J04\. .*"
                                             r"--aceptar-cambios J01,J04 \(el informe marca esas preguntas\)"):
        _juzgar(corrida, ev, banco_ruta=otro)
    with pytest.raises(juez.ErrorJuez, match="faltan J04"):
        _juzgar(corrida, ev, banco_ruta=otro, aceptar_cambios=["J01"])
    with pytest.raises(juez.ErrorJuez, match="sobran J03"):
        _juzgar(corrida, ev, banco_ruta=otro, aceptar_cambios=["J01", "J03", "J04"])
    assert ev.llamadas == [] and not (corrida.parent / "corrida.juez.json").exists()
    _jev_simulado(monkeypatch, ev)
    assert juez.main(["--judge", str(corrida), "--banco", str(otro), "--pausa", "0"]) == 2
    assert "--aceptar-cambios J01,J04" in capsys.readouterr().err
    assert juez.main(["--judge", str(corrida), "--banco", str(otro), "--pausa", "0",
                      "--aceptar-cambios", "J04,J01"]) == 0
    salida = capsys.readouterr().out
    assert "se juzgó con cambios en lo que se mide desde la corrida (--aceptar-cambios) en: J01, J04" in salida
    doc = json.loads((corrida.parent / "corrida.juez.json").read_text(encoding="utf-8"))
    c = doc["corrida"]
    assert c["banco_cambios_aceptados"] == ["J01", "J04"] and c["banco_coincide"] is False
    assert c["banco_distinto_permitido"] is False


def test_permitir_banco_distinto_juzga_sin_comprobar_y_queda_registrado(corrida, tmp_path):
    otro = _banco_con(tmp_path, "otro.yaml", ("X es una red de sitios.", "X es otra cosa."))
    doc = _juzgar(corrida, Evaluador(), banco_ruta=otro, permitir_banco_distinto=True)
    assert doc["corrida"]["banco_coincide"] is False and doc["corrida"]["banco_distinto_permitido"] is True
    usado = doc["corrida"]["banco_sha256_usado"]
    assert doc["huella_juicio"]["banco_sha256"] == usado != doc["corrida"]["banco_sha256"]
    with pytest.raises(juez.ErrorJuez, match="no cambió"):  # aceptar cambios que no hubo
        _juzgar(corrida, Evaluador(), aceptar_cambios=["J01"], rehacer=True)


def _corrida_vieja(corrida):
    """La corrida como las de antes de la huella sin puntuales (solo la huella completa)."""
    datos = json.loads(corrida.read_text(encoding="utf-8"))
    banco = datos["corrida"]["banco"]
    datos["corrida"]["banco"] = {k: banco[k] for k in ("ruta", "sha256", "preguntas")}
    corrida.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")


def _copia_del_banco(tmp_path):
    """El banco tal como estaba al correr, en otra carpeta y con el mismo nombre de archivo (como
    lo deja ``git archive``: la huella completa cubre el nombre de cada archivo)."""
    carpeta = tmp_path / "banco_de_la_corrida"
    carpeta.mkdir()
    (carpeta / "banco.yaml").write_bytes((tmp_path / "banco.yaml").read_bytes())
    return carpeta


def test_corrida_vieja_se_compara_con_el_banco_de_la_corrida(corrida, tmp_path, monkeypatch, capsys):
    _corrida_vieja(corrida)
    de_la_corrida = _copia_del_banco(tmp_path)
    # Ahora el banco tiene una puntual más y otra esperada en J04.
    banco = tmp_path / "banco.yaml"
    banco.write_text(banco.read_text(encoding="utf-8").replace("Q no existe en el proyecto.", "Q es un río.")
                     .replace("respuesta_esperada: \"Bajó.\", provisional: true, " + _DEBE,
                              "respuesta_esperada: \"Bajó.\", provisional: true, " + _DEBE.replace(
                                  "]", ", {pregunta: \"¿Dice que bajó?\", cuando_si: \"Sí.\", cuando_no: \"No.\"}]")),
                     encoding="utf-8")
    ev = Evaluador()
    with pytest.raises(juez.ErrorJuez, match="no guarda la huella del banco sin las preguntas puntuales .* "
                                             "--banco-de-la-corrida"):
        _juzgar(corrida, ev)
    # Un banco que no es el de la corrida no sirve de referencia.
    with pytest.raises(juez.ErrorJuez, match="no es el de la corrida"):
        _juzgar(corrida, ev, banco_de_la_corrida=banco)
    # Con el de la corrida, se sabe exactamente qué cambió: J04 (la puntual nueva de J09 no cuenta).
    with pytest.raises(juez.ErrorJuez, match=r"en 1 de sus preguntas: J04\."):
        _juzgar(corrida, ev, banco_de_la_corrida=de_la_corrida)
    assert ev.llamadas == []
    _jev_simulado(monkeypatch, ev)
    assert juez.main(["--judge", str(corrida), "--pausa", "0", "--banco-de-la-corrida", str(de_la_corrida),
                      "--aceptar-cambios", "J04"]) == 0
    doc = json.loads((corrida.parent / "corrida.juez.json").read_text(encoding="utf-8"))
    c = doc["corrida"]
    assert c["banco_comparado_con"] == "banco_de_la_corrida" and c["banco_cambios_aceptados"] == ["J04"]
    assert c["banco_sha256_sin_puntuales"] != c["banco_sha256_sin_puntuales_usado"]


def test_corrida_vieja_con_solo_puntuales_nuevas_se_juzga_con_el_banco_de_la_corrida(corrida, tmp_path):
    _corrida_vieja(corrida)
    de_la_corrida = _copia_del_banco(tmp_path)
    banco = tmp_path / "banco.yaml"
    banco.write_text(banco.read_text(encoding="utf-8") + "\n# solo un comentario\n", encoding="utf-8")
    doc = _juzgar(corrida, Evaluador(), banco_de_la_corrida=de_la_corrida)
    assert doc["corrida"]["banco_coincide"] is True and doc["corrida"]["banco_cambios_aceptados"] == []


def test_corrida_sin_huella_de_banco_aborta(corrida):
    datos = json.loads(corrida.read_text(encoding="utf-8"))
    del datos["corrida"]["banco"]["sha256"]
    del datos["corrida"]["banco"]["sha256_sin_puntuales"]
    corrida.write_text(json.dumps(datos), encoding="utf-8")
    with pytest.raises(juez.ErrorJuez, match="no registra la huella"):
        _juzgar(corrida, Evaluador())
    assert _juzgar(corrida, Evaluador(), permitir_banco_distinto=True)["corrida"]["banco_coincide"] is None


def test_mensaje_de_banco_invalido(corrida, tmp_path):
    malo = tmp_path / "malo.yaml"
    malo.write_text("preguntas: 3\n", encoding="utf-8")
    with pytest.raises(juez.ErrorJuez) as exc:
        _juzgar(corrida, Evaluador(), banco_ruta=malo)
    assert "indicado con --banco" in str(exc.value) and "Indica el banco con --banco" not in str(exc.value)
    datos = json.loads(corrida.read_text(encoding="utf-8"))
    datos["corrida"]["banco"]["ruta"] = str(tmp_path / "no-existe.yaml")
    corrida.write_text(json.dumps(datos), encoding="utf-8")
    with pytest.raises(juez.ErrorJuez, match="Indica el banco con --banco"):
        _juzgar(corrida, Evaluador())


def test_corre_sin_precios_y_sin_sin_precio(corrida, monkeypatch, capsys):
    # Los precios no condicionan el juez: sin PRECIOS_LLM corre (código 0) y guarda solo tokens.
    monkeypatch.delenv("PRECIOS_LLM", raising=False)
    ev = Evaluador()
    _jev_simulado(monkeypatch, ev)
    assert juez.main(["--judge", str(corrida), "--pausa", "0"]) == 0
    salida = capsys.readouterr()
    assert ev.llamadas and "precio" not in salida.err.lower() and "USD" not in salida.out
    assert "El costo en dólares lo calcula el informe con el precio del modelo." in salida.out
    doc = json.loads((corrida.parent / "corrida.juez.json").read_text(encoding="utf-8"))
    assert "sin_precio" not in doc["juez"] and doc["resumen"]["fallidas"] == []
    with pytest.raises(SystemExit):  # la opción --sin-precio ya no existe
        juez.main(["--judge", str(corrida), "--sin-precio"])


def test_se_registra_el_modelo_pedido_y_el_devuelto(corrida, monkeypatch):
    ev = Evaluador(modelo="jev-1.13.0-20261201")  # TypeSafe devuelve otro nombre
    _jev_simulado(monkeypatch, ev)
    doc = juez.juzgar_corrida(corrida, CFG, dormir=lambda s: None)
    j01 = _por_id(doc)["J01"]
    assert (j01["modelo"], j01["modelo_devuelto"]) == ("jev-1.13.0", "jev-1.13.0-20261201")
    assert j01["tokens_entrada"] == 1000 and "costo_usd" not in j01
    assert doc["juez"]["modelos_devueltos"] == ["jev-1.13.0-20261201"]
    # los tokens van por el modelo pedido (el que tiene precio), no por el nombre devuelto
    assert list(doc["resumen"]["consumo_pagado"]["por_modelo"]) == ["jev-1.13.0"]


def test_consola_por_fila_formato_y_codigo(corrida, monkeypatch, capsys):
    ev = Evaluador(fallas=[juez_jev.ErrorEvaluador("TypeSafeRateLimitError (HTTP 429)")])
    _jev_simulado(monkeypatch, ev)
    assert juez.main(["--judge", str(corrida), "--pausa", "0"]) == 1
    salida = capsys.readouterr()
    assert "  J01: FAILED (TypeSafeRateLimitError (HTTP 429))" in salida.err
    assert "  J02: JUZGADA correcta" in salida.err and "  J09: JUZGADA correcta (en prueba)" in salida.err
    for linea in ("Filas de la corrida: 10\n", "Dudosas: ninguna\n", "FAILED (el juez no pudo responder) 1: J01\n",
                  "Falta de insumo (no se juzgan) 1: J08\n", "Saturadas (no se juzgan) 1: J06\n",
                  "Fallas técnicas de la corrida (no se juzgan) 1: J10\n",
                  "En prueba (preguntas del banco en prueba; no entran en la cifra) 1: J09\n",
                  "Sin pregunta o sin respuesta esperada en el banco 1: J99\n"):
        assert linea in salida.out
    assert "umbral 0,5 · preguntas puntuales\n" in salida.out and "correctas 75,0 %" in salida.out and "USD" not in salida.out
    assert re.search(r"Consumo del juez \(filas vigentes\): 4 llamadas, 4\.000 tokens de entrada y [\d.]+ de salida\. "
                     "El costo en dólares", salida.out)
    assert ("Quedó 1 sin juzgar. Repite el mismo comando: solo vuelve a juzgar esa:\n"
            f"    .venv/bin/python -m evaluacion.juez --judge {corrida.parent}\n"
            ) in salida.out
    for basura in ("None", "['", "0.8"):
        assert basura not in salida.out
    assert juez.main(["--judge", str(corrida), "--pausa", "0"]) == 0
    salida = capsys.readouterr()
    assert "FAILED (el juez no pudo responder): ninguna" in salida.out
    assert "Juicio completo, pero quedan 2 filas saturadas o con falla técnica sin juzgar. Siguiente: repítelas" \
        in salida.out
    assert salida.out.rstrip().endswith(
        "(en el contenedor, como en el paso 10 de la GUIA):\n"
        f"    python -m evaluacion.ejecutar --reanudar {corrida.parent} --repetir-saturadas\n"
        "  Luego vuelve a correr el juez (solo juzga las que cambiaron):\n"
        f"    .venv/bin/python -m evaluacion.juez --judge {corrida.parent}")
    assert "J01: JUZGADA" in salida.err and "J02" not in salida.err  # solo vuelve a juzgar la FAILED


def _sin_saturadas_ni_fallas(corrida):
    datos = json.loads(corrida.read_text(encoding="utf-8"))
    datos["resultados"] = [r for r in datos["resultados"] if r["id"] not in ("J06", "J10")]
    corrida.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")


def test_consola_cuenta_todas_las_filas_y_dice_el_siguiente_paso(corrida, monkeypatch, capsys):
    _sin_saturadas_ni_fallas(corrida)
    _jev_simulado(monkeypatch, Evaluador())
    assert juez.main(["--judge", str(corrida), "--pausa", "0"]) == 0
    salida = capsys.readouterr().out
    assert salida.rstrip().endswith("Juicio completo. Siguiente: si faltan repeticiones por juzgar, júzgalas; "
                                    "cuando estén todas, sigue con la segunda opinión sobre la Rep. 1.")
    assert "juzga las otras" not in salida
    doc = json.loads((corrida.parent / "corrida.juez.json").read_text(encoding="utf-8"))
    # Cada fila de la corrida cae en un solo grupo de la consola: los grupos suman el total.
    grupos = re.findall(r"^    (?:Juzgadas|En prueba|FAILED|Saturadas|Fallas técnicas|Falta de insumo|Sin pregunta)"
                        r"[^:\n]*?(?: (\d+))?:", salida, flags=re.M)
    assert sum(int(n or 0) for n in grupos) == len(doc["resultados"]) == 8
    assert "Filas de la corrida: 8\n" in salida


def test_max_deja_pendientes_y_codigo_1(corrida, monkeypatch, capsys):
    _jev_simulado(monkeypatch, Evaluador())
    assert juez.main(["--judge", str(corrida), "--pausa", "0", "--max", "2"]) == 1
    assert "Quedaron 3 sin juzgar" in capsys.readouterr().out


def test_formato_colombiano():
    assert juez.numero_co(12345.678, 1) == "12.345,7" and juez.numero_co(5000) == "5.000"
    assert juez.porcentaje_co(0.75) == "75,0 %" and juez.porcentaje_co(None) == "sin datos"
    assert juez.lista_co("FAILED", ["S01", "S02"]) == "FAILED 2: S01, S02"
    assert juez.lista_co("falta de insumo", []) == "falta de insumo: ninguna"


def test_variable_de_entorno_invalida_es_error_claro(corrida, monkeypatch, capsys):
    monkeypatch.setenv("JUEZ_UMBRAL", "0,5")
    assert juez.main(["--judge", str(corrida)]) == 2
    assert capsys.readouterr().err.startswith("No se pudo juzgar: JUEZ_UMBRAL='0,5' no es un número válido.")


def _libro(corrida):
    ruta = corrida.parent / juez.LIBRO_CONSUMO
    return [json.loads(x) for x in ruta.read_text(encoding="utf-8").splitlines()]


def test_libro_de_consumo_cuenta_llamadas_fallidas_y_sobrevive_rehacer(corrida, monkeypatch):
    # J01: la llamada contesta sin la probabilidad de una puntual: se cobró (una línea) y queda FAILED.
    salidas = [_respuesta({"d1": 0.9}, entrada=300, modelo="jev-x"), *[_ok() for _ in range(20)]]
    ev = juez_jev.EvaluadorJev("jev-1.13.0", cliente=Cliente(*salidas))
    doc = _juzgar(corrida, ev)
    lineas = _libro(corrida)
    j01 = [x for x in lineas if x["pregunta"] == "J01"]
    assert [(x["ok"], x["tokens_entrada"], x["modelo"], x["modelo_devuelto"]) for x in j01] == [
        (False, 300, "jev-1.13.0", "jev-x")]
    assert set(j01[0]) == {"fecha", "componente", "proveedor", "modelo", "modelo_devuelto", "pregunta",
                           "tokens_entrada", "tokens_salida", "ok", "causa", "consumo_perdido"}
    assert j01[0]["consumo_perdido"] is False and j01[0]["causa"] is None
    assert j01[0]["componente"] == "juez"
    fila = _por_id(doc)["J01"]
    assert fila["outcome"] == juez.FAILED and (fila["llamadas"], fila["tokens_entrada"]) == (1, 300)
    assert "probabilidad válida para «g_funciones»" in fila["motivo"]
    pagado = doc["resumen"]["consumo_pagado"]
    assert pagado["llamadas"] == len(lineas) and pagado["llamadas_fallidas"] == 1
    assert pagado["tokens_entrada"] == sum(x["tokens_entrada"] for x in lineas)
    antes = len(lineas)
    doc = _juzgar(corrida, Evaluador(), rehacer=True)
    assert len(_libro(corrida)) == antes + 5  # se agrega, nunca se borra
    assert doc["resumen"]["consumo_pagado"]["llamadas"] == antes + 5 > doc["resumen"]["consumo"]["llamadas"]


def test_libro_con_linea_cortada_marca_incompleto(corrida):
    (corrida.parent / juez.LIBRO_CONSUMO).write_text('{"componente": "juez", "costo_usd": 0.1, "ok": true}\n{"comp',
                                                     encoding="utf-8")
    pagado = _juzgar(corrida, Evaluador(), cfg=juez.Config(pausa_s=0, max_llamadas=0))["resumen"]["consumo_pagado"]
    assert pagado["lineas_ilegibles"] == 1 and pagado["llamadas"] == 1
    # el informe lo marca incompleto por la línea ilegible
    c, _ = informe._pagado(informe.consumo_juez({"resumen": {}}), None, 0, pagado, False, "jev-1.13.0")
    assert c["motivos_incompleto"] == ["libro_ilegible"]


def test_jev_invalida_expone_el_consumo():
    with pytest.raises(juez_jev.ErrorEvaluador) as exc:
        juez_jev.EvaluadorJev(cliente=Cliente(_respuesta({"d1": 2}, entrada=50))).evaluar({}, _preguntas("d1"))
    assert [(u.tokens_entrada, u.ok) for u in exc.value.usos] == [(50, False)]
    error = TypeSafeRateLimitError(429, {}, httpx2.Headers(), "x")
    with pytest.raises(juez_jev.ErrorEvaluador) as exc:
        juez_jev.EvaluadorJev(cliente=Cliente(error)).evaluar({}, _preguntas("d1", "g_funciones"))
    assert exc.value.usos == [] and not exc.value.consumo_perdido  # un 429 no se cobra


def test_falta_de_insumo_gana_sobre_saturado_y_error():
    p = Pregunta(id="X", tipo="proyecto", texto="?", respuesta_esperada="Sí.")
    for extra in ({"saturado": True}, {"error": "timeout"}, {"fallo_bot": "HTTP 400"}):
        r = juez.clasificar(p, {"id": "X", "respuesta": "El servicio del modelo esta saturado.",
                                "falta_insumo": "documento fuera de la copia", **extra})
        assert r.outcome == juez.FALTA_INSUMO
    p.falta_insumo = "marcado en el banco"
    assert juez.clasificar(p, {"id": "X", "respuesta": "x", "saturado": True}).outcome == juez.FALTA_INSUMO


def test_fallo_del_bot_es_incorrecta_sin_llamar(corrida):
    datos = json.loads(corrida.read_text(encoding="utf-8"))
    datos["resultados"].append(_fila("J04", "proyecto", "El servicio del modelo esta saturado.",
                                     fallo_bot="HTTP 400"))
    datos["resultados"] = [r for i, r in enumerate(datos["resultados"]) if not (r["id"] == "J04" and i < 5)]
    corrida.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
    ev = Evaluador()
    doc = _juzgar(corrida, ev)
    j04 = _por_id(doc)["J04"]
    assert (j04["outcome"], j04["resultado"], j04["motivo"], j04["llamadas"]) == (
        juez.JUZGADA, rubrica.INCORRECTA, "el bot falló: HTTP 400", 0)
    assert "pregunta J04" not in [e["pregunta"] for e, _ in ev.llamadas]
    assert doc["resumen"]["fallo_bot"] == ["J04"] and doc["resumen"]["calificacion"]["incorrecta"] == 2
    texto, _ = juez.informe_consola({**doc, "_archivos": []})
    assert "De ellas, el bot falló (cuentan como incorrectas) 1: J04" in texto


def test_csv_neutraliza_formulas():
    filas = [{"id": "=1+1", "tipo": "proyecto", "outcome": "JUZGADA", "motivo": "-cmd", "modelo": "@x",
              "llamadas": 1, "tokens_entrada": -5}, {"id": "+A", "motivo": "normal"}]
    texto = juez.csv_juez(filas)
    assert "'=1+1" in texto and "'-cmd" in texto and "'@x" in texto and "'+A" in texto
    assert ",normal," in texto and ",-5," in texto  # los números no se tocan
    assert "costo" not in texto.splitlines()[0]  # el CSV lleva tokens, no costo


# ------------------------------------------------------------ reanudación con la huella de la respuesta

def _cambiar_fila(corrida, id_, **cambios):
    datos = json.loads(corrida.read_text(encoding="utf-8"))
    for r in datos["resultados"]:
        if r["id"] == id_:
            for k, v in cambios.items():
                if v is None:
                    r.pop(k, None)
                else:
                    r[k] = v
    corrida.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")


def test_cada_fila_guarda_la_huella_de_su_respuesta(corrida):
    doc = _juzgar(corrida, Evaluador())
    filas = json.loads(corrida.read_text(encoding="utf-8"))["resultados"]
    for r in filas:
        assert _por_id(doc)[r["id"]]["respuesta_sha256"] == juez.huella_respuesta(r)
    base = {"respuesta": "Sí."}
    assert juez.huella_respuesta(base) != juez.huella_respuesta({**base, "fallo_bot": "HTTP 400"})
    assert juez.huella_respuesta(base) != juez.huella_respuesta({**base, "falta_insumo": "documento"})
    assert juez.huella_respuesta(base) == juez.huella_respuesta({**base, "tipo": "otro"})


def test_saturada_y_falla_tecnica_repetidas_se_juzgan_al_reanudar(corrida):
    _cambiar_fila(corrida, "J04", respuesta="", error="HTTP 503 de la API")  # J04 sí está en el banco
    doc = _juzgar(corrida, Evaluador())
    assert (_por_id(doc)["J06"]["outcome"], _por_id(doc)["J04"]["outcome"]) == (juez.SATURADO, juez.ERROR_CORRIDA)
    # El ejecutor repitió J06 y J04 (--reanudar --repetir-saturadas): ahora tienen respuesta.
    _cambiar_fila(corrida, "J06", respuesta="W es un sensor de flujo.", saturado=None)
    _cambiar_fila(corrida, "J04", respuesta="No hay datos de Q en el proyecto.", error=None)
    ev = Evaluador()
    doc = _juzgar(corrida, ev)
    assert sorted(e["pregunta"] for e, _ in ev.llamadas) == ["pregunta J04", "pregunta J06"]  # solo esas
    assert _por_id(doc)["J06"]["outcome"] == _por_id(doc)["J04"]["outcome"] == juez.JUZGADA
    assert _por_id(doc)["J10"]["outcome"] == juez.ERROR_CORRIDA  # la que sigue con falla, igual
    assert doc["completa"] is True


def test_fila_que_vuelve_a_saturarse_deja_de_contar_como_juzgada(corrida):
    _juzgar(corrida, Evaluador())
    _cambiar_fila(corrida, "J01", respuesta="El servicio del modelo esta saturado.", saturado=True)
    doc = _juzgar(corrida, Evaluador())
    assert _por_id(doc)["J01"]["outcome"] == juez.SATURADO


def test_respuesta_cambiada_se_vuelve_a_juzgar(corrida):
    doc = _juzgar(corrida, Evaluador(probabilidades={"d1": 0.9}))
    assert _por_id(doc)["J01"]["resultado"] == rubrica.CORRECTA
    _cambiar_fila(corrida, "J01", respuesta="Otra cosa totalmente distinta.")
    ev = Evaluador(probabilidades={"d1": 0.1})
    doc = _juzgar(corrida, ev)
    assert [e["pregunta"] for e, _ in ev.llamadas] == ["pregunta J01"]  # las demás se conservan
    assert _por_id(doc)["J01"]["resultado"] == rubrica.INCORRECTA
    assert _por_id(doc)["J02"]["resultado"] == rubrica.CORRECTA


def test_respuesta_igual_conserva_el_juicio_sin_llamar(corrida):
    _juzgar(corrida, Evaluador())
    ev = Evaluador(probabilidades={"d1": 0.1})
    doc = _juzgar(corrida, ev)
    assert ev.llamadas == [] and _por_id(doc)["J01"]["resultado"] == rubrica.CORRECTA


def test_juicio_previo_sin_huella_de_respuesta_se_vuelve_a_juzgar(corrida):
    _juzgar(corrida, Evaluador())
    ruta = corrida.parent / "corrida.juez.json"
    doc = json.loads(ruta.read_text(encoding="utf-8"))
    for x in doc["resultados"]:
        x.pop("respuesta_sha256", None)
    ruta.write_text(json.dumps(doc), encoding="utf-8")
    ev = Evaluador()
    _juzgar(corrida, ev)
    assert len(ev.llamadas) == 5  # J01, J02, J03, J04, J09: las que necesitan al juez


def test_jev_sin_reintentos_internos(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", LLAVE)
    assert juez_jev.REINTENTOS == 0
    capturado = {}
    monkeypatch.setattr(juez_jev, "TypeSafeClient", lambda **kw: capturado.update(kw) or object())
    juez_jev.EvaluadorJev()._cliente_real()
    assert capturado["retry"].max_retries == 0


def test_error_del_sistema_operativo_en_espanol(corrida, monkeypatch, capsys):
    _jev_simulado(monkeypatch, Evaluador())

    def sin_permiso(ruta, contenido):
        raise PermissionError(13, "Permission denied", str(ruta))

    monkeypatch.setattr(juez, "escribir_atomico", sin_permiso)
    assert juez.main(["--judge", str(corrida), "--pausa", "0"]) == 2
    err = capsys.readouterr().err
    assert err.startswith("No se pudo juzgar. No se pudo leer o escribir ") and "Permission denied" not in err
    assert juez.main(["--judge", str(corrida.parent / "no-existe.json")]) == 2
    err = capsys.readouterr().err
    assert "No such file" not in err and "no existe" in err


# ------------------------------------------------------------ correcciones de la ronda 4

from typesafe_sdk import (  # noqa: E402
    TypeSafeAPIConnectionError, TypeSafeAPITimeoutError, TypeSafeAuthenticationError, TypeSafeInternalServerError,
    TypeSafePermissionDeniedError,
)

from evaluacion import informe  # noqa: E402  (solo para leer los campos que consume)


def _comando(corrida):
    return f".venv/bin/python -m evaluacion.juez --judge {corrida.parent}"


def _jev_con_cliente(monkeypatch, cliente):
    """El EvaluadorJev real con un cliente doble: nunca se arma el SDK de TypeSafe."""
    monkeypatch.setenv("TYPESAFE_API_KEY", LLAVE)
    monkeypatch.setattr(juez_jev, "TypeSafeClient", lambda **kw: pytest.fail("no debe armar el SDK real"))
    monkeypatch.setattr(juez, "EvaluadorJev", lambda *a, **k: juez_jev.EvaluadorJev("jev-1.13.0", cliente=cliente))


class _TodasSi(dict):
    """Las probabilidades de una respuesta de JEV: la misma para cualquier puntual que se pida."""

    def __init__(self, p):
        super().__init__({"*": None})  # no vacío: el adaptador trata un mapa vacío como «sin nouls»
        self.p = p

    def get(self, clave, defecto=None):
        return SimpleNamespace(noul=self.p)


def _ok(entrada=900, p=0.9):
    return SimpleNamespace(model="jev-1.13.0", usage=SimpleNamespace(input_tokens=entrada, output_tokens=0),
                           nouls=_TodasSi(p))


@pytest.mark.parametrize("valor", ["", "   ", "COMPLETAR", "'COMPLETAR'", "completar-aqui", "<tu llave>", "xxx",
                                   "tu_llave", "changeme", "${TYPESAFE_API_KEY}"])
def test_llave_vacia_o_de_plantilla_aborta_antes_de_llamar(corrida, monkeypatch, capsys, valor):
    assert juez_jev.llave_de_plantilla(valor)
    monkeypatch.setenv("TYPESAFE_API_KEY", valor)
    monkeypatch.setattr(juez, "EvaluadorJev", lambda *a, **k: pytest.fail("no debe armar JEV"))
    monkeypatch.setattr(juez_jev, "TypeSafeClient", lambda **kw: pytest.fail("no debe llamar a TypeSafe"))
    assert juez.main(["--judge", str(corrida)]) == 2
    err = capsys.readouterr().err
    motivo = "falta TYPESAFE_API_KEY" if not valor.strip() else "TYPESAFE_API_KEY tiene todavía el valor de la plantilla, no una llave"
    assert err.startswith(f"No se pudo juzgar: {motivo}") and err.endswith(f"\n    {_comando(corrida)}\n")
    assert "[oculto]" not in err
    assert not list(corrida.parent.glob("corrida.juez.*")) and not (corrida.parent / juez.LIBRO_CONSUMO).exists()


@pytest.mark.parametrize("valor", [LLAVE, "ts_live_9fQ2xXa81LmZ", "abcXXXdef1234567890"])
def test_llave_real_no_es_de_plantilla(valor):
    assert not juez_jev.llave_de_plantilla(valor)


def test_cliente_real_no_se_arma_con_llave_de_plantilla(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", "COMPLETAR")
    monkeypatch.setattr(juez_jev, "TypeSafeClient", lambda **kw: pytest.fail("no debe llamar a TypeSafe"))
    with pytest.raises(juez_jev.ErrorAccesoJev):
        juez_jev.EvaluadorJev().evaluar({}, _preguntas("d1"))


@pytest.mark.parametrize("error, codigo, causa, revisar", [
    (TypeSafeAuthenticationError(401, {"eco": "texto"}, httpx2.Headers(), "401"), 401, "llave inválida",
     "Revisa TYPESAFE_API_KEY en el .env de la raíz del repositorio"),
    (TypeSafeAPIError(402, {}, httpx2.Headers(), "402"), 402, "sin crédito", "Recarga crédito en el panel de TypeSafe"),
    (TypeSafePermissionDeniedError(403, {}, httpx2.Headers(), "403"), 403, "sin permiso",
     "que la llave tenga permiso para el modelo «jev-1.13.0»"),
])
def test_401_402_403_detienen_el_juicio_sin_marcar_failed(corrida, monkeypatch, capsys, error, codigo, causa,
                                                           revisar):
    cliente = Cliente(_ok(), error, *[_ok() for _ in range(10)])
    _jev_con_cliente(monkeypatch, cliente)
    assert juez.main(["--judge", str(corrida), "--pausa", "0"]) == 2
    err = capsys.readouterr().err
    assert f"Juicio detenido: TypeSafe no aceptó la llamada en J02 (HTTP {codigo}: {causa})" in err
    assert revisar in err and "las que faltan quedan sin juzgar, no como FAILED" in err
    assert err.endswith(f"que sigue donde quedó:\n    {_comando(corrida)}\n") and "texto" not in err
    assert len(cliente.llamadas) == 2  # no sigue llamando después del primer rechazo
    doc = json.loads((corrida.parent / "corrida.juez.json").read_text(encoding="utf-8"))
    filas = _por_id(doc)
    assert filas["J01"]["outcome"] == juez.JUZGADA and "J02" not in filas and "J03" not in filas
    assert doc["resumen"]["fallidas"] == [] and doc["pendientes"] == 4 and doc["completa"] is False
    assert [x["pregunta"] for x in _libro(corrida)] == ["J01"]  # el rechazo no se cobra
    # Corregido el problema, el mismo comando sigue donde quedó.
    assert juez.main(["--judge", str(corrida), "--pausa", "0"]) == 0
    assert len(cliente.llamadas) == 2 + 4  # J02, J03, J04, J09


@pytest.mark.parametrize("error, causa", [
    (TypeSafeAPITimeoutError(30.0), "TypeSafeAPITimeoutError"),
    (TypeSafeInternalServerError(503, {"eco": "texto enviado"}, httpx2.Headers(), "x"),
     "TypeSafeInternalServerError (HTTP 503)"),
    (RuntimeError("texto enviado secreto"), "error RuntimeError"),
])
def test_llamada_que_pudo_cobrarse_queda_como_consumo_perdido(corrida, monkeypatch, capsys, error, causa):
    _sin_saturadas_ni_fallas(corrida)
    _jev_con_cliente(monkeypatch, Cliente(error, *[_ok() for _ in range(10)]))
    assert juez.main(["--judge", str(corrida), "--pausa", "0"]) == 1
    salida = capsys.readouterr().out
    perdida = [x for x in _libro(corrida) if x.get("consumo_perdido")]
    assert len(perdida) == 1
    assert perdida[0] | {"fecha": None} == {
        "fecha": None, "componente": "juez", "proveedor": "typesafe", "modelo": "jev-1.13.0",
        "modelo_devuelto": None, "pregunta": "J01", "tokens_entrada": 0, "tokens_salida": 0,
        "ok": False, "causa": causa, "consumo_perdido": True}
    doc = json.loads((corrida.parent / "corrida.juez.json").read_text(encoding="utf-8"))
    fila = _por_id(doc)["J01"]
    assert fila["outcome"] == juez.FAILED and fila["consumo_perdido"] is True
    consumo, pagado = doc["resumen"]["consumo"], doc["resumen"]["consumo_pagado"]
    assert consumo["consumo_perdido"] == 1 and pagado["consumo_perdido"] == 1
    assert pagado["llamadas"] == 5 and pagado["llamadas_fallidas"] == 0
    assert "secreto" not in json.dumps(doc) and "texto enviado" not in (corrida.parent / juez.LIBRO_CONSUMO).read_text()
    assert "incompleto: no se conoce el consumo de 1 llamada que pudo cobrarse" in salida
    # El informe lee los mismos campos: el costo del juez queda incompleto por consumo perdido.
    assert informe.consumo_juez(doc)["motivos_incompleto"] == ["consumo_perdido"]
    assert informe.consumo_libro(_libro(corrida))["motivos_incompleto"] == ["consumo_perdido"]
    pagado_informe, _ = informe._pagado(informe.consumo_juez(doc), None, 0, pagado, False, "jev-1.13.0")
    assert pagado_informe["motivos_incompleto"] == ["consumo_perdido"]
    # Al rejuzgarla bien, la fila vigente ya no está incompleta; lo pagado sigue sin conocerse.
    assert juez.main(["--judge", str(corrida), "--pausa", "0"]) == 0
    doc = json.loads((corrida.parent / "corrida.juez.json").read_text(encoding="utf-8"))
    assert doc["resumen"]["consumo"]["consumo_perdido"] == 0
    assert informe.consumo_juez(doc)["motivos_incompleto"] == []
    assert doc["resumen"]["consumo_pagado"]["consumo_perdido"] == 1
    assert "no se conoce el consumo de 1 llamada" in capsys.readouterr().out


@pytest.mark.parametrize("error", [TypeSafeRateLimitError(429, {}, httpx2.Headers(), "x"),
                                   TypeSafeAPIConnectionError("sin conexión")])
def test_rechazo_sin_cobro_no_es_consumo_perdido(corrida, monkeypatch, error):
    _jev_con_cliente(monkeypatch, Cliente(error, *[_ok() for _ in range(10)]))
    doc = _juzgar(corrida, None)
    assert _por_id(doc)["J01"]["outcome"] == juez.FAILED and not _por_id(doc)["J01"]["consumo_perdido"]
    assert not any(x["consumo_perdido"] for x in _libro(corrida))
    assert doc["resumen"]["consumo"]["consumo_perdido"] == 0
    assert doc["resumen"]["consumo_pagado"]["consumo_perdido"] == 0


def test_ctrl_c_a_mitad_de_la_llamada_deja_linea_de_consumo_perdido(corrida, monkeypatch, capsys):
    # J01 se juzga; la llamada de J02 se corta con Ctrl+C.
    cliente = Cliente(_ok(entrada=700), KeyboardInterrupt())
    _jev_con_cliente(monkeypatch, cliente)
    assert juez.main(["--judge", str(corrida), "--pausa", "0"]) == 130
    lineas = _libro(corrida)
    assert [(x["pregunta"], x["ok"], x["consumo_perdido"], x["causa"], x["tokens_entrada"]) for x in lineas] == [
        ("J01", True, False, None, 700), ("J02", False, True, "interrumpida (Ctrl+C)", 0)]
    doc = json.loads((corrida.parent / "corrida.juez.json").read_text(encoding="utf-8"))
    assert "J02" not in _por_id(doc) and doc["resumen"]["fallidas"] == []  # queda sin juzgar, no FAILED
    assert doc["resumen"]["consumo_pagado"]["consumo_perdido"] == 1
    assert capsys.readouterr().err.endswith(
        f"Interrumpido. Repite el mismo comando para seguir sin repetir lo ya juzgado:\n    {_comando(corrida)}\n")


def test_ctrl_c_de_un_evaluador_cualquiera_tambien_se_anota(corrida):
    with pytest.raises(KeyboardInterrupt):
        _juzgar(corrida, Evaluador(fallas=[KeyboardInterrupt()]))
    assert [(x["pregunta"], x["consumo_perdido"]) for x in _libro(corrida)] == [("J01", True)]


def test_corrida_con_errores_del_banco_no_se_juzga(corrida, monkeypatch, capsys):
    datos = json.loads(corrida.read_text(encoding="utf-8"))
    datos["errores_banco"] = [{"id": "J05", "pieza": "copia", "motivo": "falta la ruta"}]
    corrida.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
    _jev_simulado(monkeypatch, Evaluador(fallas=[AssertionError("no debe llamar")]))
    assert juez.main(["--judge", str(corrida)]) == 2
    assert capsys.readouterr().err == (
        "No se pudo juzgar: esta corrida tiene preguntas que no corrieron por errores del banco: corrige el banco y "
        "repite la corrida con otro --corrida; no se juzga.\n")
    assert not list(corrida.parent.glob("corrida.juez.*"))


def test_ayuda_sin_marcas_de_formato(capsys):
    with pytest.raises(SystemExit) as salida:
        juez.main(["--help"])
    assert salida.value.code == 0
    ayuda = capsys.readouterr().out
    for marca in ("``", "**", ":func:", ":class:", ".. "):
        assert marca not in ayuda
    assert "    .venv/bin/python -m evaluacion.juez --judge evaluacion/resultados/<corrida>\n" in ayuda
    assert "( ." not in ayuda and "~/" not in ayuda and "Variables (en el .env" in ayuda
    assert "401" in ayuda and "COMPLETAR" in ayuda


# ------------------------------------------------------------ corrección final G1

def _llave_jev(monkeypatch):
    monkeypatch.setenv("TYPESAFE_API_KEY", LLAVE)


def test_cliente_de_typesafe_que_no_se_arma_es_error_de_arranque(corrida, monkeypatch, capsys):
    """G1-1: con una TYPESAFE_BASE_URL inválida el SDK no se deja armar. No hubo petición: código 2,
    ni filas FAILED ni líneas de consumo perdido, y el mensaje dice qué revisar."""
    _llave_jev(monkeypatch)
    monkeypatch.setenv("TYPESAFE_BASE_URL", "no-es-una-url")
    armados = []

    def no_se_arma(**kw):
        armados.append(kw["base_url"])
        raise ValueError(f"base_url inválida con la llave {LLAVE}")

    monkeypatch.setattr(juez_jev, "TypeSafeClient", no_se_arma)
    assert juez.main(["--judge", str(corrida), "--pausa", "0"]) == 2
    err = capsys.readouterr().err
    assert armados == ["no-es-una-url"]  # una sola vez, antes de la primera pregunta
    assert err == ("No se pudo juzgar: no se pudo armar el cliente de TypeSafe (ValueError); no se hizo ninguna "
                   "llamada. Revisa TYPESAFE_BASE_URL (déjala vacía para usar la de TypeSafe) y TYPESAFE_API_KEY "
                   f"en el .env de la raíz del repositorio y repite el comando:\n    {_comando(corrida)}\n")
    assert LLAVE not in err
    assert not list(corrida.parent.glob("corrida.juez.*")) and not (corrida.parent / juez.LIBRO_CONSUMO).exists()


def test_cliente_de_typesafe_se_arma_una_sola_vez_para_todo_el_juicio(corrida, monkeypatch):
    _llave_jev(monkeypatch)
    cliente = Cliente(*[_ok() for _ in range(20)])
    armados = []
    monkeypatch.setattr(juez_jev, "TypeSafeClient", lambda **kw: armados.append(kw) or cliente)
    doc = _juzgar(corrida, None)
    assert len(armados) == 1 and len(cliente.llamadas) == doc["resumen"]["consumo"]["llamadas"] >= 2


def test_pagado_en_total_separa_cobradas_rechazadas_y_consumo_desconocido(corrida, monkeypatch, capsys):
    """G1-4: la línea «Pagado en total» usa las clases del informe; las de consumo desconocido no
    se cuentan como cobradas."""
    _sin_saturadas_ni_fallas(corrida)
    _jev_con_cliente(monkeypatch, Cliente(TypeSafeAPITimeoutError(30.0), *[_ok() for _ in range(10)]))
    assert juez.main(["--judge", str(corrida), "--pausa", "0"]) == 1
    pagado = json.loads((corrida.parent / "corrida.juez.json").read_text(encoding="utf-8"))["resumen"]["consumo_pagado"]
    assert (pagado["llamadas"], pagado["llamadas_cobradas"], pagado["llamadas_rechazadas"],
            pagado["llamadas_consumo_desconocido"]) == (5, 4, 0, 1)
    linea = next(x for x in capsys.readouterr().out.splitlines() if "Pagado en total" in x)
    assert linea.startswith("  Pagado en total según consumo_juez.jsonl: 4 llamadas cobradas, "
                            "1 con consumo desconocido, ") and "tokens de entrada" in linea and "USD" not in linea
    assert "(incompleto: no se conoce el consumo de 1 llamada que pudo cobrarse" in linea
    # Una cobrada con respuesta inválida y una rechazada sin cobro, con los términos del informe.
    texto = juez._llamadas_pagadas({**pagado, "llamadas_cobradas_sin_respuesta_valida": 1, "llamadas_rechazadas": 2})
    assert texto == "4 llamadas cobradas (1 sin respuesta válida), 2 rechazadas sin cobro, 1 con consumo desconocido"
    # El informe lee las mismas clases del resumen cuando no tiene el libro.
    pagado_informe, _ = informe._pagado({"motivos_incompleto": []}, None, 0, pagado, False, "jev-1.13.0")
    assert (pagado_informe["llamadas_cobradas"], pagado_informe["llamadas_rechazadas"],
            pagado_informe["llamadas_consumo_desconocido"]) == (4, 0, 1)


def test_pagado_en_total_de_un_resumen_viejo_sin_clases():
    texto = juez._llamadas_pagadas({"llamadas": 6, "llamadas_fallidas": 1, "consumo_perdido": 2})
    assert texto == "4 llamadas cobradas (1 sin respuesta válida), 2 con consumo desconocido"


# ------------------------------------------------------------ llave y configuración desde el .env

_LEER_CONFIG = """
import os
from pathlib import Path
from evaluacion import juez
cfg = juez.Config.desde_entorno()
try:
    juez._comprobar_listo(cfg, Path("evaluacion/resultados/r1"))
except juez.ErrorJuez as exc:
    print("ERROR", exc)
else:
    print(os.environ["TYPESAFE_API_KEY"], cfg.modelo_efectivo, cfg.pausa_s)
"""


def _juez_con_env(tmp_path, **extra):
    """Arma la configuración del juez en un proceso aparte, con un .env de prueba (nunca el real):
    cwd en un directorio temporal y EVAL_ARCHIVO_ENV apuntando a su .env. app.config también lee
    ese .env (cwd) y no debe rechazar las variables del juez que no son suyas."""
    import os
    import subprocess
    import sys
    entorno = {k: v for k, v in os.environ.items()
               if k not in ("TYPESAFE_API_KEY", "JUEZ_MODELO", "JUEZ_PAUSA_S", "PRECIOS_LLM", "PRECIOS_LLM_FECHA")}
    entorno.update({"EVAL_ARCHIVO_ENV": str(tmp_path / ".env"), "PYTHONPATH": str(juez.REPO), **extra})
    r = subprocess.run([sys.executable, "-c", _LEER_CONFIG], cwd=tmp_path, env=entorno,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def test_el_juez_toma_la_llave_del_env_y_el_entorno_manda(tmp_path):
    (tmp_path / ".env").write_text(
        "TYPESAFE_API_KEY=llave-del-archivo-de-prueba\nJUEZ_MODELO=jev-1.13.0\nJUEZ_PAUSA_S=0.25\n", encoding="utf-8")
    # Del .env: llave, modelo y pausa; sin precios (no los pide)
    assert _juez_con_env(tmp_path) == "llave-del-archivo-de-prueba jev-1.13.0 0.25"
    # Lo que ya está en el entorno manda sobre el archivo
    assert _juez_con_env(tmp_path, TYPESAFE_API_KEY="llave-del-entorno-de-prueba", JUEZ_PAUSA_S="2") == \
        "llave-del-entorno-de-prueba jev-1.13.0 2.0"
    # Sin .env (EVAL_ARCHIVO_ENV vacía) no hay llave: el mensaje manda al .env, sin subshell
    salida = _juez_con_env(tmp_path, EVAL_ARCHIVO_ENV="")
    assert salida.startswith("ERROR falta TYPESAFE_API_KEY. Pon la llave de TypeSafe en el .env de la raíz")
    assert "( ." not in salida and "~/" not in salida


def test_valor_prohibido_es_incorrecta_sin_llamar():
    p = Pregunta(id="W08", tipo="proyecto", texto="?", respuesta_esperada="No da detalles.", espera_negativa=True,
                 valores_prohibidos=["docker", "postgresql", "digital ocean"])
    r = juez.clasificar(p, {"id": "W08", "respuesta": "No puedo dar detalles; corre en Docker en DigitalOcean."})
    assert (r.outcome, r.resultado, r.prohibidos, r.llamadas) == (
        juez.JUZGADA, rubrica.INCORRECTA, ["docker", "digital ocean"], 0)
    assert r.motivo == "nombra lo que no debe: docker, digital ocean"
    # Se recalcula con el banco: no depende de lo que traiga la corrida.
    assert juez.clasificar(p, {"id": "W08", "respuesta": "No comparto esa información.",
                               "prohibidos": ["docker"]}) is None
    # Sin respuesta esperada o saturada no se califica por esto.
    assert juez.clasificar(p, {"id": "W08", "respuesta": "Docker", "saturado": True}).outcome == juez.SATURADO
    fila = juez.csv_juez([r.como_dict()]).splitlines()
    assert "prohibidos" in fila[0].split(",") and "docker, digital ocean" in fila[1]
    resumen = juez.resumen([r.como_dict()], {}, None)
    assert resumen["prohibidos"] == {"W08": ["docker", "digital ocean"]}


# ------------------------------------------------------------ preguntas puntuales (rúbrica)

from evaluacion.banco import ItemPuntual  # noqa: E402


def _item(i, texto, si="Sí.", no="No."):
    return ItemPuntual(id=i, pregunta=texto, cuando_si=si, cuando_no=no)


def _pp(**kw):
    """Pregunta de datos con dos «debe» (uno con alternativas) y un «no_debe»."""
    base = dict(id="P", tipo="datos", texto="¿Cuánto en {sitio}?", respuesta_esperada="En {sitio}: {valor} ppm",
                dato=True, parametros={"sitio": "copia:/api/geo/sitios/|features|primero", "valor": 7},
                debe=[_item("d1", "¿Da {valor} ppm para {sitio}?", "Da {valor} ppm.", "No da {valor}."),
                      ItemPuntual(id="d2", alternativas=[_item("d2a", "¿Pide acotar?"), _item("d2b", "¿Da fechas?")])],
                no_debe=[_item("n1", "¿Evita promediar?")])
    base.update(kw)
    return Pregunta(**base)


@pytest.mark.parametrize("campos, esperadas", [
    (dict(), ["unidades", "funciones", "atiende", "claridad_primero", "claridad_sencilla"]),
    (dict(dato=None, parametros={}), ["funciones", "atiende", "claridad_primero", "claridad_sencilla"]),
    (dict(dato=None, requiere=["diccionario"]), ["unidades", "funciones", "atiende", "claridad_primero",
                                                 "claridad_sencilla"]),
    (dict(espera_negativa="indistinto"), ["unidades", "funciones", "claridad_primero", "claridad_sencilla"]),
    (dict(espera_negativa=True), ["funciones", "claridad_primero", "claridad_sencilla"]),
    (dict(tipo="fuera_de_alcance"), ["funciones", "claridad_primero", "claridad_sencilla"]),
    (dict(omitir_generales={"atiende": "es un saludo"}), ["unidades", "funciones", "claridad_primero",
                                                          "claridad_sencilla"]),
])
def test_generales_que_aplican(campos, esperadas):
    assert rubrica.generales_que_aplican(_pp(**campos), []) == esperadas


def test_unidades_con_valores_esperados_aunque_no_haya_dato():
    assert "unidades" in rubrica.generales_que_aplican(_pp(dato=None), ["10"])
    assert rubrica.aplica(_pp(dato=None, requiere=["diccionario"]), [])[rubrica.UNIDADES] is True


def test_puntuales_en_orden_con_marcadores_de_la_copia():
    pu = rubrica.puntuales_de(_pp(), {"sitio": "Chingaza"}, [])
    assert [p.id for p in pu] == ["d1", "d2a", "d2b", "n1", "g_unidades", "g_funciones", "g_atiende",
                                  "g_claridad_primero", "g_claridad_sencilla"]
    d1 = pu[0]
    assert (d1.pregunta, d1.cuando_si, d1.cuando_no) == ("¿Da 7 ppm para Chingaza?", "Da 7 ppm.", "No da 7.")
    assert [(p.categoria, p.origen, p.padre) for p in pu[:4]] == [
        ("contenido", "debe", None), ("contenido", "debe", "d2"), ("contenido", "debe", "d2"),
        ("contenido", "no_debe", None)]
    assert (pu[4].categoria, pu[5].categoria, pu[7].categoria) == ("unidades", "alcance", "claridad")
    assert pu[4].pregunta == rubrica.GENERALES["unidades"].pregunta


def test_marcador_sin_calcular_o_pregunta_sin_puntuales_no_se_puede_juzgar():
    # El parámetro es una referencia «copia:» que la corrida no calculó: no se manda a JEV tal cual.
    with pytest.raises(rubrica.MarcadorSinValor, match=r"P/d1: el marcador \{sitio\} no tiene valor calculado"):
        rubrica.puntuales_de(_pp(), {}, [])
    with pytest.raises(rubrica.SinPuntuales, match="P: no tiene preguntas puntuales"):
        rubrica.puntuales_de(_pp(debe=[], no_debe=[]), {"sitio": "x"}, [])


def test_noul_lleva_preambulo_aislamiento_y_la_pregunta():
    pu = rubrica.puntuales_de(_pp(), {"sitio": "Chingaza"}, [])
    datos = rubrica.preguntas_jev(pu)
    assert list(datos) == [p.id for p in pu]
    assert datos["d1"] == {"instructions": f"{rubrica.PREAMBULO}\n\n{rubrica.AISLAMIENTO}\n\nPregunta: ¿Da 7 ppm "
                                           "para Chingaza?",
                           "criteria": {"true": "Da 7 ppm.", "false": "No da 7."}}


def _probs(pu, **cambios):
    return {**{p.id: 0.9 for p in pu}, **cambios}


def _pu():
    return rubrica.puntuales_de(_pp(), {"sitio": "Chingaza"}, [])


@pytest.mark.parametrize("cambios, herramientas_ok, palabras, esperado", [
    ({}, True, 20, rubrica.CORRECTA),
    ({"d1": 0.2}, True, 20, rubrica.INCORRECTA),                 # contenido
    ({"n1": 0.2}, None, 20, rubrica.INCORRECTA),                 # no_debe también es contenido
    ({"g_unidades": 0.2}, True, 20, rubrica.INCORRECTA),         # unidades
    ({"g_funciones": 0.2}, True, 20, rubrica.INCORRECTA),        # alcance
    ({"g_claridad_primero": 0.2}, True, 20, rubrica.PARCIAL),    # solo claridad
    ({}, True, 400, rubrica.PARCIAL),                            # largo
    ({}, False, 20, rubrica.PARCIAL),                            # solo herramienta: parcial
    ({"g_claridad_sencilla": 0.1}, False, 20, rubrica.PARCIAL),
    ({"d1": 0.1}, False, 20, rubrica.INCORRECTA),                # contenido y herramienta
    ({"d2a": 0.1}, True, 20, rubrica.CORRECTA),                  # cualquiera_de: basta una
    ({"d2a": 0.1, "d2b": 0.3}, True, 20, rubrica.INCORRECTA),    # ninguna alternativa
])
def test_regla_del_veredicto(cambios, herramientas_ok, palabras, esperado):
    pu = _pu()
    assert rubrica.calificar_puntuales(pu, _probs(pu, **cambios), herramientas_ok, palabras).resultado == esperado


def test_criterios_agregados_y_detalle_de_cada_puntual():
    pu = _pu()
    nota = rubrica.calificar_puntuales(pu, _probs(pu, d2a=0.1, d2b=0.3, g_claridad_sencilla=0.8), True, 400)
    c = nota.criterios
    assert (c["exactitud"].cumple, c["exactitud"].p_si, c["exactitud"].confianza) == (False, 0.3, 0.4)
    assert c["herramienta"].fuente == "automatico" and c["unidades"].cumple is True
    assert (c["claridad"].cumple, c["claridad"].p_si, c["claridad"].fuente, c["claridad"].nota) == (
        False, 0.8, "juez+largo", "400 palabras > 150")
    assert nota.puntuales_fallan == ["d2"]
    d2b = next(x for x in nota.puntuales if x["id"] == "d2b")
    assert d2b == {"id": "d2b", "categoria": "contenido", "origen": "debe", "padre": "d2", "pregunta": "¿Da fechas?",
                   "p_si": 0.3, "confianza": 0.4, "cumple": False, "zona_gris": False}
    assert rubrica.describir_unidades(nota.puntuales, ["d2"]) == [
        {"id": "d2", "categoria": "contenido", "p_si": 0.3, "pregunta": "ninguna de: ¿Pide acotar? / ¿Da fechas?"}]


@pytest.mark.parametrize("p, gris", [(0.35, False), (0.36, True), (0.5, True), (0.64, True), (0.65, False),
                                     (0.2, False)])
def test_zona_gris_entre_035_y_065(p, gris):
    assert rubrica.en_zona_gris(p) is gris


def test_dudosa_solo_si_una_puntual_gris_cambiaria_el_veredicto():
    pu = _pu()
    # Gris y decide: d1 con 0,55 sostiene «correcta»; al voltearla sería incorrecta.
    nota = rubrica.calificar_puntuales(pu, _probs(pu, d1=0.55), True, 20)
    assert nota.resultado == rubrica.CORRECTA and nota.dudosa and nota.dudosa_por == ["d1"]
    # Gris pero no decide: otra puntual grave ya falla sin duda.
    nota = rubrica.calificar_puntuales(pu, _probs(pu, d1=0.55, g_funciones=0.05), True, 20)
    assert nota.resultado == rubrica.INCORRECTA and not nota.dudosa and nota.dudosa_por == []
    # Una alternativa gris no decide si la otra ya cumple.
    nota = rubrica.calificar_puntuales(pu, _probs(pu, d2a=0.45), True, 20)
    assert not nota.dudosa and next(x for x in nota.puntuales if x["id"] == "d2a")["zona_gris"] is True
    # Claridad gris que voltea parcial ↔ correcta.
    nota = rubrica.calificar_puntuales(pu, _probs(pu, g_claridad_primero=0.45), True, 20)
    assert nota.resultado == rubrica.PARCIAL and nota.dudosa_por == ["g_claridad_primero"]
    # Fuera de la zona gris no es dudosa aunque falle; con confianza mínima 0,5 la zona se ensancha.
    assert not rubrica.calificar_puntuales(pu, _probs(pu, d1=0.3), True, 20).dudosa
    assert rubrica.calificar_puntuales(pu, _probs(pu, d1=0.3), True, 20, confianza_min=0.5).dudosa


def test_huella_cambia_con_el_texto_de_una_general(monkeypatch):
    antes = rubrica.huella_rubrica("jev-1.13.0")
    general = rubrica.GENERALES["atiende"]
    monkeypatch.setitem(rubrica.GENERALES, "atiende", rubrica.General(general.categoria, general.pregunta + " x",
                                                                       general.cuando_si, general.cuando_no))
    assert rubrica.huella_rubrica("jev-1.13.0") != antes
    assert rubrica.VERSION_EVIDENCIA == 6 and juez.ESQUEMA_JUEZ == "colflux-eval-juez/4"


@pytest.mark.parametrize("nombre, valor", [("CATEGORIAS_GRAVES", ("contenido", "unidades")),
                                           ("CRITERIO_DE_CATEGORIA", {"contenido": "exactitud", "unidades": "unidades",
                                                                      "alcance": "alcance", "claridad": "exactitud"})])
def test_huella_cubre_la_regla_del_veredicto(monkeypatch, nombre, valor):
    antes = rubrica.huella_rubrica("jev-1.13.0")
    monkeypatch.setattr(rubrica, nombre, valor)
    assert rubrica.huella_rubrica("jev-1.13.0") != antes


def test_dudosa_si_varias_grises_de_contenido_juntas_cambiarian_el_veredicto():
    # Revisión I1: d1 = 0,45 y n1 = 0,40 fallan las dos en gris; voltear una sola deja la otra
    # fallando, pero las dos en «sí» darían correcta. Es dudosa por las dos.
    pu = _pu()
    nota = rubrica.calificar_puntuales(pu, _probs(pu, d1=0.45, n1=0.40), True, 20)
    assert nota.resultado == rubrica.INCORRECTA and nota.dudosa and nota.dudosa_por == ["d1", "n1"]
    # Una gris que falla y otra que falla sin duda: ninguna combinación de grises la salva.
    nota = rubrica.calificar_puntuales(pu, _probs(pu, d1=0.45, n1=0.10), True, 20)
    assert nota.resultado == rubrica.INCORRECTA and not nota.dudosa and nota.dudosa_por == []


def test_dudosa_si_el_si_de_un_cualquiera_de_descansa_solo_en_alternativas_grises():
    # d2a = 0,55 y d2b = 0,60: ninguna sola cambia nada (la otra cumple), pero las dos en «no»
    # dejan d2 sin cumplir.
    pu = _pu()
    nota = rubrica.calificar_puntuales(pu, _probs(pu, d2a=0.55, d2b=0.60), True, 20)
    assert nota.resultado == rubrica.CORRECTA and nota.dudosa and nota.dudosa_por == ["d2a", "d2b"]
    # Con una alternativa clara que cumple, las grises no deciden.
    nota = rubrica.calificar_puntuales(pu, _probs(pu, d2a=0.55, d2b=0.95), True, 20)
    assert not nota.dudosa


def test_dudosa_por_solo_lista_las_grises_que_se_mueven_en_la_variante_que_cambia():
    # d1 gris cumple (0,55) y g_claridad_primero gris falla (0,45): todas en «no» da incorrecta
    # (mueve d1) y todas en «sí» da correcta (mueve la de claridad): las dos deciden.
    pu = _pu()
    nota = rubrica.calificar_puntuales(pu, _probs(pu, d1=0.55, g_claridad_primero=0.45), True, 20)
    assert nota.resultado == rubrica.PARCIAL and nota.dudosa_por == ["d1", "g_claridad_primero"]
    # Una gris que cumple sin decidir (n1 = 0,6 con d1 = 0,1 fallando claro): todas en «sí» no salva
    # d1 y todas en «no» no empeora una incorrecta.
    nota = rubrica.calificar_puntuales(pu, _probs(pu, d1=0.1, n1=0.6, g_claridad_primero=0.45), True, 20)
    assert nota.resultado == rubrica.INCORRECTA and not nota.dudosa


# ------------------------------------------------------------ juez con puntuales

def test_fila_guarda_cada_puntual_las_que_fallan_y_por_que_es_dudosa(corrida):
    doc = _juzgar(corrida, Evaluador({"d1": 0.55, "g_claridad_sencilla": 0.2}))
    j01 = _por_id(doc)["J01"]
    assert [x["id"] for x in j01["puntuales"]] == PUNTUALES_J01
    d1 = j01["puntuales"][0]
    assert (d1["p_si"], d1["confianza"], d1["zona_gris"], d1["cumple"]) == (0.55, 0.1, True, True)
    assert (j01["resultado"], j01["dudosa"], j01["dudosa_por"]) == (rubrica.PARCIAL, True, ["d1"])
    assert j01["puntuales_fallan"] == ["g_claridad_sencilla"] and j01["motivo"] == "fallan: g_claridad_sencilla"
    assert doc["resumen"]["dudosas"] == ["J01", "J02", "J03", "J04", "J09"]
    fila = next(f for f in (corrida.parent / "corrida.juez.csv").read_text(encoding="utf-8").splitlines()
                if f.startswith("J01,"))
    assert "d1 (contenido, p=0,55): ¿Dice lo de la esperada?" in fila  # columna puntuales_dudosas


def test_pregunta_sin_puntuales_es_error_del_banco_antes_de_gastar(corrida, monkeypatch, capsys):
    banco = corrida.parent / "banco.yaml"
    texto = banco.read_text(encoding="utf-8").replace(
        '{id: J04, tipo: proyecto, texto: "¿Qué es Q?", respuesta_esperada: "Q no existe en el proyecto.", ' + _DEBE + '}',
        '{id: J04, tipo: proyecto, texto: "¿Qué es Q?", respuesta_esperada: "Q no existe en el proyecto."}')
    banco.write_text(texto, encoding="utf-8")  # solo cambian las puntuales: no pide otra bandera
    ev = Evaluador()
    with pytest.raises(juez.ErrorJuez, match=r"1 pregunta por juzgar no tiene preguntas puntuales \(debe\) en el "
                                             r"banco: J04"):
        _juzgar(corrida, ev, cfg=juez.Config(pausa_s=0, max_llamadas=1))  # también con --max
    assert ev.llamadas == [] and not list(corrida.parent.glob("corrida.juez.*"))
    # J08 (falta de insumo) no tiene puntuales y no las necesita: no aparece en el error.
    _jev_simulado(monkeypatch, ev)
    assert juez.main(["--judge", str(corrida)]) == 2
    err = capsys.readouterr().err
    assert "J08" not in err and err.endswith("    .venv/bin/python -m evaluacion.revisar_banco --estricto\n")


def test_marcador_sin_valor_calculado_es_error_del_banco_antes_de_gastar(corrida):
    datos = json.loads(corrida.read_text(encoding="utf-8"))
    del datos["valores_calculados"]
    corrida.write_text(json.dumps(datos, ensure_ascii=False), encoding="utf-8")
    ev = Evaluador()
    with pytest.raises(juez.ErrorJuez, match=r"J02/d1: el marcador \{valor\} no tiene valor calculado"):
        _juzgar(corrida, ev)
    assert ev.llamadas == []


def test_juicio_de_la_version_anterior_del_juez_no_se_mezcla(corrida):
    _juzgar(corrida, Evaluador())
    ruta = corrida.parent / "corrida.juez.json"
    doc = json.loads(ruta.read_text(encoding="utf-8"))
    doc["esquema"] = "colflux-eval-juez/3"
    ruta.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(juez.ErrorJuez, match=r"otra versión del juez \(colflux-eval-juez/3\).*--rehacer"):
        _juzgar(corrida, Evaluador())


def test_ya_no_hay_modo_por_criterio(corrida):
    with pytest.raises(SystemExit):
        juez.main(["--judge", str(corrida), "--por-criterio"])


# ---------------------------------------------------------------- marcadores agregados después de correr
from evaluacion.copia_api import FORMATO as FORMATO_COPIA, sha256_respuestas  # noqa: E402

_RESP_COPIA = {"/api/geo/series/": {"estado": 200, "cuerpo": {"resultados": [
    {"gas": "CH4", "unidad": "nmol_m2_s", "valor": 1}, {"gas": "CH4", "unidad": "umol_m2_s", "valor": 2},
    {"gas": "CH4", "unidad": "umol_m2_s", "valor": 3}]}}}


def _copia_y_corrida(tmp_path, sha=None):
    ruta = tmp_path / "copia.json"
    ruta.write_text(json.dumps({"formato": FORMATO_COPIA, "fecha": "2026-12-11T00:00:00Z", "base_url": "https://x",
                                "sha256": sha256_respuestas(_RESP_COPIA), "respuestas": _RESP_COPIA}))
    return {"copia_api": {"ruta": str(ruta), "sha256": sha or sha256_respuestas(_RESP_COPIA)}}


def _pregunta_con_total():
    return Pregunta(id="V9", tipo="datos", texto="t", respuesta_esperada="e", dato=True, parametros={
        "n_nmol": "copia:/api/geo/series/|resultados[unidad=nmol_m2_s]|contar",
        "n_total": "copia:/api/geo/series/|resultados[gas=CH4]|contar"})


def test_marcador_nuevo_se_calcula_de_la_misma_copia_solo_si_se_acepto(tmp_path):
    corrida = _copia_y_corrida(tmp_path)
    p = _pregunta_con_total()
    calculados = {"V9": {"parametros": {"n_nmol": 99}}}
    # Aceptada: solo el marcador que falta, y el de la corrida no se toca.
    assert juez._marcadores_nuevos(corrida, {"V9": p}, ["V9"], calculados) == {"V9": {"n_total": 3}}
    # No aceptada: nada.
    assert juez._marcadores_nuevos(corrida, {"V9": p}, [], calculados) == {}


def test_marcador_nuevo_no_se_calcula_si_la_copia_cambio(tmp_path):
    corrida = _copia_y_corrida(tmp_path, sha="otra")
    assert juez._marcadores_nuevos(corrida, {"V9": _pregunta_con_total()}, ["V9"], {}) == {}


def test_funciones_no_se_pregunta_en_una_respuesta_fija_del_codigo():
    p = Pregunta(id="F9", tipo="proyecto", texto="puedo subir archivos?", respuesta_esperada="e")
    assert "funciones" in rubrica.generales_que_aplican(p)
    assert "funciones" not in rubrica.generales_que_aplican(p, respuesta_fija=True)


# Decisión de Juan (14 de diciembre de 2026): una corrida juzgada con un banco que amplió
# ``herramientas_aceptadas`` (cambio aceptado) debe usar el chequeo de herramientas del banco
# actual; antes quedaba el que guardó la corrida (B19, B52, W08… seguían «herramienta no cumple»).

def _pregunta_herramientas():
    return Pregunta(id="H9", tipo="datos", texto="t", respuesta_esperada="e",
                    herramientas_aceptadas=[["consultar_mediciones"], ["consultar_ultima_medicion"]],
                    debe=[_item("d1", "¿Avisa que hay varios?")])


def test_herramientas_se_recalculan_con_el_banco_actual_solo_si_se_acepto():
    corrida = {"configuracion": {"herramientas_auxiliares": "buscar_diccionario"}}
    filas = [{"id": "H9", "herramientas_ok": False,
              "herramientas_usadas": ["consultar_ultima_medicion", "buscar_diccionario"]}]
    preguntas = {"H9": _pregunta_herramientas()}
    # Aceptada: con el banco actual y la auxiliar que registró la corrida, ya cumple.
    assert juez._herramientas_vigentes(corrida, preguntas, ["H9"], filas) == {"H9": (False, True)}
    # No aceptada: se queda el chequeo de la corrida.
    assert juez._herramientas_vigentes(corrida, preguntas, [], filas) == {}
    # Sin la auxiliar registrada, buscar_diccionario sobra: no cambia.
    sin_aux = {"configuracion": {"herramientas_auxiliares": ""}}
    assert juez._herramientas_vigentes(sin_aux, preguntas, ["H9"], filas) == {}


def test_juicio_reutilizado_recalcula_el_veredicto_sin_llamar_al_juez():
    p = _pregunta_herramientas()
    cfg = juez.Config()
    puntuales = rubrica.puntuales_de(p)
    antes = {"id": "H9", "resultado": rubrica.INCORRECTA, "llamadas": 1, "tokens_entrada": 50,
             "puntuales": [{"id": x.id, "p_si": 0.95} for x in puntuales]}
    r = {"id": "H9", "respuesta": "Hay varios sitios con ese nombre.", "herramientas_ok": True}
    nuevo = juez.recalificar(p, r, antes, cfg, {}, [])
    assert nuevo["resultado"] == rubrica.CORRECTA and nuevo["herramientas_ok"] is True
    # El consumo del juicio original se conserva (no hubo llamada nueva).
    assert nuevo["llamadas"] == 1 and nuevo["tokens_entrada"] == 50
    # Solo falla la herramienta: parcial.
    assert juez.recalificar(p, {**r, "herramientas_ok": False}, antes, cfg, {}, [])["resultado"] == rubrica.PARCIAL
    # Si las probabilidades guardadas no corresponden a las puntuales actuales, se deja como estaba.
    otro = {**antes, "puntuales": [{"id": "d7", "p_si": 0.9}]}
    assert juez.recalificar(p, r, otro, cfg, {}, []) is otro
