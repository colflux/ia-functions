"""Lee las arquitecturas de app/arquitecturas/<nombre>.yaml, sus fragmentos de
prompt (app/arquitecturas/prompts/<fragmento>.txt) y sus descripciones de
herramientas (app/arquitecturas/herramientas/<archivo>.yaml), y las entrega ya validadas.

El archivo se trata como no confiable: se lee con el cargador seguro de PyYAML
(una etiqueta que pida crear objetos de Python es un error, no se ejecuta), sin
alias, y ni el nombre ni un enlace simbólico pueden sacar la lectura de la carpeta.
"""
import re
from pathlib import Path
from typing import Any

import yaml

from app.domain.arquitectura.definicion import Arquitectura, ErrorArquitectura
from app.domain.arquitectura.llaves import parece_llave, visible
from app.domain.arquitectura.validacion import (
    IDENTIFICADOR, NOMBRE_ARQUITECTURA, lugares_con_llaves, validar,
)

CARPETA = Path(__file__).resolve().parents[2] / "arquitecturas"
PROMPTS = "prompts"
HERRAMIENTAS = "herramientas"


def cargar_arquitectura(nombre: str, carpeta: Path = CARPETA) -> Arquitectura:
    """La arquitectura de `<carpeta>/<nombre>.yaml`. ErrorArquitectura, con todos los
    problemas encontrados, si el nombre, el archivo o su contenido no sirven."""
    if not isinstance(nombre, str) or not NOMBRE_ARQUITECTURA.fullmatch(nombre):
        raise ErrorArquitectura(visible(nombre).strip("«»"), [
            f"nombre: solo admite minúsculas, números y guiones (sin rutas ni extensión), y es {visible(nombre)}"])
    archivo = f"{carpeta.name}/{nombre}.yaml"
    texto = _leer(carpeta / f"{nombre}.yaml", archivo)
    if texto is None:
        disponibles = ", ".join(arquitecturas_disponibles(carpeta)) or "ninguna"
        raise ErrorArquitectura(archivo, [f"archivo: no existe; arquitecturas disponibles: {disponibles}"])
    datos, errores = _datos(texto, archivo)
    return validar(datos, archivo, _fragmentos(carpeta), nombre, errores, _descripciones(carpeta))


def arquitecturas_disponibles(carpeta: Path = CARPETA) -> list[str]:
    return sorted(r.stem for r in carpeta.glob("*.yaml"))


def _leer(ruta: Path, archivo: str) -> str | None:
    """El texto del archivo, o None si no existe o es un enlace que sale de la carpeta."""
    if not ruta.is_file() or ruta.resolve().parent != ruta.parent.resolve():
        return None
    try:
        return ruta.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        raise ErrorArquitectura(archivo, ["archivo: no se puede leer como texto UTF-8"]) from None


def _fragmentos(carpeta: Path) -> dict[str, str]:
    """Todos los fragmentos de prompt por nombre. El último salto de línea del archivo,
    que muchos editores agregan solos, no cuenta como parte del texto."""
    fragmentos = {}
    for ruta in sorted((carpeta / PROMPTS).glob("*.txt")):
        if IDENTIFICADOR.fullmatch(ruta.stem):
            texto = _leer(ruta, f"{carpeta.name}/{PROMPTS}/{ruta.name}")
            if texto is not None:
                fragmentos[ruta.stem] = texto.removesuffix("\n")
    return fragmentos


def _descripciones(carpeta: Path) -> dict[str, tuple[Any, list[str]]]:
    """Cada archivo de herramientas/ por nombre, con sus datos y lo que falló al leerlo. Un archivo
    dañado solo detiene a la arquitectura que lo pide."""
    archivos = {}
    for ruta in sorted((carpeta / HERRAMIENTAS).glob("*.yaml")):
        if not IDENTIFICADOR.fullmatch(ruta.stem):
            continue
        archivo = f"{carpeta.name}/{HERRAMIENTAS}/{ruta.name}"
        try:
            texto = _leer(ruta, archivo)
            if texto is not None:
                archivos[ruta.stem] = _datos(texto, archivo)
        except ErrorArquitectura as exc:
            archivos[ruta.stem] = (None, list(exc.errores))
    return archivos


def _datos(texto: str, archivo: str) -> tuple[Any, list[str]]:
    """Los datos del YAML y los problemas de sus claves y de sus comentarios."""
    datos, errores = _interpretar(texto, archivo)
    if not lugares_con_llaves(datos):
        # Una llave en un comentario no llega a los datos, pero igual queda publicada.
        errores += [f"línea {n}: hay un valor con aspecto de llave de proveedor. Las llaves van solo en el .env"
                    for n, linea in enumerate(texto.splitlines(), 1) if parece_llave(linea)]
    return datos, errores


class _Cargador(yaml.SafeLoader):
    """yaml.safe_load con dos reglas más: una clave repetida es un error (YAML se queda
    con la última y la otra se pierde sin aviso) y no se admiten alias (unas pocas
    líneas con alias anidados pueden crecer hasta agotar la memoria)."""

    def __init__(self, texto: str) -> None:
        super().__init__(texto)
        self.problemas: list[str] = []

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            evento = self.peek_event()
            raise yaml.composer.ComposerError(None, None, "no se admiten alias («*nombre»): repite el valor",
                                              evento.start_mark)
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        vistas = set()
        for clave, _ in node.value:
            if not isinstance(clave, yaml.ScalarNode):
                continue
            if clave.tag == "tag:yaml.org,2002:merge":
                self.problemas.append(f"línea {clave.start_mark.line + 1}: no se admite «<<»: escribe las claves")
            elif clave.value in vistas:
                self.problemas.append(f"línea {clave.start_mark.line + 1}: la clave {visible(clave.value)} "
                                      "está repetida")
            vistas.add(clave.value)
        return super().construct_mapping(node, deep)


def _interpretar(texto: str, archivo: str) -> tuple[Any, list[str]]:
    """Los datos del YAML y los problemas de sus claves. Del error de PyYAML solo se usan la
    línea y el problema: su mensaje completo copia el trozo del archivo, y ahí puede
    haber una llave. Por lo mismo se corta la cadena de excepciones (`from None`)."""
    try:
        cargador = _Cargador(texto)
        try:
            return cargador.get_single_data(), cargador.problemas
        finally:
            cargador.dispose()
    except yaml.YAMLError as exc:
        marca = getattr(exc, "problem_mark", None)
        lugar = f"línea {marca.line + 1}" if marca else "archivo"
        problema = str(getattr(exc, "problem", None) or "no se puede leer")
        etiqueta = re.search(r"tag '([^']*)'", problema)
        if etiqueta:
            detalle = f"etiqueta de YAML no permitida {visible(etiqueta.group(1))}"
        else:
            detalle = f"no es YAML válido: {visible(problema)}"
    except (ValueError, RecursionError):  # una fecha imposible, o demasiados niveles
        lugar, detalle = "archivo", "tiene un valor que no se puede leer"
    raise ErrorArquitectura(archivo, [f"{lugar}: {detalle}"])
