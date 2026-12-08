"""Model choices and local, non-inference evidence from native clients."""
import json
import os
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path

from . import native, runtime_config, telemetry
from .project import _read_optional

TIERS = ("ECONOMY", "STANDARD", "ADVANCED")
CAPABILITIES = ("read", "implement", "reason")
CLAUDE_ALIASES = ("haiku", "sonnet", "opus")
EFFORT = {
    "codex": ("minimal", "low", "medium", "high", "xhigh", "max", "ultra"),
    "claude": ("low", "medium", "high", "xhigh", "max"),
}
DEFAULTS = {
    "codex": (
        ("gpt-6-luna", "low", ("read",)),
        ("gpt-6.2-sol", "medium", CAPABILITIES),
        ("gpt-6.2-sol", "high", CAPABILITIES),
    ),
    "claude": (
        ("haiku", None, ("read",)),
        ("sonnet", None, CAPABILITIES),
        ("opus", None, CAPABILITIES),
    ),
}


def model_id(agent: str, value: object, *, aliases: bool = True) -> str | None:
    pattern = telemetry.CODEX_MODEL if agent == "codex" else telemetry.CLAUDE_MODEL
    if isinstance(value, str) and len(value) <= 80:
        if re.fullmatch(pattern, value) or aliases and agent == "claude" and value in CLAUDE_ALIASES:
            return value
    return None


def registry(agent: str, value=None) -> dict:
    if value is None:
        value = {tier: {"model": model, "effort": effort, "capabilities": list(capabilities)}
                 for tier, (model, effort, capabilities) in zip(TIERS, DEFAULTS[agent], strict=True)}
    if not isinstance(value, dict) or set(value) != set(TIERS):
        raise ValueError("Registry must define ECONOMY, STANDARD and ADVANCED")
    for tier, entry in value.items():
        if (not isinstance(entry, dict) or set(entry) != {"model", "effort", "capabilities"}
                or not model_id(agent, entry["model"])
                or entry["effort"] not in (None, *EFFORT[agent])
                or not isinstance(entry["capabilities"], list)
                or not entry["capabilities"]
                or any(cap not in CAPABILITIES for cap in entry["capabilities"])):
            raise ValueError(f"Invalid {agent} model entry for {tier}")
    return value


def _read(path: Path, decoder) -> dict:
    raw = _read_optional(path)
    if raw is None:
        return {}
    value = decoder(raw.decode("utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError("Expected a settings object")
    return value


def _catalog(data: object) -> dict:
    entries = telemetry.mapping(data).get("models")
    if not isinstance(entries, list):
        return {}
    models = {}
    for item in map(telemetry.mapping, entries):
        slug = model_id("codex", item.get("slug"))
        if slug and item.get("visibility") == "list":
            levels = item.get("supported_reasoning_levels")
            models[slug] = sorted({entry["effort"] for entry in map(telemetry.mapping, levels)
                                   if entry.get("effort") in EFFORT["codex"]}) if isinstance(levels, list) else []
    return models


def configured(home: Path, project: Path | None, agent: str, *, include_cache: bool = True) -> dict:
    """Read local declarations. A CLI override, org policy or UI can supersede them."""
    client = runtime_config.client_dir(home, agent)
    if agent == "codex":
        configs = [client / "config.toml"]
        if project is not None:
            configs.append(project / ".codex" / "config.toml")
        decoder = tomllib.loads
    else:
        configs = [client / "settings.json"]
        if project is not None:
            configs.extend((project / ".claude" / "settings.json", project / ".claude" / "settings.local.json"))
        decoder = json.loads
    models, provider, cache, blocked = {}, "default", {}, False
    if agent == "codex" and os.environ.get("OPENAI_BASE_URL"):
        provider = "custom"
    for path in configs:
        data = _read(path, decoder)
        if model := model_id(agent, data.get("model")):
            models[str(path)] = model
        if agent == "codex":
            selectors = [data, *telemetry.mapping(data.get("profiles")).values()]
            for selector in map(telemetry.mapping, selectors):
                if selector.get("model_provider", "openai") != "openai":
                    provider = "custom"
                flags = telemetry.mapping(selector.get("features"))
                settings = telemetry.mapping(selector.get("agents"))
                if settings.get("enabled") is False or (
                    flags.get("multi_agent") is False and flags.get("multi_agent_v2") is not True
                ):
                    blocked = True
        else:
            config_env = telemetry.mapping(data.get("env"))
            if any(config_env.get(key) or os.environ.get(key) for key in (
                "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
                "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_SUBAGENT_MODEL",
            )):
                provider = "custom"
            blocked |= data.get("disableAllHooks") is True
    if agent == "codex" and include_cache:
        cache = _catalog(_read(client / "models_cache.json", json.loads))
    elif agent == "claude" and (model := model_id(agent, os.environ.get("ANTHROPIC_MODEL"))):
        models["ANTHROPIC_MODEL"] = model
    return {"configured_models": models, "provider_configuration": provider,
            "disabled_in_settings": blocked, "cached_models": cache}


def probe(home: Path, project: Path | None, agent: str) -> dict:
    report = {"agent": agent, "executable": None, "executable_source": None, "version": None,
              "subagents": "unknown", "bundled_models": {}, "documented_aliases": [],
              "account_availability": "unknown", "execution": "unverified", "model_turn": False}
    try:
        report.update(configured(home, project, agent))
        executable, source = native.resolve_executable(agent)
        report.update(executable=executable, executable_source=source)
        if not executable:
            return report
        env = {key: value for key, value in os.environ.items() if key.lower() in native.BOOT_ENV}
        with tempfile.TemporaryDirectory(prefix="agentfoundry-amr-probe-") as directory:
            env.update(CODEX_HOME=directory, CLAUDE_CONFIG_DIR=directory,
                       DISABLE_AUTOUPDATER="1", DISABLE_TELEMETRY="1")

            def local(*args):
                return subprocess.run([executable, *args], cwd=directory, env=env,
                                      capture_output=True, encoding="utf-8", errors="replace",
                                      timeout=5, check=True).stdout

            version = local("--version")
            if match := re.search(r"\b\d+\.\d+\.\d+(?:-[\w.]+)?\b", version[:300]):
                report["version"] = match[0]
            if agent == "codex":
                flags = local("features", "list")
                if re.search(r"(?m)^multi_agent(?:_v2)?\s+\S.*\s+true\s*$", flags):
                    report["subagents"] = "client_support_detected"
                report["bundled_models"] = _catalog(json.loads(local("debug", "models", "--bundled")))
            elif "--agents" in local("--help"):
                report["subagents"] = "client_support_detected"
                report["documented_aliases"] = list(CLAUDE_ALIASES)
    except (OSError, ValueError, subprocess.SubprocessError, RecursionError):
        report["probe_error"] = "Could not complete the local capability probe"
    return report


def native_gate(home: Path, project: Path | None, agent: str, models: dict) -> None:
    info = probe(home, project, agent)
    if ("probe_error" in info or info["subagents"] != "client_support_detected"
            or info["provider_configuration"] != "default" or info["disabled_in_settings"]):
        raise ValueError("Native client capabilities or provider could not be confirmed. Run feature probe.")
    for entry in models.values():
        model, effort = entry["model"], entry["effort"]
        if agent == "codex":
            # A cache is evidence of a prior listing. It does not prove entitlement today.
            advertised = info["bundled_models"] | info["cached_models"]
            usable = model in advertised and (effort is None or effort in advertised[model])
        else:
            usable = model in info["documented_aliases"] or model in info["configured_models"].values()
        if not usable:
            raise ValueError(f"No local or documented client evidence for {model} at the configured effort")
