"""Herramienta genérica para consultar registros de campo: materia orgánica
muerta y variables ambientales, opcionalmente acotados por sitio y por fecha.

Los agregados geográficos (flujos, carbono del suelo, biomasa y producción) se
consultan con consultar_promedio, que los devuelve ya resumidos."""

import re

from mcp_server import backend_client
from mcp_server.geografia import nivel_de
from mcp_server.catalogo import VISTAS
from mcp_server.texto import normalizar

def _clave_fecha(datos: dict) -> str:
    """La clave Modelo.campo de la columna de fecha de la vista, si la hay. Se
    deduce de las columnas que describe el backend en vez de fijarla a mano,
    para que siga valiendo en vistas que se añadan más adelante."""
    for c in datos.get("columnas", []):
        if c.get("campo") == "fecha":
            return c.get("clave") or ""
    return ""



MAX_SITIOS = 8  # con más registros de un mismo nombre se pide concretar: es una consulta por cada uno
LIMITE_ESTADISTICAS = 500

IGNORAR_EN_ESTADISTICAS = ("latitud", "longitud", "id")


def _estadisticas(filas: list[dict]) -> dict:
    """Promedio, mínimo y máximo de cada columna numérica, calculados aquí y no
    por el modelo. Se le observó presentar el promedio de una muestra como si
    fuera el del conjunto, y deducir totales multiplicando promedio por conteo."""
    acumulado: dict[str, list[float]] = {}
    for fila in filas:
        for clave, valor in fila.items():
            if any(p in clave.lower() for p in IGNORAR_EN_ESTADISTICAS):
                continue
            try:
                acumulado.setdefault(clave, []).append(float(valor))
            except (TypeError, ValueError):
                continue
    return {
        clave: {"n": len(v), "promedio": round(sum(v) / len(v), 4),
                "minimo": min(v), "maximo": max(v)}
        for clave, v in acumulado.items() if len(v) > 1
    }

def _proyectos_llamados(texto: str) -> list[dict]:
    buscado = normalizar(texto)
    return [p for p in backend_client.get_proyectos()
            if len(buscado) >= 4 and normalizar(p["nombre"]).startswith(buscado)]


_DEL_PROYECTO = ("proyecto", "fecha", "total", "estadisticas", "nota", "filas_de_ejemplo")


def _proyectos_con(clave: str) -> list[dict]:
    """Los proyectos que tienen registros de ese tipo, y cuántos."""
    con_datos = []
    for p in backend_client.get_proyectos():
        total = backend_client.get_datos(p["id"], clave, limite=1).get("total", 0)
        if total:
            con_datos.append({"proyecto": p["nombre"], "registros": total})
    return con_datos


def _lugar(texto: str) -> str:
    """«Guatavita es un municipio», si el texto es un lugar que contiene sitios. En «Monquetiva, Guatavita», el primero."""
    for parte in (texto, *str(texto).split(",")):
        nivel = nivel_de(parte)
        if nivel:
            return f"{parte.strip()} es {'una' if nivel == 'vereda' else 'un'} {nivel}"
    return ""


