"""El formato de las arquitecturas (specs/arquitectura-modular.md): actual.yaml describe el
bot de hoy, y un archivo mal escrito se rechaza diciendo dónde está cada error.

Sin red, sin base de datos y sin modelos. Las constantes de hoy se leen del código fuente
con `ast`, sin importarlo. Cuando la subtarea que conecta una parte quite su constante, la
comparación con ella se omite y queda la huella o el valor escrito aquí."""

import ast
import copy
import dataclasses
import hashlib
import sys
from pathlib import Path

import pytest
import yaml

from app.adapters.arquitectura.cargador import CARPETA, arquitecturas_disponibles, cargar_arquitectura
from app.domain.arquitectura import catalogo
from app.domain.arquitectura.definicion import ErrorArquitectura
from app.domain.arquitectura.llaves import parece_llave
from app.domain.arquitectura.prompts import rellenar
from app.domain.arquitectura.validacion import validar
from app.domain.services.atributos_sitio import esquema_para_prompt

RAIZ = Path(__file__).resolve().parents[1]
ORQUESTADOR = "app/domain/services/agent_orchestrator.py"
CARGA = "app/domain/services/carga_documentos.py"
VALIDACION = "app/domain/services/validacion_datos.py"
FILTRO = "app/domain/services/filtro_descripciones.py"
VISION = "app/adapters/vision/gemini_vision.py"
OBSERVADOR = "app/adapters/vision/gemini_observador.py"

FRAGMENTOS = {r.stem: r.read_text(encoding="utf-8") for r in (CARPETA / "prompts").glob("*.txt")}


def constante(archivo: str, nombre: str):
    """El valor de una constante del código, o skip si ya se quitó."""
    ruta = RAIZ / archivo
    for nodo in ast.parse(ruta.read_text(encoding="utf-8")).body if ruta.exists() else []:
        if isinstance(nodo, ast.Assign) and getattr(nodo.targets[0], "id", None) == nombre:
            return ast.literal_eval(nodo.value)
    pytest.skip(f"{nombre} ya no está en {archivo}: lo cuida el valor fijado en esta prueba")


# ── actual.yaml es el bot de hoy ───────────────────────────────────────────

# agente, instrucción (None: su prompt), archivo, constante y sha256 del texto
PROMPTS = [
    ("general", None, ORQUESTADOR, "SYSTEM_PROMPT",
     "1002a990818aefc881a189b26d7f8a41d3ed6bf0c5bd4eb1def3178049e4acb4"),
    ("revisor_descripcion", None, CARGA, "PROMPT_DESCRIPCION",
     "ddd293014f03d9e8ce5bdb9777b39c2acda620fdb4c77afdff23a34b5cb9a347"),
    ("revisor_documentos", None, CARGA, "PROMPT_REVISION",
     "0aef1cde0bca0cf1f0de6d184c80731aacca8d4edcbf43f17048ae4d52eeaaef"),
    ("validador_datos", None, VALIDACION, "PROMPT_VALIDACION",
     "7d2d1681fc77f40c74a1e103cb37de2d7dbbce04d71395cd521f88d29afe3184"),
    ("filtro_descripciones", None, FILTRO, "PROMPT",
     "624b158a1e7e8aaa0b9e7c30aee156e65fbefede7035c6c0aedffc1c73d4193b"),
    ("imagenes", "revisar_imagen", VISION, "PROMPT_IMAGEN",
     "cb4c951da74f5797536e8818ae051bbf6154678237e30ab58486bac47e27fb22"),
    ("imagenes", "observar_foto", OBSERVADOR, "PROMPT",
     "737df83fcd93380618f32817e5851d1763bb471466c3e8dc33ded3e2d45b2e13"),
    ("imagenes", "detallar_foto", OBSERVADOR, "PROMPT_DETALLE",
     "16a08bf6cb32994d3d97fc1744c5bf3991877e555442ca74169adc41f39a8b3e"),
]
IDS = [p[3] + ":" + (p[1] or p[0]) for p in PROMPTS]


def prompt_de(agente: str, instruccion: str | None) -> str:
    definido = cargar_arquitectura("actual").agentes[agente]
    return definido.instrucciones[instruccion] if instruccion else definido.prompt


@pytest.mark.parametrize("agente,instruccion,archivo,nombre,huella", PROMPTS, ids=IDS)
def test_prompt_identico_a_la_constante(agente, instruccion, archivo, nombre, huella):
    assert prompt_de(agente, instruccion).encode() == constante(archivo, nombre).encode()


@pytest.mark.parametrize("agente,instruccion,archivo,nombre,huella", PROMPTS, ids=IDS)
def test_prompt_conserva_su_huella(agente, instruccion, archivo, nombre, huella):
    assert hashlib.sha256(prompt_de(agente, instruccion).encode()).hexdigest() == huella


def test_huecos_se_rellenan_como_hoy():
    esquema = esquema_para_prompt()
    # Un valor con llaves no se vuelve a interpretar.
    dicho = "una foto {rara} de {esquema}"
    casos = [
        ("imagen", "imagenes", "revisar_imagen", {"descripcion": dicho}, str.format),
        ("foto_de_grupo", "imagenes", "observar_foto", {"esquema": esquema}, str.format),
        ("texto_de_grupo", "filtro_descripciones", None, {"esquema": esquema}, str.format),
        ("validar_datos", "validador_datos", None, {"categorias": dicho},
         lambda texto, categorias: texto.replace("{categorias}", categorias)),
        ("detallar_foto", "imagenes", "detallar_foto", {}, lambda texto: texto),
        ("documento", "revisor_documentos", None, {}, lambda texto: texto),
    ]
    for uso, agente, instruccion, valores, como_hoy in casos:
        texto = prompt_de(agente, instruccion)
        assert rellenar(uso, texto, **valores) == como_hoy(texto, **valores), uso
    with pytest.raises(ValueError):
        rellenar("imagen", prompt_de("imagenes", "revisar_imagen"), otro="x")


def _pieza(piezas, nombre):
    return next(p for p in piezas if p.nombre == nombre).parametros


def test_actual_trae_los_valores_de_hoy():
    a = cargar_arquitectura("actual")
    general = a.agentes["general"]
    primera = general.herramientas.primera_vuelta
    assert general.herramientas.disponibles is None  # todas
    assert general.max_vueltas == 7
    assert primera.mas_parecidas == 3
    assert primera.siempre == ("listar_sitios",)
    assert primera.con_sesion == ("consultar_observaciones_grupo",)
    assert set(primera.si_pide_excel) == {"consultar_mediciones", "consultar_datos_campo",
                                          "consultar_mediciones_chat", "consultar_observaciones_grupo"}
    assert _pieza(general.antes, "diccionario_previo") == {"parecido_minimo": 0.86, "max_terminos": 2}
    assert [p.nombre for p in a.entradas["texto"].pasos] == ["respuestas_fijas"]
    assert [p.nombre for p in a.entradas["texto"].salida] == [
        "texto_plano", "sin_tablas_ni_citas", "frase_diccionario", "oferta_excel"]
    despues = a.entradas["imagen"].despues
    assert _pieza(despues, "relacionar_diccionario") == {"parecido_minimo": 0.86, "max_terminos": 2}
    assert _pieza(despues, "relacionar_mediciones") == {"gases": ("CO2", "CH4")}
    assert a.agentes["revisor_documentos"].max_caracteres == 6000
    assert a.agentes["revisor_descripcion"].max_caracteres is None  # hoy no se recorta
    assert a.agentes["validador_datos"].max_lineas == 15
    assert a.agentes["filtro_descripciones"].max_caracteres == 1500
    assert _pieza(a.entradas["documento"].despues, "validar_datos") == {"agente": "validador_datos"}
    assert _pieza(a.entradas["foto_de_grupo"].en_segundo_plano, "detallar_foto") == {
        "agente": "imagenes", "instruccion": "detallar_foto"}
    assert (a.entradas["imagen"].instruccion, a.entradas["foto_de_grupo"].instruccion) == (
        "revisar_imagen", "observar_foto")


@pytest.mark.parametrize("archivo,nombre,valor", [
    (ORQUESTADOR, "MAX_TURNS", lambda a: a.agentes["general"].max_vueltas),
    (ORQUESTADOR, "SIEMPRE_VISIBLES", lambda a: set(a.agentes["general"].herramientas.primera_vuelta.siempre)),
    (ORQUESTADOR, "VISIBLES_CON_SESION",
     lambda a: set(a.agentes["general"].herramientas.primera_vuelta.con_sesion)),
    (ORQUESTADOR, "HERRAMIENTAS_EXPORTABLES",
     lambda a: set(a.agentes["general"].herramientas.primera_vuelta.si_pide_excel)),
    (ORQUESTADOR, "PARECIDO_DICCIONARIO_PREVIO",
     lambda a: _pieza(a.agentes["general"].antes, "diccionario_previo")["parecido_minimo"]),
    (ORQUESTADOR, "MAX_TERMINOS_PREVIOS",
     lambda a: _pieza(a.agentes["general"].antes, "diccionario_previo")["max_terminos"]),
    (CARGA, "MUESTRA_REVISION", lambda a: a.agentes["revisor_documentos"].max_caracteres),
    (CARGA, "PARECIDO_DICCIONARIO_IMAGEN",
     lambda a: _pieza(a.entradas["imagen"].despues, "relacionar_diccionario")["parecido_minimo"]),
    (CARGA, "MAX_TERMINOS_IMAGEN",
     lambda a: _pieza(a.entradas["imagen"].despues, "relacionar_diccionario")["max_terminos"]),
    (VALIDACION, "LINEAS_MUESTRA", lambda a: a.agentes["validador_datos"].max_lineas),
], ids=lambda x: x if isinstance(x, str) and x.isupper() else "")
def test_valor_igual_a_la_constante(archivo, nombre, valor):
    assert valor(cargar_arquitectura("actual")) == constante(archivo, nombre)


