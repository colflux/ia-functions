"""Concordancia del juez con una segunda opinión: lectura de la muestra y los pesos, acuerdo
simple y ponderado, intervalo de Wilson, estratos, meta y consola. Sin red ni modelos."""

from __future__ import annotations

import json
import math

import pytest

from evaluacion import concordancia


def _juez(*filas):
    """Documento del juez mínimo: (id, outcome, resultado, dudosa)."""
    return {"resultados": [{"id": i, "outcome": o, "resultado": r, "dudosa": d, "motivo": ""}
                           for i, o, r, d in filas]}


JUEZ = _juez(("J01", "JUZGADA", "parcial", False), ("J02", "JUZGADA", "parcial", False),
             ("J03", "JUZGADA", "parcial", True), ("J07", "JUZGADA", "incorrecta", False),
             ("J06", "SATURADO", None, False))


@pytest.fixture
def juez_json(tmp_path):
    ruta = tmp_path / "corrida.juez.json"
    ruta.write_text(json.dumps(JUEZ), encoding="utf-8")
    return str(ruta)


def test_concordancia_con_resultados_y_con_si_no(tmp_path, juez_json, capsys):
    muestra = tmp_path / "m.csv"
    muestra.write_text("id,resultado\nJ01,parcial\nJ02,correcta\nJ03,si\nJ07,no\nJ06,si\nZZ,no\n", encoding="utf-8")
    inf = concordancia.concordancia(JUEZ, concordancia.leer_muestra(muestra))
    assert (inf["comparadas"], inf["acuerdos"], inf["concordancia"], inf["ponderada"]) == (4, 3, 0.75, 0.75)
    assert [d["id"] for d in inf["desacuerdos"]] == ["J02"] and inf["cumple_meta"] is False
    assert inf["sin_juicio_del_juez"] == [{"id": "J06", "outcome": "SATURADO"}]
    assert inf["ids_fuera_de_la_corrida"] == ["ZZ"]
    assert inf["con_pesos"] is False and inf["n_efectivo"] == 4
    muestra.write_text("id,resultado\nJ01,parcial\nJ03,pasa\nJ07,incorrecta\n", encoding="utf-8")
    assert concordancia.main(["--juez", juez_json, "--muestra", str(muestra)]) == 0
    assert concordancia.TEXTO_NO_CUMPLE not in capsys.readouterr().out
    muestra.write_text("id,resultado\nJ01,correcta\n", encoding="utf-8")
    assert concordancia.main(["--juez", juez_json, "--muestra", str(muestra)]) == 1
    salida = capsys.readouterr().out
    assert "0,0 %" in salida and "frente a la meta de 85 %: NO CUMPLE" in salida
    assert salida.rstrip().endswith(concordancia.TEXTO_NO_CUMPLE)


def test_muestra_invalida(tmp_path):
    m = tmp_path / "m.csv"
    m.write_text("id,otra\nA,si\n", encoding="utf-8")
    with pytest.raises(concordancia.ErrorMuestra):
        concordancia.leer_muestra(m)
    m.write_text("id,resultado\nA,quizá\n", encoding="utf-8")
    with pytest.raises(concordancia.ErrorMuestra):
        concordancia.leer_muestra(m)


# ------------------------------------------------------------ pesos

def test_leer_pesos(tmp_path):
    m = tmp_path / "m.csv"
    m.write_text("id,resultado\nA,si\n", encoding="utf-8")
    assert concordancia.leer_pesos(m) == {}
    m.write_text('id,resultado,peso\nA,si,1.0\nB,no,"2,5"\n,si,\n', encoding="utf-8")
    assert concordancia.leer_pesos(m) == {"A": 1.0, "B": 2.5}
    assert concordancia.leer_muestra(m) == {"A": True, "B": False}  # la columna peso no estorba


