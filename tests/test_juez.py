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

BANCO = """
rubrica:
  - id: exactitud
    descripcion: coincide
    escala: {min: 0, max: 1}
preguntas:
  - {id: J01, tipo: proyecto, texto: "¿Qué es X?", respuesta_esperada: "X es una red de sitios."}
  - {id: J02, tipo: datos, texto: "¿Cuánto CO2 en Chingaza?", respuesta_esperada: "En {sitio} hay {valor} ppm.",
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


def test_resumen_tasas_criterios_provisionales_y_tokens(corrida, monkeypatch):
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
    assert s["consumo_pagado"]["llamadas"] == 5 and s["consumo_pagado"]["tokens_entrada"] == 5000
    assert s["consumo_pagado"]["por_modelo"] == {"jev-1.13.0": [5000, s["consumo_pagado"]["tokens_salida"]]}
    # el juicio guarda solo tokens: el costo lo calcula el informe
    assert not re.search(r'"[a-z_]*(costo|precio)[a-z_]*":', json.dumps(doc))
    assert doc["completa"] is True and doc["juez"] == {"proveedor": "typesafe", "modelo": "jev-1.13.0",
                                                        "modelos_devueltos": ["jev-1.13.0"],
                                                        "por_criterio": False}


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
    for cambio, nombre in ((dict(umbral=0.6), "umbral"), (dict(confianza_min=0.3), "confianza mínima"),
                           (dict(por_criterio=True), "una llamada por criterio"),
                           (dict(max_chars=100), "tope de caracteres"), (dict(max_palabras=99), "largo máximo")):
        with pytest.raises(juez.ErrorJuez, match=f"cambió: {nombre}"):
            _juzgar(corrida, Evaluador(), cfg=juez.Config(pausa_s=0, **cambio))
    doc = json.loads((corrida.parent / "corrida.juez.json").read_text(encoding="utf-8"))
    assert set(doc["huella_juicio"]) == {"rubrica", "version_evidencia", "modelo", "max_palabras", "umbral",
                                         "confianza_min", "por_criterio", "max_chars", "banco_sha256"}
    assert doc["huella_juicio"]["banco_sha256"] == doc["corrida"]["banco_sha256"]


def test_banco_distinto_aborta_salvo_permiso(corrida, tmp_path, monkeypatch, capsys):
    otro = tmp_path / "otro.yaml"
    otro.write_text((tmp_path / "banco.yaml").read_text(encoding="utf-8") + "\n# cambio\n", encoding="utf-8")
    ev = Evaluador()
    with pytest.raises(juez.ErrorJuez, match="no es el mismo"):
        _juzgar(corrida, ev, banco_ruta=otro)
    assert ev.llamadas == [] and not (corrida.parent / "corrida.juez.json").exists()
    _jev_simulado(monkeypatch, ev)
    assert juez.main(["--judge", str(corrida), "--banco", str(otro), "--pausa", "0"]) == 2
    assert "--permitir-banco-distinto" in capsys.readouterr().err
    doc = _juzgar(corrida, ev, banco_ruta=otro, permitir_banco_distinto=True)
    assert doc["corrida"]["banco_coincide"] is False and doc["corrida"]["banco_distinto_permitido"] is True
    usado = doc["corrida"]["banco_sha256_usado"]
    assert doc["huella_juicio"]["banco_sha256"] == usado != doc["corrida"]["banco_sha256"]


def test_corrida_sin_huella_de_banco_aborta(corrida):
    datos = json.loads(corrida.read_text(encoding="utf-8"))
    del datos["corrida"]["banco"]["sha256"]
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
    assert "umbral 0,5\n" in salida.out and "correctas 75,0 %" in salida.out and "USD" not in salida.out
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
    # J01: primera llamada válida y la segunda sin probabilidad (por criterio): dos líneas, FAILED.
    salidas = [_respuesta({"exactitud": 0.9}, entrada=700, modelo="jev-x"), _respuesta({}, entrada=300),
               *[_respuesta(dict.fromkeys(rubrica.CRITERIOS, 0.9)) for _ in range(20)]]
    ev = juez_jev.EvaluadorJev("jev-1.13.0", cliente=Cliente(*salidas), por_criterio=True)
    cfg = juez.Config(pausa_s=0, por_criterio=True)
    doc = _juzgar(corrida, ev, cfg=cfg)
    lineas = _libro(corrida)
    j01 = [x for x in lineas if x["pregunta"] == "J01"]
    assert [(x["ok"], x["tokens_entrada"], x["modelo"], x["modelo_devuelto"]) for x in j01] == [
        (True, 700, "jev-1.13.0", "jev-x"), (False, 300, "jev-1.13.0", "jev-1.13.0")]
    assert set(j01[0]) == {"fecha", "componente", "proveedor", "modelo", "modelo_devuelto", "pregunta",
                           "tokens_entrada", "tokens_salida", "ok", "causa", "consumo_perdido"}
    assert j01[0]["consumo_perdido"] is False and j01[0]["causa"] is None
    assert j01[0]["componente"] == "juez"
    fila = _por_id(doc)["J01"]
    assert fila["outcome"] == juez.FAILED and (fila["llamadas"], fila["tokens_entrada"]) == (2, 1000)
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
        juez_jev.EvaluadorJev(cliente=Cliente(_respuesta({"exactitud": 2}, entrada=50))).evaluar({}, ["exactitud"])
    assert [(u.tokens_entrada, u.ok) for u in exc.value.usos] == [(50, False)]
    error = TypeSafeRateLimitError(429, {}, httpx2.Headers(), "x")
    cliente = Cliente(_respuesta({"exactitud": 0.8}, entrada=10), error)
    with pytest.raises(juez_jev.ErrorEvaluador) as exc:
        juez_jev.EvaluadorJev(cliente=cliente, por_criterio=True).evaluar({}, ["exactitud", "alcance"])
    assert [(u.tokens_entrada, u.ok) for u in exc.value.usos] == [(10, True)]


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
    doc = _juzgar(corrida, Evaluador(probabilidades={"exactitud": 0.9}))
    assert _por_id(doc)["J01"]["resultado"] == rubrica.CORRECTA
    _cambiar_fila(corrida, "J01", respuesta="Otra cosa totalmente distinta.")
    ev = Evaluador(probabilidades={"exactitud": 0.1})
    doc = _juzgar(corrida, ev)
    assert [e["pregunta"] for e, _ in ev.llamadas] == ["pregunta J01"]  # las demás se conservan
    assert _por_id(doc)["J01"]["resultado"] == rubrica.INCORRECTA
    assert _por_id(doc)["J02"]["resultado"] == rubrica.CORRECTA


def test_respuesta_igual_conserva_el_juicio_sin_llamar(corrida):
    _juzgar(corrida, Evaluador())
    ev = Evaluador(probabilidades={"exactitud": 0.1})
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


def _jev_con_cliente(monkeypatch, cliente, por_criterio=False):
    """El EvaluadorJev real con un cliente doble: nunca se arma el SDK de TypeSafe."""
    monkeypatch.setenv("TYPESAFE_API_KEY", LLAVE)
    monkeypatch.setattr(juez_jev, "TypeSafeClient", lambda **kw: pytest.fail("no debe armar el SDK real"))
    monkeypatch.setattr(juez, "EvaluadorJev",
                        lambda *a, **k: juez_jev.EvaluadorJev("jev-1.13.0", cliente=cliente, por_criterio=por_criterio))


def _ok():
    return _respuesta(dict.fromkeys(rubrica.CRITERIOS, 0.9))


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
        juez_jev.EvaluadorJev().evaluar({}, ["exactitud"])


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
    # Por criterio: J01 tiene una llamada contestada y la segunda se corta con Ctrl+C.
    cliente = Cliente(_respuesta(dict.fromkeys(rubrica.CRITERIOS, 0.9), entrada=700), KeyboardInterrupt())
    _jev_con_cliente(monkeypatch, cliente, por_criterio=True)
    assert juez.main(["--judge", str(corrida), "--pausa", "0", "--por-criterio"]) == 130
    lineas = _libro(corrida)
    assert [(x["pregunta"], x["ok"], x["consumo_perdido"], x["causa"], x["tokens_entrada"]) for x in lineas] == [
        ("J01", True, False, None, 700), ("J01", False, True, "interrumpida (Ctrl+C)", 0)]
    doc = json.loads((corrida.parent / "corrida.juez.json").read_text(encoding="utf-8"))
    assert "J01" not in _por_id(doc) and doc["resumen"]["fallidas"] == []  # queda sin juzgar, no FAILED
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
