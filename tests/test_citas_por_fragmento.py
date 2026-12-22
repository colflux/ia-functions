"""Las citas: un fragmento repetido sale una vez; fragmentos distintos de una misma página, cada uno.

Sin red, base de datos ni modelos: solo se prueba la deduplicación de las fuentes del orquestador."""

from app.domain.services.agent_orchestrator import AgentOrchestrator

ENCABEZADO = "# Sitio Pozo Verde\n\nEsta página describe el sitio de monitoreo del páramo.\n\n"


def fuente(contenido, score=0.5, source="wiki/pozo-verde"):
    return {"source": source, "content": contenido, "score": score}


def test_cuatro_fragmentos_distintos_de_una_pagina_dejan_cuatro_citas():
    # Mismo encabezado al principio: antes, los primeros 80 caracteres los igualaban y quedaba una sola cita.
    fragmentos = [fuente(f"{ENCABEZADO}Fragmento {n}: medición de CO2 en la época {n}.", score=0.9 - n / 10)
                  for n in range(4)]
    assert len(AgentOrchestrator._dedupe_sources(fragmentos)) == 4


def test_un_fragmento_repetido_deja_una_sola_cita():
    repetido = fuente(f"{ENCABEZADO}Fragmento único que llega dos veces.", score=0.4)
    otro = fuente(f"{ENCABEZADO}Fragmento único que llega dos veces, pero con otro final.", score=0.3)
    resultado = AgentOrchestrator._dedupe_sources([repetido, dict(repetido, score=0.7), otro])
    assert len(resultado) == 2
    assert resultado[0]["score"] == 0.7  # se queda con el de mayor puntaje


def test_misma_fuente_con_contenido_igual_al_inicio_pero_distinto_no_se_pierde():
    a = fuente(ENCABEZADO + "Dato A")
    b = fuente(ENCABEZADO + "Dato B")
    assert {s["content"] for s in AgentOrchestrator._dedupe_sources([a, b])} == {a["content"], b["content"]}