@pytest.mark.parametrize("peso", ["", "x", "0", "-1", "nan", "inf"])
def test_peso_invalido(tmp_path, peso):
    m = tmp_path / "m.csv"
    m.write_text(f"id,resultado,peso\nA,si,{peso}\n", encoding="utf-8")
    with pytest.raises(concordancia.ErrorMuestra, match="fila 2"):
        concordancia.leer_pesos(m)


def test_ponderada_estima_la_corrida():
    # 2 dudosas (peso 1): 1 acuerdo; 2 no dudosas que representan 9 cada una: las 2 de acuerdo.
    juez = _juez(("A", "JUZGADA", "correcta", True), ("B", "JUZGADA", "correcta", True),
                 ("C", "JUZGADA", "correcta", False), ("D", "JUZGADA", "incorrecta", False))
    muestra = {"A": "correcta", "B": "incorrecta", "C": "correcta", "D": "incorrecta"}
    pesos = {"A": 1.0, "B": 1.0, "C": 9.0, "D": 9.0}
    inf = concordancia.concordancia(juez, muestra, pesos=pesos)
    assert inf["concordancia"] == 0.75  # en la muestra
    assert inf["ponderada"] == round(19 / 20, 4) and inf["cumple_meta"] is True and inf["con_pesos"] is True
    assert inf["n_efectivo"] == round(20 ** 2 / (1 + 1 + 81 + 81), 2)
    assert inf["por_estrato"] == {"dudosas": {"comparadas": 2, "acuerdos": 1, "valor": 0.5},
                                  "no_dudosas": {"comparadas": 2, "acuerdos": 2, "valor": 1.0}}
    assert inf["desacuerdos"][0]["id"] == "B" and inf["desacuerdos"][0]["peso"] == 1.0
    bajo, alto = inf["ic95"]
    assert bajo < inf["ponderada"] < alto <= 1.0
    # la meta se decide con la ponderada, no con la de la muestra
    assert concordancia.concordancia(juez, muestra)["cumple_meta"] is False


def test_sin_pesos_ponderada_igual_y_wilson_clasico():
    juez = _juez(*[(f"X{j}", "JUZGADA", "correcta", False) for j in range(40)])
    muestra = {f"X{j}": ("correcta" if j < 34 else "incorrecta") for j in range(40)}
    inf = concordancia.concordancia(juez, muestra)
    p, n, z = 34 / 40, 40, concordancia.Z_95
    centro = (p + z * z / (2 * n)) / (1 + z * z / n)
    medio = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    assert inf["ponderada"] == inf["concordancia"] == 0.85 and inf["cumple_meta"] is True
    assert inf["ic95"] == [round(centro - medio, 4), round(centro + medio, 4)]
    assert inf["ic95"] == [0.7093, 0.9294]
    # pesos todos iguales: mismo resultado que sin pesos
    iguales = concordancia.concordancia(juez, muestra, pesos={i: 3.0 for i in muestra})
    assert (iguales["ponderada"], iguales["ic95"], iguales["n_efectivo"]) == (0.85, inf["ic95"], 40)


def test_wilson_en_los_extremos():
    assert concordancia.wilson(1.0, 10)[1] == 1.0 and concordancia.wilson(1.0, 10)[0] < 1.0
    assert concordancia.wilson(0.0, 10)[0] == 0.0 and concordancia.wilson(0.0, 10)[1] > 0.0


def test_peso_faltante_es_error():
    with pytest.raises(concordancia.ErrorMuestra, match="falta el peso de J02"):
        concordancia.concordancia(JUEZ, {"J01": "parcial", "J02": "parcial"}, pesos={"J01": 1.0})


def test_sin_comparables():
    inf = concordancia.concordancia(JUEZ, {"J06": True})
    assert inf["ponderada"] is None and inf["ic95"] is None and inf["cumple_meta"] is False
    assert inf["por_estrato"]["dudosas"] == {"comparadas": 0, "acuerdos": 0, "valor": None}