def test_actual_no_define_perfiles():
    a = cargar_arquitectura("actual")
    assert not a.modelos
    assert {n: g.modelo for n, g in a.agentes.items()} == {
        "general": "env_texto", "revisor_descripcion": "env_texto", "revisor_documentos": "env_texto",
        "validador_datos": "env_texto", "filtro_descripciones": "env_texto", "imagenes": "env_imagenes"}


@pytest.mark.parametrize("ruta", sorted(CARPETA.glob("*.yaml")), ids=lambda r: r.name)
def test_todas_las_arquitecturas_del_repositorio_son_validas(ruta):
    assert cargar_arquitectura(ruta.stem).nombre == ruta.stem


def test_actual_esta_disponible():
    assert "actual" in arquitecturas_disponibles()


def test_la_definicion_no_se_puede_cambiar():
    a = cargar_arquitectura("actual")
    with pytest.raises(dataclasses.FrozenInstanceError):
        a.agentes["general"].max_vueltas = 9
    with pytest.raises(TypeError):
        a.agentes["otro"] = None
    with pytest.raises(TypeError):
        a.agentes["general"].antes[0].parametros["max_terminos"] = 9


# ── el catálogo coincide con el código ─────────────────────────────────────

def test_herramientas_conocidas_son_las_del_codigo():
    """Las locales (ToolSpec en app/adapters/tools) y las del servidor MCP. Si se agrega
    una herramienta, hay que sumarla al catálogo."""
    nombres, ocultas = set(), set()
    for ruta in (RAIZ / "app/adapters/tools").glob("*.py"):
        for nodo in ast.walk(ast.parse(ruta.read_text(encoding="utf-8"))):
            if isinstance(nodo, ast.Call) and getattr(nodo.func, "id", "") == "ToolSpec":
                nombres |= {k.value.value for k in nodo.keywords
                            if k.arg == "name" and isinstance(k.value, ast.Constant)}
            if isinstance(nodo, ast.Assign) and getattr(nodo.targets[0], "id", "") == "ocultas":
                ocultas |= set(ast.literal_eval(nodo.value))
    for nodo in ast.walk(ast.parse((RAIZ / "mcp_server/__main__.py").read_text(encoding="utf-8"))):
        if isinstance(nodo, ast.Call) and getattr(nodo.func, "attr", "") == "add_tool":
            nombres.add(nodo.args[0].id)
    assert nombres - ocultas == set(catalogo.HERRAMIENTAS)
    assert ocultas == set(catalogo.HERRAMIENTAS_OCULTAS)


def test_proveedores_conocidos_son_los_del_container():
    arbol = ast.parse((RAIZ / "app/bootstrap/container.py").read_text(encoding="utf-8"))
    claves = [{k.value for k in n.value.keys} for n in arbol.body
              if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "PROVEEDORES_LLM"]
    assert claves == [set(catalogo.PROVEEDORES)]


def test_el_dominio_no_importa_yaml_adaptadores_ni_fastapi():
    permitidos = {"app.domain.arquitectura"}
    archivos = sorted((RAIZ / "app/domain/arquitectura").glob("**/*.py"))
    assert archivos
    for ruta in archivos:
        for nodo in ast.walk(ast.parse(ruta.read_text(encoding="utf-8"))):
            if isinstance(nodo, ast.Import):
                modulos = [alias.name for alias in nodo.names]
            elif isinstance(nodo, ast.ImportFrom):
                assert nodo.level == 0, f"import relativo en {ruta.name}"
                modulos = [nodo.module]
            else:
                continue
            for modulo in modulos:
                propio = any(modulo == p or modulo.startswith(p + ".") for p in permitidos)
                assert propio or modulo.split(".")[0] in sys.stdlib_module_names, f"{ruta.name} importa {modulo}"
                assert modulo.split(".")[0] not in {"pathlib", "os", "io"}, f"{ruta.name} usa archivos"


# ── un archivo mal escrito se rechaza ──────────────────────────────────────

@pytest.fixture
def carpeta(tmp_path):
    """Una carpeta de arquitecturas aparte, con los fragmentos de verdad y algunos malos."""
    (tmp_path / "prompts").mkdir()
    propios = {
        "base": "Eres el asistente.", "datos": "Consulta las mediciones.",
        "hueco_raro": "Hola {persona}", "sin_doblar": '{esquema} y {"json": true}',
        "con_atributo": "{esquema.__class__}", "en_blanco": "  \n",
    }
    for nombre, texto in {**FRAGMENTOS, **propios}.items():
        (tmp_path / "prompts" / f"{nombre}.txt").write_text(texto, encoding="utf-8")
    return tmp_path


@pytest.fixture
def datos():
    return copy.deepcopy(yaml.safe_load((CARPETA / "actual.yaml").read_text(encoding="utf-8")))


def errores_de(carpeta, contenido) -> str:
    """El mensaje completo con el que se rechaza `contenido` (datos o texto YAML)."""
    texto = contenido if isinstance(contenido, str) else yaml.safe_dump(contenido, allow_unicode=True)
    (carpeta / "actual.yaml").write_text(texto, encoding="utf-8")
    with pytest.raises(ErrorArquitectura) as excepcion:
        cargar_arquitectura("actual", carpeta)
    assert "actual.yaml" in str(excepcion.value)
    return str(excepcion.value)


def _poner(*camino_y_valor):
    *camino, clave, valor = camino_y_valor

    def cambio(d):
        for paso in camino:
            d = d[paso]
        d[clave] = valor
    return cambio


def _quitar(*camino):
    def cambio(d):
        for paso in camino[:-1]:
            d = d[paso]
        del d[camino[-1]]
    return cambio


def _rutas(rutas, **mas):
    def cambio(d):
        d["entradas"]["texto"] = {"rutas": rutas}
        d.update(mas)
    return cambio


TEXTO, GENERAL = ("entradas", "texto"), ("agentes", "general")
PRIMERA = (*GENERAL, "herramientas", "primera_vuelta")
AGENTE = {"agente": "general"}
JEV = {"proveedor": "jev", "modelo": "jev-1.13.0"}
RUTAS_JEV = ("datos", "documentos", "campo", "carga", "mixta", "fuera", "por_defecto")


def _clasifica(filtro=0.2, intencion=0.6, clasificador=JEV, sin_rutas=(), pasos=None):
    """actual.yaml con los pasos que clasifican; sin cambios es una arquitectura válida."""
    def cambio(d):
        d["entradas"]["texto"] = {
            "pasos": pasos or ["respuestas_fijas", {"filtro_tema": {"umbral": filtro}},
                               {"clasificar_intencion": {"umbral": intencion}}],
            "rutas": {r: dict(AGENTE) for r in RUTAS_JEV if r not in sin_rutas}}
        if clasificador is not None:
            d["clasificador"] = clasificador
    return cambio


MIXTA = (*TEXTO, "rutas", "mixta")


def _a_la_vez(cambiar=lambda d: None):
    """La ruta «mixta» con tres agentes y su unión; sin cambios es una arquitectura válida."""
    def cambio(d):
        _clasifica()(d)
        for nombre in ("datos", "documentos", "campo"):
            d["agentes"][nombre] = {"modelo": "env_texto", "prompt": ["general"], "max_vueltas": 3,
                                    "herramientas": {"disponibles": ["listar_sitios"]}}
        d["agentes"]["union"] = {"modelo": "env_texto", "prompt": ["general"]}
        d["entradas"]["texto"]["rutas"]["mixta"] = {
            "agentes": {t: t for t in ("datos", "documentos", "campo")}, "union": "union", "max_agentes": 3,
            "segundos_por_agente": 30, "diccionario": {"parecido_minimo": 0.86, "max_terminos": 2}}
        cambiar(d)
    return cambio


PAQUETES = {"datos": ["consultar_mediciones", "listar_sitios"], "documentos": ["buscar_documentos"],
            "campo": ["buscar_diccionario"], "carga": ["registrar_medicion"]}
POR_TEMA = (*PRIMERA, "por_tema")


def _temas(cambiar=lambda d: None, umbral=0.2, carga=0.35, filtro=0.05, disponibles="todas"):
    """actual.yaml con las herramientas elegidas por tema; sin cambios es una arquitectura válida."""
    def cambio(d):
        _clasifica(pasos=["respuestas_fijas", {"filtro_tema": {"umbral": filtro}},
                          {"detectar_temas": {"umbral": umbral, "umbral_carga": carga}}],
                   sin_rutas=("datos", "documentos", "campo", "mixta"))(d)
        d["agentes"]["general"]["herramientas"] = {"disponibles": disponibles, "primera_vuelta": {
            "por_tema": copy.deepcopy(PAQUETES), "siempre": ["listar_sitios"]}}
        cambiar(d)
    return cambio


def _previos(**opciones):
    """El general busca antes en los documentos, con esas opciones además de las obligatorias."""
    return _poner(*GENERAL, "antes", [{"documentos_previos": {"parecido_minimo": 0.8, "max_fragmentos": 3, **opciones}}])


POR_PREGUNTA = (*GENERAL, "prompt_por_pregunta")
BLOQUE = (*POR_PREGUNTA, "bloques", "registro")


def _bloques(cambiar=lambda d: None, activo=True):
    """El prompt general por partes; sin cambios es una arquitectura válida."""
    def cambio(d):
        _temas()(d)
        d["agentes"]["general"].update(prompt=["general_base", "lenguaje_sencillo"], prompt_por_pregunta={
            "activo": activo, "bloques": {
                "registro": {"fragmento": "general_registro", "con_herramientas": ["registrar_medicion"]},
                "excel": {"fragmento": "general_excel", "al_pedir_excel": True}}})
        cambiar(d)
    return cambio


def _con_ruta_de_carga(d):
    d["entradas"]["texto"]["rutas"]["carga"] = {"agente": "campo"}


