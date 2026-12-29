"""Copia local de los GET de la API pública, referencias del banco y cargador por carpeta."""

import json

import pytest

from evaluacion.banco import ErrorBanco, cargar_banco, sha256_banco
from evaluacion.copia_api import (
    FORMATO, ErrorCopia, NoResoluble, cargar_copia, rellenar, resolver, rutas_requeridas, sha256_respuestas,
)

RESPUESTAS = {
    "/api/geo/sitios/": {"estado": 200, "cuerpo": {"features": [
        {"properties": {"id": 105, "vereda": "Monquetiva", "departamento": "Cundinamarca"}},
        {"properties": {"id": 7, "vereda": "", "departamento": "Cundinamarca"}},
        {"properties": {"id": 300, "vereda": "", "departamento": "Caldas"}},
    ]}},
    "/api/geo/series/?gas=CH4&sitio=105": {"estado": 200, "cuerpo": {"resultados": [
        {"fecha": "2024-03-01", "valor": 12.5}, {"fecha": "2025-10-07", "valor": 0.0735}]}},
    "/api/auth/me/": {"estado": 401, "cuerpo": {"detail": "sin credenciales"}},
}


@pytest.fixture
def copia(tmp_path):
    ruta = tmp_path / "copia.json"
    ruta.write_text(json.dumps({"formato": FORMATO, "fecha": "2026-12-10T12:00:00Z", "base_url": "https://x",
                                "sha256": sha256_respuestas(RESPUESTAS), "respuestas": RESPUESTAS}))
    return cargar_copia(ruta)


@pytest.mark.parametrize("referencia,valor", [
    ("copia:/api/geo/sitios/|features|contar", 3),
    ("copia:/api/geo/sitios/|features.properties.departamento|unicos", ["Caldas", "Cundinamarca"]),
    ("copia:/api/geo/sitios/|features[properties.id=105]|primero|properties.vereda", "Monquetiva"),
    ("copia:/api/geo/sitios/|features[0].properties.id", 105),
    ("copia:/api/geo/sitios/|features[-1].properties.id", 300),
    ("copia:/api/geo/series/?gas=CH4&sitio=105|resultados|max_por:fecha|valor", 0.0735),
    ("copia:/api/geo/series/?gas=CH4&sitio=105|resultados.valor|max", 12.5),
    ("copia:/api/geo/series/?gas=CH4&sitio=105|resultados.valor|min|redondear:2", 0.07),
    ("copia:/api/geo/series/?gas=CH4&sitio=105|resultados.valor|promedio|redondear:2", 6.29),
    # «~=»: texto contenido, sin distinguir mayúsculas; un campo vacío no coincide con nada.
    ("copia:/api/geo/sitios/|features[properties.vereda~=QUETI]|contar", 1),
    ("copia:/api/geo/sitios/|features[properties.departamento~=cal]|primero|properties.id", 300),
    # Sin tildes, mayúsculas, espacios ni signos, como compara el bot (mcp_server/texto.py).
    ("copia:/api/geo/sitios/|features[properties.departamento~=CALDÁS]|contar", 1),
    ("copia:/api/geo/sitios/|features[properties.vereda~=mon quetiva]|contar", 1),
    # Desigualdad: «None» compara con el campo nulo o ausente.
    ("copia:/api/geo/sitios/|features[properties.departamento!=Caldas]|contar", 2),
    ("copia:/api/geo/sitios/|features[properties.departamento!=Caldas][properties.vereda!=]|primero|properties.id", 105),
    # Guarda «igual»: deja pasar el valor si es exactamente ese.
    ("copia:/api/geo/sitios/|features|contar|igual:3", 3),
    ("copia:/api/geo/sitios/|features[properties.departamento=Caldas]|primero|properties.id|igual:300", 300),
    ("copia:/api/geo/sitios/|features|contar|igual:3.0", 3),
    ("copia:/api/geo/series/?gas=CH4&sitio=105|resultados[0].valor|igual:12.50", 12.5),
    # «None» es nulo o ausente; el texto vacío se filtra con «[campo=]».
    ("copia:/api/geo/sitios/|features[properties.vereda!=None]|contar", 3),
    ("copia:/api/geo/sitios/|features[properties.vereda=]|contar", 2),
    ("copia:/api/geo/sitios/|features[properties.nombre=None]|contar", 3),
])
def test_referencias(copia, referencia, valor):
    assert resolver(referencia, copia) == valor


@pytest.mark.parametrize("referencia", [
    "copia:/api/geo/resumen/|features|contar",          # ruta que no está en la copia
    "copia:/api/auth/me/|detail",                         # ruta con error en la copia
    "copia:/api/geo/sitios/|features[properties.id=9999]|primero",
    "copia:/api/geo/sitios/|nada",
    "copia:/api/geo/sitios/|features[properties.vereda~=lagunaseca]|primero",  # nada contiene el texto
    "copia:/api/geo/sitios/|features.properties.vereda|promedio",                # promedio sin números
    # «~=» con texto vacío, solo espacios o solo signos coincidiría con todo: error del banco.
    "copia:/api/geo/sitios/|features[properties.vereda~=]|contar",
    "copia:/api/geo/sitios/|features[properties.vereda~= ]|contar",
    "copia:/api/geo/sitios/|features[properties.vereda~=_-]|contar",
    # «igual» con otro valor: la premisa cambió.
    "copia:/api/geo/sitios/|features|contar|igual:4",
    "copia:/api/geo/sitios/|features[properties.departamento=Caldas]|contar|igual:0",
    "copia:/api/geo/sitios/|features|contar|igual:",                                # sin valor
    "copia:/api/geo/sitios/|features|contar|igual:tres",
])
def test_referencias_no_resolubles(copia, referencia):
    with pytest.raises(NoResoluble):
        resolver(referencia, copia)


