"""Los datos del asistente: las arquitecturas (.yaml), los textos de sus prompts (prompts/*.txt) y las
descripciones cortas de las herramientas (herramientas/*.yaml).

Este paquete es dueño de sus archivos y ofrece como constantes los textos que el código usa sin
pasar por una arquitectura. Así cada prompt vive solo en su archivo de prompts/ y el dominio lo
importa como cualquier otro valor, sin saber que viene de un archivo. Aquí no va lógica: leer
y validar un YAML es de app/adapters/arquitectura.
"""
from importlib.resources import files


def _fragmento(nombre: str) -> str:
    # El último salto de línea no cuenta, igual que en el cargador: muchos editores lo agregan solos.
    return files(__name__).joinpath("prompts", f"{nombre}.txt").read_text(encoding="utf-8").removesuffix("\n")


PROMPT_GENERAL = _fragmento("general")
PROMPT_REVISAR_DESCRIPCION = _fragmento("revisar_descripcion")
PROMPT_REVISAR_DOCUMENTO = _fragmento("revisar_documento")
PROMPT_VALIDAR_DATOS = _fragmento("validar_datos")
PROMPT_FILTRAR_DESCRIPCION = _fragmento("filtrar_descripcion")
