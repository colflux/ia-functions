"""Le entrega al modelo una versión corta de los resultados largos de las herramientas.

Una consulta de todos los sitios pesaba unos 13.000 tokens, y casi todo eran sitios que la respuesta
no nombra. Aquí se acortan las listas, nunca los totales, las estadísticas ni los avisos. Toda lista
acortada dice cuánto quedó fuera y cómo acotar, para que una parte no se presente como el total.

No se calcula ni se convierte ningún valor: lo único que se cuenta es lo que quedó fuera."""
from typing import Any

from app.domain.services.piezas.turno import Ajuste

# Lo que ocupa espacio en cada archivo de consultar_archivos_subidos.
_TEXTO_DE_ARCHIVO = ("encabezado", "filas", "fragmento", "comienzo")


class ResultadosCompactos(Ajuste):
    def __init__(self, max_sitios: int, max_filas: int) -> None:
        self._max_sitios = max_sitios
        self._max_filas = max_filas

    def ajustar(self, herramienta: str, resultado: dict[str, Any],
                argumentos: dict[str, Any] | None = None) -> dict[str, Any]:
        return compactar(herramienta, resultado, self._max_sitios, self._max_filas)


def compactar(herramienta: str, resultado: dict[str, Any], max_sitios: int, max_filas: int) -> dict[str, Any]:
    """Una copia corta del resultado. Una herramienta sin regla propia pasa igual."""
    regla = _REGLAS.get(herramienta)
    return regla(resultado, max_sitios, max_filas) if regla else resultado


def _mediciones(resultado: dict[str, Any], max_sitios: int, max_filas: int) -> dict[str, Any]:
    corto = dict(resultado)
    sitios, filas = resultado.get("sitios") or [], resultado.get("mediciones") or []
    if len(sitios) > max_sitios:
        corto["sitios"] = sorted(sitios, key=lambda s: s.get("mediciones") or 0, reverse=True)[:max_sitios]
        parte = _parte("sitios", f"los {max_sitios} con más mediciones", len(sitios), max_sitios)
        corto["nota_sitios"] = (
            f"{parte} Los totales, las fechas, 'por_unidad' y 'mayor_por_unidad' sí cuentan todos: para decir qué "
            "sitio tiene el valor más alto usa solo 'mayor_por_unidad'. Para ver otros sitios, acota por municipio, "
            "vereda o sitio.")
    if len(filas) > max_filas:
        corto["mediciones"] = filas[:max_filas]
        parte = _parte("mediciones", f"las {max_filas} más recientes", resultado["total_mediciones"], max_filas)
        # Reemplaza la de la herramienta, que habla de las filas que ella mandó.
        corto["nota_muestra"] = (
            f"{parte} No sirven para decir cuál es el mayor, el menor ni el promedio. Compara solo dentro de una misma "
            "unidad y nunca conviertas entre unidades. Para ver otras, acota por sitio o por fechas.")
    return corto


def _datos_campo(resultado: dict[str, Any], max_sitios: int, max_filas: int) -> dict[str, Any]:
    filas = resultado.get("filas_de_ejemplo") or []
    if len(filas) <= max_filas:
        return resultado
    parte = _parte("filas_de_ejemplo", f"{max_filas} registros", resultado["total"], max_filas)
    return {**resultado, "filas_de_ejemplo": filas[:max_filas],
            "nota_muestra": f"{parte} Para ver otros registros, acota por sitio o por fecha."}


def _mediciones_chat(resultado: dict[str, Any], max_sitios: int, max_filas: int) -> dict[str, Any]:
    filas = resultado.get("mediciones") or []
    if len(filas) <= max_filas:
        return resultado
    parte = _parte("mediciones", f"las {max_filas} más recientes", resultado["total"], max_filas)
    return {**resultado, "mediciones": filas[:max_filas],
            "nota_muestra": f"{parte} Para ver otras, acota por sitio o por gas."}