# caso: (cambio sobre actual.yaml, lo que el mensaje debe nombrar: lugar, regla y valor)
CASOS = {
    "pieza desconocida": (_poner(*TEXTO, "salida", ["resumir"]),
                          ["entradas.texto.salida", "pieza desconocida", "resumir"]),
    "pieza en una entrada que no le toca": (
        _poner("entradas", "documento", "despues",
               [{"validar_datos": {"agente": "validador_datos"}}, {"relacionar_mediciones": {"gases": ["CO2"]}}]),
        ["entradas.documento.despues", "relacionar_mediciones", "va en entradas.imagen.despues"]),
    "pieza en una parte que no le toca": (_poner(*TEXTO, "pasos", ["texto_plano"]),
                                          ["entradas.texto.pasos", "texto_plano", "va en entradas.texto.salida"]),
    "pieza de agente en la entrada": (
        _poner(*TEXTO, "pasos", [{"diccionario_previo": {"parecido_minimo": 0.8, "max_terminos": 2}}]),
        ["entradas.texto.pasos", "diccionario_previo", "«antes» de un agente"]),
    "pieza repetida": (_poner(*TEXTO, "salida", ["texto_plano", "texto_plano"]), ["texto_plano", "repetida"]),
    "pieza mal escrita": (_poner(*TEXTO, "salida", [["texto_plano"]]), ["entradas.texto.salida", "texto_plano"]),
    "parte que no es de la entrada": (_poner("entradas", "imagen", "salida", ["texto_plano"]),
                                      ["entradas.imagen", "clave desconocida", "salida"]),
    "parámetro desconocido": (
        _poner(*GENERAL, "antes", [{"diccionario_previo": {"parecido_minimo": 0.8, "max_terminos": 2, "top": 4}}]),
        ["agentes.general.antes.diccionario_previo", "parámetro desconocido", "top"]),
    "parámetro que falta": (_poner(*GENERAL, "antes", [{"diccionario_previo": {"parecido_minimo": 0.8}}]),
                            ["agentes.general.antes.diccionario_previo", "max_terminos"]),
    "parámetro fuera de rango": (
        _poner(*GENERAL, "antes", [{"diccionario_previo": {"parecido_minimo": 1.5, "max_terminos": 2}}]),
        ["agentes.general.antes.diccionario_previo.parecido_minimo", "entre 0 y 1", "1.5"]),
    "parámetro que no es un número": (
        _poner(*GENERAL, "antes", [{"diccionario_previo": {"parecido_minimo": float("nan"), "max_terminos": True}}]),
        ["parecido_minimo", "nan", "max_terminos", "número entero", "True"]),
    "gas desconocido": (_poner("entradas", "imagen", "despues", [{"relacionar_mediciones": {"gases": ["SO2"]}}]),
                        ["entradas.imagen.despues.relacionar_mediciones.gases", "SO2"]),
    "límite fuera de rango": (_poner(*GENERAL, "max_vueltas", 700), ["agentes.general.max_vueltas", "700"]),
    "límite que falta": (_quitar("agentes", "revisor_documentos", "max_caracteres"),
                         ["agentes.revisor_documentos", "max_caracteres"]),
    "límite que no aplica": (_poner(*GENERAL, "max_lineas", 5), ["agentes.general", "max_lineas"]),
    "entrada que falta": (_quitar("entradas", "imagen"), ["entradas", "falta la entrada «imagen»"]),
    "entrada desconocida": (_poner("entradas", "correo", AGENTE), ["entrada desconocida", "correo"]),
    "documento sin validar_datos": (_quitar("entradas", "documento", "despues"),
                                    ["entradas.documento.despues", "validar_datos", "obligatoria"]),
    "texto con agente y rutas": (_poner(*TEXTO, "rutas", {"por_defecto": AGENTE}),
                                 ["entradas.texto", "no los dos", "general", "por_defecto"]),
    "texto sin agente ni rutas": (_quitar(*TEXTO, "agente"), ["entradas.texto", "«agente» o «rutas»"]),
    "otra entrada con rutas": (_poner("entradas", "documento", "rutas", {"por_defecto": AGENTE}),
                               ["entradas.documento", "rutas"]),
    "agente inexistente en una entrada": (_poner("entradas", "documento", "agente", "nadie"),
                                          ["entradas.documento.agente", "nadie", "no existe"]),
    "agente inexistente en una pieza": (
        _poner("entradas", "documento", "despues", [{"validar_datos": {"agente": "nadie"}}]),
        ["entradas.documento.despues.validar_datos.agente", "nadie", "no existe"]),
    "ruta a un agente inexistente": (_rutas({"datos": {"agente": "nadie"}, "por_defecto": AGENTE}),
                                     ["entradas.texto.rutas.datos.agente", "nadie", "no existe"]),
    "ruta a una respuesta inexistente": (_rutas({"fuera": {"respuesta": "nada"}, "por_defecto": AGENTE}),
                                         ["entradas.texto.rutas.fuera.respuesta", "nada", "no existe"]),
    "rutas sin por_defecto": (_rutas({"datos": AGENTE}), ["entradas.texto.rutas", "por_defecto", "datos"]),
    "ruta con agente y respuesta": (
        _rutas({"por_defecto": {"agente": "general", "respuesta": "fija"}}, respuestas={"fija": "Hola"}),
        ["entradas.texto.rutas.por_defecto", "uno de los dos"]),
    "respuesta sin texto": (_poner("respuestas", {"fuera": " "}), ["respuestas.fuera", "debe ser un texto"]),
    "agente sin prompt ni instrucciones": (_quitar(*GENERAL, "prompt"), ["agentes.general", "falta «prompt»"]),
    "agente con prompt e instrucciones": (_poner(*GENERAL, "instrucciones", ["detallar_foto"]),
                                          ["agentes.general", "no los dos"]),
    "agente de imágenes con prompt": (_poner("agentes", "imagenes", {"modelo": "env_imagenes", "prompt": ["base"]}),
                                      ["agentes.imagenes", "imágenes", "«instrucciones»"]),
    "agente que nadie usa": (_poner("agentes", "suelto", {"modelo": "env_texto", "prompt": ["base"]}),
                             ["agentes.suelto", "ninguna entrada"]),
    "agente para texto y para imágenes": (_poner("entradas", "descripcion_de_archivo", {"agente": "imagenes"}),
                                          ["agentes.imagenes", "no puede atender"]),
    "instrucción que el agente no tiene": (_poner("entradas", "imagen", "instruccion", "contar_vacas"),
                                           ["entradas.imagen.instruccion", "contar_vacas", "agentes.imagenes"]),
    "instrucción de una pieza que el agente no tiene": (
        _poner("entradas", "foto_de_grupo", "en_segundo_plano",
               [{"detallar_foto": {"agente": "imagenes", "instruccion": "contar_vacas"}}]),
        ["entradas.foto_de_grupo.en_segundo_plano.detallar_foto.instruccion", "contar_vacas"]),
    "fragmento que no existe": (_poner(*GENERAL, "prompt", ["base", "perdido"]),
                                ["agentes.general.prompt", "perdido", "no existe"]),
    "fragmento con ruta": (_poner(*GENERAL, "prompt", ["../../config"]),
                           ["agentes.general.prompt", "../../config", "no existe"]),
    "fragmento vacío": (_poner(*GENERAL, "prompt", ["en_blanco"]), ["agentes.general.prompt", "en_blanco", "vacío"]),
    "prompt que no es una lista": (_poner(*GENERAL, "prompt", "general"),
                                   ["agentes.general.prompt", "debe ser una lista"]),
    "hueco desconocido": (_poner(*GENERAL, "prompt", ["hueco_raro"]),
                          ["agentes.general.prompt", "hueco desconocido", "{persona}", "hueco_raro"]),
    "hueco que falta": (_poner("agentes", "filtro_descripciones", "prompt", ["base"]),
                        ["agentes.filtro_descripciones.prompt", "falta el hueco «{esquema}»", "base"]),
    "hueco de otra instrucción": (_poner("entradas", "imagen", "instruccion", "observar_foto"),
                                  ["agentes.imagenes.instrucciones", "{esquema}", "falta el hueco «{descripcion}»"]),
    "llaves sin doblar": (_poner("agentes", "filtro_descripciones", "prompt", ["sin_doblar"]),
                          ["agentes.filtro_descripciones.prompt", "sin_doblar", "van dobles"]),
    "hueco con atributo": (_poner("agentes", "filtro_descripciones", "prompt", ["con_atributo"]),
                           ["agentes.filtro_descripciones.prompt", "con_atributo"]),
    "herramienta desconocida": (_poner(*PRIMERA, "siempre", ["borrar_todo"]),
                                [".".join(PRIMERA) + ".siempre", "herramienta desconocida", "borrar_todo"]),
    "herramienta oculta": (_poner(*GENERAL, "herramientas", {"disponibles": ["buscar_diccionario", "guardar_medicion"]}),
                           ["agentes.general.herramientas.disponibles", "guardar_medicion", "confirmo"]),
    "primera vuelta con una que no está disponible": (
        _poner(*GENERAL, "herramientas", {"disponibles": ["buscar_diccionario"],
                                          "primera_vuelta": {"mas_parecidas": 1, "siempre": ["listar_sitios"]}}),
        ["primera_vuelta.siempre", "listar_sitios", "no está en las disponibles"]),
    "diccionario previo sin su herramienta": (_quitar(*GENERAL, "herramientas"),
                                              ["agentes.general.antes", "diccionario_previo", "buscar_diccionario"]),
    "documentos previos sin su herramienta": (
        lambda d: d["agentes"]["general"].update(
            herramientas={"disponibles": ["buscar_diccionario"]},
            antes=[{"documentos_previos": {"parecido_minimo": 0.8, "max_fragmentos": 3}}]),
        ["agentes.general.antes", "documentos_previos", "buscar_documentos"]),
    "documentos previos sin parecido_minimo": (
        _poner(*GENERAL, "antes", [{"documentos_previos": {"max_fragmentos": 3}}]),
        ["agentes.general.antes.documentos_previos", "parecido_minimo"]),
    "documentos previos sin max_fragmentos": (
        _poner(*GENERAL, "antes", [{"documentos_previos": {"parecido_minimo": 0.8}}]),
        ["agentes.general.antes.documentos_previos", "max_fragmentos"]),
    "documentos previos sin parámetros": (
        _poner(*GENERAL, "antes", ["documentos_previos"]),
        ["agentes.general.antes.documentos_previos", "parecido_minimo"]),
    "documentos previos con un tope mínimo": (
        _previos(max_caracteres=100), ["agentes.general.antes.documentos_previos.max_caracteres", "entre 1500 y 20000"]),
    "documentos previos con demasiadas búsquedas": (
        _previos(busquedas_despues=6), ["agentes.general.antes.documentos_previos.busquedas_despues", "entre 0 y 5"]),
    "documentos previos con una opción mal escrita": (
        _previos(max_caracter=3500), ["agentes.general.antes.documentos_previos", "parámetro desconocido", "max_caracter"]),
    "documentos previos sin los fragmentos del tema dudoso": (
        _previos(tema_claro=0.35), ["agentes.general.antes.documentos_previos", "falta «max_fragmentos_sin_tema»"]),
    "documentos previos sin tema_claro": (
        _previos(max_fragmentos_sin_tema=2), ["agentes.general.antes.documentos_previos", "falta «tema_claro»"]),
    "documentos previos con campo_sin_termino y sin tema_claro": (
        _previos(campo_sin_termino=0.86),
        ["agentes.general.antes.documentos_previos.campo_sin_termino", "necesita «tema_claro»"]),
    "sitios previos sin quien detecte los temas": (
        _poner(*GENERAL, "antes", ["sitios_previos"]), ["agentes.general.antes.sitios_previos", "detectar_temas"]),
    "documentos previos con más fragmentos si el tema es dudoso": (
        _previos(tema_claro=0.35, max_fragmentos_sin_tema=4),
        ["agentes.general.antes.documentos_previos.max_fragmentos_sin_tema", "max_fragmentos es «3»"]),
    "documentos previos sin quien detecte los temas": (
        _previos(tema_claro=0.35, max_fragmentos_sin_tema=2),
        ["agentes.general.antes.documentos_previos.tema_claro", "detectar_temas"]),
    "documentos previos con un tema claro sin detectar": (
        lambda d: (_temas(umbral=0.35)(d), _previos(tema_claro=0.2, max_fragmentos_sin_tema=2)(d)),
        ["agentes.general.antes.documentos_previos.tema_claro", "al menos el umbral de «detectar_temas»"]),
    "ajuste desconocido": (_poner(*GENERAL, "ajustes", ["resumir"]),
                           ["agentes.general.ajustes", "pieza desconocida", "resumir", "resultados_compactos"]),
    "ajuste sin sus topes": (_poner(*GENERAL, "ajustes", ["resultados_compactos"]),
                             ["agentes.general.ajustes.resultados_compactos", "falta el parámetro «max_sitios»"]),
    "ajuste sin uno de sus topes": (
        _poner(*GENERAL, "ajustes", [{"resultados_compactos": {"max_sitios": 8}}]),
        ["agentes.general.ajustes.resultados_compactos", "falta el parámetro «max_filas»"]),
    "ajuste con un tope fuera de rango": (
        _poner(*GENERAL, "ajustes", [{"resultados_compactos": {"max_sitios": 0, "max_filas": 5}}]),
        ["agentes.general.ajustes.resultados_compactos.max_sitios", "entre 1 y 50", "0"]),
    "ajuste en la salida": (
        _poner(*TEXTO, "salida", [{"resultados_compactos": {"max_sitios": 8, "max_filas": 5}}]),
        ["entradas.texto.salida", "resultados_compactos", "va en «ajustes» de un agente"]),
    "ajuste en un agente que no conversa": (
        _poner("agentes", "revisor_documentos", "ajustes", []),
        ["agentes.revisor_documentos", "clave desconocida", "ajustes"]),
    "ajuste en un agente sin herramientas": (
        lambda d: (_quitar(*GENERAL, "herramientas")(d), _quitar(*GENERAL, "antes")(d),
                   _poner(*GENERAL, "ajustes", [{"resultados_compactos": {"max_sitios": 8, "max_filas": 5}}])(d)),
        ["agentes.general.ajustes", "no tiene ninguna"]),
    "agente sin modelo": (_quitar(*GENERAL, "modelo"), ["agentes.general", "falta la clave «modelo»"]),
    "perfil inexistente": (_poner(*GENERAL, "modelo", "rapido"), ["agentes.general.modelo", "rapido", "no existe"]),
    "perfil con nombre reservado": (_poner("modelos", {"env_texto": {"proveedor": "groq", "modelo": "m"}}),
                                    ["modelos.env_texto", "reservado"]),
    "proveedor desconocido": (_poner("modelos", {"p": {"proveedor": "openai", "modelo": "m"}}),
                              ["modelos.p.proveedor", "proveedor desconocido", "openai"]),
    "proveedor de respaldo desconocido": (
        _poner("modelos", {"p": {"proveedor": "groq", "modelo": "m", "respaldo": ["openai"]}}),
        ["modelos.p.respaldo", "proveedor desconocido", "openai"]),
    "respaldo igual al principal": (
        _poner("modelos", {"p": {"proveedor": "groq", "modelo": "m", "respaldo": ["groq"]}}),
        ["modelos.p.respaldo", "groq", "principal"]),
    "perfil con llave": (_poner("modelos", {"p": {"proveedor": "groq", "modelo": "m", "api_key": "abc"}}),
                         ["modelos.p", "clave desconocida", "api_key"]),
    "clave desconocida en la raíz": (_poner("version", 2), ["clave desconocida", "version"]),
    "clave desconocida en un agente": (_poner(*GENERAL, "temperatura", 1),
                                       ["agentes.general", "clave desconocida", "temperatura"]),
    "nombre distinto al del archivo": (_poner("nombre", "otra"), ["nombre", "otra", "actual"]),
    "nombre de agente con tilde": (_poner("agentes", "añadido", {"modelo": "env_texto", "prompt": ["base"]}),
                                   ["agentes", "añadido", "sin tildes"]),
    "entradas que no son un mapa": (_poner("entradas", ["texto"]), ["entradas", "debe ser un mapa"]),
    "agente que no es un mapa": (_poner("agentes", "general", None), ["agentes.general", "debe ser un mapa"]),
    # Criterio 4: qué modelo acepta cada clase de agente
    "imágenes con env_texto": (_poner("agentes", "imagenes", "modelo", "env_texto"),
                               ["agentes.imagenes.modelo", "imágenes", "env_texto"]),
    "imágenes con un perfil de otro proveedor": (
        lambda d: (d.update(modelos={"p": {"proveedor": "groq", "modelo": "m"}}),
                   d["agentes"]["imagenes"].update(modelo="p")),
        ["agentes.imagenes.modelo", "imágenes", "groq"]),
    "imágenes con un perfil con respaldo": (
        lambda d: (d.update(modelos={"p": {"proveedor": "gemini", "modelo": "m", "respaldo": ["groq"]}}),
                   d["agentes"]["imagenes"].update(modelo="p")),
        ["agentes.imagenes.modelo", "imágenes", "respaldo", "groq"]),
    "texto con env_imagenes": (_poner(*GENERAL, "modelo", "env_imagenes"),
                               ["agentes.general.modelo", "env_imagenes", "solo para agentes que reciben imágenes"]),
    # Los pasos que clasifican
    "filtro sin la ruta fuera": (_clasifica(sin_rutas=("fuera",)),
                                 ["entradas.texto.rutas", "filtro_tema", "fuera"]),
    "intención sin sus rutas": (_clasifica(sin_rutas=("campo", "mixta")),
                                ["entradas.texto.rutas", "clasificar_intencion", "campo, mixta"]),
    "filtro con un agente en vez de rutas": (
        lambda d: (_poner(*TEXTO, "pasos", [{"filtro_tema": {"umbral": 0.2}}])(d), d.update(clasificador=JEV)),
        ["entradas.texto.rutas", "filtro_tema", "fuera"]),
    "filtro sin umbral": (_clasifica(pasos=["filtro_tema"]), ["entradas.texto.pasos.filtro_tema", "umbral"]),
    "umbral del filtro fuera de rango": (_clasifica(filtro=0.7), ["filtro_tema.umbral", "entre 0 y 0.5", "0.7"]),
    "rechazar exige menos que elegir": (_clasifica(filtro=0.4, intencion=0.7),
                                        ["filtro_tema.umbral", "0.4", "máximo 0.3"]),
    "saludos después de clasificar": (_clasifica(pasos=[{"filtro_tema": {"umbral": 0.2}}, "respuestas_fijas"]),
                                      ["entradas.texto.pasos", "respuestas_fijas", "antes de «filtro_tema»"]),
    "saludos cortos después de clasificar": (
        _clasifica(pasos=[{"filtro_tema": {"umbral": 0.2}}, "respuestas_fijas_cortas"]),
        ["entradas.texto.pasos", "respuestas_fijas_cortas", "antes de «filtro_tema»"]),
    "saludos largos y cortos": (
        _poner(*TEXTO, "pasos", ["respuestas_fijas", "respuestas_fijas_cortas"]),
        ["entradas.texto.pasos", "«respuestas_fijas» o «respuestas_fijas_cortas»", "no las dos"]),
    "pasos sin clasificador": (_clasifica(clasificador=None),
                               ["archivo", "clasificador", "filtro_tema, clasificar_intencion"]),
    "clasificador que nadie usa": (_poner("clasificador", JEV), ["clasificador", "ningún paso lo usa"]),
    "clasificador desconocido": (_clasifica(clasificador={"proveedor": "otro", "modelo": "x"}),
                                 ["clasificador.proveedor", "otro", "jev"]),
    "clasificador sin versión fija": (_clasifica(clasificador={"proveedor": "jev", "modelo": "jev-latest"}),
                                      ["clasificador.modelo", "versión fija", "jev-latest"]),
    "clasificador con llave": (_clasifica(clasificador={**JEV, "api_key": "abc"}),
                               ["clasificador", "clave desconocida", "api_key"]),
    # Varios agentes a la vez
    "a la vez: tema carga": (_a_la_vez(_poner(*MIXTA, "agentes", {"datos": "datos", "campo": "campo", "carga": "general",
                                                                  "documentos": "documentos"})),
                             ["entradas.texto.rutas.mixta.agentes", "«carga» no puede ir aquí"]),
    "a la vez: agente con la herramienta de carga": (
        _a_la_vez(_poner("agentes", "campo", "herramientas", "disponibles", ["registrar_medicion"])),
        ["rutas.mixta.agentes.campo", "«campo» no puede ir aquí", "registrar_medicion"]),
    "a la vez: agente con todas las herramientas": (
        _a_la_vez(_poner("agentes", "campo", "herramientas", "disponibles", "todas")),
        ["rutas.mixta.agentes.campo", "«campo» no puede ir aquí", "registrar_medicion"]),
    "a la vez: el agente de la ruta carga": (_a_la_vez(_con_ruta_de_carga),
                                             ["rutas.mixta.agentes.campo", "es el de la ruta «carga»"]),
    "a la vez: sin unión": (_a_la_vez(lambda d: (_quitar(*MIXTA, "union")(d), _quitar("agentes", "union")(d))),
                            ["entradas.texto.rutas.mixta", "falta la clave «union»"]),
    "a la vez: unión inexistente": (
        _a_la_vez(lambda d: (_poner(*MIXTA, "union", "nadie")(d), _quitar("agentes", "union")(d))),
        ["rutas.mixta.union", "nadie", "no existe"]),
    "a la vez: unión con herramientas": (
        _a_la_vez(_poner("agentes", "union", "herramientas", {"disponibles": ["listar_sitios"]})),
        ["agentes.union", "clave desconocida", "herramientas"]),
    "a la vez: más agentes que el máximo": (_a_la_vez(_poner(*MIXTA, "max_agentes", 2)),
                                            ["rutas.mixta.agentes", "son 3 agentes", "max_agentes es 2"]),
    "a la vez: máximo fuera de rango": (_a_la_vez(_poner(*MIXTA, "max_agentes", 4)),
                                        ["rutas.mixta.max_agentes", "entre 2 y 3", "4"]),
    "a la vez: un solo agente": (
        _a_la_vez(lambda d: (_poner(*MIXTA, "agentes", {"datos": "datos", "campo": "datos"})(d),
                             _quitar("agentes", "campo")(d), _quitar("agentes", "documentos")(d))),
        ["rutas.mixta.agentes", "al menos 2 agentes distintos", "datos"]),
    "a la vez: tema desconocido": (_a_la_vez(_poner(*MIXTA, "agentes", "clima", "campo")),
                                   ["rutas.mixta.agentes", "tema desconocido", "clima"]),
    "a la vez: sin tiempo": (_a_la_vez(_quitar(*MIXTA, "segundos_por_agente")),
                             ["entradas.texto.rutas.mixta", "falta la clave «segundos_por_agente»"]),
    "a la vez: más tiempo del que cabe": (_a_la_vez(_poner(*MIXTA, "segundos_por_agente", 41)),
                                          ["rutas.mixta.segundos_por_agente", "entre 5 y 40", "41"]),
    "a la vez: muy poco tiempo": (_a_la_vez(_poner(*MIXTA, "segundos_por_agente", 4)),
                                  ["rutas.mixta.segundos_por_agente", "entre 5 y 40", "4"]),
    "a la vez: diccionario sin umbral": (_a_la_vez(_quitar(*MIXTA, "diccionario", "parecido_minimo")),
                                         ["rutas.mixta.diccionario", "falta el parámetro «parecido_minimo»"]),
    "a la vez: en otra ruta": (
        _a_la_vez(lambda d: d["entradas"]["texto"]["rutas"].update(datos=d["entradas"]["texto"]["rutas"]["mixta"],
                                                                   mixta=dict(AGENTE))),
        ["entradas.texto.rutas.datos", "solo la ruta «mixta»"]),
    "a la vez: por_defecto sin agente": (
        _a_la_vez(lambda d: (_poner(*TEXTO, "rutas", "por_defecto", {"respuesta": "fija"})(d),
                             d.update(respuestas={"fija": "Hola"}))),
        ["entradas.texto.rutas.por_defecto", "debe llevar a un agente"]),
    # Las opciones de un agente
    "opción: no es true ni false": (_poner(*GENERAL, "cierre_obligado", "sí"),
                                    ["agentes.general.cierre_obligado", "true o false", "un texto", "sí"]),
    "opción: un número": (_poner(*GENERAL, "no_repetir_consultas", 1),
                          ["agentes.general.no_repetir_consultas", "true o false", "un número entero"]),
    "opción: en un agente que no conversa": (_poner("agentes", "revisor_documentos", "cierre_obligado", True),
                                             ["agentes.revisor_documentos", "clave desconocida", "cierre_obligado"]),
    "opción: en un agente sin herramientas": (
        lambda d: (_quitar(*GENERAL, "herramientas")(d), _quitar(*GENERAL, "antes")(d),
                   _poner(*GENERAL, "no_repetir_consultas", True)(d)),
        ["agentes.general.no_repetir_consultas", "no tiene ninguna"]),
    "opción: cierre con una sola vuelta": (
        lambda d: d["agentes"]["general"].update(cierre_obligado=True, max_vueltas=1),
        ["agentes.general.cierre_obligado", "max_vueltas: 1", "al menos 2"]),
    "opción: exigir el registro sin su herramienta": (
        lambda d: d["agentes"]["general"].update(
            exigir_registro=True, antes=[], herramientas={"disponibles": ["buscar_diccionario"]}),
        ["agentes.general.exigir_registro", "registrar_medicion", "herramientas.disponibles"]),
    "opción: exigir el registro sin vueltas para hacerlo": (
        lambda d: d["agentes"]["general"].update(exigir_registro=True, max_vueltas=2),
        ["agentes.general.exigir_registro", "max_vueltas: 2", "al menos 3"]),
    "opción: exigir el registro con un texto": (_poner(*GENERAL, "exigir_registro", "una vez"),
                                                ["agentes.general.exigir_registro", "true o false", "una vez"]),
    "consultas a la vez: true en vez del tope": (
        _poner(*GENERAL, "consultas_a_la_vez", True),
        ["agentes.general.consultas_a_la_vez", "número entero", "un sí/no"]),
    "consultas a la vez: una": (_poner(*GENERAL, "consultas_a_la_vez", 1),
                                ["agentes.general.consultas_a_la_vez", "entre 2 y 8", "1"]),
    "consultas a la vez: demasiadas": (_poner(*GENERAL, "consultas_a_la_vez", 9),
                                       ["agentes.general.consultas_a_la_vez", "entre 2 y 8", "9"]),
    "consultas a la vez: en un agente que no conversa": (
        _poner("agentes", "revisor_documentos", "consultas_a_la_vez", 4),
        ["agentes.revisor_documentos", "clave desconocida", "consultas_a_la_vez"]),
    "consultas a la vez: en un agente sin herramientas": (
        lambda d: (_quitar(*GENERAL, "herramientas")(d), _quitar(*GENERAL, "antes")(d),
                   _poner(*GENERAL, "consultas_a_la_vez", 4)(d)),
        ["agentes.general.consultas_a_la_vez", "no tiene ninguna"]),
    # La sesión para registrar y para el Excel
    "sesión: Excel sin decir los canales": (
        _poner(*TEXTO, "salida", ["excel_con_sesion"]),
        ["entradas.texto.salida.excel_con_sesion", "falta el parámetro «canales_sin_sesion»"]),
    "sesión: canal desconocido": (
        _poner(*TEXTO, "salida", [{"excel_con_sesion": {"canales_sin_sesion": ["whatsapp"]}}]),
        ["entradas.texto.salida.excel_con_sesion.canales_sin_sesion", "desconocido", "whatsapp", "telegram"]),
    "sesión: las dos ofertas de Excel": (
        _poner(*TEXTO, "salida", ["oferta_excel", {"excel_con_sesion": {"canales_sin_sesion": []}}]),
        ["entradas.texto.salida", "«oferta_excel» o «excel_con_sesion»", "no las dos"]),
    "sesión: las dos ofertas al revés": (
        _poner(*TEXTO, "salida", [{"excel_con_sesion": {"canales_sin_sesion": []}}, "oferta_excel"]),
        ["entradas.texto.salida", "«excel_con_sesion» o «oferta_excel»", "no las dos"]),
    "sesión: dictado después de clasificar": (
        _clasifica(pasos=["respuestas_fijas", {"filtro_tema": {"umbral": 0.2}}, "dictado_con_sesion"]),
        ["entradas.texto.pasos", "«dictado_con_sesion» va antes de «filtro_tema»"]),
    "sesión: unidad sin la herramienta de registro": (
        lambda d: d["agentes"]["general"].update(
            herramientas={"disponibles": ["buscar_diccionario"]}, ajustes=["unidad_completa"]),
        ["agentes.general.ajustes", "unidad_completa", "registrar_medicion"]),
    "sesión: seguimiento sin la herramienta de registro": (
        lambda d: d["agentes"]["general"].update(
            herramientas={"disponibles": ["buscar_diccionario"]}, antes=["seguimiento_de_registro"]),
        ["agentes.general.antes", "seguimiento_de_registro", "registrar_medicion"]),
    # Las herramientas de la primera vuelta, por tema
    "por tema: junto a mas_parecidas": (
        _temas(_poner(*PRIMERA, "mas_parecidas", 3)),
        [".".join(PRIMERA), "«mas_parecidas», «por_tema» o «solo»", "no más de una"]),
    "por tema: ni una ni la otra": (_quitar(*PRIMERA, "mas_parecidas"),
                                    [".".join(PRIMERA), "«mas_parecidas», «por_tema» o «solo»", "falta decir cuál"]),
    "por tema: un tema sin paquete": (_temas(_quitar(*POR_TEMA, "campo")),
                                      [".".join(POR_TEMA), "falta el de: campo"]),
    "por tema: un paquete vacío": (_temas(_poner(*POR_TEMA, "campo", [])),
                                   [".".join(POR_TEMA) + ".campo", "la lista está vacía"]),
    "por tema: tema desconocido": (_temas(_poner(*POR_TEMA, "clima", ["listar_sitios"])),
                                   [".".join(POR_TEMA), "tema desconocido", "clima"]),
    "por tema: herramienta no disponible": (
        _temas(disponibles=["listar_sitios", "consultar_mediciones", "buscar_diccionario", "registrar_medicion"]),
        [".".join(POR_TEMA) + ".documentos", "buscar_documentos", "no está en las disponibles"]),
    "por tema: herramienta desconocida": (_temas(_poner(*POR_TEMA, "campo", ["borrar_todo"])),
                                          [".".join(POR_TEMA) + ".campo", "herramienta desconocida", "borrar_todo"]),
    "por tema: herramienta oculta": (_temas(_poner(*POR_TEMA, "carga", ["guardar_medicion"])),
                                     [".".join(POR_TEMA) + ".carga", "guardar_medicion", "confirmo"]),
    "por tema: no es un mapa": (_temas(_poner(*PRIMERA, "por_tema", ["datos"])),
                                [".".join(POR_TEMA), "debe ser un mapa", "una lista"]),
    "por tema: sin detectar_temas": (
        _temas(_poner(*TEXTO, "pasos", [{"filtro_tema": {"umbral": 0.05}}])),
        [".".join(POR_TEMA), "necesita el paso «detectar_temas»"]),
    "por tema: sin la ruta carga": (_temas(_quitar(*TEXTO, "rutas", "carga")),
                                    ["entradas.texto.rutas", "detectar_temas", "carga"]),
    "por tema: sin umbral_carga": (
        _temas(_poner(*TEXTO, "pasos", [{"detectar_temas": {"umbral": 0.2}}])),
        ["entradas.texto.pasos.detectar_temas", "falta el parámetro «umbral_carga»"]),
    "por tema: desviar con menos seguridad que ofrecer": (
        _temas(umbral=0.4, carga=0.35), ["detectar_temas.umbral_carga", "0.35", "al menos el umbral", "0.4"]),
    "por tema: rechazar exige menos que elegir": (_temas(umbral=0.7, carga=0.8, filtro=0.4),
                                                  ["filtro_tema.umbral", "detectar_temas", "máximo 0.3"]),
    "por tema: con clasificar_intencion": (
        _clasifica(pasos=[{"clasificar_intencion": {"umbral": 0.35}},
                          {"detectar_temas": {"umbral": 0.2, "umbral_carga": 0.35}}]),
        ["entradas.texto.pasos", "«clasificar_intencion» o «detectar_temas»", "no las dos"]),
    "por tema: saludos después de detectar": (
        _temas(_poner(*TEXTO, "pasos", [{"detectar_temas": {"umbral": 0.2, "umbral_carga": 0.35}}, "respuestas_fijas"])),
        ["entradas.texto.pasos", "«respuestas_fijas» va antes de «detectar_temas»"]),
    # Los bloques del prompt, por pregunta
    "bloques: fragmento que no existe": (_bloques(_poner(*BLOQUE, "fragmento", "perdido")),
                                         [".".join(BLOQUE) + ".fragmento", "perdido", "no existe"]),
    "bloques: fragmento que no existe, apagado": (_bloques(_poner(*BLOQUE, "fragmento", "perdido"), activo=False),
                                                  [".".join(BLOQUE) + ".fragmento", "perdido", "no existe"]),
    "bloques: fragmento vacío": (_bloques(_poner(*BLOQUE, "fragmento", "en_blanco")),
                                 [".".join(BLOQUE) + ".fragmento", "en_blanco", "vacío"]),
    "bloques: fragmento con un hueco": (_bloques(_poner(*BLOQUE, "fragmento", "hueco_raro")),
                                        [".".join(BLOQUE) + ".fragmento", "hueco desconocido", "{persona}"]),
    "bloques: sin fragmento": (_bloques(_quitar(*BLOQUE, "fragmento")), [".".join(BLOQUE), "falta la clave «fragmento»"]),
    "bloques: fragmento que ya va en la base": (_bloques(_poner(*BLOQUE, "fragmento", "general_base")),
                                                [".".join(BLOQUE) + ".fragmento", "general_base", "dos veces"]),
    "bloques: fragmento de otro bloque": (  # el archivo de esta prueba queda en orden alfabético
        _bloques(_poner(*BLOQUE, "fragmento", "general_excel")),
        [".".join(BLOQUE) + ".fragmento", "general_excel", "dos veces"]),
    "bloques: sin condición": (_bloques(_quitar(*BLOQUE, "con_herramientas")),
                               [".".join(BLOQUE), "«con_herramientas» o «al_pedir_excel»", "falta decir cuándo"]),
    "bloques: con las dos condiciones": (_bloques(_poner(*BLOQUE, "al_pedir_excel", True)),
                                         [".".join(BLOQUE), "«con_herramientas» o «al_pedir_excel»", "no las dos"]),
    "bloques: Excel en false": (_bloques(_poner(*POR_PREGUNTA, "bloques", "excel", "al_pedir_excel", False)),
                                [".".join(POR_PREGUNTA) + ".bloques.excel.al_pedir_excel", "solo admite true"]),
    "bloques: sin herramientas en la lista": (_bloques(_poner(*BLOQUE, "con_herramientas", [])),
                                              [".".join(BLOQUE) + ".con_herramientas", "la lista está vacía"]),
    "bloques: herramienta que el agente no tiene": (
        _bloques(lambda d: (d["agentes"]["general"].pop("antes"), _poner(*GENERAL, "herramientas", {
            "disponibles": ["listar_sitios"]})(d))),
        [".".join(BLOQUE) + ".con_herramientas", "registrar_medicion", "no está en las disponibles"]),
    "bloques: herramienta desconocida": (_bloques(_poner(*BLOQUE, "con_herramientas", ["borrar_todo"])),
                                         [".".join(BLOQUE) + ".con_herramientas", "desconocida", "borrar_todo"]),
    "bloques: herramienta oculta": (_bloques(_poner(*BLOQUE, "con_herramientas", ["guardar_medicion"])),
                                    [".".join(BLOQUE) + ".con_herramientas", "guardar_medicion", "confirmo"]),
    "bloques: agente sin herramientas": (
        _bloques(lambda d: [d["agentes"]["general"].pop(clave) for clave in ("antes", "herramientas")]),
        [".".join(BLOQUE) + ".con_herramientas", "no tiene ninguna"]),
    "bloques: clave desconocida": (_bloques(_poner(*BLOQUE, "siempre", True)),
                                   [".".join(BLOQUE), "clave desconocida", "siempre"]),
    "bloques: ninguno": (_bloques(_poner(*POR_PREGUNTA, "bloques", {})),
                         [".".join(POR_PREGUNTA) + ".bloques", "no hay ninguno"]),
    "bloques: en lista": (_bloques(_poner(*POR_PREGUNTA, "bloques", ["general_registro"])),
                          [".".join(POR_PREGUNTA) + ".bloques", "debe ser un mapa"]),
    "bloques: sin decir si está activo": (_bloques(_quitar(*POR_PREGUNTA, "activo")),
                                          [".".join(POR_PREGUNTA), "falta la clave «activo»"]),
    "bloques: activo que no es true ni false": (_bloques(activo="sí"),
                                                [".".join(POR_PREGUNTA) + ".activo", "true o false", "sí"]),
    "bloques: en un agente que no conversa": (
        _poner("agentes", "revisor_documentos", "prompt_por_pregunta", {}),
        ["agentes.revisor_documentos", "clave desconocida", "prompt_por_pregunta"]),
    "bloques: sin quien detecte los temas": (
        _bloques(lambda d: (_poner(*TEXTO, "pasos", [{"filtro_tema": {"umbral": 0.05}}])(d),
                            _poner(*GENERAL, "herramientas", {"disponibles": "todas"})(d))),
        [".".join(POR_PREGUNTA), "necesita el paso «detectar_temas» o «clasificar_intencion»"]),
}