def consultar_datos_campo(tipo: str, proyecto: str = "", sitio: str | int = "",
                          fecha: str = "", limite: int = 5, exportar: bool = False) -> dict:
    """Registros de materia orgánica muerta (tipo mom) o de variables
    ambientales (tipo clima: temperatura del suelo y del aire, presión, humedad,
    punto de rocío y nivel de agua). Se acota por sitio, dando su nombre o su
    número, y por fecha: 2021, 2021-10 o 2021-10-05. No admite rangos de fechas
    ni filtro por vereda, municipio o departamento. Úsala cuando pregunten por
    hojarasca, restos vegetales o condiciones ambientales. Con exportar=true
    entrega además todas las filas para el Excel."""
    # Ese texto lo lee el modelo en casi todas las preguntas: explicarle aquí qué pasa con un municipio cambió
    # respuestas de otros temas. Lo resuelve el código, más abajo.
    sitio = str(sitio).strip() if sitio is not None else ""  # el modelo a veces lo manda como número
    clave = (tipo or "").strip().lower()
    if clave not in VISTAS:
        # «carbono orgánico del suelo» o «biomasa» no son datos de campo de esta
        # herramienta: se indica cuál usar en vez de solo listar los tipos.
        otra = next((c for p, c in (("carbono", "cos"), ("suelo", "cos"), ("cos", "cos"),
                                    ("biomasa", "biomasa"), ("produccion", "produccion"))
                     if p in normalizar(clave)), None)
        if otra:
            return {"error": f"'{tipo}' no es un tipo de esta herramienta.",
                    "siguiente_paso": f"Usa consultar_ultima_medicion o consultar_promedio con categoria='{otra}'."}
        return {"error": "Tipo no reconocido.", "tipos_validos": VISTAS}

    if sitio and not proyecto:
        # «temperatura del suelo en SWAMP»: el modelo pasaba el proyecto como sitio.
        como_proyecto = _proyectos_llamados(sitio)
        if len(como_proyecto) == 1:
            proyecto, sitio = como_proyecto[0]["nombre"], ""

    nombre_proyecto = str(proyecto or "").strip()
    if not nombre_proyecto:
        resumen = _proyectos_con(clave)
        if not resumen:
            return {"tipo": clave, "descripcion": VISTAS[clave], "sin_datos": True,
                    "nota": ("No hay registros de este tipo cargados en ningún proyecto de la "
                             "plataforma. Dilo así, sin pedir más filtros.")}
        if len(resumen) > 1:
            return {"tipo": clave, "descripcion": VISTAS[clave],
                    "por_proyecto": resumen,
                    "siguiente_paso": "Indica el proyecto para acotar por sitio o por fecha."}
        # Con un solo proyecto con datos, preguntar cual sobra: se usa ese y se
        # ahorra una vuelta entera del agente.
        nombre_proyecto = resumen[0]["proyecto"]

    proyecto_obj, error = backend_client.resolve_proyecto(nombre_proyecto)
    if error:
        return error

    sitio_ids: list = []
    descripcion_sitio = "todos los sitios"
    aviso_lugar = alcance = ""
    if str(sitio or "").strip():
        # «78» es el sitio 78, y no los trece que llevan un 78 en el nombre.
        numero = backend_client.numero_de_sitio(sitio)
        encontrados = ([s for s in backend_client.get_sitios() if s["id"] == numero] if numero is not None
                       else backend_client.get_sitios(sitio))
        if not encontrados:
            uno, _ = backend_client.resolve_sitio(sitio)
            if uno:
                encontrados = [uno]
        # «Guatavita» son 77 sitios, y antes se pedía concretar el nombre. El backend no separa estos datos por lugar:
        # se dan los del proyecto y se dice que no son solo de allí.
        lugar = _lugar(sitio) if not encontrados or len(encontrados) > MAX_SITIOS else ""
        if lugar:
            encontrados = []
            alcance = (f"Estos registros son de todo el proyecto {proyecto_obj['nombre']}: la plataforma no los separa por "
                       f"{lugar.rsplit(' ', 1)[1]}.")
            aviso_lugar = (f"{lugar}: estos registros no se pueden separar por vereda, municipio ni departamento. Son de todo "
                           f"el proyecto {proyecto_obj['nombre']}. Da los valores que trae esta consulta (si no hay "
                           "promedios, los de 'filas_de_ejemplo', con su fecha), aclara que son de todo el "
                           "proyecto, y después ofrece ver un sitio concreto por su número. No digas que allí no "
                           "hay datos ni pidas un sitio en vez de responder.")
        elif not encontrados:
            # A «¿qué dijo don Aurelio y qué muestran los datos de humedad?» buscaba el sitio «don Aurelio» y se quedaba
            # sin la humedad. Van también los del proyecto: solo el modelo sabe si le preguntaron por un sitio.
            # Si es el nombre de otro proyecto, avisos_de_lugar le dice cómo consultarlo.
            del_proyecto = ({} if _proyectos_llamados(sitio)
                            else consultar_datos_campo(clave, proyecto_obj["nombre"], "", fecha, limite))
            salida = {"error": "Ningún sitio coincide con " + str(sitio) + ".",
                      "sugerencia": "Usa listar_sitios para ver los nombres disponibles."}
            if del_proyecto.get("total"):
                salida["del_proyecto"] = {c: del_proyecto[c] for c in _DEL_PROYECTO if del_proyecto.get(c)}
                salida["sugerencia"] = (
                    "Si la persona preguntó por un sitio con ese nombre, dile que no lo hay y usa listar_sitios. Si no "
                    "nombró un sitio, responde con 'del_proyecto' y aclara que son de todo el proyecto.")
            return salida
        if len(encontrados) > MAX_SITIOS:
            return {"error": "Demasiados sitios coinciden con " + str(sitio) + ".",
                    "coincidencias": len(encontrados),
                    "sugerencia": "Concreta más el nombre."}
        # Un mismo lugar puede estar registrado como varios Sitio, con series de
        # medición distintas. Se consultan todos y se suman: rendirse aquí hacía
        # que el modelo acabara dando el total del proyecto como si fuera del sitio.
        sitio_ids = [e["id"] for e in encontrados]
        nombres = sorted(set(e["nombre"] for e in encontrados))
        descripcion_sitio = ", ".join(nombres) or descripcion_sitio
        if len(encontrados) > 1:
            descripcion_sitio += " (" + str(len(encontrados)) + " registros con ese nombre)"

    filtros = None
    texto_fecha = str(fecha or "").strip()
    if texto_fecha:
        if not re.fullmatch(r"[0-9]{4}(-[0-9]{2}(-[0-9]{2})?)?", texto_fecha):
            return {"error": "Formato de fecha no válido: " + texto_fecha,
                    "formatos_validos": ["2021", "2021-10", "2021-10-05"],
                    "sugerencia": "No se admiten rangos: consulta un año, un mes o un día."}
        campo = _clave_fecha(backend_client.get_datos(proyecto_obj["id"], clave, limite=1))
        if not campo:
            return {"error": "Esta vista no tiene columna de fecha para filtrar."}
        filtros = {campo: texto_fecha}

    tope = max(1, min(int(limite or 5), 25))
    objetivos = sitio_ids or [None]

    # Una sola peticion por sitio, con el tope de estadisticas, y de ahi salen tanto
    # la muestra como los calculos. Antes se pedia dos veces cada sitio: con cinco
    # registros homonimos eran diez llamadas en lugar de cinco.
    etiquetas: dict = {}
    por_sitio: list = []
    total = 0
    for sid in objetivos:
        datos = backend_client.get_datos(proyecto_obj["id"], clave,
                                         limite=LIMITE_ESTADISTICAS, sitio=sid,
                                         filtros=filtros)
        if not etiquetas:
            etiquetas = {c["clave"]: (c.get("verbose_name") or c.get("campo") or c["clave"])
                         for c in datos.get("columnas", [])}
        por_sitio.append([{etiquetas.get(k, k): v for k, v in f.items() if v not in (None, "")}
                          for f in datos.get("filas", [])])
        total += datos.get("total") or 0

    # La muestra se reparte por turnos entre los sitios. Truncar la lista concatenada
    # dejaba las filas de ejemplo casi todas del primero, aunque los totales y las
    # estadisticas si agregaran a todos.
    filas: list = []
    ronda = 0
    while len(filas) < tope and any(len(g) > ronda for g in por_sitio):
        for g in por_sitio:
            if ronda < len(g) and len(filas) < tope:
                filas.append(g[ronda])
        ronda += 1

    estadisticas = {}
    nota = ""
    if 0 < total <= LIMITE_ESTADISTICAS:
        estadisticas = _estadisticas([f for g in por_sitio for f in g])
        nota = ("Promedios, mínimos y máximos ya calculados sobre los " + str(total) +
                " registros que cumplen el filtro. Úsalos tal cual: no los recalcules "
                "a partir de las filas de ejemplo.")
    elif total > LIMITE_ESTADISTICAS:
        nota = ("Hay " + str(total) + " registros, demasiados para resumirlos aquí. "
                "Acota por sitio o por fecha si necesitas promedios. Si preguntan qué valores se han medido, da uno o "
                "dos de 'filas_de_ejemplo', cada uno con su sitio y, si la trae, su fecha, y di que son ejemplos.")

    elif filtros or sitio_ids:
        # Sin esto, de un filtro que no trae nada el modelo concluía que el dato no existe.
        en_total = backend_client.get_datos(proyecto_obj["id"], clave, limite=1).get("total") or 0
        if en_total:
            nota = (f"No hay registros con ese filtro, pero el proyecto tiene {en_total} de este tipo. No digas que no "
                    "hay datos: di que no los hay para ese sitio o esa fecha. Si la persona no pidió ese filtro, vuelve "
                    "a consultar sin él.")

    salida = {
        "tipo": clave,
        "descripcion": VISTAS[clave],
        "proyecto": proyecto_obj["nombre"],
        "sitio": descripcion_sitio,
        "fecha": texto_fecha or "todas las fechas",
        "total": total,
        "estadisticas": estadisticas,
        "nota": nota,
        "filas_de_ejemplo": filas,
    }
    if aviso_lugar and total:
        salida.update(aviso=aviso_lugar, alcance=alcance)
    # El diccionario dice que el clima es de los sitios IDEAM, y ese proyecto no tiene: el modelo lo pedía y concluía
    # que no había temperaturas. Avisarle no bastó, así que se consulta de una vez el único que sí tiene.
    if not total and not nota:
        otros = _proyectos_con(clave)
        if len(otros) == 1:
            del_otro = consultar_datos_campo(clave, otros[0]["proyecto"], sitio, fecha, limite, exportar)
            cambio = (f"{proyecto_obj['nombre']} no tiene registros de este tipo: estos son del proyecto "
                      f"{otros[0]['proyecto']}, el único que los tiene. Si la persona preguntó por "
                      f"{proyecto_obj['nombre']}, dilo.")
            return {**del_otro, "aviso": f"{cambio} {del_otro.get('aviso', '')}".strip()}
        if otros:
            salida["por_proyecto"] = otros
            salida["siguiente_paso"] = (f"{proyecto_obj['nombre']} no tiene registros de este tipo, pero los proyectos de "
                                        "'por_proyecto' sí: consulta uno de ellos o pregunta cuál.")
    if exportar:
        todas = [f for g in por_sitio for f in g]
        salida["exportar"] = {"titulo": f"{clave} {descripcion_sitio}"[:60], "filas": todas}
        if total > len(todas):
            salida["aviso_excel"] = (f"El Excel lleva {len(todas)} de {total} registros; para el resto, "
                                     "acota por sitio o por fecha.")
    return salida