def test_cli_con_pesos_del_csv(tmp_path, juez_json, capsys):
    m = tmp_path / "segunda_opinion.csv"
    m.write_text("id,resultado,peso\nJ01,parcial,10\nJ02,parcial,10\nJ03,correcta,1\n", encoding="utf-8")
    assert concordancia.main(["--juez", juez_json, "--muestra", str(m)]) == 0
    salida = capsys.readouterr().out
    assert salida.startswith("Concordancia estimada 95,2 % (IC 95 %: ")
    assert ": CUMPLE" in salida and concordancia.NOTA_META in salida
    assert "En la muestra, sin pesos: 66,7 % (2 de 3)" in salida
    assert "Dudosas del juez: 0,0 % (0 de 1)" in salida and "No dudosas: 100,0 % (2 de 2)" in salida
    assert "Desacuerdo en J03: juez parcial (dudosa), segunda opinión correcta" in salida


def test_cli_errores_con_prefijo(tmp_path, juez_json, capsys):
    assert concordancia.main(["--juez", str(tmp_path / "no.json"), "--muestra", str(tmp_path / "no.csv")]) == 2
    err = capsys.readouterr().err
    assert err.startswith("No se pudo calcular la concordancia: no existe el archivo ") and "Revisa la ruta." in err
    m = tmp_path / "m.csv"
    m.write_text("id,resultado,peso\nJ01,parcial,0\n", encoding="utf-8")
    assert concordancia.main(["--juez", juez_json, "--muestra", str(m)]) == 2
    assert "No se pudo calcular la concordancia: fila 2: el peso" in capsys.readouterr().err


@pytest.mark.parametrize("valor,texto", [(0.9333, "93,3 %"), (1.0, "100,0 %"), (0.0, "0,0 %"), (None, "sin dato")])
def test_porcentaje_colombiano(valor, texto):
    assert concordancia.porcentaje(valor) == texto


def test_porcentaje_meta():
    assert concordancia.porcentaje_meta(0.85) == "85 %" and concordancia.porcentaje_meta(0.875) == "87,5 %"


# ------------------------------------------------------------ sesgo neto y acuerdo binario (N5)

def test_sesgo_neto_y_acuerdo_binario_ponderados():
    # Juez: A correcta, B correcta, C parcial, D correcta. Segunda: A correcta, B parcial, C parcial,
    # D incorrecta. Pesos 1, 1, 4, 4 (suma 10).
    juez = _juez(("A", "JUZGADA", "correcta", True), ("B", "JUZGADA", "correcta", True),
                 ("C", "JUZGADA", "parcial", False), ("D", "JUZGADA", "correcta", False))
    muestra = {"A": "correcta", "B": "parcial", "C": "parcial", "D": "incorrecta"}
    pesos = {"A": 1.0, "B": 1.0, "C": 4.0, "D": 4.0}
    inf = concordancia.concordancia(juez, muestra, pesos=pesos)
    # correcta según el juez: A, B, D = 6/10; según la segunda: A = 1/10 → el juez infla 50 puntos
    assert inf["sesgo_neto"] == 0.5
    # correcta sí/no coincide en A (sí/sí) y C (no/no): (1 + 4) / 10
    binario = inf["acuerdo_binario"]
    assert binario["valor"] == 0.5 and binario["comparadas"] == 4
    n_ef = 10 ** 2 / (1 + 1 + 16 + 16)
    assert binario["ic95"] == [round(x, 4) for x in concordancia.wilson(0.5, n_ef)]
    # lo existente se mantiene y la concordancia estimada es la misma cifra que «ponderada»
    assert inf["concordancia_estimada"] == inf["ponderada"] == round(5 / 10, 4)
    assert inf["concordancia"] == 0.5 and inf["en_prueba"] == []


def test_sesgo_negativo_cuando_el_juez_es_mas_severo():
    juez = _juez(("A", "JUZGADA", "parcial", False), ("B", "JUZGADA", "correcta", False))
    inf = concordancia.concordancia(juez, {"A": "correcta", "B": "correcta"})
    assert inf["sesgo_neto"] == -0.5
    assert inf["acuerdo_binario"]["valor"] == 0.5