@pytest.mark.parametrize("caso", CASOS)
def test_se_rechaza(caso, carpeta, datos):
    cambio, esperado = CASOS[caso]
    cambio(datos)
    mensaje = errores_de(carpeta, datos)
    # Lugar, regla y valor en una misma línea, salvo los casos que juntan dos errores.
    lineas = mensaje.splitlines()[1:]
    if not any(all(e in linea for e in esperado) for linea in lineas):
        assert caso in {"parámetro que no es un número", "hueco de otra instrucción"}, mensaje
        assert all(e in mensaje for e in esperado), mensaje


def test_una_sola_falla_da_un_solo_error(carpeta, datos):
    """Los casos de un solo cambio no arrastran errores falsos que confundan."""
    for caso in ("pieza desconocida", "límite fuera de rango", "herramienta desconocida", "perfil inexistente",
                 "imágenes con env_texto", "hueco que falta", "agente sin prompt ni instrucciones",
                 "filtro sin la ruta fuera", "intención sin sus rutas", "filtro con un agente en vez de rutas",
                 "filtro sin umbral", "umbral del filtro fuera de rango", "rechazar exige menos que elegir",
                 "saludos después de clasificar", "pasos sin clasificador", "clasificador que nadie usa",
                 "clasificador sin versión fija", "ajuste desconocido", "ajuste sin uno de sus topes",
                 "ajuste en un agente sin herramientas",
                 *(c for c in CASOS if c.startswith(("a la vez: ", "opción: ", "sesión: ", "por tema: ",
                                                             "bloques: ")))):
        propios = copy.deepcopy(datos)
        CASOS[caso][0](propios)
        assert len(errores_de(carpeta, propios).splitlines()) == 2, caso


