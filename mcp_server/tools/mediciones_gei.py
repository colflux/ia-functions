"""Mediciones individuales de flujos de gases: los datos tal como están
guardados, con su unidad, sin promediar ni convertir nada."""

import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from mcp_server import backend_client
from mcp_server.geografia import en_su_nivel, id_de_nivel, nivel_de
from mcp_server.backend_client import GASES
from mcp_server.texto import en_cifras, nombre_y_parque

RADIO_M = 10            # «en el punto»: sitios a esta distancia o menos de la coordenada
RADIO_CERCANOS_M = 50   # se nombran aparte, sin sumar sus mediciones
MAX_RADIO_M = 1000
MAX_SITIOS_PUNTO = 50   # con más sitios en una coordenada, una sola consulta de todo el gas en vez de una por sitio
# Un solo grupo de hilos para todas las personas: uno por consulta multiplicaría lo que recibe el backend, que
# acota MAX_HERRAMIENTAS_A_LA_VEZ en __main__.py.
_HILOS = ThreadPoolExecutor(max_workers=8, thread_name_prefix="punto")

_VARIOS_IDS = re.compile(r"\d+(?:,\d+)+")

NOTA = ("Muestra cada valor con su unidad. Unidades distintas no son equivalentes: no compares, "
        "sumes ni promedies entre ellas.")
NOTA_UN_GAS = "Todo esto es solo de {gas}: no dice si hay mediciones de otro gas ni de otro tipo de datos."
SIN_SITIO = "sin sitio asociado"  # la medición no dice de qué sitio es; no es un sitio al que le falte el nombre
_LUZ = {"dia": "día", "noche": "noche"}
# Ni /api/geo/series/ ni /api/geo/resumen/ dicen el método: solo el nombre del analizador.
NOTA_METODO = "Estos datos no indican si se midió con cámara o torre: no lo supongas."


def _nombre_sitio(fila: dict) -> str:
    return SIN_SITIO if fila.get("sitio_id") is None else fila.get("sitio_nombre") or "sin nombre"


def _luz(fila: dict) -> str:
    return _LUZ.get(fila.get("condicion_luz") or "", "sin dato")


def _por_luz(filas: list[dict]) -> dict[str, dict]:
    """Cuántas mediciones son de día y de noche, y su mayor valor en cada unidad. Vacío si ninguna lo dice."""
    grupos: dict[str, dict] = {}
    for f in filas:
        grupo = grupos.setdefault(_luz(f), {"mediciones": 0, "maximo_por_unidad": {}})
        unidad, mayores = f.get("unidad") or "sin unidad", grupo["maximo_por_unidad"]
        grupo["mediciones"] += 1
        mayores[unidad] = max(mayores.get(unidad, f["valor"]), f["valor"])
    return grupos if set(grupos) - {"sin dato"} else {}


def _por_dia(filas: list[dict]) -> list[dict]:
    """El mayor valor de cada día, por unidad y por luz: para saber en qué fechas se pasó un límite."""
    dias: dict[tuple, float] = {}
    for f in filas:
        if f.get("fecha"):
            clave = (f["fecha"][:10], f.get("unidad") or "sin unidad", _luz(f))
            dias[clave] = max(dias.get(clave, f["valor"]), f["valor"])
    return [{"fecha": d, "unidad": u, "luz": luz, "mayor": v} for (d, u, luz), v in sorted(dias.items())]


