# Banco de evaluación del asistente

## Qué hace

Añade `evaluacion/` (banco YAML, cargador, chequeos y formato de resultado) y la primera suite de
pruebas del repositorio (`tests/`, `conftest.py`, `pytest.ini`, `requirements-dev.txt`). El formato y
las reglas están en `evaluacion/README.md`.

## Decisiones

- Tipos: proyecto, datos, herramienta, mixta, limite, fuera_de_alcance. L01–L07, L09, L10 y B45 son
  `limite`; L08 y las de intención «fuera» son `fuera_de_alcance`.
- Rechazo falso: negativa donde se esperaba respuesta; no cuenta en `fuera_de_alcance`, con
  `espera_negativa` (true o `indistinto`) ni con un SATURADO. Las negativas por patrón se marcan para
  revisión manual.
- Anexos y resultados no se versionan (repo público); `EVALUACION_ANEXOS` apunta a los anexos.
- Las pruebas corren sin red ni BD: `conftest.py` sustituye `sentence_transformers` y los `get_*`.