@pytest.mark.parametrize("filtro,intencion", [(0.2, 0.6), (0.3, 0.7), (0, 0.95)])
def test_pasos_que_clasifican_bien_escritos(carpeta, datos, filtro, intencion):
    _clasifica(filtro, intencion)(datos)
    (carpeta / "actual.yaml").write_text(yaml.safe_dump(datos), encoding="utf-8")
    a = cargar_arquitectura("actual", carpeta)
    assert [dict(p.parametros) for p in a.entradas["texto"].pasos] == [{}, {"umbral": filtro}, {"umbral": intencion}]
    assert (a.clasificador.proveedor, a.clasificador.modelo) == ("jev", "jev-1.13.0")


@pytest.mark.parametrize("umbral,carga", [(0.2, 0.35), (0.35, 0.35)])
def test_herramientas_por_tema_bien_escritas(carpeta, datos, umbral, carga):
    _temas(umbral=umbral, carga=carga)(datos)
    (carpeta / "actual.yaml").write_text(yaml.safe_dump(datos), encoding="utf-8")
    a = cargar_arquitectura("actual", carpeta)
    paso, primera = a.entradas["texto"].pasos[-1], a.agentes["general"].herramientas.primera_vuelta
    assert (paso.nombre, paso.parametros) == ("detectar_temas", {"umbral": umbral, "umbral_carga": carga})
    assert primera.por_tema == {tema: tuple(paquete) for tema, paquete in PAQUETES.items()}
    assert primera.mas_parecidas is None and primera.siempre == ("listar_sitios",)
    with pytest.raises(TypeError):
        primera.por_tema["datos"] = ()