def _resumir(filas: list[dict]) -> dict:
    """Totales por sitio y por unidad sobre TODAS las filas, no sobre la muestra.
    Cada sitio lleva su valor máximo en cada unidad: con solo la muestra de las
    más recientes, el modelo llegó a nombrar «el sitio con más emisiones»."""
    fechas = [f.get("fecha") for f in filas if f.get("fecha")]
    por_sitio: dict = {}
    maximos: dict = {}
    unidades: dict = {}
    for f in filas:
        clave = (f.get("sitio_id"), _nombre_sitio(f))
        unidad = f.get("unidad") or "sin unidad"
        por_sitio[clave] = por_sitio.get(clave, 0) + 1
        unidades[unidad] = unidades.get(unidad, 0) + 1
        if f.get("valor") is not None:
            del_sitio = maximos.setdefault(clave, {})
            del_sitio[unidad] = max(del_sitio.get(unidad, f["valor"]), f["valor"])
    return {
        "total_mediciones": len(filas),
        "sitios": [{"id": k[0], "nombre": k[1], "mediciones": v, "maximo_por_unidad": maximos.get(k, {})}
                   for k, v in sorted(por_sitio.items(), key=lambda kv: -kv[1])],
        "desde": min(fechas) if fechas else None,
        "hasta": max(fechas) if fechas else None,
        "por_unidad": [{"unidad": u, "mediciones": n}
                       for u, n in sorted(unidades.items(), key=lambda kv: -kv[1])],
        # El mayor valor de cada unidad y en qué sitio: el modelo llegó a comparar
        # nmol con umol «convirtiendo» mal. Aquí ya viene resuelto, unidad por unidad.
        "mayor_por_unidad": {
            u: max(({"sitio_id": k[0], "sitio": k[1], "valor": m[u]} for k, m in maximos.items() if u in m),
                   key=lambda x: x["valor"])
            for u in unidades if any(u in m for m in maximos.values())
        },
    }


def _terminos_archivos(gas: str, sitio: str, desde: str, hasta: str,
                       latitud: float | None, longitud: float | None) -> list[str]:
    """Lo que debe aparecer, tal cual, en una fila de un archivo subido."""
    terminos = [gas]
    if desde and (not hasta or hasta == desde):
        terminos.append(desde)  # un rango de fechas no se puede buscar como texto
    if latitud is not None and longitud is not None:
        terminos += [str(latitud), str(longitud)]
    elif sitio and not str(sitio).strip().isdigit():
        terminos.append(str(sitio).strip())
    return terminos


def _de_los_sitios(ids: list[int], gas: str, desde: str, hasta: str) -> list[dict]:
    """Las mediciones de esos sitios. El backend filtra por un solo sitio: con pocos se piden a la vez, y con
    muchos sale mejor una sola consulta de todo el gas."""
    fechas = {"desde": desde or None, "hasta": hasta or None}
    if len(ids) > MAX_SITIOS_PUNTO:
        suyos = set(ids)
        return [f for f in backend_client.get_mediciones(gas=gas, **fechas) if f.get("sitio_id") in suyos]
    return [f for filas in _HILOS.map(lambda i: backend_client.get_mediciones(gas=gas, sitio=i, **fechas), ids)
            for f in filas]


