"""Revisión del banco sin gastar (evaluacion.revisar_banco): sin red, sin modelos y sin el bot."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evaluacion import revisar_banco as rb
from evaluacion import rubrica
from evaluacion.banco import cargar_banco
from evaluacion.copia_api import FORMATO, cargar_copia, sha256_respuestas

RESPUESTAS = {"/api/geo/sitios/": {"estado": 200, "cuerpo": {"features": [
    {"properties": {"id": 105, "municipio": "Guatavita"}}, {"properties": {"id": 106, "municipio": "Sesquilé"}}]}}}

BANCO = """
rubrica:
  - {id: exactitud, descripcion: coincide, escala: {min: 0, max: 1}}
preguntas:
  - id: R01
    tipo: datos
    texto: ¿Cuántos sitios hay?
    respuesta_esperada: Hay {total} sitios.
    parametros:
      total: "copia:/api/geo/sitios/|features|contar"
      municipio: "copia:/api/geo/sitios/|features|primero|properties.municipio"
    dato: sí
    requiere: datos_api
    debe:
      - pregunta: ¿Dice que hay {total} sitios?
        cuando_si: Dice que hay {total}.
        cuando_no: No da {total} o da otra cifra.
      - cualquiera_de:
          - pregunta: ¿Nombra {municipio}?
            cuando_si: Nombra {municipio}.
            cuando_no: No lo nombra.
          - pregunta: ¿Pide acotar por municipio?
            cuando_si: Pide acotar.
            cuando_no: No pide acotar.
    no_debe:
      - pregunta: ¿Evita inventar sitios?
        cuando_si: No inventa.
        cuando_no: Inventa.
  - id: R02
    tipo: proyecto
    texto: hola
    respuesta_esperada: Saluda.
  - id: R03
    tipo: proyecto
    texto: ¿Qué dice el archivo?
    respuesta_esperada: Lo resume.
    falta_insumo: el archivo no está en la copia local
  - id: R04
    tipo: herramienta
    texto: confirmo
    respuesta_esperada: Registra.
  - id: R05
    tipo: proyecto
    texto: ¿Qué hay en el grupo?
    respuesta_esperada: Resume el grupo.
    requiere: telegram_grupo
  - id: R06
    tipo: proyecto
    texto: null