def test_copia_editada_se_rechaza(tmp_path):
    ruta = tmp_path / "copia.json"
    ruta.write_text(json.dumps({"formato": FORMATO, "sha256": "0" * 64, "respuestas": RESPUESTAS}))
    with pytest.raises(ErrorCopia, match="sha256"):
        cargar_copia(ruta)
    ruta.write_text(json.dumps({"formato": "otro", "respuestas": {}}))
    with pytest.raises(ErrorCopia, match="formato"):
        cargar_copia(ruta)


def test_rellenar_marcadores_y_valores(copia):
    r = rellenar({"sitio": "copia:/api/geo/sitios/|features[0].properties.id", "gas": "CH4"},
                 ["copia:/api/geo/sitios/|features.properties.departamento|unicos", "metano"], True, copia)
    assert r.falta is None
    assert r.parametros == {"sitio": 105, "gas": "CH4"}
    assert r.valores_esperados == ["Caldas", "Cundinamarca", "metano"]
    assert rellenar({}, [], True, None).falta.startswith("la pregunta depende de un dato real")
    assert "no da un valor simple" in rellenar(
        {"x": "copia:/api/geo/sitios/|features.properties.id"}, [], False, copia).falta
    assert rellenar({"x": 1}, [2], False, None).falta is None  # sin referencias ni dato: no hace falta copia


def test_rutas_requeridas_para_la_captura(tmp_path):
    (tmp_path / "b.yaml").write_text("""
rubrica: [{id: r, descripcion: d, escala: {min: 0, max: 1}}]
preguntas:
  - {id: A, tipo: datos, texto: "sitio {s}", respuesta_esperada: y, parametros: {s: "copia:/api/geo/sitios/|features[0].properties.id"},
     valores_esperados: ["copia:/api/geo/series/?gas=CH4&sitio=105|resultados|contar"]}
""")
    assert rutas_requeridas(cargar_banco(tmp_path).preguntas) == ["/api/geo/series/?gas=CH4&sitio=105",
                                                                  "/api/geo/sitios/"]


def test_cargador_acepta_la_carpeta_del_banco(tmp_path):
    r = "rubrica: [{id: r, descripcion: d, escala: {min: 0, max: 1}}]\n"
    (tmp_path / "1-bateria.yaml").write_text(r + "preguntas: [{id: B01, tipo: proyecto, texto: hola, respuesta_esperada: x}]")
    (tmp_path / "2-nuevas.yml").write_text(r + "preguntas: [{id: M01, tipo: mixta, texto: y, respuesta_esperada: x}]")
    (tmp_path / "notas.txt").write_text("no es YAML")
    banco = cargar_banco(tmp_path)
    assert [p.id for p in banco.preguntas] == ["B01", "M01"] and len(banco.rubrica) == 1
    assert len(sha256_banco(tmp_path)) == 64
    (tmp_path / "3-dup.yaml").write_text(r + "preguntas: [{id: B01, tipo: proyecto, texto: z, respuesta_esperada: x}]")
    with pytest.raises(ErrorBanco, match="B01: id duplicado"):
        cargar_banco(tmp_path)


def test_carpeta_sin_yaml_da_error_claro(tmp_path):
    with pytest.raises(ErrorBanco, match="no hay ningún archivo .yaml"):
        cargar_banco(tmp_path)


def test_referencia_que_no_resuelve_es_error_del_banco_y_sin_copia_es_pieza_ausente(copia):
    r = rellenar({}, ["copia:/api/geo/resumen/|features|contar"], True, copia)
    assert r.falta and r.error_banco
    r = rellenar({"x": "copia:/api/geo/sitios/|features.properties.id"}, [], False, copia)
    assert "no da un valor simple" in r.falta and r.error_banco
    # sin copia no es un defecto del banco: falta la pieza
    for relleno in (rellenar({}, [], True, None),
                    rellenar({}, ["copia:/api/geo/sitios/|features|contar"], False, None)):
        assert relleno.falta and not relleno.error_banco


def test_lista_vacia_real_es_un_dato_valido_para_los_valores_esperados(copia):
    vacia = "copia:/api/geo/sitios/|features[properties.departamento=Boyacá]"
    r = rellenar({}, [vacia, "metano"], True, copia)
    assert r.falta is None and not r.error_banco
    assert r.valores_esperados == ["metano"] and r.vacias == [vacia] and r.referencias[vacia] == []
    # pero no sirve para llenar un marcador del texto
    r = rellenar({"sitio": vacia}, [], True, copia)
    assert r.falta and r.error_banco
    # y sigue siendo error tomar el primero de una lista vacía
    assert rellenar({}, [vacia + "|primero"], True, copia).error_banco


def test_copia_inexistente_da_mensaje_en_espanol(tmp_path):
    with pytest.raises(ErrorCopia, match="no existe") as e:
        cargar_copia(tmp_path / "nada.json")
    assert "No such file" not in str(e.value)


def test_copia_que_no_es_json_da_el_motivo_en_espanol(tmp_path):
    from evaluacion.copia_api import ErrorCopia, cargar_copia
    ruta = tmp_path / "copia.json"
    ruta.write_text('{"formato": ', encoding="utf-8")
    with pytest.raises(ErrorCopia) as exc:
        cargar_copia(ruta)
    assert "no es un JSON válido (línea 1, columna 13)" in str(exc.value) and "Expecting" not in str(exc.value)


def test_igual_sin_valor_lo_dice(copia):
    with pytest.raises(NoResoluble, match="«igual:» sin valor"):
        resolver("copia:/api/geo/sitios/|features|contar|igual:", copia)
