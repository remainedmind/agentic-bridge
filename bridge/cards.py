"""Read-only capability discovery and short-lived, self-reported session evidence."""

import json
import threading
import time
from pathlib import Path

import yaml

from .inventory import SERVER_NAME, label, native, settings
from .project import HARNESSES, Catalog, belongs, location

PROFILES = Path(__file__).resolve().parents[1] / "capabilities/models.yaml"
INPUTS = ("text", "image", "audio", "video")
ROUTES = ("local", "signed-in", "api", "unknown")
TTL = 3600


def discover(cwd, **filters):
    """Local profiles and exact session metadata need no stream state or reports."""
    info = location(cwd)
    return Cards(Catalog()).query(info["project"], info["cwd"], **filters)


def load_profiles():
    # Small, owner-edited file. Re-read per query so edits never need a service restart.
    try:
        data = yaml.safe_load(PROFILES.read_text())
        aliases = {}
        for model, p in data["models"].items():
            if not label(model) or p["harness"] not in HARNESSES or not label(p["provider"]):
                raise ValueError()
            if not set(p["inputs"]) <= set(INPUTS) or not isinstance(p["strengths"], list):
                raise ValueError()
            if p["source"] not in data["sources"] or not p["limits"]:
                raise ValueError()
            for alias in (model, *p["aliases"]):
                if not label(alias) or alias.casefold() in aliases:
                    raise ValueError()
                aliases[alias.casefold()] = model
        if not aliases or not data["assessed"] or not data["assessment_source"]:
            raise ValueError()
        return data, aliases
    except (OSError, KeyError, TypeError, ValueError, AttributeError, yaml.YAMLError):
        raise ValueError(
            "Check capabilities/models.yaml for invalid profiles or duplicate aliases"
        ) from None


def names(items, media=False):
    if items is None:
        return []
    if not isinstance(items, list) or len(items) > 128:
        raise ValueError("Expected a list of up to 128 names")
    for item in items:
        if not isinstance(item, str) or not (item in INPUTS if media else SERVER_NAME.fullmatch(item)):
            raise ValueError("Use MCP server names or text, image, audio and video")
    return sorted(set(items))


def assess(card, mcps, inputs, wake):
    """Report concrete gaps without ranking models or authorizing a launch."""
    missing, blocked = [], []
    connection = card["connection"]
    if connection["state"] in ("finished", "ended", "unavailable"):
        blocked.append(connection["state"])
    elif connection["state"] == "paused":
        missing.append("stream paused")
    elif connection["state"] != "joined":
        missing.append("verify session")
    if not card["model"]:
        missing.append("model unknown")
    if wake and connection["wake"] not in ("codex_queue", "managed", "freehand_resume"):
        if connection["wake"] == "disabled":
            blocked.append("wake disabled")
        else:
            missing.append("verify wake or listener")
    tools = card["mcp"]
    for name in mcps:
        key = name.casefold()
        if key in map(str.casefold, tools["unavailable"]):
            blocked.append(f"{name} unavailable")
        elif key in map(str.casefold, tools["disabled"]):
            blocked.append(f"{name} disabled")
        elif key not in map(str.casefold, tools["confirmed"]):
            missing.append(f"check MCP {name}")
    for item in inputs:
        if item in card["unavailable_inputs"]:
            blocked.append(f"{item} unavailable")
        elif item not in card["confirmed_inputs"]:
            if item not in card["inputs"] and card["inputs_complete"]:
                blocked.append(f"no native {item} or confirmed tool access")
            else:
                missing.append(f"check {item} access")
    card["reasons"] = blocked + missing
    return "excluded" if blocked else "potential" if missing else "confirmed"