def _sitios(resultado: dict[str, Any], max_sitios: int, max_filas: int) -> dict[str, Any]:
    """Solo la lista de sitios. Los departamentos, municipios o veredas de 'elige_uno_de' van todos:
    son las opciones para acotar, y sin ellas no se llega a los sitios que faltan."""
    sitios = resultado.get("sitios") or []
    if len(sitios) <= max_sitios:
        return resultado
    corto = {**resultado, "sitios": sitios[:max_sitios]}
    if "total_sitios" in resultado:
        total = resultado["total_sitios"]
        parte = _parte("sitios", str(max_sitios), total, max_sitios)
        corto.update(mostrados=max_sitios, resumen=f"mostrando {max_sitios} de {total} sitios")
    else:  # los más cercanos a un punto: la herramienta no dice cuántos hay en total
        parte = (f"'sitios' trae solo los {max_sitios} más cercanos: quedaron fuera {len(sitios) - max_sitios} de los "
                 "que encontró esta búsqueda, y puede haber más. No los presentes como si fueran todos.")
    corto["nota_muestra"] = f"{parte} Para ver otros, acota por municipio, vereda o nombre del sitio."
    return corto


def _archivos(resultado: dict[str, Any], max_sitios: int, max_filas: int) -> dict[str, Any]:
    """Todos los archivos se nombran siempre; lo que se acorta es el texto que trae cada uno."""
    archivos = resultado.get("archivos") or []
    cortos, vistos, notas = [], {}, []
    sin_comienzo = 0
    for archivo in archivos:
        texto = {c: archivo[c] for c in _TEXTO_DE_ARCHIVO if archivo.get(c)}
        # El mismo archivo subido dos veces trae dos veces lo mismo.
        igual = next((nombre for nombre, visto in vistos.items() if texto and visto == texto), None)
        corto = {c: v for c, v in archivo.items() if not (igual and c in texto)}
        if igual:
            corto["mismo_extracto_que"] = igual
        else:
            vistos.setdefault(archivo.get("archivo"), texto)
        filas = corto.get("filas") or []
        if len(filas) > max_filas:
            corto["filas"] = filas[:max_filas]
            corto["filas_omitidas"] = archivo.get("filas_encontradas", len(filas)) - max_filas
        if "comienzo" in corto and len(cortos) >= max_filas:
            del corto["comienzo"]
            sin_comienzo += 1
        cortos.append(corto)
    if any("filas_omitidas" in a for a in cortos):
        notas.append("Donde dice 'filas_omitidas', 'filas' es solo una parte de las que coinciden: no la presentes "
                     "como todas. Para acotar, agrega otro término (sitio, fecha o gas).")
    if sin_comienzo:
        notas.append(f"{sin_comienzo} de los {len(archivos)} archivos van sin su comienzo: para leer uno, pasa su "
                     "nombre en 'archivo'.")
    if cortos == archivos:
        return resultado
    return {**resultado, "archivos": cortos, **({"nota_muestra": " ".join(notas)} if notas else {})}


def _documentos(resultado: dict[str, Any], max_sitios: int, max_filas: int) -> dict[str, Any]:
    """Quita los fragmentos que ya están dentro de otro. Si venían de otra fuente, no se pierde cuál."""
    unicos: list[dict[str, Any]] = []
    fragmentos = resultado.get("resultados") or []
    for fragmento in fragmentos:
        texto = _plano(fragmento.get("content"))
        igual = next((i for i, u in enumerate(unicos) if texto and texto in _plano(u.get("content"))), None)
        if igual is None:
            unicos.append(fragmento)
            continue
        fuente, otras = fragmento.get("source"), unicos[igual].get("tambien_en", [])
        if fuente not in (unicos[igual].get("source"), *otras):
            unicos[igual] = {**unicos[igual], "tambien_en": [*otras, fuente]}
    return resultado if len(unicos) == len(fragmentos) else {**resultado, "resultados": unicos}


_REGLAS = {
    "consultar_mediciones": _mediciones,
    "consultar_datos_campo": _datos_campo,
    "consultar_mediciones_chat": _mediciones_chat,
    "listar_sitios": _sitios,
    "consultar_archivos_subidos": _archivos,
    "buscar_documentos": _documentos,
}


def _parte(clave: str, cuales: str, total: int, quedan: int) -> str:
    """Que la lista está incompleta, y cuánto falta."""
    return (f"'{clave}' trae solo {cuales}, de {total} en total: quedaron fuera {total - quedan}. No lo presentes "
            "como si fuera todo.")


def _plano(texto: Any) -> str:
    return " ".join(str(texto or "").split())