@pytest.mark.parametrize("activo", [True, False])
def test_prompt_por_pregunta_bien_escrito(carpeta, datos, activo):
    """`prompt` y `fragmentos` son los completos, para la huella y la evaluación."""
    assert cargar_arquitectura("actual").agentes["general"].prompt_por_pregunta is None  # el bot de hoy
    _bloques(activo=activo)(datos)
    (carpeta / "actual.yaml").write_text(yaml.safe_dump(datos, sort_keys=False), encoding="utf-8")
    general = cargar_arquitectura("actual", carpeta).agentes["general"]
    base, registro, excel = ("\n\n".join(FRAGMENTOS[f].removesuffix("\n") for f in nombres) for nombres in (
        ("general_base", "lenguaje_sencillo"), ("general_registro",), ("general_excel",)))
    assert general.fragmentos == ("general_base", "lenguaje_sencillo", "general_registro", "general_excel")
    assert general.prompt == f"{base}\n\n{registro}\n\n{excel}"
    opcion = general.prompt_por_pregunta
    assert (opcion.activo, opcion.base) == (activo, base)
    assert [(b.nombre, b.fragmento, b.texto, b.con_herramientas, b.al_pedir_excel) for b in opcion.bloques] == [
        ("registro", "general_registro", registro, ("registrar_medicion",), False),
        ("excel", "general_excel", excel, (), True)]


