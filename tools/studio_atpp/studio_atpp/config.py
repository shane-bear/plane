# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The caller supplies a complete personal binding, never a bag of overrides."""

import hashlib
import json
import math
import os
import re
import stat
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

VERSION = "1.1.0"
EXECUTION_STATES = {
    "backlog": {"name": "Backlog", "group": "backlog"},
    "submitted": {"name": "Submitted", "group": "backlog"},
    "open": {"name": "Open", "group": "unstarted"},
    "reopen": {"name": "Reopen", "group": "unstarted"},
    "in_progress": {"name": "In Progress", "group": "started"},
    "in_review": {"name": "In Review", "group": "started"},
    "in_playtest": {"name": "In Playtest", "group": "started"},
    "done": {"name": "Done", "group": "completed"},
    "closed": {"name": "Closed", "group": "cancelled"},
}
PHASES = {"Explore": 3, "Build": 5, "Polish": 7, "Finalize": 10}
Data = dict[str, Any]


class Problem(Exception):
    """Only locally defined codes and sanitized facts may enter the result."""

    def __init__(self, code: str, **facts: Any):
        super().__init__(code)
        self.code = code
        self.facts = facts


def require(condition: Any, code: str = "invalid_input", **facts: Any) -> None:
    if not condition:
        raise Problem(code, **facts)


def text(x: Any) -> bool:
    return isinstance(x, str) and bool(x.strip()) and "\x00" not in x


def positive(x: Any) -> bool:
    return type(x) is int and x > 0


def uuid(x: Any) -> bool:
    try:
        return isinstance(x, str) and str(UUID(x)) == x
    except ValueError:
        return False


def fields(obj: Data, required: set[str], optional: set[str] = frozenset()) -> None:
    require(isinstance(obj, dict) and required <= obj.keys() <= required | optional)


def canonical(data: Any) -> str:
    return json.dumps(data, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(data: Any) -> str:
    return hashlib.sha256(canonical(data).encode()).hexdigest()


def decode(raw: bytes) -> Data:
    def unique(pairs: list[tuple[str, Any]]) -> Data:
        result = dict(pairs)
        require(len(result) == len(pairs))
        return result

    def invalid(_: str) -> None:
        raise Problem("invalid_input")

    try:

        def number(value: str) -> float:
            result = float(value)
            require(math.isfinite(result))
            return result

        data = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid, parse_float=number)
    except (ValueError, RecursionError):
        raise Problem("invalid_input") from None
    require(isinstance(data, dict))
    return data


def load(path: Path, *, private: bool = False) -> Data:
    if private:
        require(path.is_absolute() and not path.is_symlink(), "binding_required")
        if os.name == "posix":
            info = path.stat()
            require(
                info.st_uid == os.getuid() and not info.st_mode & 0o077 and stat.S_ISREG(info.st_mode),
                "binding_required",
            )
    return decode(path.read_bytes())


def key(value: Any) -> str:
    if type(value) is int:
        value = str(value)
    require(text(value) and len(value.strip()) <= 255)
    return value.strip()


def profile(data: Data) -> Data:
    fields(
        data,
        {
            "profile_schema",
            "client_contract",
            "instance_ref",
            "workspace",
            "project_id",
            "identifier",
            "external_source",
            "phase_source",
            "states",
            "task_subtypes",
            "ideas",
        },
        {"actions", "execution_states"},
    )
    for version in (data["profile_schema"], data["client_contract"]):
        require(positive(version) and version == 1, "unsupported_contract")
    require(uuid(data["project_id"]) and type(data["ideas"]) is bool)
    for name in ("workspace", "identifier", "instance_ref"):
        require(text(data[name]) and re.fullmatch(r"[a-zA-Z0-9_-]+", data[name]))
    require(
        text(data["phase_source"])
        and text(data["external_source"])
        and key(data["external_source"]) == data["external_source"]
    )
    require(isinstance(data["states"], dict))
    for alias, definition in data["states"].items():
        fields(definition, {"name", "group"})
        require(text(alias) and text(definition["name"]) and text(definition["group"]))
    if "execution_states" in data:
        require(data["execution_states"] == EXECUTION_STATES, "unmapped_state")
    for names in (data["task_subtypes"], data.get("actions", [])):
        require(isinstance(names, list) and all(map(text, names)) and len(names) == len(set(names)))
    return data