class Cards:
    def __init__(self, catalog):
        self.catalog = catalog
        self.reports = {}
        self.lock = threading.Lock()

    def observation(self, stream, key, facts, update=None):
        slot = (stream, key)
        now = time.time()
        with self.lock:
            for k, r in list(self.reports.items()):
                if r["expires_at"] <= now or (k[1] == key and r["native"] != facts):
                    del self.reports[k]
            if update is not None:
                for k, r in list(self.reports.items()):
                    if k[1] == key and (r["model"], r["provider"]) != (update["model"], update["provider"]):
                        del self.reports[k]
                self.reports[slot] = dict(update, native=facts, reported_at=now, expires_at=now + TTL)
            return self.reports.get(slot, {})

    def report(
        self,
        stream,
        key,
        project,
        cwd,
        *,
        model=None,
        provider=None,
        effort=None,
        route=None,
        visible_mcps=None,
        confirmed_mcps=None,
        unavailable_mcps=None,
        confirmed_inputs=None,
        unavailable_inputs=None,
    ):
        if route is not None and route not in ROUTES:
            raise ValueError("Unknown route")
        if any(v is not None and not label(v) for v in (model, provider, effort)):
            raise ValueError("Use model, provider and effort identifiers only")
        h, sid = key.split(":", 1)
        hits = self.catalog.find(project, harness=h, chat_id=sid)["matches"]
        if len(hits) != 1 or hits[0]["cwd"] != cwd:
            raise ValueError("Cannot verify the original chat")
        facts = native(self.catalog.roots[h], hits[0])
        confirmed, denied = names(confirmed_mcps), names(unavailable_mcps)
        media, refused = names(confirmed_inputs, True), names(unavailable_inputs, True)
        if set(map(str.casefold, confirmed)).intersection(map(str.casefold, denied)) or set(media) & set(
            refused
        ):
            raise ValueError("Conflicting availability report")
        if model and facts.get("model"):
            _, aliases = load_profiles()
            actual = facts["model"].casefold()
            if aliases.get(model.casefold(), model.casefold()) != aliases.get(actual, actual):
                raise ValueError("Report conflicts with the native session model")
        report = self.observation(
            stream,
            key,
            facts,
            {
                "model": facts.get("model", model),
                "provider": facts.get("provider", provider),
                "effort": facts.get("effort", effort),
                "route": route,
                "visible": names(visible_mcps),
                "confirmed": confirmed,
                "unavailable": denied,
                "confirmed_inputs": media,
                "unavailable_inputs": refused,
            },
        )
        return {"key": key, "stream": stream, "expires_at": report["expires_at"]}

    def query(
        self,
        project,
        cwd,
        state=None,
        *,
        harness=None,
        model=None,
        provider=None,
        chat_id=None,
        required_mcps=None,
        required_inputs=None,
        require_wake=False,
    ):
        if harness is not None and harness not in HARNESSES:
            raise ValueError("Unknown harness")
        if chat_id is not None and (not harness or not chat_id or ":" in chat_id):
            raise ValueError("An exact chat requires a harness and chat ID")
        if any(v is not None and not label(v) for v in (model, provider)):
            raise ValueError("Invalid selector")
        mcps, inputs = names(required_mcps), names(required_inputs, True)
        data, aliases = load_profiles()
        profiles = data["models"]
        state = state or {}
        result = {
            "confirmed": [],
            "potential": [],
            "excluded": [],
            "gaps": [],
            "approved": [],
            "assessed": data["assessed"],
            "assessment_source": data["assessment_source"],
            "sources": {},
        }
        for row in state.get("approved", []):
            selection = json.loads(row["config"])
            result["approved"].append(
                {
                    "harness": row["harness"],
                    "settings": {k: v for k, v in selection.items() if isinstance(v, bool) or label(v)},
                }
            )

        def resolve(value):
            return aliases.get(value.casefold(), value) if value else None

        configs, checkouts = {}, {}

        def config(h, directory):
            if (h, directory) not in configs:
                if directory not in checkouts:
                    info = location(directory)
                    if not info["checkout"] or not belongs(project, info):
                        raise ValueError("Working directory left the project")
                    checkouts[directory] = Path(info["checkout"])
                root = checkouts[directory]
                cfg = settings(h, self.catalog.roots[h], root, Path(directory))
                configs[h, directory] = cfg
                result["gaps"].extend(cfg["gaps"])
            return configs[h, directory]

        def emit(h, cfg, raw, source, prov, connection, report=None, **extra):
            canonical = resolve(raw)
            if model and canonical != resolve(model):
                return
            if provider and (prov or "").casefold() != provider.casefold():
                return
            profile = profiles.get(canonical, {})
            report = report or {}
            route = report.get("route") or cfg["choices"].get((prov, raw), "unknown")
            card = dict(
                harness=h,
                model=canonical,
                model_source=source,
                provider=prov,
                route=route,
                route_source="reported"
                if report.get("route")
                else "configured"
                if route != "unknown"
                else "unknown",
                configured_default=cfg["default"],
                default_provider=cfg["provider"],
                connection=connection,
                mcp={
                    "configured": cfg["configured"],
                    "disabled": cfg["disabled"],
                    **{k: report.get(k, []) for k in ("visible", "confirmed", "unavailable")},
                },
                inputs=profile.get("inputs", []),
                inputs_complete=profile.get("inputs_complete", bool(profile)),
                confirmed_inputs=report.get("confirmed_inputs", []),
                unavailable_inputs=report.get("unavailable_inputs", []),
                **extra,
            )
            if raw != canonical:
                card["model_label"] = raw
            if report:
                card.update(reported_at=report["reported_at"], expires_at=report["expires_at"])
            if profile:
                card.update(
                    {
                        k: profile[k]
                        for k in ("source", "strengths", "limits", "ratings", "evidence")
                        if k in profile
                    }
                )
                ref = profile["source"]
                result["sources"][ref] = data["sources"][ref]
            result[assess(card, mcps, inputs, require_wake)].append(card)

        members = {m["key"]: m for m in state.get("members", [])}
        keys = [harness + ":" + chat_id] if chat_id else list(members)
        for key in keys:
            h, sid = key.split(":", 1)
            if harness and h != harness:
                continue
            member = members.get(key, {})
            matches = self.catalog.find(project, harness=h, chat_id=sid)["matches"]
            if (
                len(matches) != 1
                or member.get("unavailable")
                or member.get("cwd", matches[0]["cwd"]) != matches[0]["cwd"]
            ):
                result["gaps"].append(f"{key} unavailable in this project")
                continue
            hit = matches[0]
            facts = native(self.catalog.roots[h], hit)
            report = self.observation(state.get("id"), key, facts)
            raw = facts.get("model") or report.get("model")
            source = "native" if facts.get("model") else "reported" if raw else "unknown"
            prov = facts.get("provider") or report.get("provider")
            wake = "codex_queue" if h in ("codex", "custom") else "background_listener"
            status = "unjoined"
            if member:
                status = (
                    "finished"
                    if member["finished"]
                    else "joined"
                    if state["state"] == "active"
                    else state["state"]
                )
                if member["managed"]:
                    wake = "managed"
                elif h == "freehand":
                    wake = "freehand_resume" if member["freehand_wake"] else "disabled"
                elif h in ("codex", "custom") and not member["codex_wake"]:
                    wake = "disabled"
            emit(
                h,
                config(h, hit["cwd"]),
                raw,
                source,
                prov,
                {"state": status, "wake": wake, "live_join": True, "saved_resume": True},
                report,
                key=key,
                cwd=hit["cwd"],
                effort=facts.get("effort") or report.get("effort"),
            )

        if not chat_id:
            for h in (harness,) if harness else HARNESSES:
                cfg = config(h, cwd)
                pairs = {(p["provider"], m): "catalog" for m, p in profiles.items() if p["harness"] == h}
                if h in ("freehand", "custom"):
                    pairs.update({pair: "configured" for pair in cfg["choices"]})
                if h == "hermes":
                    pairs.update({pair: "configured" for pair in cfg["choices"]})
                    # A provider may support models outside its local picker. Never invent a provider.
                    if harness and provider and model and resolve(model) in profiles:
                        for name, _ in cfg["choices"]:
                            if name.casefold() == provider.casefold():
                                pairs.setdefault((name, resolve(model)), "requested")
                                break
                for approval in result["approved"]:
                    grant = approval["settings"]
                    if approval["harness"] == h and grant.get("model"):
                        mid = resolve(grant["model"])
                        pairs.setdefault(
                            (grant.get("provider") or profiles.get(mid, {}).get("provider"), mid), "grant"
                        )
                for (prov, mid), source in pairs.items():
                    emit(
                        h,
                        cfg,
                        mid,
                        source,
                        prov,
                        {
                            "state": "profile",
                            "wake": "codex_queue" if h in ("codex", "custom") else "background_listener",
                            "live_join": True,
                            "saved_resume": True,
                        },
                    )
        result["gaps"] = sorted(set(result["gaps"]))
        return result