def test_documentos_previos_bien_escritos(carpeta, datos):
    """Sin las opcionales no aparece ninguna: la pieza trabaja como antes."""
    def leer(**opciones):
        _temas()(datos)
        _previos(**opciones)(datos)
        (carpeta / "actual.yaml").write_text(yaml.safe_dump(datos), encoding="utf-8")
        return dict(cargar_arquitectura("actual", carpeta).agentes["general"].antes[0].parametros)

    todas = {"tema_claro": 0.35, "max_fragmentos_sin_tema": 2, "max_caracteres": 3500, "busquedas_despues": 0,
             "campo_sin_termino": 0.86, "por_partes": True}
    assert leer() == {"parecido_minimo": 0.8, "max_fragmentos": 3}
    assert leer(**todas) == {"parecido_minimo": 0.8, "max_fragmentos": 3, **todas}


def test_ajustes_bien_escritos(carpeta, datos):
    assert cargar_arquitectura("actual").agentes["general"].ajustes == ()  # el bot de hoy no trae ninguno
    datos["agentes"]["general"]["ajustes"] = [{"resultados_compactos": {"max_sitios": 8, "max_filas": 5}}]
    (carpeta / "actual.yaml").write_text(yaml.safe_dump(datos), encoding="utf-8")
    (ajuste,) = cargar_arquitectura("actual", carpeta).agentes["general"].ajustes
    assert (ajuste.nombre, ajuste.parametros) == ("resultados_compactos", {"max_sitios": 8, "max_filas": 5})


@pytest.mark.parametrize("canales", [["telegram"], []])
def test_los_canales_del_excel_se_escriben_aunque_sean_ninguno(carpeta, datos, canales):
    datos["entradas"]["texto"]["salida"] = ["texto_plano", {"excel_con_sesion": {"canales_sin_sesion": canales}}]
    (carpeta / "actual.yaml").write_text(yaml.safe_dump(datos), encoding="utf-8")
    pieza = cargar_arquitectura("actual", carpeta).entradas["texto"].salida[-1]
    assert (pieza.nombre, pieza.parametros) == ("excel_con_sesion", {"canales_sin_sesion": tuple(canales)})


def test_opciones_apagadas_si_no_se_escriben(carpeta, datos):
    def leer():
        (carpeta / "actual.yaml").write_text(yaml.safe_dump(datos), encoding="utf-8")
        general = cargar_arquitectura("actual", carpeta).agentes["general"]
        return general.no_repetir_consultas, general.cierre_obligado, general.exigir_registro

    assert not any(opcion in datos["agentes"]["general"] for opcion in catalogo.OPCIONES)  # el bot de hoy
    assert leer() == (False, False, False)
    datos["agentes"]["general"].update(no_repetir_consultas=True, cierre_obligado=False)
    assert leer() == (True, False, False)
    datos["agentes"]["general"].update(no_repetir_consultas=False, cierre_obligado=True)
    assert leer() == (False, True, False)
    datos["agentes"]["general"].update(cierre_obligado=False, exigir_registro=True)
    assert leer() == (False, False, True)


@pytest.mark.parametrize("tope", [None, 2, 8])
def test_consultas_a_la_vez_admite_sus_extremos_y_se_puede_omitir(carpeta, datos, tope):
    assert "consultas_a_la_vez" not in datos["agentes"]["general"]  # el bot de hoy
    if tope:
        datos["agentes"]["general"]["consultas_a_la_vez"] = tope
    (carpeta / "actual.yaml").write_text(yaml.safe_dump(datos), encoding="utf-8")
    assert cargar_arquitectura("actual", carpeta).agentes["general"].consultas_a_la_vez == tope


def test_varios_agentes_a_la_vez_bien_escritos(carpeta, datos):
    _a_la_vez()(datos)
    (carpeta / "actual.yaml").write_text(yaml.safe_dump(datos), encoding="utf-8")
    texto = cargar_arquitectura("actual", carpeta).entradas["texto"]
    varios = texto.rutas["mixta"].varios
    assert dict(varios.agentes) == {t: t for t in ("datos", "documentos", "campo")}
    assert (varios.union, varios.max_agentes, varios.segundos_por_agente) == ("union", 3, 30)
    assert dict(varios.diccionario) == {"parecido_minimo": 0.86, "max_terminos": 2}
    assert sorted(texto.rutas["mixta"].agentes) == ["campo", "datos", "documentos", "union"]
    assert sorted(texto.agentes) == ["campo", "datos", "documentos", "general", "union"]


@pytest.mark.parametrize("segundos", [5, 40])
def test_segundos_por_agente_admite_sus_extremos(carpeta, datos, segundos):
    _a_la_vez(_poner(*MIXTA, "segundos_por_agente", segundos))(datos)
    (carpeta / "actual.yaml").write_text(yaml.safe_dump(datos), encoding="utf-8")
    assert cargar_arquitectura("actual", carpeta).entradas["texto"].rutas["mixta"].varios.segundos_por_agente == segundos


def test_perfil_de_gemini_sin_respaldo_sirve_para_imagenes(carpeta, datos):
    datos["modelos"] = {"fotos": {"proveedor": "gemini", "modelo": "gemini-3.5-flash-lite"}}
    datos["agentes"]["imagenes"]["modelo"] = "fotos"
    (carpeta / "actual.yaml").write_text(yaml.safe_dump(datos), encoding="utf-8")
    assert cargar_arquitectura("actual", carpeta).agentes["imagenes"].modelo == "fotos"


def test_se_informan_todos_los_errores(carpeta, datos):
    for caso in ("pieza desconocida", "límite fuera de rango", "proveedor desconocido", "entrada que falta"):
        CASOS[caso][0](datos)
    texto = yaml.safe_dump(datos) + "nombre: actual\n"  # y además una clave repetida
    mensaje = errores_de(carpeta, texto)
    for parte in ("resumir", "700", "openai", "falta la entrada «imagen»", "«nombre» está repetida"):
        assert parte in mensaje
    assert "(5 errores)" in mensaje


