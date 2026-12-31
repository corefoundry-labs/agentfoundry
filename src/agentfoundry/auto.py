"""Bounded manifest inspection and deterministic bilingual task classification."""
import hashlib
import json
import os
import re
import stat
import unicodedata
from pathlib import Path

from .filesystem import linklike, read_regular, safe_path

MANIFESTS = {
    "package.json": ("JavaScript",), "tsconfig.json": ("TypeScript",),
    "angular.json": ("Angular",), "vue.config.js": ("Vue",),
    "pyproject.toml": ("Python",), "requirements.txt": ("Python",),
    "environment.yml": ("Python",), "uv.lock": ("Python",),
    "Cargo.toml": ("Rust",), "tauri.conf.json": ("Tauri",), "tauri.conf.json5": ("Tauri",),
    "pnpm-workspace.yaml": ("JavaScript",), "nx.json": ("JavaScript",),
    "global.json": (".NET",), "Directory.Build.props": (".NET",),
    "playwright.config.ts": ("Playwright",), "playwright.config.js": ("Playwright",),
    "playwright.config.mts": ("Playwright",), "remotion.config.ts": ("Remotion",),
    "remotion.config.js": ("Remotion",), ".gitlab-ci.yml": ("CI/CD",),
    "azure-pipelines.yml": ("CI/CD",), "Jenkinsfile": ("CI/CD",),
}
PROJECT_SUFFIXES = {".csproj", ".fsproj", ".vbproj", ".sln", ".slnx"}
WORKSPACES = ("apps", "packages", "services", "libs", "src-tauri")
MARKERS = {
    "package.json": {
        "Angular": r'"@angular/core"', "React": r'"(?:react|react-dom)"', "Vue": r'"vue"',
        "TypeScript": r'"typescript"', "Tauri": r'"@tauri-apps/[^"]+"',
        "Playwright": r'"(?:@playwright/test|playwright)"', "Remotion": r'"(?:remotion|@remotion/[^"]+)"',
        "CoreFoundry": r'"@corefoundry-labs/[^"]+"',
    },
    "python": {
        "Machine Learning": r'\b(?:torch|torchvision|tensorflow|scikit-learn|jax|ultralytics|transformers|keras)\b',
        "Playwright": r'\bplaywright\b',
        "CoreFoundry": r'\b(?:corefoundry|forge-ui)\b',
    },
}
MAX_MANIFEST = 256 * 1024


def _names(path: Path, limit: int) -> list[str]:
    try:
        safe_path(path)
        with os.scandir(path) as entries:
            names = []
            for entry in entries:
                if len(names) == limit:
                    return []  # Avoid an order-dependent sample of large directories.
                names.append(entry.name)
            return sorted(names)
    except (OSError, ValueError):
        return []


def _manifests(folder: Path) -> dict[Path, tuple[str, ...]]:
    files = {folder / name: tags for name, tags in MANIFESTS.items()}
    files.update({folder / name: (".NET",) for name in _names(folder, 256)
                  if Path(name).suffix.casefold() in PROJECT_SUFFIXES})
    files.update({folder / ".github" / "workflows" / name: ("CI/CD",)
                  for name in _names(folder / ".github" / "workflows", 64)
                  if Path(name).suffix.lower() in {".yml", ".yaml"}})
    found = {}
    for path, tags in files.items():
        try:
            info = path.lstat()
            if stat.S_ISREG(info.st_mode) and not linklike(info) and info.st_nlink == 1:
                safe_path(path)
                found[path] = tags
        except (OSError, ValueError):
            continue
    return found


def detect(cwd: Path, cache=None) -> tuple[Path | None, list[str]]:
    safe_path(cwd)
    layers = {}
    root = None
    for folder in (cwd, *cwd.parents[:11]):
        if folder == Path.home() or folder == folder.parent:
            break
        manifests = _manifests(folder)
        if manifests:
            layers.update(manifests)
            root = folder
        for marker in (folder / ".git", folder / ".agentfoundry" / "project.json"):
            try:
                safe_path(marker)
            except (OSError, ValueError):
                continue
            root = folder
            break
        else:
            continue
        break
    if root is None:
        return None, []
    for name in WORKSPACES:
        base = root / name
        if name == "src-tauri":
            layers.update(_manifests(base))
        else:
            for child in _names(base, 16):
                layers.update(_manifests(base / child))
    stats = [(path, path.lstat()) for path in sorted(layers)]
    key = hashlib.sha256(os.fsencode(cwd)).hexdigest()
    signature = hashlib.sha256(repr([(str(p), s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_ino)
                                    for p, s in stats]).encode()).hexdigest()
    if cache is not None:
        cache.execute("CREATE TABLE IF NOT EXISTS runtime_project_cache "
                      "(cwd TEXT PRIMARY KEY, signature TEXT NOT NULL, stacks TEXT NOT NULL)")
        row = cache.execute("SELECT stacks FROM runtime_project_cache WHERE cwd=? AND signature=?",
                            (key, signature)).fetchone()
        if row is not None:
            return root, json.loads(row[0])
    stacks = {tag for tags in layers.values() for tag in tags}
    for path, info in stats:
        markers = MARKERS.get(path.name)
        if path.name in {"pyproject.toml", "requirements.txt", "environment.yml"}:
            markers = MARKERS["python"]
        if markers and info.st_size <= MAX_MANIFEST:
            try:
                text = read_regular(path).decode("utf-8-sig")
            except (OSError, ValueError):
                continue
            stacks.update(tag for tag, pattern in markers.items() if re.search(pattern, text, re.I))
    result = sorted(stacks)
    if cache is not None:
        cache.execute("INSERT OR REPLACE INTO runtime_project_cache VALUES (?, ?, ?)",
                      (key, signature, json.dumps(result)))
    return root, result


