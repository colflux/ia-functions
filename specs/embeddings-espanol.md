# Modelo de embeddings multilingüe

## Contexto

La última línea de `adl.md` deja este punto abierto:

> Embeddings: se mantiene tu decisión (sentence-transformers local), no la suya
> (Gemini) — pendiente de confirmar si la cambias.

Este documento aporta la medición que faltaba para cerrarlo. La propuesta no
cambia el enfoque: los embeddings siguen siendo locales y siguen siendo
sentence-transformers. Lo que cambia es el modelo, por uno que entienda
español.

## El problema

`all-MiniLM-L6-v2` está entrenado únicamente en inglés. Sobre texto en español
no compara significados: se apoya en la coincidencia de palabras, que es
justamente lo que la búsqueda semántica debería superar. Si la pregunta usa
sinónimos, no encuentra el fragmento.

Además trunca la entrada a 256 unidades sin emitir ningún aviso, así que los
fragmentos largos se indexan a medias y nadie se entera.

## La medición

Seis preguntas parafraseadas —sin repetir las palabras del texto original—
contra el diccionario de campo de 48 términos:

```
all-MiniLM-L6-v2       el fragmento correcto cae al 2.º y 3.º puesto
multilingual-e5-base   5 de 6 quedan en primer puesto
                       6 de 6 dentro de los primeros 8 resultados
```

## Qué cambia

```
modelo      all-MiniLM-L6-v2  →  multilingual-e5-base
dimensión   384               →  768 (configurable con EMBEDDING_DIM)
prefijos    ninguno           →  query: al consultar, passage: al indexar
```

Los modelos E5 exigen esos prefijos: distinguen si el texto es una pregunta o
un pasaje del corpus, y sin ellos la calidad cae. El adaptador los añade solo
cuando el nombre del modelo contiene "e5", así que volver a otro modelo no
obliga a tocar código.

## Por qué hace falta migrar la columna

Dos modelos distintos producen vectores que no son comparables entre sí, aunque
coincidan en dimensión. Cambiar solo la variable de entorno dejaría la base de
conocimiento llena de vectores del modelo anterior, y las búsquedas devolverían
resultados sin sentido, sin ningún error visible.

Por eso el arranque compara la dimensión declarada en la tabla con
`EMBEDDING_DIM`. Si no coinciden, vacía la columna conservando el texto, y los
vectores se recalculan en lotes de 32.

Además, cada fragmento guarda el nombre del modelo que calculó su vector
(`embedding_model`). Al arrancar, los vectores de otro modelo, y los de filas que
no dicen su modelo (las de antes de esa columna), se vacían y se recalculan una
vez. Así un cambio de `EMBEDDING_MODEL` con la misma dimensión tampoco deja vectores
mezclados.

## Cómo se parten, guardan y buscan los textos

**Partir** (`app/domain/services/chunking.py`). Hay dos entradas:

- Lo que ya viene por apartados, como la wiki: `partir_apartados`. Junta apartados
  vecinos completos, cada uno con su título, hasta 1.400 caracteres, y solo parte el que
  no cabe. No repite el título en cada parte ni arrastra el final del fragmento anterior.
- Lo demás, como un documento subido: `partir_texto`. Agrupa párrafos completos hasta
  un tamaño objetivo de 900 caracteres, sin pasar de 1.400, y arrastra al fragmento
  siguiente el final del anterior (hasta 150 caracteres) para que una idea partida en el
  límite se encuentre desde ambos lados.

En los dos casos el corte va por párrafos, luego por líneas, luego por frases y, si una
frase sola no cabe, entre palabras. Nunca se corta dentro de una palabra. Las filas de una
tabla no se parten ni se arrastran, aunque una tabla larga sí se corta entre filas, y un título no queda al final de un fragmento, separado de lo que
le sigue. En la wiki tampoco queda al final la frase que presenta una lista o una tabla
(«…las columnas son estas:»). La wiki entrega sus tablas aplanadas en una sola frase, sin
marcas de fila: hasta 2.000 caracteres van enteras. El modelo lee 512 tokens, así que las
últimas líneas de una tabla así se entregan, pero no cuentan para encontrarla. Un Excel o un CSV se parte por filas: un bloque de números va entero, porque
partirlo llenaría la búsqueda de fragmentos casi iguales. El título de la sección va en
el campo `section`. Solo la wiki y sus PDF llevan un encabezado al comienzo de cada fragmento
(el título de la página); un archivo subido no lo lleva.

