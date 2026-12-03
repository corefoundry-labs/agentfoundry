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

El modo persiste por proyecto y cliente en el directorio de estado local de AgentFoundry.
OFF es el valor inicial. SHADOW registra la decisión mediante AUTO y conserva la
orientación habitual del hook. NATIVE puede añadir una única recomendación de delegación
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

Las definiciones se generan como `agentfoundry-amr-*` en `.codex/agents` o
`.claude/agents` dentro del proyecto. La escritura controla colisiones y mantiene un
registro de transición que permite recuperar una operación interrumpida. Si el usuario
modifica un archivo administrado, el comando señala el conflicto para que revise el
archivo antes de reintentar. Elimina o restaura tus ediciones de forma explícita si
quieres que AgentFoundry retire el archivo. La telemetría se conserva al apagar la funcionalidad.

## Uso en VS Code

Con los hooks de AUTO habilitados, abre el proyecto normalmente y envía tu tarea.
AUTO selecciona las skills aplicables y disponibles al recibir el prompt. Si AMR
está en NATIVE para ese cliente y proyecto, puede recomendar un subagente con un
modelo adecuado. El cliente aplica sus permisos y decide si lo invoca.

AMR es experimental y está en OFF por defecto. Para habilitarlo una vez en un
proyecto, desde su raíz y con el mismo launcher que usa el hook:

```powershell
agentfoundry feature enable adaptive-model-routing --agent claude --project . --mode NATIVE --apply --yes
```

Usa `--agent codex` para Codex. Para volver a OFF en ese proyecto, usa
`feature disable adaptive-model-routing --agent CLIENT --project . --apply --yes`.
Los hooks de AUTO siguen activos.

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