def test_binario_ignora_las_filas_si_no():
    juez = _juez(("A", "JUZGADA", "correcta", False), ("B", "JUZGADA", "parcial", False))
    inf = concordancia.concordancia(juez, {"A": True, "B": "correcta"})
    assert inf["comparadas"] == 2 and inf["acuerdo_binario"]["comparadas"] == 1
    assert inf["sesgo_neto"] == -1.0 and inf["acuerdo_binario"]["valor"] == 0.0
    solo_si_no = concordancia.concordancia(juez, {"A": True, "B": False})
    assert solo_si_no["sesgo_neto"] is None
    assert solo_si_no["acuerdo_binario"] == {"valor": None, "ic95": None, "comparadas": 0}


def test_sin_comparables_sin_sesgo_ni_binario():
    inf = concordancia.concordancia(JUEZ, {"J06": True})
    assert inf["concordancia_estimada"] is None and inf["sesgo_neto"] is None
    assert inf["acuerdo_binario"]["valor"] is None


@pytest.mark.parametrize("sesgo,texto", [
    (0.05, "El juez califica como correctas 5,0 puntos más que la segunda opinión."),
    (-0.125, "El juez califica como correctas 12,5 puntos menos que la segunda opinión."),
    (0.01, "El juez califica como correctas 1,0 punto más que la segunda opinión."),
    (0.0, "El juez califica como correctas la misma proporción de respuestas que la segunda opinión."),
    (None, None),
])
def test_texto_sesgo_en_lenguaje_llano(sesgo, texto):
    assert concordancia.texto_sesgo(sesgo) == texto


def test_consola_con_ic_junto_al_veredicto_sesgo_y_nota():
    juez = _juez(("A", "JUZGADA", "correcta", False), ("B", "JUZGADA", "correcta", False))
    lineas = concordancia.resumen(concordancia.concordancia(juez, {"A": "correcta", "B": "parcial"}))
    assert lineas[0] == ("Concordancia estimada 50,0 % (IC 95 %: 9,4 % a 90,5 %) frente a la meta de 85 %: "
                         "NO CUMPLE (1 de 2)")
    texto = "\n".join(lineas)
    assert "La meta se decide sobre la estimación, no sobre el límite inferior del intervalo." in texto
    assert "Sesgo neto: el juez califica como correctas 50,0 puntos más que la segunda opinión." in texto
    assert "Acuerdo en «correcta sí o no»: 50,0 % (IC 95 %: " in texto


# ------------------------------------------------------------ muestra incompleta (UX N14)

def test_muestra_incompleta_no_da_veredicto():
    juez = _juez(("A", "JUZGADA", "correcta", False))
    inf = concordancia.concordancia(juez, {"A": "correcta"})
    assert inf["cumple_meta"] is True
    lineas = concordancia.resumen(inf, hechas=1, total=4)
    assert lineas[0].endswith("frente a la meta de 85 %: muestra incompleta (1 de 4): todavía no hay veredicto")
    assert "  Acuerdos hasta ahora: 1 de 1" in lineas
    texto = "\n".join(lineas)
    assert "CUMPLE" not in texto and concordancia.NOTA_META not in texto
    assert "CUMPLE" in concordancia.resumen(inf, hechas=4, total=4)[0]
    vacio = concordancia.resumen(concordancia.concordancia(juez, {"Z": True}), hechas=0, total=4)
    assert vacio == ["Concordancia estimada: sin dato todavía; muestra incompleta (0 de 4): todavía no hay veredicto"]


# ------------------------------------------------------------ preguntas en prueba

def test_preguntas_en_prueba_no_se_comparan():
    juez = {"resultados": [
        {"id": "A", "outcome": "JUZGADA", "resultado": "correcta", "dudosa": False},
        {"id": "P", "outcome": "JUZGADA", "resultado": "correcta", "dudosa": False, "provisional": True},
    ]}
    inf = concordancia.concordancia(juez, {"A": "correcta", "P": "incorrecta"}, pesos={"A": 1.0, "P": 1.0})
    assert inf["comparadas"] == 1 and inf["concordancia_estimada"] == 1.0 and inf["en_prueba"] == ["P"]
    assert inf["desacuerdos"] == []