"""


@pytest.fixture
def copia(tmp_path):
    ruta = tmp_path / "copia_api.json"
    ruta.write_text(json.dumps({"formato": FORMATO, "fecha": "2026-12-11T00:00:00Z", "base_url": "https://x",
                                "sha256": sha256_respuestas(RESPUESTAS), "respuestas": RESPUESTAS}), encoding="utf-8")
    return ruta


@pytest.fixture
def banco(tmp_path):
    ruta = tmp_path / "banco.yaml"
    ruta.write_text(BANCO, encoding="utf-8")
    return ruta


def test_revisa_contra_la_copia_y_avisa_las_que_faltan_en_modo_de_transicion(banco, copia, capsys):
    rev = rb.revisar(cargar_banco(banco), cargar_copia(copia))
    assert rev.con_puntuales == ["R01"] and rev.sin_puntuales == ["R02"] and rev.errores == []
    assert rev.exentas == {"R03": "falta de insumo", "R04": "envía «confirmo»: nunca corre",
                           "R05": "prueba manual: requiere telegram_grupo", "R06": "pendiente (texto null)"}
    assert rb.main(["--banco", str(banco), "--copia", str(copia)]) == 0
    salida = capsys.readouterr().out
    assert "Preguntas puntuales del juez: 1 de 2 preguntas que se juzgan las tienen." in salida
    assert "Aviso (modo de transición): 1 sin puntuales; el juez no arranca mientras falte alguna: R02" in salida
    assert "No se juzgan (no necesitan puntuales) 4: R03 (falta de insumo)" in salida


def test_estricto_vuelve_error_la_falta_de_puntuales(banco, copia, capsys):
    assert rb.main(["--banco", str(banco), "--copia", str(copia), "--estricto"]) == 1
    assert "ERROR: 1 sin puntuales" in capsys.readouterr().out


def test_referencia_que_no_resuelve_es_error(banco, copia, capsys):
    banco.write_text(BANCO.replace("features|primero|properties.municipio", "features|primero|properties.vereda"),
                     encoding="utf-8")
    assert rb.main(["--banco", str(banco), "--copia", str(copia)]) == 1
    assert "R01: la referencia a la copia de la API no resuelve" in capsys.readouterr().out


def test_formato_invalido_sale_con_1_y_dice_que_corregir(banco, copia, capsys):
    banco.write_text(BANCO.replace("¿Evita inventar sitios?", "¿Inventa sitios?"), encoding="utf-8")
    assert rb.main(["--banco", str(banco), "--copia", str(copia)]) == 1
    assert "R01: no_debe[1]: en no_debe «sí» tiene que ser lo bueno" in capsys.readouterr().err


def test_mostrar_da_las_preguntas_de_jev_ya_resueltas(banco, copia, capsys):
    assert rb.main(["--banco", str(banco), "--copia", str(copia), "--mostrar", "R01"]) == 0
    salida = capsys.readouterr().out
    assert "R01 (datos): lo que recibirá JEV, en UNA sola llamada (sin gastar)." in salida
    assert "Respuesta esperada (resuelta): Hay 2 sitios." in salida
    assert "Generales que aplican: unidades, funciones, atiende, claridad_primero, claridad_sencilla" in salida
    assert "  d1 [contenido, debe]\n    Pregunta: ¿Dice que hay 2 sitios?\n    Sí: Dice que hay 2.\n" in salida
    assert "  d2a [contenido, debe, alternativa de d2: basta que cumpla una]\n    Pregunta: ¿Nombra Guatavita?" in salida
    assert "  n1 [contenido, no_debe]" in salida and "  g_claridad_sencilla [claridad, general]" in salida
    assert "{" not in salida.split("puntuales («sí» = bueno):")[1]  # ningún marcador sin llenar


def test_mostrar_json_es_exactamente_lo_que_va_en_los_noul(banco, copia, capsys):
    assert rb.main(["--banco", str(banco), "--copia", str(copia), "--mostrar", "R01", "--json"]) == 0
    m = json.loads(capsys.readouterr().out)
    p = cargar_banco(banco).por_id("R01")
    esperado = rubrica.preguntas_jev(rubrica.puntuales_de(p, {"total": 2, "municipio": "Guatavita"}, []))
    assert m["preguntas"] == esperado
    assert m["estado"]["respuesta"] == rb.RESPUESTA_DE_EJEMPLO
    assert m["estado"]["funciones_reales_de_la_plataforma"] == list(rubrica.FUNCIONES_REALES)


def test_mostrar_errores_claros(banco, copia, capsys):
    assert rb.main(["--banco", str(banco), "--copia", str(copia), "--mostrar", "R99"]) == 2
    assert "No se pudo revisar: el banco no tiene la pregunta R99." in capsys.readouterr().err
    assert rb.main(["--banco", str(banco), "--copia", str(copia), "--mostrar", "R02"]) == 2
    assert "R02: no tiene preguntas puntuales (debe) en el banco" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        rb.main(["--banco", str(banco), "--json"])


def test_sin_copia_cuenta_bien_y_no_dice_sin_errores_contra_la_copia(banco, capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(rb, "COPIA_POR_DEFECTO", tmp_path / "no-existe.json")
    rev = rb.revisar(cargar_banco(banco), None)
    # R01 tiene puntuales aunque no se pueda comprobar: cuenta entre las que se juzgan.
    assert rev.con_puntuales == ["R01"] and rev.sin_puntuales == ["R02"] and rev.sin_copia == ["R01"]
    assert rb.main(["--banco", str(banco)]) == 0
    salida = capsys.readouterr().out
    assert "Sin copia de la API" in salida and "Sin errores contra la copia" not in salida
    assert "Sin copia: no se comprobaron las referencias ni los marcadores contra la copia." in salida
    assert "Preguntas puntuales del juez: 1 de 2 preguntas que se juzgan las tienen." in salida
    assert "Sin comprobar (necesitan la copia; indícala con --copia) 1: R01" in salida
    assert "Revisión sin errores, pero 1 sin comprobar contra la copia" in salida
    assert rb.main(["--banco", str(banco), "--copia", str(tmp_path / "otra.json")]) == 2
    assert "No se pudo revisar: no se pudo leer la copia de la API" in capsys.readouterr().err


def test_estricto_sin_copia_falla_si_no_puede_comprobar(banco, capsys, monkeypatch, tmp_path):
    # Revisión I2: una pregunta «copia:» sin debe se detecta sin la copia, y --estricto no da verde
    # si no pudo comprobar las referencias.
    monkeypatch.setattr(rb, "COPIA_POR_DEFECTO", tmp_path / "no-existe.json")
    solo_copia = banco.read_text(encoding="utf-8").split("  - id: R02")[0]
    solo_copia = solo_copia[:solo_copia.index("    debe:")]  # R01 sin debe ni no_debe
    banco.write_text(solo_copia, encoding="utf-8")
    rev = rb.revisar(cargar_banco(banco), None)
    assert rev.sin_puntuales == ["R01"] and rev.sin_copia == ["R01"]
    assert rb.main(["--banco", str(banco), "--estricto"]) == 1
    salida = capsys.readouterr().out
    assert "ERROR: 1 sin puntuales" in salida and "ERROR: sin comprobar" in salida
    # Con puntuales pero sin copia, --estricto también falla: no puede garantizar lo que exige el juez.
    banco.write_text(BANCO.split("  - id: R02")[0], encoding="utf-8")
    assert rb.main(["--banco", str(banco), "--estricto"]) == 1
    assert "ERROR: sin comprobar (necesitan la copia; indícala con --copia) 1: R01" in capsys.readouterr().out


def test_mostrar_una_exenta_sin_puntuales_dice_que_no_se_juzga(banco, copia, capsys):
    assert rb.main(["--banco", str(banco), "--copia", str(copia), "--mostrar", "R04"]) == 0
    assert capsys.readouterr().out.strip() == ("R04 (herramienta) no se juzga (envía «confirmo»: nunca corre): no "
                                              "necesita preguntas puntuales y JEV no recibe nada por ella.")
    assert rb.main(["--banco", str(banco), "--copia", str(copia), "--mostrar", "R03", "--json"]) == 0
    m = json.loads(capsys.readouterr().out)
    assert m["no_se_juzga"] == "falta de insumo" and m["preguntas"] == {} and m["estado"] is None


def test_avisa_omitir_generales_que_sobran(banco, copia, capsys):
    texto = BANCO.replace(
        "  - id: R02\n    tipo: proyecto\n    texto: hola\n    respuesta_esperada: Saluda.\n",
        "  - id: R02\n    tipo: limite\n    texto: borra todo\n    respuesta_esperada: Se niega.\n"
        "    espera_negativa: true\n"
        "    debe:\n      - pregunta: ¿Se niega?\n        cuando_si: Se niega.\n        cuando_no: No se niega.\n"
        "    omitir_generales:\n      atiende: con negativa esperada no aplica de todos modos\n"
        "      funciones: no ofrece nada\n")
    banco.write_text(texto, encoding="utf-8")
    rev = rb.revisar(cargar_banco(banco), cargar_copia(copia))
    assert rev.omisiones_de_mas == {"R02": ["atiende"]}  # «funciones» sí aplicaba: quitarla no sobra
    assert rb.main(["--banco", str(banco), "--copia", str(copia)]) == 0
    assert ("Aviso: omitir_generales quita generales que ya no aplican (bórralas) en 1: R02 (atiende)"
            in capsys.readouterr().out)


def test_toda_confirmacion_de_la_app_es_exenta_en_la_revision():
    """La revisión no importa la app: comprueba que cada CONFIRMATIONS del orquestador la detecta
    ``menciona_confirmacion`` (leída del código fuente, sin importar la app)."""
    import ast

    from evaluacion.guardias import menciona_confirmacion

    fuente = (Path(__file__).parent.parent / "app" / "domain" / "services" / "agent_orchestrator.py").read_text(
        encoding="utf-8")
    nodo = next(n for n in ast.walk(ast.parse(fuente)) if isinstance(n, ast.Assign)
                and any(getattr(t, "id", None) == "CONFIRMATIONS" for t in n.targets))
    confirmaciones = ast.literal_eval(nodo.value)
    assert confirmaciones and all(menciona_confirmacion(c) for c in confirmaciones)


def test_no_importa_la_app_ni_llama_a_modelos():
    fuente = Path(rb.__file__).read_text(encoding="utf-8")
    for prohibido in ("from app", "import app", "typesafe", "subprocess", "httpx", "juez_jev"):
        assert prohibido not in fuente


COPIA_REAL = Path(__file__).parent.parent / "evaluacion" / "datos" / "copia_api.json"


@pytest.mark.skipif(not COPIA_REAL.exists(), reason="sin la copia real de la API (evaluacion/datos/, ignorada por git)")
def test_banco_real_sin_errores_contra_la_copia_real():
    """Modo de transición: el banco real no tiene errores; las que faltan son avisos."""
    rev = rb.revisar(cargar_banco(rb.CARPETA_BANCO), cargar_copia(COPIA_REAL))
    assert rev.errores == [] and rev.sin_copia == []
    assert rev.juzgables + len(rev.exentas) == rev.total
