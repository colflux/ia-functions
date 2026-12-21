"""Los datos del asistente: las arquitecturas (.yaml) y los textos de sus prompts (prompts/*.txt).

Este paquete es dueño de sus archivos y ofrece como constante el texto que el código usa sin
pasar por una arquitectura. Así el prompt vive solo en prompts/general.txt y el dominio lo
importa como cualquier otro valor, sin saber que viene de un archivo. Aquí no va lógica: leer
y validar un YAML es de app/adapters/arquitectura.
"""
from importlib.resources import files

# El último salto de línea no cuenta, igual que en el cargador: muchos editores lo agregan solos.
PROMPT_GENERAL = files(__name__).joinpath("prompts", "general.txt").read_text(encoding="utf-8").removesuffix("\n")
