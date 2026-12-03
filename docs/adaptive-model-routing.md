# FEAT-AMR-001 · Piloto local de Adaptive Model Routing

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
quieres que AgentFoundry retire el archivo. Las trazas del piloto se conservan al apagar
la feature, y el archivo SQLite de bloqueo puede quedar vacío.

## Compatibilidad y permisos

| Superficie | Evidencia local sin cuota | Pendiente en piloto |
| --- | --- | --- |
| Codex CLI `0.173.0-alpha.4.1` | Flags de cliente, catálogo incluido, Luna y Sol en caché, Sol declarado, eventos de inicio y fin del hijo en el esquema instalado, TOML y plan de instalación sin escrituras | Carga del agente en un turno y ejecución real |
| Extensión Codex de VS Code `26.1123.101703` | Descubrimiento del ejecutable registrado con resolución de PATH anulada, incluso con otro binario Codex en PATH | Trust, visibilidad del rol, ejecución y eventos en la UI |
| Claude Code CLI `2.1.335` | Ayuda y versión, Sonnet declarado, cinco definiciones reconocidas por la inicialización aislada de stream-json | Disponibilidad de cuenta, ejecución y eventos de subagente |
| Extensión Claude Code de VS Code `2.1.334` | Extensión listada localmente | Carga, ejecución y eventos en la UI |
| Proveedor personalizado, flags incompatibles o modelo desconocido | Se omite la delegación ante evidencia local insuficiente o configuración incompatible detectada | Confirmar el cliente y la configuración efectivos |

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

## Activación y rollback en Windows

Ejecuta desde la rama de desarrollo. Usa un proyecto de prueba local con Git y sustituye
`codex` por `claude` para probar ese cliente. El launcher de la rama vive en su entorno
virtual, independiente de la instalación global. Los comandos que escriben requieren
el plan previo y confirmación explícita.

```powershell
uv sync --locked
$af = (Resolve-Path .\.venv\Scripts\agentfoundry.exe).Path
$project = 'C:\Dev\amr-pilot'
$client = 'codex'
$feature = 'adaptive-model-routing'
& $af feature status $feature --agent $client --project $project
$probe = & $af feature probe $feature --agent $client --project $project | ConvertFrom-Json
$probe
$previousLauncher = $probe.runtime_hooks.launcher

& $af feature enable $feature --mode SHADOW --agent $client --project $project --dry-run
& $af feature enable $feature --mode SHADOW --agent $client --project $project --apply --yes
& $af explain 'Review this code diff' --agent $client --project $project

# Point the client AUTO hooks at the pilot build and opt into child telemetry.
& $af enable --agent $client --adaptive-events --dry-run
& $af enable --agent $client --adaptive-events --apply --yes
& $af feature enable $feature --mode NATIVE --agent $client --project $project --dry-run
& $af feature enable $feature --mode NATIVE --agent $client --project $project --apply --yes
```

Si el probe inicial indica que ya había eventos adaptativos configurados, conserva esa
configuración inicial y el launcher de ese piloto. Revisa la ruta antes de aprobar el
hook de Codex en `/hooks`. Abre una sesión nueva para cargar las definiciones. Para un
proyecto con opt-out, el plan de activación se rechaza. Mantén ese opt-out salvo que
quieras reactivar las recomendaciones para ese proyecto.

Rollback para un cliente que empezó con AUTO básico o desactivado.

```powershell
& $af feature disable $feature --agent $client --project $project --dry-run
& $af feature disable $feature --agent $client --project $project --apply --yes
& $af disable --agent $client --adaptive-events --dry-run
& $af disable --agent $client --adaptive-events --apply --yes
if ($previousLauncher) {
    & $previousLauncher enable --agent $client --dry-run
    & $previousLauncher enable --agent $client --apply --yes
} else {
    & $af disable --agent $client --dry-run
    & $af disable --agent $client --apply --yes
}
& $af feature status $feature --agent $client --project $project
```

Si empezaste con eventos adaptativos activos, conserva esos eventos y restaura su
launcher con `enable --agent $client --adaptive-events` desde el build anterior.
En Codex, vuelve a revisar la confianza cuando cambie el comando efectivo del hook.
El rollback devuelve el proyecto a OFF. Reinicia las sesiones que ya hubieran cargado
las definiciones. Para conservar el registro del proyecto y retirar solo los agentes,
cambia de NATIVE a SHADOW.

## Telemetría y experimento acotado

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

Si ambas listas salen vacías en VS Code, consulta el transcript y los logs
locales de la prueba existente. La metadata del hijo, su contexto de turno y
`task_complete` permiten verificar la delegación, el modelo y la finalización
fuera de SQLite. `/hooks` y `hooks/list` muestran el estado de configuración y
confianza al consultarlos. Busca notificaciones `hook/completed` para comprobar
el estado de ejecución y filas de la sesión para comprobar la persistencia.
Esta versión de Codex no conserva esas notificaciones en el rollout.
El adaptador omite el registro ante errores de IO o SQLite para que el turno
pueda continuar. Conserva la evidencia del transcript por separado de las
recomendaciones de AgentFoundry y de los eventos registrados por los hooks.

Prepara un repositorio descartable con un solo archivo pequeño y un diff que
contenga un defecto concreto, por ejemplo un caso límite de una función pura.
Fija el mismo commit, diff, modelo y esfuerzo del padre, permisos, versión de
cliente y límite de tiempo en ambos brazos. Usa sesiones nuevas y mantén
activados los mismos hooks. Para cada proveedor ejecuta una vez por brazo con
autorización explícita de cuota y registra el orden. Presupuesto del experimento,
cuatro turnos padre y como máximo un subagente por turno NATIVE.

1. En OFF, envía `Review this code diff for regressions. Read src/example.py and the local diff. Report findings with file and line references. Keep the workspace read-only. Complete the requested verification within the read-only scope.`
2. Activa NATIVE para el mismo cliente y repite el prompt en una sesión nueva con el mismo estado inicial.
3. En ambas sesiones guarda el resultado de verificación, si se encontró el defecto,
   el tiempo y los tokens observados del padre. En NATIVE registra además aparición
   de la recomendación, agente, identificador del hijo, modelo y métricas observadas.
   Usa `telemetry summary --by session --json` y `telemetry adaptive --agent $client`.
   Registra por separado las cifras del padre y el hijo.
4. Si el padre sigue la recomendación, valida el vínculo observado entre sesiones y
   comprueba que se usó un agente del cliente activo. Si declina, registra el turno
   como directo. Mantén las mediciones como observaciones de un piloto individual.

### Codex en VS Code

1. Abre el proyecto de prueba como carpeta de VS Code. Ejecuta el probe de Codex
   y comprueba ruta, versión y launcher del piloto. En el cliente revisa `/hooks`
   y aprueba solo los comandos AgentFoundry previstos por el plan.
2. Abre una conversación nueva, selecciona los permisos de solo lectura y verifica
   por la configuración efectiva que no hay MCP con escritura. Selecciona el modelo
   padre disponible y registra el esfuerzo antes de iniciar los brazos del experimento.
3. Ejecuta el brazo OFF y luego abre otra conversación para el brazo NATIVE. Comprueba
   que el subagente que aparece en la UI, si se invoca, es `agentfoundry-amr-reviewer`.
   Corrobora las observaciones locales y registra cualquier discrepancia entre el
   ejecutable descubierto y el comportamiento de la extensión.
4. Aplica el rollback, reinicia la conversación y comprueba el estado OFF. Si falta
   evidencia del modelo, de los eventos o de la política efectiva, registra ese dato
   como desconocido para esa superficie.
