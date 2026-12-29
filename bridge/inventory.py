"""Read local configuration and exact-chat metadata. Never start a harness or an MCP."""

import json
import re
import sqlite3
import tomllib
from urllib.parse import urlparse

import yaml

from .project import database, freehand_info

SERVER_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
LABEL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./ ()+-]{0,127}")


def label(value):
    return value if isinstance(value, str) and LABEL.fullmatch(value) else None


def mapping(value):
    return value if isinstance(value, dict) else {}


def settings(harness, root, checkout, cwd):
    """Only return server names and model selectors. Never serialize a config or parser error."""
    gaps = []
    servers = {}
    choices = {}
    default = provider = None

    def read(path, project=False):
        try:
            if project and not path.resolve().is_relative_to(checkout):
                raise ValueError()
            if not path.is_file():
                return {}
            parser = {".json": json.loads, ".yaml": yaml.safe_load, ".toml": tomllib.loads}[path.suffix]
            obj = parser(path.read_text())
            if not isinstance(obj, dict):
                raise TypeError()
            return obj
        except FileNotFoundError:
            return {}
        except (ValueError, TypeError, OSError, yaml.YAMLError, RuntimeError):
            gaps.append(f"{harness} could not read {path.name}")
            return {}

    def add(data):
        for name, config in mapping(data).items():
            if isinstance(name, str) and SERVER_NAME.fullmatch(name) and isinstance(config, dict):
                enabled = config.get("enabled", True) is True and config.get("disabled", False) is False
                servers[name.casefold()] = (name, enabled)

    def disable(data):
        if isinstance(data, list):
            for name in data:
                if isinstance(name, str) and SERVER_NAME.fullmatch(name):
                    servers[name.casefold()] = (name, False)

    if harness in ("codex", "custom"):
        configs = [read(root / "config.toml")]
        if harness == "codex":
            configs.append(read(checkout / ".codex/config.toml", True))
        for conf in configs:
            add(conf.get("mcp_servers"))
            default = conf.get("model", default)
            provider = conf.get("model_provider", provider)
        if harness == "custom" and label(default) and label(provider):
            choices[provider, default] = "unknown"
    elif harness == "claude":
        conf = read(root.parent / ".claude.json" if root.name == ".claude" else root / ".claude.json")
        add(conf.get("mcpServers"))
        add(read(checkout / ".mcp.json", True).get("mcpServers"))
        for path in dict.fromkeys((checkout, cwd)):
            local = mapping(mapping(conf.get("projects")).get(str(path)))
            add(local.get("mcpServers"))
            disable(local.get("disabledMcpServers"))
        for file in ("settings.json", "settings.local.json"):
            for directory in (root, checkout / ".claude"):
                options = read(directory / file, directory != root)
                default = options.get("model", default)
                disable(options.get("disabledMcpjsonServers"))
    elif harness == "freehand":
        conf = read(root / "config.json")
        add(conf.get("mcp_servers"))
        default = conf.get("model")
        provider = conf.get("provider", "openai-responses")
        if label(default) and label(provider):
            choices[provider, default] = "unknown"
    elif harness == "agy":
        default = read(root / "settings.json").get("model")
        add(read(root.parent / "config/mcp_config.json").get("mcpServers"))
    else:
        conf = read(root / "config.yaml")
        add(conf.get("mcp_servers"))
        selection = conf.get("model")
        provider = mapping(selection).get("provider")
        default = selection if isinstance(selection, str) else mapping(selection).get("default")
        for name, spec in mapping(conf.get("providers")).items():
            if not label(name) or not isinstance(spec, dict):
                continue
            try:
                endpoint = urlparse(str(spec.get("api", "")))
                local = endpoint.scheme in ("http", "https") and endpoint.hostname in (
                    "127.0.0.1",
                    "::1",
                    "localhost",
                )
            except ValueError:
                local = False
            for model in mapping(spec.get("models")):
                if label(model):
                    choices[name, model] = "local" if local else "unknown"
        if label(provider) and label(default):
            choices.setdefault((provider, default), "api" if provider.endswith("-api") else "unknown")

    return {
        "default": label(default),
        "provider": label(provider),
        "choices": choices,
        "configured": sorted(n for n, on in servers.values() if on),
        "disabled": sorted(n for n, on in servers.values() if not on),
        "gaps": gaps,
    }


def native(root, hit):
    """Call only after an exact native identity and project match."""
    harness = hit["harness"]
    if harness == "freehand":
        try:
            _, cfg = freehand_info(root / "sessions" / hit["chat_id"])
            return {
                k: v
                for k, v in (
                    ("model", cfg.get("model")),
                    ("provider", cfg.get("provider")),
                    ("effort", cfg.get("reasoning_effort")),
                )
                if label(v)
            }
        except (OSError, ValueError):
            return {}
    if harness == "claude":
        return {"model": hit["model"]} if hit.get("model") else {}
    if harness == "agy":
        return {}  # Conversation summaries have no model field.
    if harness in ("codex", "custom"):
        path, sql = (
            root / "state_5.sqlite",
            (
                "SELECT model,model_provider AS provider,reasoning_effort AS effort FROM threads "
                "WHERE id=? AND cwd=? AND archived=0"
            ),
        )
    else:
        path, sql = (
            root / "state.db",
            ("SELECT model,billing_provider AS provider FROM sessions WHERE id=? AND cwd=? AND archived=0"),
        )
    try:
        with database(path) as db:
            row = db.execute(sql, (hit["chat_id"], hit["cwd"])).fetchone()
            return {k: v for k, v in dict(row or {}).items() if label(v)}
    except (OSError, sqlite3.Error):
        return {}