@dataclass(frozen=True)
class Binding:
    """Trusted host adapter. Providers are invoked afresh for each command."""

    profile: Data
    origin: str
    actor: str
    credential: Callable[[], str] = field(repr=False)
    phase: Callable[[], Data | None] = field(repr=False)
    verified_personal: bool
    journal: Path | None = None
    authorize: Callable[[str, str], Data | None] | None = field(default=None, repr=False)

    def validate(self) -> None:
        profile(self.profile)
        require(self.verified_personal is True and uuid(self.actor), "identity_mismatch")
        parsed = urlsplit(self.origin)
        require(
            parsed.hostname
            and parsed.username is None
            and parsed.password is None
            and parsed.scheme in ("http", "https")
            and self.origin == f"{parsed.scheme}://{parsed.netloc}"
            and (parsed.scheme == "https" or parsed.hostname in ("localhost", "127.0.0.1", "::1"))
            and not re.search(r"[\s\\%]", self.origin),
            "target_mismatch",
        )

    def declaration(self) -> Data | None:
        try:
            local = self.phase()
            if (
                isinstance(local, dict)
                and local.get("source") == self.profile["phase_source"]
                and local.get("development_phase", "") in (*PHASES, None)
                and text(local.get("phase_ref"))
            ):
                return {k: local[k] for k in ("development_phase", "phase_ref")}
        except (OSError, Problem, ValueError):
            pass
        return None


def resolve(config: Path, *, binding: str | None = None, checkout: Path | None = None) -> Binding:
    """Resolve an operator-pinned profile; a checkout never supplies a server or credential provider."""
    host = load(config, private=True)
    fields(host, {"bindings", "instances"})
    entries = host["bindings"]
    require(isinstance(entries, dict) and (binding or checkout is not None), "binding_required")
    if checkout is not None:
        root = checkout.resolve(strict=True)
        candidates = [n for n, e in entries.items() if e.get("checkout") and Path(e["checkout"]).resolve() == root]
        require(len(candidates) == 1 and binding in (None, candidates[0]), "target_mismatch")
        binding = candidates[0]
    require(binding in entries, "binding_required")
    entry = entries[binding]
    fields(entry, {"profile", "sha256", "release", "phase_file"}, {"checkout", "grants", "journal"})
    path = Path(entry["profile"])
    require(path.is_absolute() and entry["release"] == VERSION, "target_mismatch")
    if checkout is not None:
        require(path.resolve(strict=True).is_relative_to(root), "target_mismatch")
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == entry["sha256"], "target_mismatch")
    info = profile(decode(raw))
    require(info["instance_ref"] in host["instances"], "binding_required")
    instance = host["instances"][info["instance_ref"]]
    fields(instance, {"origin", "actor", "credential_env", "verified_personal"})
    phase_file = Path(entry["phase_file"])
    require(phase_file.is_absolute(), "binding_required")

    def authorize(operation: str, intent: str) -> Data | None:
        if not entry.get("grants"):
            return None
        grant = load(Path(entry["grants"]), private=True).get(intent)
        if isinstance(grant, dict) and grant.get("operation") == operation:
            return grant
        return None

    return Binding(
        info,
        instance["origin"],
        instance["actor"],
        lambda: os.environ.get(instance["credential_env"], ""),
        lambda: load(phase_file),
        instance["verified_personal"],
        Path(entry["journal"]) if entry.get("journal") else None,
        authorize,
    )
