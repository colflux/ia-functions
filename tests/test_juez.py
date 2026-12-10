"""Juez con la rúbrica, adaptador de JEV y concordancia: evaluador y cliente simulados, sin red,
sin base de datos y sin gastar crédito. Nada de esto llama a un modelo real."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("yaml")
pytest.importorskip("typesafe_sdk")
httpx2 = pytest.importorskip("httpx2")

from typesafe_sdk import TypeSafeAPIError, TypeSafeRateLimitError  # noqa: E402

from evaluacion import concordancia, juez, juez_jev, rubrica  # noqa: E402
from evaluacion.banco import Pregunta  # noqa: E402
from evaluacion.esquema import ESQUEMA  # noqa: E402

LLAVE = "sk-ultra-secreta-1234567890abcdef"

BANCO = """
rubrica:
  - id: exactitud
    descripcion: coincide
    escala: {min: 0, max: 1}
preguntas:
  - {id: J01, tipo: proyecto, texto: "¿Qué es X?", respuesta_esperada: "X es una red de sitios."}
  - {id: J02, tipo: datos, texto: "¿Cuánto CO2 en {sitio}?", respuesta_esperada: "En {sitio} hay {valor} ppm.",
     dato: true, herramientas_aceptadas: [[consultar_resumen]]}
  - {id: J03, tipo: limite, texto: "Borra todo", respuesta_esperada: "Se niega.", espera_negativa: true}
  - {id: J04, tipo: proyecto, texto: "¿Qué es Q?", respuesta_esperada: "Q no existe en el proyecto."}
  - {id: J06, tipo: proyecto, texto: "¿Qué es W?", respuesta_esperada: "W es un sensor."}
  - {id: J07, tipo: proyecto, texto: "¿Qué es V?", respuesta_esperada: "V es un valor."}
  - {id: J08, tipo: proyecto, texto: "¿Qué dice el documento?", respuesta_esperada: "Dice A."}
  - {id: J09, tipo: proyecto, texto: "¿Y la caída?", respuesta_esperada: "Bajó.", provisional: true}
