# Adaptive Model Routing experimental

## Arquitectura

AUTO clasifica el prompt y llama al Skill Router con su tarea, complejidad y riesgo.
Adaptive Model Routing reutiliza ese resultado y conserva las comprobaciones L0–L4.
Los comandos Git de inspección reconocidos usan herramientas locales. Las erratas y las
lecturas acotadas se resuelven directamente. La exploración que indica un alcance amplio
puede recomendar Reader y una revisión acotada puede recomendar Reviewer. El trabajo de
implementación independiente puede recomendar Worker o Builder. El diseño arquitectónico
complejo y la evaluación compleja de alternativas pueden recomendar Architect. La
implementación arquitectónica se recomienda como ejecución directa. El nivel de
verificación y las decisiones de riesgo alto conservan el piso de seguridad existente.

El modo global persiste por cliente en el directorio de estado local de AgentFoundry.
Cada proyecto hereda ese modo y el registro de modelos, salvo que tenga una
configuración explícita. OFF es el valor inicial. SHADOW registra la decisión
mediante AUTO y conserva la orientación habitual del hook. NATIVE puede añadir una única recomendación de delegación
al contexto del turno padre. El cliente y el modelo principal deciden si invocan al agente,
cuándo hacerlo y si el modelo está disponible. El hook ejecuta Python local y los probes
de capacidades se ejecutan por separado. Las sesiones sin identificadores estables
mantienen la orientación de AUTO. Los opt-outs de AUTO prevalecen.

El registro separa identificador de modelo, esfuerzo, capacidades y rol. Codex usa
`gpt-6-luna` para ECONOMY y `gpt-6.2-sol` con esfuerzo medio o alto para STANDARD o
ADVANCED. Claude usa los alias `haiku`, `sonnet` y `opus` respectivamente. Cambia las
tres entradas pasando un archivo JSON con la estructura de `registry` mostrada por
`feature status`. Cada entrada acepta `model`, `effort` y una lista `capabilities`
con valores `read`, `implement` y `reason`. Un modelo de Codex debe figurar en el
catálogo local incluido o cacheado con el esfuerzo solicitado para activar NATIVE.
Claude exige un alias nativo documentado o un identificador Claude declarado en su
configuración local. El catálogo incluido, la caché y las declaraciones locales
aportan evidencia distinta. El acceso actual de la cuenta se comprueba en el cliente.

Las definiciones globales `agentfoundry-amr-*` se guardan en el directorio
`agents` del cliente (`~/.codex/agents` o `~/.claude/agents`, con soporte para
`CODEX_HOME` y `CLAUDE_CONFIG_DIR`). Una excepción `NATIVE` conserva sus propias
definiciones en el proyecto. La escritura controla colisiones y mantiene un
registro de transición que permite recuperar una operación interrumpida. Si el usuario
modifica un archivo administrado, el comando señala el conflicto para que revise el
archivo antes de reintentar. Elimina o restaura tus ediciones de forma explícita si
quieres que AgentFoundry retire el archivo. La telemetría se conserva al apagar la funcionalidad.

## Activación y excepciones

Con los hooks de AUTO habilitados, configura AMR una vez para ambos clientes.
Usa el mismo `agentfoundry` que ejecutan los hooks:

```powershell
agentfoundry feature enable adaptive-model-routing --mode NATIVE --dry-run
agentfoundry feature enable adaptive-model-routing --mode NATIVE --apply --yes
agentfoundry feature status adaptive-model-routing
```

La configuración se aplica en proyectos existentes y nuevos. Abre una sesión
nueva para que el cliente cargue las definiciones. Usa `--agent codex` o
`--agent claude` para cambiar solo un cliente. Para inspeccionar un proyecto,
añade `--project PATH --agent CLIENT` a `feature status` y consulta `source`
y `effective_mode`.

Una configuración previa por proyecto sigue siendo una excepción. Usa
`feature disable adaptive-model-routing --agent CLIENT --project PATH --apply --yes`
para fijar `OFF` solo en ese proyecto. Añade `--inherit` para quitar la excepción
y recuperar la configuración global. `feature enable` con `--project PATH --agent CLIENT`
permite fijar el modo o registro de ese proyecto. Los opt-outs de AUTO se aplican
antes de AMR.

`feature disable adaptive-model-routing --apply --yes` retira las definiciones
globales administradas de ambos clientes. Las excepciones existentes y los hooks
de AUTO permanecen activos. El registro de métricas se conserva.

## Permisos

Reader, Reviewer y Architect de Claude reciben únicamente Read, Grep y Glob. Worker y
Builder reciben herramientas para trabajar en su alcance y quedan sujetos a los
permisos existentes. Ninguna definición Claude incluye Agent. Las definiciones de
lectura de Codex deshabilitan apps, plugins y solicitudes de ampliación de permisos
mediante los campos soportados del cliente. Codex conserva la capacidad de lectura
por shell dentro del sandbox del padre y puede heredar servidores MCP. Para trabajo
de lectura con Codex, selecciona un sandbox padre de solo lectura y comprueba que
las herramientas MCP heredadas carecen de acceso de escritura. La instrucción del rol
es una restricción de comportamiento. Los permisos efectivos los aplica el cliente.
El límite de una delegación y la ausencia de recursión son instrucciones para Codex.
AgentFoundry omite la recomendación en hooks identificados como invocados por hijos.

Referencias oficiales de configuración y eventos. [Subagentes de Codex](https://developers.openai.com/codex/subagents) · [Hooks de Codex](https://developers.openai.com/codex/hooks) · [Subagentes de Claude Code](https://code.claude.com/docs/en/sub-agents) · [Hooks de Claude Code](https://code.claude.com/docs/en/hooks)

## Telemetría

Para observar el inicio y fin de los subagentes, habilita los eventos
opcionales una vez con `agentfoundry enable --adaptive-events --dry-run` y luego
`agentfoundry enable --adaptive-events --apply --yes`. Revisa las nuevas entradas
en `/hooks` de Codex y abre una sesión nueva en ambos clientes.

`agentfoundry telemetry adaptive --agent codex` muestra recomendaciones por turno
y observaciones por subagente con claves pseudónimas. SubagentStart acredita la
invocación, SubagentStop acredita el término de una respuesta y el log del hijo
puede aportar modelo y tokens. La observación no implica que el resultado haya
pasado la verificación. Si falta un identificador de turno, queda vacío el vínculo
con la recomendación. Las sumas del hijo se muestran por separado del resumen
histórico. El registro usa campos permitidos y conserva la deduplicación de turnos
y subagentes. Una métrica sin evidencia queda vacía.

Claude Code puede enviar el resultado de un hijo en segundo plano a
`UserPromptSubmit` con un identificador de turno nuevo. Los avisos de finalización
con el formato `task-notification` conservan las comprobaciones normales de AUTO
y quedan fuera de las recomendaciones adaptativas. Para comparar una recomendación
con una invocación, usa la sesión y el turno que registra el hijo. Un turno sin
observación permanece sin evidencia de invocación.

En Codex `0.173.0-alpha.4.1`, `SubagentStart` y `SubagentStop` incluyen la
sesión raíz compartida y el identificador del turno del hijo. El vínculo con
el turno padre queda vacío porque el payload no lo identifica. Para extraer
métricas de un transcript bifurcado, AgentFoundry valida la cabecera del hijo
y toma los registros del turno que identifica el hook.