def consultar_mediciones(gas: str = "CO2", sitio: str | int = "", vereda: str = "",
                         municipio: str = "", departamento: str = "",
                         desde: str = "", hasta: str = "", limite: int = 10,
                         latitud: float | None = None, longitud: float | None = None,
                         radio_m: int = RADIO_M, exportar: bool = False) -> dict:
    """Mediciones individuales de un gas (CO2, CH4, N2O) tal como están guardadas:
    fecha, valor, unidad y sitio. Acota por sitio (nombre o id), vereda, municipio,
    departamento y fechas AAAA-MM-DD. Con latitud y longitud usa los sitios en ese
    punto (a radio_m metros o menos, 10 por defecto; si no hay, el más cercano) y
    nombra aparte los cercanos. No promedia. Dice qué sitio tiene el valor más alto en
    cada unidad: úsala para «dónde hay más» o «qué sitio emite más». Con
    exportar=true entrega además todas las filas para el Excel."""
    sitio = str(sitio).strip() if sitio is not None else ""  # el modelo a veces lo manda como número
    # «428,429,430»: los registros de un lugar, como los junta agrupar_sitios. La manda el código, no el modelo.
    varios = {int(n) for n in sitio.split(",")} if _VARIOS_IDS.fullmatch(sitio) else set()
    sitio = en_cifras(sitio)
    if sitio and not (vereda or municipio or departamento) and not re.search(r"\d", sitio):
        # «Guatavita» como sitio: es un municipio y hay 76 sitios ahí; se consulta
        # como municipio en vez de responder que coinciden demasiados.
        nivel = nivel_de(sitio)
        if nivel == "vereda":
            vereda, sitio = sitio, ""
        elif nivel == "municipio":
            municipio, sitio = sitio, ""
        elif nivel == "departamento":
            departamento, sitio = sitio, ""
    g = (gas or "CO2").strip().upper()
    if g not in GASES:
        return {"error": "Gas no reconocido.", "gases_validos": sorted(GASES),
                "nota": f"La plataforma solo mide {', '.join(sorted(GASES))}: dilo en la respuesta."}
    vereda, municipio, departamento = en_su_nivel(vereda, municipio, departamento)
    tope = max(1, min(int(limite or 10), 30))
    filas: list[dict] = []
    ambito = "todos los sitios"
    aviso_radio = ""
    otros_cercanos: list[dict] = []
    if varios:
        suyos = [s for s in backend_client.get_sitios() if s["id"] in varios]
        if not suyos:
            return {"error": "Ningún sitio tiene esos números."}
        filas = _de_los_sitios([s["id"] for s in suyos], g, desde, hasta)
        # Con el nombre, y no con los números, se busca en los archivos subidos.
        sitio = Counter(nombre_y_parque(s["nombre"])[0] for s in suyos).most_common(1)[0][0]
        ambito = f"{len(suyos)} registros de {sitio}"
    elif latitud is not None and longitud is not None:
        # Varios registros de Sitio comparten ubicacion (son series de medicion
        # distintas del mismo lugar), asi que se toman todos los que caen a menos
        # de medio kilometro del mas cercano, no solo el primero.
        todos = backend_client.sitios_cerca(latitud, longitud, limite=None)
        if not todos:
            return {"error": "Ningún sitio tiene coordenadas registradas."}
        radio = max(1, min(int(radio_m or RADIO_M), MAX_RADIO_M)) / 1000
        # En el punto: los sitios a menos del radio. Si no hay ninguno, el más
        # cercano (y los que están en su misma ubicación). Los demás a menos de
        # RADIO_CERCANOS_M se nombran aparte, sin sumar sus mediciones: pedir «el
        # punto exacto» no debe traer datos de 50 sitios alrededor.
        tope_km = radio if todos[0]["distancia_km"] <= radio else todos[0]["distancia_km"] + 0.005
        if todos[0]["distancia_km"] > radio:
            aviso_radio = (f"No hay ningún sitio en ese punto: el más cercano está a "
                           f"{round(todos[0]['distancia_km'] * 1000)} m. Dilo en la respuesta.")
        cercanos = [c for c in todos if c["distancia_km"] <= tope_km]
        vecinos = [c for c in todos[len(cercanos):] if c["distancia_km"] <= max(tope_km, RADIO_CERCANOS_M / 1000)]
        filas = _de_los_sitios([c["id"] for c in cercanos], g, desde, hasta)
        nombres = sorted(set(c["nombre"] for c in cercanos))
        distancia = round(cercanos[-1]["distancia_km"] * 1000)
        ambito = (f"punto {latitud}, {longitud}: " + ", ".join(nombres)
                  + (f" (a {distancia} m o menos)" if distancia else " (en el punto exacto)"))
        if vecinos:
            otros_cercanos = [{"sitio": v["nombre"], "id": v["id"], "distancia_m": round(v["distancia_km"] * 1000)}
                              for v in vecinos[:15]]
    elif sitio:
        # «254» o «sitio 254» es un número de sitio, no parte de un nombre.
        numero = backend_client.numero_de_sitio(sitio)
        if numero is not None:
            encontrados = [s for s in backend_client.get_sitios() if s["id"] == numero]
        else:
            encontrados = backend_client.get_sitios(sitio)
        if not encontrados:
            return {"error": "Ningún sitio coincide con " + str(sitio),
                    "sugerencia": "Usa listar_sitios para ver los nombres."}
        encontrados, error = backend_client.filtrar_por_lugar(
            encontrados, sitio, {"vereda": vereda, "municipio": municipio, "departamento": departamento})
        if error:
            return error
        if len(encontrados) > 6:
            return {"error": "Demasiados sitios coinciden con " + str(sitio),
                    "coincidencias": len(encontrados),
                    "sugerencia": "Acota por vereda o municipio."}
        for s in encontrados:
            filas.extend(backend_client.get_mediciones(gas=g, desde=desde or None,
                                                       hasta=hasta or None, sitio=s["id"]))
        nombres = sorted(set(s["nombre"] for s in encontrados))
        ambito = "sitio " + ", ".join(nombres)
        if len(encontrados) > 1:
            ambito += " (" + str(len(encontrados)) + " registros con ese nombre)"
            lugares = sorted({", ".join(x for x in (s.get("municipio"), s.get("departamento")) if x) or "sin lugar"
                              for s in encontrados})
            # «Palacios» son tres sitios, en Cundinamarca y en Caldas: sumarlos sin
            # decirlo hace pasar por un solo lugar lo que son varios.
            aviso_radio = (f"Hay {len(encontrados)} sitios llamados así ({'; '.join(lugares)}) y se sumaron. "
                           "Dilo en la respuesta y ofrece acotar por municipio.")
    else:
        campo, valor = "", ""
        for nivel, dado in (("vereda", vereda), ("municipio", municipio),
                            ("departamento", departamento)):
            if dado:
                campo, valor = nivel, dado
                break
        params = {}
        if campo:
            id_nivel, nombre, err = id_de_nivel(valor, campo)
            if err:
                return err
            params[campo] = id_nivel
            ambito = campo + " " + str(nombre)
        filas = backend_client.get_mediciones(gas=g, desde=desde or None,
                                              hasta=hasta or None, **params)
    vacias = [f for f in filas if f.get("valor") is None]
    filas = [f for f in filas if f.get("valor") is not None]
    if not filas and vacias:
        return {"gas": g, "ambito": ambito, "sin_datos": True,
                "nota": (f"Hay {len(vacias)} registros de medición de ese gas, pero ninguno tiene valor "
                         "(están vacíos). Dilo así: no hay datos medidos.")}
    if not filas:
        return {"gas": g, "ambito": ambito, "sin_datos": True,
                "nota": "No hay mediciones de ese gas con esos criterios en la plataforma.",
                # El orquestador ejecuta esta consulta de una vez: el dato puede estar
                # en un archivo subido desde el chat, que no pasa por el backend.
                "consultar_tambien": {
                    "herramienta": "consultar_archivos_subidos",
                    "argumentos": {"terminos": _terminos_archivos(g, sitio, desde, hasta, latitud, longitud)},
                }}
    salida = {"gas": g, "ambito": ambito}
    salida.update(_resumir(filas))
    salida["mediciones"] = [
        {"fecha": f.get("fecha"), "valor": f.get("valor"), "unidad": f.get("unidad"),
         "sitio": f.get("sitio_nombre"), "sitio_id": f.get("sitio_id"),
         **({"luz": _luz(f)} if f.get("condicion_luz") else {})}
        for f in sorted(filas, key=lambda x: x.get("fecha") or "", reverse=True)[:tope]
    ]
    if por_luz := _por_luz(filas):
        salida["por_luz"] = por_luz
    salida["por_dia"] = _por_dia(filas)  # el orquestador la saca del resultado antes de que llegue al modelo
    salida["nota"] = f"{NOTA} {NOTA_UN_GAS.format(gas=g)}"
    salida["metodo"] = NOTA_METODO
    if len(filas) > tope:
        salida["nota_muestra"] = (f"'mediciones' son solo las {tope} más recientes de {len(filas)}: no sirven "
                                  "para decir cuál es el mayor, el menor ni el promedio. Para comparar sitios "
                                  "usa 'mayor_por_unidad' o 'maximo_por_unidad' de cada sitio, compara solo "
                                  "dentro de una misma unidad y nunca conviertas entre unidades.")
    if aviso_radio:
        salida["aviso"] = aviso_radio
    if vacias:
        salida["registros_sin_valor"] = len(vacias)
    if otros_cercanos:
        salida["otros_sitios_cercanos"] = otros_cercanos
        salida["nota_cercanos"] = ("Estos sitios están cerca pero no se incluyeron. Menciónalos en una "
                                   "frase y ofrece incluirlos (se vuelve a llamar con radio_m mayor).")
    if exportar:
        # Todas las filas, con todos los campos que da el backend. El orquestador
        # las saca del resultado antes de que lleguen al modelo.
        salida["exportar"] = {
            "titulo": f"{g} {ambito}"[:60],
            "filas": [dict(f, gas=g) for f in sorted(filas, key=lambda x: x.get("fecha") or "")],
        }
    return salida