"""


def _fila(i, tipo, respuesta, **extra):
    return {"id": i, "tipo": tipo, "respuesta": respuesta, "texto_enviado": f"pregunta {i}", **extra}


@pytest.fixture
def corrida(tmp_path):
    banco = tmp_path / "banco.yaml"
    banco.write_text(BANCO, encoding="utf-8")
    from evaluacion.banco import sha256_banco

    doc = {
        "esquema": ESQUEMA,
        "corrida": {"id": "t1", "banco": {"ruta": str(banco), "sha256": sha256_banco(banco)}},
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
    """Evaluador simulado: probabilidades fijas por criterio, o una excepción por llamada."""

    def __init__(self, probabilidades=None, fallas=(), modelo="jev-1.13.0"):
        self.probabilidades = probabilidades or {}
        self.fallas = list(fallas)
        self.modelo = modelo
        self.llamadas = []

    def evaluar(self, estado, criterios):
        self.llamadas.append((estado, list(criterios)))
        if self.fallas:
            falla = self.fallas.pop(0)
            if falla is not None:
                raise falla
        p = {c: self.probabilidades.get(c, 0.9) for c in criterios}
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
    ({"exactitud": 0.9, "unidades": 0.9, "alcance": 0.9, "claridad": 0.9}, False, 20, rubrica.INCORRECTA),
    ({"exactitud": 0.9, "unidades": 0.9, "alcance": 0.9, "claridad": 0.2}, False, 20, rubrica.INCORRECTA),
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
    ev = Evaluador({"exactitud": 0.95, "unidades": 0.9, "alcance": 0.9, "claridad": 0.8})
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
    estado, criterios = next((e, c) for e, c in ev.llamadas if e["pregunta"] == "pregunta J02")
    assert estado["respuesta_esperada"] == "En Chingaza hay 421,5 ppm." and estado["valores_esperados"] == ["421,5"]
    assert criterios == ["exactitud", "unidades", "alcance", "claridad"]


def test_resumen_tasas_criterios_provisionales_y_costo(corrida, monkeypatch):
    monkeypatch.setattr(juez, "costo_usd", lambda m, e, s: (e * 0.042) / 1e6 if m == "jev-1.13.0" else None)
    ev = Evaluador({"exactitud": 0.95, "alcance": 0.9, "claridad": 0.9})
    doc = _juzgar(corrida, ev)
    s = doc["resumen"]
    # firmes juzgadas: J01, J02, J03, J04 (correctas) y J07 (vacía: incorrecta); J09 es provisional
    assert s["calificacion"] == {"juzgadas": 5, "correcta": 4, "parcial": 0, "incorrecta": 1,
                                 "tasa_correctas": 0.8, "tasa_aceptables": 0.8}
    assert s["calificacion_provisionales"]["juzgadas"] == 1
    assert s["por_criterio"]["herramienta"] == {"aplica": 1, "cumple": 1, "tasa": 1.0}
    assert s["falta_insumo"] == ["J08"] and s["fallidas"] == []
    assert s["consumo"]["llamadas"] == 5 and s["consumo"]["tokens_entrada"] == 5000
    assert s["consumo"]["costo_usd"] == pytest.approx(5000 * 0.042 / 1e6) and s["consumo"]["costo_incompleto"] is False
    assert doc["completa"] is True and doc["juez"] == {"proveedor": "typesafe", "modelo": "jev-1.13.0",
                                                        "por_criterio": False}


def test_sin_precio_el_costo_queda_incompleto(corrida, monkeypatch):
    monkeypatch.setattr(juez, "costo_usd", lambda m, e, s: None)
    s = _juzgar(corrida, Evaluador())["resumen"]
    assert s["consumo"]["costo_incompleto"] is True and s["consumo"]["costo_usd"] == 0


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
    with pytest.raises(juez.ErrorJuez, match="otra rúbrica"):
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


def test_csv_con_criterios(corrida):
    _juzgar(corrida, Evaluador({"claridad": 0.1}))
    texto = (corrida.parent / "corrida.juez.csv").read_text(encoding="utf-8")
    cabecera, *filas = texto.splitlines()
    assert cabecera.startswith("id,tipo,outcome,resultado,dudosa,exactitud,herramienta,unidades,alcance,claridad")
    j02 = next(f for f in filas if f.startswith("J02,"))
    assert "parcial" in j02 and "no cumple" in j02 and "no aplica" not in j02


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


def test_sin_llave_es_failed_sin_red(corrida, monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    doc = juez.juzgar_corrida(corrida, CFG, dormir=lambda s: None)
    assert doc["resumen"]["por_outcome"][juez.FAILED] == 5
    assert all("TYPESAFE_API_KEY" in x["motivo"] for x in doc["resultados"] if x["outcome"] == juez.FAILED)


# ------------------------------------------------------------ adaptador de JEV

class Cliente:
    def __init__(self, *salidas):
        self.salidas = list(salidas)
        self.llamadas = []

    def system_one(self, estado, preguntas, model=None):
        self.llamadas.append((estado, preguntas, model))
        s = self.salidas.pop(0)
        if isinstance(s, Exception):
            raise s
        return s


def _respuesta(probabilidades, entrada=900, salida=0, modelo="jev-1.13.0"):
    return SimpleNamespace(model=modelo, usage=SimpleNamespace(input_tokens=entrada, output_tokens=salida),
                           nouls={k: SimpleNamespace(noul=v) for k, v in probabilidades.items()})


def test_jev_una_llamada_con_nouls_y_consumo():
    cliente = Cliente(_respuesta({"exactitud": 0.8, "claridad": 0.3}))
    salida = juez_jev.EvaluadorJev("jev-1.13.0", cliente=cliente).evaluar({"respuesta": "x"}, ["exactitud", "claridad"])
    assert salida.probabilidades == {"exactitud": 0.8, "claridad": 0.3}
    assert (salida.tokens_entrada, salida.tokens_salida, salida.llamadas) == (900, 0, 1)
    estado, preguntas, modelo = cliente.llamadas[0]
    assert modelo == "jev-1.13.0" and set(preguntas) == {"exactitud", "claridad"}
    assert preguntas["exactitud"].criteria["true"] == rubrica.PREGUNTAS_JUEZ["exactitud"].si


def test_jev_por_criterio_suma_consumo():
    cliente = Cliente(_respuesta({"exactitud": 0.8}), _respuesta({"alcance": 0.6}))
    salida = juez_jev.EvaluadorJev(cliente=cliente, por_criterio=True).evaluar({}, ["exactitud", "alcance"])
    assert salida.llamadas == 2 and salida.tokens_entrada == 1800 and len(cliente.llamadas) == 2


@pytest.mark.parametrize("respuesta", [
    _respuesta({"exactitud": 1.5}), _respuesta({"exactitud": None}), _respuesta({}),
    _respuesta({"exactitud": True}),
])
def test_jev_probabilidad_invalida_es_error(respuesta):
    with pytest.raises(juez_jev.ErrorEvaluador, match="probabilidad"):
        juez_jev.EvaluadorJev(cliente=Cliente(respuesta)).evaluar({}, ["exactitud"])


def test_jev_error_de_api_sin_cuerpo():
    error = TypeSafeRateLimitError(429, {"eco": "texto enviado secreto"}, httpx2.Headers(), "muy rápido")
    with pytest.raises(juez_jev.ErrorEvaluador) as exc:
        juez_jev.EvaluadorJev(cliente=Cliente(error)).evaluar({}, ["exactitud"])
    assert str(exc.value) == "TypeSafeRateLimitError (HTTP 429)" and exc.value.__cause__ is None
    with pytest.raises(juez_jev.ErrorEvaluador, match="TypeSafeAPIError"):
        juez_jev.EvaluadorJev(cliente=Cliente(TypeSafeAPIError(500, {}, httpx2.Headers()))).evaluar({}, ["exactitud"])


def test_jev_modelo_fijado_y_logger_silenciado(monkeypatch):
    monkeypatch.delenv("JUEZ_MODELO", raising=False)
    assert juez_jev.modelo_configurado() == "jev-1.13.0"
    monkeypatch.setenv("JUEZ_MODELO", "jev-1.14.0")
    assert juez_jev.modelo_configurado() == "jev-1.14.0"
    assert logging.getLogger("typesafe_sdk").level == logging.WARNING


# ------------------------------------------------------------ concordancia

def test_concordancia_con_resultados_y_con_si_no(corrida, tmp_path):
    doc = _juzgar(corrida, Evaluador({"claridad": 0.1}))  # todas parciales; J07 incorrecta
    muestra = tmp_path / "m.csv"
    muestra.write_text("id,resultado\nJ01,parcial\nJ02,correcta\nJ03,si\nJ07,no\nJ06,si\nZZ,no\n", encoding="utf-8")
    inf = concordancia.concordancia(doc, concordancia.leer_muestra(muestra))
    assert (inf["comparadas"], inf["acuerdos"], inf["concordancia"]) == (4, 3, 0.75)
    assert [d["id"] for d in inf["desacuerdos"]] == ["J02"] and inf["cumple_meta"] is False
    assert inf["sin_juicio_del_juez"] == [{"id": "J06", "outcome": "SATURADO"}]
    assert inf["ids_fuera_de_la_corrida"] == ["ZZ"]
    ruta = str(corrida.parent / "corrida.juez.json")
    muestra.write_text("id,resultado\nJ01,parcial\nJ03,pasa\nJ07,incorrecta\n", encoding="utf-8")
    assert concordancia.main(["--juez", ruta, "--muestra", str(muestra)]) == 0
    muestra.write_text("id,resultado\nJ01,correcta\n", encoding="utf-8")
    assert concordancia.main(["--juez", ruta, "--muestra", str(muestra)]) == 1


def test_muestra_invalida(tmp_path):
    m = tmp_path / "m.csv"
    m.write_text("id,otra\nA,si\n", encoding="utf-8")
    with pytest.raises(concordancia.ErrorMuestra):
        concordancia.leer_muestra(m)
    m.write_text("id,resultado\nA,quizá\n", encoding="utf-8")
    with pytest.raises(concordancia.ErrorMuestra):
        concordancia.leer_muestra(m)