def normalize(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def _signal(text: str, pattern: str) -> bool:
    for clause in re.split(r"[.!?;,\n]|\b(?:but|pero|instead|sino)\b", text):
        for found in re.finditer(pattern, clause):
            previous = clause[:found.start()]
            if not re.search(r"\b(?:no|not|never|sin|without|avoid|evita|don't|do not)\b(?:\W+\w+){0,4}\W*$", previous):
                return True
    return False


def classify(prompt: str, *, adaptive_operations: bool = False) -> dict:
    text = normalize(prompt[:24000])
    def has(pattern: str) -> bool:
        return _signal(text, r"\b(?:" + pattern + r")\b")

    high = len(prompt) > 24000 or has(
        r"production|produccion|credentials?|credenciales|secrets?|secretos|security|seguridad"
        r"|permissions?|permisos|migrations?|migracion(?:es)?|irreversible|drop table"
        r"|(?:delete|remove|wipe|borr\w*|elimina\w*) (?:the |la |el )?(?:database|base de datos|user data|datos)"
    )
    technical = has(r"codigo|code|repo(?:sitory|sitorio)?|router|api|diff|frontend|backend|software|pipeline|tests?|pruebas|bug|stack|compila\w*|scripts?|configura\w*|database|base de datos|readme|git|componentes?|components?")
    scientific = has(r"investigacion cientifica|scientific research|resultados cientificos")
    audiovisual = has(r"documental(?:es)?|documentar(?:y|ies)|audio|musica|music|video|remotion|audiovisual")
    trivial = has(r"typo|errata|ortografia|spelling") and not high
    rules = (
        ("audit", "audit", r"audit|auditoria|audita"),
        ("review", "code review", r"code review|review (?:this |the )?(?:code|diff|pr)|revisa\w*.{0,30}(?:codigo|diff|router|pr)|revision de codigo"),
        ("simplify", "simplification", r"simplif\w*"),
        ("design", "UI/UX", r"disena\w*|diseno (?:ui|ux|visual|de interfaz)|(?:ui|ux) design|design (?:the |a |an )?(?:ui|ux|interface|screen|dashboard)"),
        ("bug", "debugging", r"debug\w*|depura\w*|bug|regresion|traceback|corrige\w*.{0,24}(?:fallo|error|bug)|fix (?:the |this |a )?(?:bug|error|failure)"),
        ("code", "refactoring", r"refactor\w*"),
        ("code", "testing", r"tests?|pruebas|coverage|cobertura"),
        ("code", "frontend implementation", r"frontend|ui implementation|implement\w*.{0,24}(?:interfaz|dashboard|interface)"),
        ("code", "feature development", r"implement\w*|develop\w*|desarrolla\w*|agrega\w*|add|build|crea\w*"),
        ("general", "documentation", r"documentation|documentacion|readme|documenta"),
        ("code", "security", r"security|seguridad|hardening|endurecimiento"),
    )
    if (scientific or audiovisual) and not technical and not high:
        intent = "scientific research" if scientific else "audiovisual production"
        return dict(task=None, intent=intent, complexity="low", risk="low", trivial=False)
    if has(r"^(?:hola|hello|hi|gracias|thanks)$"):
        return dict(task=None, intent="outside engineering", complexity="low", risk="low", trivial=False)
    task, intent = next(((task, intent) for task, intent, pattern in rules if has(pattern)),
                        ("general", "engineering" if technical else "ambiguous"))
    if trivial and task in {"general", "bug"} and not has(r"multi\w*|architecture|arquitectura|refactor\w*|migration|migracion|production|produccion"):
        return dict(task="general", intent="minor edit", complexity="low", risk="low", trivial=True)
    complexity = "high" if has(r"architecture|arquitectura|monorepo|multi(?:ple|ples)|end.to.end|cross.service") else "medium"
    risk = "high" if high else "medium" if intent == "ambiguous" else "low"
    # These operation labels are for model selection. Preserve the existing task
    # and verification inputs used by Skill Router.
    def requests(pattern: str) -> bool:
        return _signal(text, r"(?:^|\b(?:and|then|y|luego)\b)\s*"
                       r"(?:(?:please|por favor|can you|could you|puedes)\s+)?(?:" + pattern + r")\b")

    operation = None
    if adaptive_operations and not high:
        architecture = has(r"architectur(?:e|al)|arquitectur(?:a|al)")
        reading = has(
            r"explore|explora\w*|inventory|inventaria\w*|map|mapea\w*|inspect|inspecciona\w*"
            r"|read|lee|leer|extract\w*|extrae\w*|list|lista\w*|summari[sz]e|resume\w*"
            r"|describe\w*|locate|localiza\w*|identify|identifica\w*"
        )
        if re.fullmatch(r"\s*(?:git (?:status|diff(?: --check)?)|agentfoundry rtk (?:status|diff|check))\s*[.!]?\s*", text):
            operation = "mechanical check"
        elif architecture and requests(r"implement|implementa\w*|build|develop|desarrolla\w*"):
            operation = "architectural implementation"
        elif architecture and requests(r"design|redesign|disena\w*|redisena\w*|propose|propon\w*"):
            operation = "architectural design"
        elif architecture and (requests(r"review|revisa\w*") or (
            requests(r"compare|evaluate|reason|assess|compara\w*|evalua\w*|razona\w*")
            and has(r"trade[ -]?offs?|compromisos|alternatives?|alternativas?|failure modes|modos de fallo")
        )):
            operation = "architectural reasoning"
        elif (task == "general" and (architecture or reading)
              or architecture and requests(r"read|lee|leer|extract|extrae\w*")):
            broad = has(
                r"monorepo|end.to.end|cross.service"
                r"|(?:entire|whole|full) (?:repository|repo|codebase)"
                r"|todo el (?:repositorio|repo)|multiple (?:modules|packages|services|components)"
                r"|multiples (?:modulos|paquetes|servicios|componentes)"
            )
            operation = "exploration" if broad else "bounded read"
        elif task in {"code", "bug"} and risk == "low" and has(
            r"self.contained|independent|isolated|autoconteni\w*|independiente|aislad\w*"
        ):
            operation = "implementation slice" if intent in {"feature development", "frontend implementation"} else "bounded work"
    result = dict(task=task, intent=intent, complexity=complexity, risk=risk, trivial=False)
    if operation:
        result["operation"] = operation
    if risk == "low" and intent in {"feature development", "debugging", "refactoring", "testing"}:
        result["engineering_efficiency"] = not (scientific or audiovisual or has(
            r"scientific|cienti\w*|research|investigacion|bioinformatics|bioinformatica|genomics|genomica|rna-seq"
            r"|figma|front[ -]?end|ui|ux|design|diseno|disena\w*|interfaz|interface (?:copy|layout)"
            r"|accessibility|accesibilidad|a11y|videos?|footage|motion graphics|animations?|animacion|films?|cinematografia"
            r"|docs?|documentation|documentacion|readme|runbooks?|risk|riesgos?"
        ))
    # Only accept an explicit scope constraint, never a filename or a single-file format.
    if result.get("engineering_efficiency") and intent == "feature development" and complexity != "high":
        if re.search(r"\b(?:in one file only|in a single file only|solo en un archivo|en un solo archivo)"
                     r"[.!\s]*$", text) and not re.search(
            r"\b(?:not|no|never|avoid|without|sin|evita|other files|otros archivos|varios|several|files)\b", text
        ):
            result["single_file"] = True
    focus = None
    if task in {"code", "audit", "review", "general"} and has(
        r"insecure defaults?|unsafe defaults?|valores? (?:por defecto |predeterminados? )inseguros?"
    ):
        focus = "insecure-defaults"
    elif task in {"code", "audit", "review", "general"} and has(
        r"footguns?|sharp edges|misuse.resistan\w*|api misuse|mal uso de (?:la )?api"
    ):
        focus = "sharp-edges"
    elif task == "bug" and result.get("engineering_efficiency") and has(
        r"recurring|recurrente\w*|same root cause|misma causa raiz|related variants|variantes relacionadas"
    ):
        focus = "variant-analysis"
    elif task == "code" and has(
        r"invariants?|invariantes?|property.based test\w*|pruebas? de propiedades|critical logic|logica critica"
    ):
        focus = "property-based-testing"
    if focus:
        result["skill_focus"] = focus
    if focus in {"insecure-defaults", "sharp-edges"}:
        result["risk"] = "high"
        result.pop("operation", None)
    return result