def test_un_validador_no_falla_con_tipos_raros(carpeta, datos):
    """Cualquier valor en cualquier lugar da ErrorArquitectura o una definición, nunca otra excepción."""
    raros = (None, [], {}, 3, "x", True, [None], [{}], {"a": None}, {1: 2}, [[1]], float("nan"))

    def caminos(nodo, previo=()):
        for clave in (nodo if isinstance(nodo, dict) else range(len(nodo)) if isinstance(nodo, list) else ()):
            yield (*previo, clave)
            yield from caminos(nodo[clave], (*previo, clave))

    # Lo que actual.yaml no trae, para recorrerlo también.
    _a_la_vez()(datos)
    datos["modelos"] = {"p": {"proveedor": "groq", "modelo": "m", "respaldo": ["gemini"]}}
    datos["respuestas"] = {"fuera": "Hola"}
    datos["entradas"]["texto"]["rutas"]["fuera"] = {"respuesta": "fuera"}
    todos = list(caminos(datos))
    assert len(todos) > 80
    for camino in todos:
        for raro in raros:
            propios = copy.deepcopy(datos)
            _poner(*camino, raro)(propios)
            try:
                validar(propios, "actual.yaml", FRAGMENTOS)
            except ErrorArquitectura as exc:
                assert exc.errores

    # `por_tema` no cabe con lo anterior: se recorre aparte, solo su parte.
    datos = yaml.safe_load((CARPETA / "actual.yaml").read_text(encoding="utf-8"))
    _temas()(datos)
    for camino in caminos(datos):
        if camino[:len(PRIMERA)] != PRIMERA and camino[:3] != (*TEXTO, "pasos"):
            continue
        for raro in raros:
            propios = copy.deepcopy(datos)
            _poner(*camino, raro)(propios)
            try:
                validar(propios, "actual.yaml", FRAGMENTOS)
            except ErrorArquitectura as exc:
                assert exc.errores


# ── lectura del archivo ────────────────────────────────────────────────────

@pytest.mark.parametrize("texto", ["", "# solo un comentario\n", "{}"])
def test_archivo_vacio(carpeta, texto):
    assert "está vacío" in errores_de(carpeta, texto)


def test_clave_repetida_dice_la_linea(carpeta):
    texto = (CARPETA / "actual.yaml").read_text(encoding="utf-8") + "    modelo: env_imagenes\n"
    mensaje = errores_de(carpeta, texto)
    assert f"línea {len(texto.splitlines())}: la clave «modelo» está repetida" in mensaje


def test_yaml_mal_formado_y_alias(carpeta):
    assert "línea 2" in errores_de(carpeta, "nombre: a\n  mal: [\n")
    assert "alias" in errores_de(carpeta, "nombre: &n actual\ndescripcion: *n\n")
    assert "«<<»" in errores_de(carpeta, "nombre: actual\n<<: {descripcion: x}\n")


def test_etiqueta_de_python_no_se_ejecuta(carpeta):
    testigo = carpeta / "testigo"
    for etiqueta in ("object/apply:os.mkdir", "object/new:os.mkdir"):
        mensaje = errores_de(carpeta, f"nombre: !!python/{etiqueta} ['{testigo}']\n")
        assert "línea 1: etiqueta de YAML no permitida" in mensaje
        assert not testigo.exists()


@pytest.mark.parametrize("nombre", [
    "../actual", "/etc/passwd", "sub/actual", "actual.yaml", "..", ".", "", "Actual", "mi_arq", "actual\n",
    "a\\b", "ñandu", None,
])
def test_nombre_de_arquitectura_no_admitido(nombre):
    with pytest.raises(ErrorArquitectura, match="solo admite minúsculas, números y guiones"):
        cargar_arquitectura(nombre)


def test_arquitectura_que_no_existe_dice_cuales_hay():
    with pytest.raises(ErrorArquitectura, match="no existe; arquitecturas disponibles: .*actual"):
        cargar_arquitectura("inventada-2")


def test_un_enlace_no_saca_la_lectura_de_la_carpeta(carpeta, tmp_path_factory):
    fuera = tmp_path_factory.mktemp("fuera") / "secreto.yaml"
    fuera.write_text("nombre: enlace\n", encoding="utf-8")
    (carpeta / "enlace.yaml").symlink_to(fuera)
    with pytest.raises(ErrorArquitectura, match="no existe"):
        cargar_arquitectura("enlace", carpeta)


def test_el_salto_de_linea_final_del_editor_no_cambia_el_prompt(carpeta):
    (carpeta / "actual.yaml").write_text((CARPETA / "actual.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    general = carpeta / "prompts" / "general.txt"
    general.write_text(general.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert cargar_arquitectura("actual", carpeta).agentes["general"].prompt == prompt_de("general", None)


# ── llaves ─────────────────────────────────────────────────────────────────

# Inventadas y armadas por partes, para que ningún buscador de secretos las confunda.
_RELLENO = "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3z"
LLAVES = {
    "groq": "gsk_" + _RELLENO, "cerebras": "csk-" + _RELLENO, "anthropic": "sk-ant-api03-" + _RELLENO,
    "gemini": "AIza" + _RELLENO, "gemini nueva": "AQ." + _RELLENO, "sin prefijo": _RELLENO,
    "hexadecimal": "0a1b2c3d" * 4, "telegram": "123456789:" + _RELLENO,
}


@pytest.mark.parametrize("llave", LLAVES.values(), ids=LLAVES)
@pytest.mark.parametrize("donde", ["valor", "modelo", "agente", "clave", "respuesta", "lista", "comentario",
                                   "yaml roto", "etiqueta"])
def test_una_llave_se_rechaza_sin_mostrarla(carpeta, datos, llave, donde):
    if donde == "valor":
        datos["modelos"] = {"p": {"proveedor": "groq", "modelo": "m", "api_key": llave}}
    elif donde == "modelo":
        datos["modelos"] = {"p": {"proveedor": "groq", "modelo": llave}}
    elif donde == "agente":
        datos["entradas"]["documento"]["agente"] = llave
    elif donde == "clave":
        datos["agentes"][llave] = {"modelo": llave}
    elif donde == "respuesta":
        datos["respuestas"] = {"fuera": f"Usa {llave} para entrar"}
    elif donde == "lista":
        datos["agentes"]["general"]["prompt"] = ["general", llave]
    texto = yaml.safe_dump(datos, allow_unicode=True, width=1000)
    if donde == "comentario":
        texto += f"# llave: {llave}\n"
    elif donde == "yaml roto":
        texto = f"nombre: '{llave}\n"
    elif donde == "etiqueta":
        texto = f"nombre: !{llave} x\n"
    mensaje = errores_de(carpeta, texto)
    if donde not in ("yaml roto", "etiqueta"):
        assert "aspecto de llave" in mensaje
    for pedazo in range(len(_RELLENO) - 8):
        assert _RELLENO[pedazo:pedazo + 8] not in mensaje
    assert llave not in mensaje


def test_la_excepcion_no_arrastra_el_error_de_yaml(carpeta):
    """El error original copia el trozo del archivo; saldría en el registro del arranque."""
    (carpeta / "actual.yaml").write_text(f"nombre: '{LLAVES['groq']}\n", encoding="utf-8")
    with pytest.raises(ErrorArquitectura) as excepcion:
        cargar_arquitectura("actual", carpeta)
    assert excepcion.value.__cause__ is None and excepcion.value.__context__ is None


@pytest.mark.parametrize("modelo", [
    "gpt-oss-120b", "openai/gpt-oss-120b", "gemini-3.5-flash-lite", "claude-sonnet-5", "llama3.1",
    "claude-haiku-4-5-20251001", "deepseek-r1-distill-llama-70b-instruct", "mistralai/Mixtral-8x7B-Instruct-v0.1",
    "meta-llama/llama-4-maverick-17b-128e-instruct",
])
def test_un_nombre_de_modelo_no_parece_llave(modelo):
    assert not parece_llave(modelo)


# ── lo que usará el siguiente plan ─────────────────────────────────────────

def test_varios_agentes_rutas_perfiles_y_respuesta_fija(carpeta, datos):
    datos["modelos"] = {
        "principal": {"proveedor": "cerebras", "modelo": "gpt-oss-120b", "respaldo": ["groq", "gemini"]},
        "liviano": {"proveedor": "gemini", "modelo": "gemini-3.5-flash-lite", "respaldo": ["cerebras"]},
    }
    datos["respuestas"] = {"fuera_de_tema": "Solo puedo ayudarte con COLFLUX."}
    datos["entradas"]["texto"] = {
        "pasos": ["respuestas_fijas"],
        "rutas": {"datos": {"agente": "datos"}, "fuera": {"respuesta": "fuera_de_tema"},
                  "por_defecto": {"agente": "proyecto"}},
        "salida": ["texto_plano"],
    }
    del datos["agentes"]["general"]
    datos["agentes"]["datos"] = {
        "modelo": "principal", "prompt": ["base", "datos"], "max_vueltas": 5,
        "herramientas": {"disponibles": ["listar_sitios", "consultar_mediciones", "buscar_diccionario"]},
        "antes": [{"diccionario_previo": {"parecido_minimo": 0.9, "max_terminos": 1}}],
    }
    datos["agentes"]["proyecto"] = {"modelo": "liviano", "prompt": ["base"], "max_vueltas": 1}
    (carpeta / "por-intencion.yaml").write_text(
        yaml.safe_dump({**datos, "nombre": "por-intencion"}, allow_unicode=True), encoding="utf-8")

    a = cargar_arquitectura("por-intencion", carpeta)
    texto = a.entradas["texto"]
    assert texto.agente is None
    assert texto.rutas["datos"].agente == "datos" and texto.rutas["fuera"].respuesta == "fuera_de_tema"
    assert texto.rutas["por_defecto"].agente == "proyecto"
    assert a.respuestas["fuera_de_tema"] == "Solo puedo ayudarte con COLFLUX."
    assert a.modelos["principal"].respaldo == ("groq", "gemini")
    agente = a.agentes["datos"]
    assert agente.prompt == "Eres el asistente.\n\nConsulta las mediciones."
    assert agente.herramientas.disponibles == ("listar_sitios", "consultar_mediciones", "buscar_diccionario")
    assert agente.herramientas.primera_vuelta is None
    assert a.agentes["proyecto"].herramientas is None and a.agentes["proyecto"].max_vueltas == 1
