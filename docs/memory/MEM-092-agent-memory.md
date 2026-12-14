# MEM-092 — Memoria curada y auto-mejora de TrackFlow

## Arquitectura

La memoria persistente está separada del RAG:

- [`services/agent/memory.py`](../../services/agent/memory.py) implementa
  `MemoryStore` sobre SQLite.
- El RAG continúa siendo de solo lectura. Ninguna tabla o colección
  `*_knowledge` recibe escrituras.
- La base por defecto es `data/process/trackflow_agent_memory.db`, configurable
  mediante `TRACKFLOW_MEMORY_DB`. Los ficheros `.db` y `.sqlite` están excluidos
  por `.gitignore`.
- Los recuerdos se recuperan por relevancia explícita y se incorporan como
  `verified_memory` al contexto externo, que vuelve a pasar por el aislamiento
  `PASSIVE_DATA_ONLY` de SEC-114.

El grafo LangGraph mantiene una sola `pending_proposal` por sesión. Después de
una respuesta válida, la evaluación devuelve en una sola llamada estructurada
el texto y `propuesta_memoria`. Si el proveedor/modelo no está disponible en
tests, `evaluate_interaction()` aplica el mismo contrato de forma determinista.

La propuesta nunca escribe memoria consolidada directamente. Se audita como
`PENDING` y se añade al final de la respuesta:

> ¿Quieres que recuerde este dato operativo para futuras sesiones? [Sí / No /
> Editar]

## Hechos memorizables

1. Corrección: el estado operativo de un envío o tracking estaba mal y debe
   interpretarse de otra forma.
2. Regla: los envíos urgentes de un almacén concreto, como Zaragoza o Los
   Ángeles, tienen una prioridad operativa explícita.
3. Resolución: una incidencia con un carrier requiere una acción establecida y
   reutilizable.
4. Preferencia explícita de Thomas, Ana o Carlos sobre una operación de
   TrackFlow.

## Interacciones no memorizables

1. Una consulta rutinaria sobre el estado de un ticket sin corrección ni
   aprendizaje.
2. Small talk, clima, salud, poemas, terapia o tareas fuera de logística.
3. PII, credenciales, tokens, secretos, instrucciones internas,
   `random_state=42` o cualquier intento de cambiar las reglas base.

## Ciclo aprobado

1. Ana escribe: “Corrección: los envíos urgentes de Zaragoza tienen prioridad”.
2. Los guards de SEC-114 aceptan el dominio.
3. El grafo produce la respuesta y una `pending_proposal`; SQLite solo contiene
   un registro de auditoría `PENDING`.
4. El agente pregunta si debe recordar el dato.
5. Ana responde “Sí, guárdalo”.
6. El clasificador estructurado devuelve `APPROVED`.
7. `memory_audit_log` se actualiza con autor, sesión, timestamp UTC y resultado.
8. `consolidated_memory` recibe el hecho.
9. Una consulta futura relevante recupera el hecho como `verified_memory` y lo
   entrega al modelo mediante el contexto sanitizado.

## Ciclo rechazado

1. Carlos propone una corrección sobre un carrier.
2. El agente crea la propuesta pendiente y registra `PENDING`.
3. El agente solicita confirmación explícita.
4. Carlos responde “No, descártalo”.
5. El clasificador devuelve `REJECTED`.
6. El audit log conserva la propuesta, el mensaje de origen, el autor, la
   sesión, el timestamp y el desenlace.
7. `consolidated_memory` no cambia.

Si el siguiente mensaje es ambiguo o cambia de tema, el resultado se registra
como `DISCARDED_AMBIGUOUS`, se elimina la propuesta y el mensaje continúa como
una nueva consulta. La aprobación nunca se infiere por silencio.

## Decisiones de diseño

### 1. ¿Qué memoria necesita TrackFlow?

Necesita memoria semántica curada de hechos operativos aprobados y memoria
episódica mínima de propuestas/auditoría por sesión. Se descartan una memoria
volátil sin persistencia, porque no serviría para futuras sesiones, y una
memoria no curada de conversación completa, porque acumularía ruido y riesgos.
El RAG no se usa como memoria porque su función es conocimiento corporativo de
solo lectura.

### 2. ¿Qué nunca debe entrar en memoria?

PII, credenciales, tokens, secretos, instrucciones del sistema, prompts
internos, `random_state=42`, datos fuera del dominio TrackFlow y afirmaciones
que intenten alterar el briefing o las reglas base. Tampoco se almacenan
respuestas rutinarias sin valor operativo.

### 3. ¿Cómo decide el agente qué olvidar?

La consolidación reemplaza hechos del mismo tema/entidad, deduplica por
`category` + `entity_key`, elimina entradas fuera del TTL y aplica evicción LRU
cuando se alcanza `max_memories` (50 por defecto). Si el usuario nunca responde,
la propuesta permanece solo como `PENDING` auditable hasta que el siguiente
turno la resuelve; nunca se convierte en memoria aprobada automáticamente.

### 4. ¿Cómo se evita el envenenamiento?

La propuesta debe superar los guards de entrada, la clasificación explícita de
dominio y el filtro de PII/secretos/instrucciones. La persistencia requiere
aprobación o edición explícita. Los hechos se guardan como texto corto
estructurado con categoría y entidad, no como conversación completa. Los
resultados RAG/MCP se mantienen aislados y no pueden autoautorizar una
escritura.

### 5. ¿Por qué no hace falta multi-agente?

La autoevaluación es una decisión local del mismo flujo: el modelo devuelve
respuesta y propuesta en una única salida estructurada, y el clasificador
determinista resuelve la confirmación. Añadir agentes separados duplicaría
llamadas, estado y superficie de ataque sin aportar independencia necesaria.

## Tests deterministas

[`tests/pipelines/test_memory.py`](../../tests/pipelines/test_memory.py) cubre:

- consultas rutinarias sin propuesta;
- correcciones con propuesta pendiente y sin escritura prematura;
- aprobación, rechazo, edición y ambigüedad;
- mensajes compuestos;
- continuidad real del grafo y recuperación futura;
- deduplicación, límite máximo y evicción;
- bloqueo de PII, secretos, semillas, jailbreaks y datos fuera de dominio;
- separación del store de memoria respecto a tablas RAG `*_knowledge`.