# ------------------------------------------------------------ CLI: sin comparables y errores del sistema

def test_cli_sin_comparables_sale_con_2(tmp_path, juez_json, capsys):
    m = tmp_path / "m.csv"
    m.write_text("id,resultado\nJ06,si\n", encoding="utf-8")
    assert concordancia.main(["--juez", juez_json, "--muestra", str(m)]) == 2
    salida = capsys.readouterr()
    assert concordancia.TEXTO_SIN_COMPARABLES in salida.err and "CUMPLE" not in salida.out
    assert concordancia.TEXTO_NO_CUMPLE not in salida.out


def test_cli_error_del_sistema_en_espanol(tmp_path, juez_json, capsys):
    carpeta = tmp_path / "carpeta.csv"
    carpeta.mkdir()
    assert concordancia.main(["--juez", juez_json, "--muestra", str(carpeta)]) == 2
    err = capsys.readouterr().err
    assert err.startswith(f"No se pudo calcular la concordancia: no se pudo leer o escribir {carpeta}: "
                          "es una carpeta, no un archivo.")
    assert "Is a directory" not in err and "Errno" not in err


# ------------------------------------------------------------ huella de las candidatas (ronda 4)

def _fila_juicio(i, outcome="JUZGADA", criterios=True, dudosa=False, provisional=False, huella="a" * 64):
    return {"id": i, "outcome": outcome, "criterios": {"exactitud": {}} if criterios else None,
            "dudosa": dudosa, "provisional": provisional, "respuesta_sha256": huella, "resultado": "correcta"}


def test_candidatas_filtra_como_la_segunda_opinion():
    filas = [_fila_juicio("A"), _fila_juicio("B", outcome="SATURADO"), _fila_juicio("C", criterios=False),
             _fila_juicio("D", provisional=True), {**_fila_juicio("E"), "id": ""}]
    assert [x["id"] for x in concordancia.candidatas(filas)] == ["A"]


def test_huella_candidatas_es_estable_y_no_depende_del_orden():
    filas = [_fila_juicio("B"), _fila_juicio("A", dudosa=True)]
    h = concordancia.huella_candidatas(filas)
    assert len(h) == 64 and h == concordancia.huella_candidatas(list(reversed(filas)))
    # lo que no es candidata ni lo que no forma parte de la huella la cambia
    extra = filas + [_fila_juicio("Z", outcome="SATURADO"), _fila_juicio("Y", provisional=True)]
    assert concordancia.huella_candidatas(extra) == h
    otra = [dict(filas[0], resultado="parcial", motivo="x"), filas[1]]
    assert concordancia.huella_candidatas(otra) == h
    assert concordancia.huella_candidatas([]) == concordancia.huella_candidatas([_fila_juicio("Z", outcome="FAILED")])


@pytest.mark.parametrize("cambio", [
    lambda f: f[0].update(dudosa=True),                      # otra dudosa
    lambda f: f[0].update(respuesta_sha256="b" * 64),        # respuesta repetida
    lambda f: f.append(_fila_juicio("C")),                   # saturada que ahora responde
    lambda f: f.pop(),                                       # una que ya no es candidata
    lambda f: f[1].update(provisional=True),                 # pregunta pasada a prueba
])
def test_huella_candidatas_cambia_si_cambia_el_juicio(cambio):
    filas = [_fila_juicio("A"), _fila_juicio("B", dudosa=True)]
    antes = concordancia.huella_candidatas(filas)
    cambio(filas)
    assert concordancia.huella_candidatas(filas) != antes


def test_ayuda_sin_marcas_de_codigo(capsys):
    with pytest.raises(SystemExit):
        concordancia.main(["--help"])
    ayuda = capsys.readouterr().out
    assert "``" not in ayuda and "**" not in ayuda and "--muestra" in ayuda