**Por qué así la wiki.** Se midió con `python -m evaluacion.medir_busqueda` (52 preguntas).
Un fragmento por apartado encontraba menos que el partido de `a6a1d37`: 45 preguntas con el
correcto entre los 4 primeros, contra 49. Los apartados largos quedaban en trozos de 900
caracteres que perdían su contexto y competían entre sí. Juntando apartados hasta 1.400
quedan 49 entre los 4 y 42 de primero (antes, 41). Repetir el título en cada parte o arrastrar
el final del fragmento anterior bajó los aciertos de primero.

**Guardar** (`document_chunks`, `app/adapters/vectorstore/pgvector_store.py`). Una fila por
fragmento, con `source` (la fuente: la URL de la wiki o el nombre del archivo),
`content`, `collection` (`documents` o `dictionary`), `embedding` (el vector),
`section` (el título del apartado, o de todos los que junta) y `embedding_model`. Reemplazar una fuente
(`actualizar_fuente`) cambia todas sus filas en una sola transacción, así que nunca
queda a medias.

**Buscar** (`RagService.retrieve`). La pregunta se convierte en un vector con el mismo
modelo, con el prefijo `query:`. Luego se buscan los fragmentos más cercanos por coseno
en pgvector, filtrando por `collection`, por `embedding_model` y por vector no nulo. Los
fragmentos que aún no tienen vector no salen: esperan a recalcularse. Se descartan los
que quedan por debajo de `RETRIEVAL_MIN_SCORE`. No hay índice vectorial: cada búsqueda
recorre la tabla de la colección.

## Lo que no entró y por qué

- **Búsqueda por palabras (híbrida).** Los embeddings no distinguen un código de sitio
  o una fórmula química de palabras parecidas. Combinarlos con la búsqueda de texto de
  PostgreSQL resolvería eso, pero cambia cómo se elige el resultado y necesita su propia
  medición. Queda como cambio aparte.
- **Índice vectorial.** No se agregó: la búsqueda recorre la tabla completa y, con el
  volumen actual, no se midió que tarde lo suficiente para justificarlo. Un índice pide
  elegir parámetros y reconstruirse cada vez que cambia el modelo, así que se deja para
  cuando una medición lo pida.
- **Otro modelo de embeddings.** La única medida de modelos es la de «La medición», arriba:
  `all-MiniLM-L6-v2` contra `multilingual-e5-base`, con el diccionario de campo en español. No
  se midió ningún otro modelo. Cambiar de modelo recalcula todos los vectores, así que no se hace sin una
  medición que lo justifique.

## Consecuencias que conviene conocer

- **El primer arranque tras el cambio hace trabajo extra**: recalcular los
  vectores de todo el contenido, en segundo plano. Tarda unos minutos. Mientras tanto
  el servicio ya atiende, y la búsqueda omite los fragmentos sin vector. El arranque
  deja en el registro cuántos se recalcularon (`[schema]`).
- **La columna queda sin `NOT NULL`** después de migrar, porque las filas
  existentes pasan un momento sin vector. Es necesario para el diseño.
- **El modelo multilingüe pesa más de 1 GB**, frente a los 90 MB del actual, y
  hoy se descarga en cada despliegue porque no hay volumen de caché. Conviene
  añadir ese volumen antes de fusionar esto.
- **No existe índice vectorial** sobre la columna `embedding`, ni antes ni
  después de este cambio, así que las búsquedas recorren la tabla completa.
  Con el volumen actual no se nota; queda anotado aparte.

## Verificación

Probado en un entorno aislado, con su propia base, en los dos sentidos: de 384
a 768 y de vuelta. En ambos casos el contenido se conserva y los vectores se
recalculan solos al arrancar.

## Fuera de alcance

La búsqueda híbrida. Los embeddings no distinguen términos exactos como códigos
de sitio o fórmulas químicas; combinarlos con la búsqueda de texto de
PostgreSQL cubriría ese punto ciego, pero es un cambio aparte.
