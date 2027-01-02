# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""One discovery context per invocation. No ambient project, identity or cursor cache."""

import html
import re
import unicodedata
from collections.abc import Callable
from typing import Any

from .config import Binding, Data, Problem, key, positive, require, text, uuid
from .grade import FACTS, FILTERS, PHASES, RULES, SUMMARY, estimate, inputs, projection
from .pages import ITEM, TERMINAL, csv, parse_filters, scan, timestamp
from .wire import Transport, Wire

TITLE = re.compile(r"^\s*\[ATPP-(0[1-9]|1[01]|pending)\](?:\[([a-z][a-z0-9_-]*)\])?", re.I)
BANDS = ("urgent", "high", "medium", "low", "none")


def plain_text(value: str | None) -> str:
    """Text for the flat reader. Never interpret markup as instructions."""
    require(value is None or isinstance(value, str), "projection_incomplete")
    lines = re.sub(r"</p>|<br\s*/?>", "\n", value or "", flags=re.I)
    return html.unescape(re.sub(r"<[^>]*>", "", lines)).strip()


def normalized(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", value).casefold()))


def revision(item: Data) -> int:
    return (item.get("atpp") or {}).get("revision", 0)


def take(row: Data, names: set[str]) -> Data:
    return {k: row[k] for k in names if k in row}


def strings(value: Any) -> set[str]:
    require(isinstance(value, list) and all(map(text, value)), "projection_incomplete")
    return set(value)


class Reader:
    def __init__(self, binding: Binding, transport: Transport, *, legacy: bool = False):
        self.binding = binding
        self.wire = Wire(binding, transport)
        self.profile = binding.profile
        self.workspace = f"workspaces/{self.profile['workspace']}/"
        self.project = self.workspace + f"projects/{self.profile['project_id']}/"
        self.collection = self.project + "work-items/"
        self.protected = self.project + "atpp/v1/work-items/"
        self.legacy = legacy
        self.warnings: set[str] = set()
        self.target: Data | None = None
        self.states: dict[str, Data] = {}
        self.mapping: dict[str, str | None] = {}
        self.available: set[str] = set()
        self.known = False
        self.policy = 0
        self.phase: Data = {}
        self.phase_match = False
        self.execution = False

    def identity(self) -> None:
        me = self.wire.get("users/me/", allow_legacy=self.legacy)
        require(me.get("id") == self.binding.actor, "identity_mismatch")

    def discover(self) -> Data:
        self.identity()
        detail = self.wire.get(self.project, allow_legacy=self.legacy)
        require(
            detail.get("id") == self.profile["project_id"]
            and detail.get("identifier") == self.profile["identifier"]
            and detail.get("workspace_slug") == self.profile["workspace"],
            "target_mismatch",
        )
        self.target = take(self.profile, {"instance_ref", "workspace", "identifier", "project_id"})
        self.target["actor"] = self.binding.actor
        contract = detail.get("atpp_contract")
        self.mode = detail.get("priority_mode") if contract else "unknown"
        report: Data = {
            "identity_match": True,
            "priority_mode": self.mode if self.mode in ("atpp", "standard") else "unknown",
            "supported": [],
            "states": {},
            "phase": {"agreement": False},
        }
        if not isinstance(contract, dict) or contract.get("schema") != 1 or not positive(contract.get("schema")):
            self.warnings.add("unsupported_contract")
            return report
        self.contract = contract
        self.policy = contract.get("policy_revision")
        require(positive(self.policy) and self.mode in ("atpp", "standard"), "projection_incomplete")
        self.known = contract.get("rules_version") == RULES
        if self.mode == "atpp":
            require(
                "development_phase" in contract and contract["development_phase"] in (*PHASES, None),
                "projection_incomplete",
            )
        if not self.known:
            self.warnings.add("unsupported_contract")
        server = take(contract, {"development_phase", "phase_ref"})
        local = self.binding.declaration()
        self.phase_match = local is not None and server == local
        if not self.phase_match:
            self.warnings.add("phase_mismatch")
        self.phase = {"server": server, "local": local, "agreement": self.phase_match}
        capabilities = strings(contract.get("capabilities", []))
        allowed = strings(detail.get("allowed_actions", []))
        if self.known and self.mode == "atpp":
            self.available = (
                capabilities
                & allowed
                & {"read", "stable", "filter", "history", "create", "regrade", "state_cas", "transition_note", "idea"}
            )
            if "comment" in allowed:
                self.available.add("comment")
            if not self.profile["ideas"]:
                self.available.discard("idea")
            if "actions" in self.profile:
                self.available.intersection_update(self.profile["actions"])
        self.capabilities = capabilities
        self.allowed = allowed

        def check(state: Data) -> None:
            require(
                state.get("project") == self.profile["project_id"]
                and text(state.get("name"))
                and text(state.get("group"))
                and state.get("is_triage") is False,
                "scan_incomplete",
            )

        catalog = scan(self.wire, self.project + "states/", self.policy, check, order="id")
        self.states = {s["id"]: s for s in catalog}
        self.execution = "execution_states" in detail
        aliases = self.profile["states"]
        if self.execution:
            aliases = self.profile.get("execution_states", {})
            self.available.difference_update({"state_cas", "transition_note"})
        for alias, spec in aliases.items():
            matches = [s["id"] for s in catalog if s["name"] == spec["name"] and s["group"] == spec["group"]]
            self.mapping[alias] = matches[0] if len(matches) == 1 else None
        if self.execution:
            # An enabled project never falls back to a legacy name or group.
            actual = {spec["name"]: self.mapping[key] for key, spec in aliases.items()}
            if (
                not aliases
                or len(catalog) != len(aliases)
                or not all(actual.values())
                or actual != detail["execution_states"]
            ):
                self.warnings.add("unmapped_state")
                self.available.intersection_update({"read", "filter", "history", "stable"})
                self.execution = False
            else:
                self.mapping["initial"] = self.mapping["submitted"]
            report["execution_ready"] = self.execution
        report.update(
            schema_version=1,
            rules_version=contract.get("rules_version"),
            supported=sorted(self.available),
            states=self.mapping,
            state_catalog=[[s["name"], s["group"]] for s in catalog],
            phase=self.phase,
            policy_revision=self.policy,
        )
        return report

    def guard(self) -> None:
        """Revalidate identity and discovery after a traversal and before dispatch."""
        self.identity()
        current = self.wire.get(self.project)
        require(
            current.get("id") == self.profile["project_id"]
            and current.get("identifier") == self.profile["identifier"]
            and current.get("workspace_slug") == self.profile["workspace"],
            "target_mismatch",
        )
        require(
            current.get("atpp_contract") == self.contract and self.phase["local"] == self.binding.declaration(),
            "policy_conflict",
        )
        require(strings(current.get("allowed_actions", [])) == self.allowed, "not_authorized")

    def need(self, *names: str) -> None:
        require(self.known and self.mode == "atpp", "unsupported_contract")
        for name in names:
            require(name == "comment" or name in self.capabilities, "unsupported_contract")
            require(name in self.available, "not_authorized")

    def state(self, alias: str) -> str:
        require(text(alias) and self.mapping.get(alias), "unmapped_state")
        return self.mapping[alias]

    def number(self, ref: str) -> int:
        require(
            text(ref)
            and (match := re.fullmatch(r"([A-Za-z0-9_-]+)-([1-9][0-9]*)", ref))
            and match[1] == self.profile["identifier"],
            "target_mismatch",
        )
        return int(match[2])

    def ref(self, row: Data) -> str:
        return f"{self.profile['identifier']}-{row['sequence_id']}"

    def item(self, row: Data, *, detail: bool = False) -> Data:
        require(row.get("project") == self.profile["project_id"] and uuid(row.get("id")), "target_mismatch")
        require(
            positive(row.get("sequence_id")) and text(row.get("name")) and row.get("priority") in BANDS,
            "projection_incomplete",
        )
        if not self.policy:
            return take(row, ITEM)
        if self.known and self.mode == "atpp":
            self.need("read")
        require(
            ITEM <= row.keys()
            and positive(row["policy_revision"])
            and row["policy_revision"] == self.policy
            and positive(row["state_revision"])
            and type(row["is_draft"]) is bool
            and (uuid(row["state"]) or (row["is_draft"] and row["state"] is None)),
            "projection_incomplete",
        )
        timestamp(row["created_at"])
        for name in ("external_source", "external_id", "archived_at", "state_group"):
            require(row[name] is None or isinstance(row[name], str), "projection_incomplete")
        clean = take(row, ITEM | {"created_by"})
        if self.mode == "standard":
            require("atpp" not in row, "projection_incomplete")
        elif self.known:
            require("atpp" in row, "projection_incomplete")
            a = row["atpp"]
            clean["atpp"] = None
            if a is not None:
                require(
                    isinstance(a, dict)
                    and SUMMARY <= a.keys()
                    and positive(a["revision"])
                    and text(a["rules_version"])
                    and type(a["direct_requirement"]) is bool
                    and type(a["has_decision"]) is bool,
                    "projection_incomplete",
                )
                clean["atpp"] = take(
                    a, SUMMARY | FACTS | {"change_reason"} if detail and "history" in self.allowed else SUMMARY
                )
                if a["rules_version"] != RULES:
                    self.warnings.add("rules_mismatch")
                elif a["status"] == "review_required":
                    require(a["scope"] is None and a["code"] is None, "projection_incomplete")
                    if detail and "history" in self.allowed:
                        require(isinstance(row.get("band_history"), list), "projection_incomplete")
                        clean["band_history"] = [
                            take(b, {"id", "before", "after", "actor", "created_at", "revision"})
                            for b in row["band_history"]
                        ]
                else:
                    require(a["kind"] in tuple(FILTERS["atpp_kind"]), "projection_incomplete")
                    phase = self.phase["server"].get("development_phase")
                    if phase in (*PHASES, None):
                        expected = projection(a, phase)
                        require(
                            all(a[k] == expected[k] for k in ("code", "scope", "status"))
                            and row["priority"] == expected["priority"],
                            "projection_incomplete",
                        )
                    if detail and "history" in self.allowed:
                        try:
                            estimate(inputs(a), None, phase, create=True)
                        except Problem:
                            raise Problem("projection_incomplete") from None
                        require(a["has_decision"] == bool(a.get("decision_ref")), "projection_incomplete")
        return clean

    def present(self, item: Data) -> Data:
        result = {k: v for k, v in item.items() if k != "atpp"}
        result["identifier"] = self.ref(item)
        result["state_name"] = self.states.get(item.get("state"), {}).get("name")
        title = TITLE.match(item["name"])
        pending = bool(title and title[1].lower() == "pending")
        hint = ("pending" if pending else "ATPP-" + title[1]) if title else None
        if "atpp" in item:
            a = item["atpp"]
            result["assessment"] = {**(a or {}), "source": "native", "status": a["status"] if a else "unclassified"}
            if a and hint and hint != ("pending" if a["status"] == "pending" else a["code"]):
                self.warnings.add("legacy_title_conflict")
            if not a and hint:
                result["legacy_hint"] = hint
            if not self.phase_match or (a and a["rules_version"] != RULES):
                result["assessment"]["scope_authoritative"] = False
        elif self.legacy and title:
            result["assessment"] = {"source": "legacy_title", "kind": title[2], "code": None if pending else hint}
            if pending:
                result["assessment"]["status"] = "pending"
        else:
            result["assessment"] = {"source": "standard" if self.mode == "standard" else "unknown"}
        return result

    def show(
        self,
        ref: str,
        *,
        visible: bool = False,
        behind: Callable[[Data], bool] | None = None,
        include_description: bool = False,
    ) -> Data:
        if uuid(ref):
            path = self.collection + ref + "/"
        else:
            self.number(ref)
            require(not visible)
            path = self.workspace + "work-items/" + ref + "/"
        response = self.wire.get(
            path,
            {"population": "visible"} if visible else None,
            behind=behind,
            allow_legacy=self.legacy and not self.policy,
        )
        row = self.item(response, detail=True)
        require(ref in (row["id"], self.ref(row)), "target_mismatch")
        if include_description:
            row["description"] = plain_text(response.get("description_html"))
        return row

    def lookup(self, external_id: str, *, behind: Callable[[Data], bool] | None = None) -> Data:
        pair = {"external_source": self.profile["external_source"], "external_id": key(external_id)}
        row = self.item(
            self.wire.get(self.collection, pair, behind=behind, allow_legacy=self.legacy and not self.policy),
            detail=True,
        )
        require(all(key(row.get(k)) == value for k, value in pair.items()), "target_mismatch")
        return row

    def listing(
        self,
        *,
        managed: bool = False,
        all_states: bool = False,
        visible: bool = False,
        filters: Data | None = None,
        fields: str | None = None,
        per_page: int = 100,
        decision: bool = False,
    ) -> tuple[list[Data], Data]:
        require(self.policy, "unsupported_contract")
        if self.mode == "atpp" and self.known:
            self.need("read", "stable")
        parsed = parse_filters(filters or {})
        if parsed:
            self.need("filter")
            require("atpp_scope" not in parsed or self.phase_match, "phase_mismatch")
        selected = csv(fields) if fields is not None else []
        if selected:
            require(ITEM <= set(selected) and (self.mode != "atpp" or "atpp" in selected), "projection_incomplete")
        source = self.profile["external_source"] if managed else None
        lifecycle = "all" if all_states else "active"
        population = "visible" if visible else "regular"
        rows: list[Data] = []

        def check(row: Data) -> None:
            item = self.item(row)
            for column in ("labels", "assignees", "updated_at"):
                if column in selected:
                    item[column] = row[column]
            require(
                not managed or (text(row["external_source"]) and row["external_source"].strip() == source),
                "scan_incomplete",
            )
            require(all_states or row["state_group"] not in TERMINAL, "scan_incomplete")
            require(
                visible or (not row["is_draft"] and not row["archived_at"] and row["state_group"] != "triage"),
                "scan_incomplete",
            )
            a = item.get("atpp") or {"status": "unclassified"}
            for name, values in parsed.items():
                require(a.get(name.removeprefix("atpp_")) in values, "scan_incomplete")
            rows.append(item)

        scan(
            self.wire,
            self.collection,
            self.policy,
            check,
            population=population,
            lifecycle=lifecycle,
            source=source,
            filters=parsed,
            fields=selected,
            per_page=per_page,
            recheck=decision,
        )
        self.guard()
        coverage = {
            "population": population,
            "states": lifecycle,
            "sources": "managed" if managed else "all",
            "filters": parsed,
            "fields": selected,
            "excludes": ["deleted", "invisible", "workspace_drafts"]
            + ([] if visible else ["archived", "draft", "triage"]),
        }
        return rows, coverage

    def stream(self, item: Data, name: str, *, visible: bool = False, decision: bool = False) -> list[Data]:
        require(name in ("comments", "activities", "history"))
        history = name == "history"
        if history:
            self.need("history", "stable")
        path = (self.protected if history else self.collection) + item["id"] + "/" + name + "/"
        head = revision(item) if history else None
        base = {"issue", "actor", "created_at", "id"}
        keys = {
            "comments": {"comment_html", "access", "external_id", "external_source"},
            "activities": {"field", "old_value", "new_value", "verb", "comment"},
            "history": {"before", "after", "policy", "revision", "reason", "evidence", "previous_priority"},
        }[name]

        def check(row: Data) -> None:
            require(
                base <= row.keys() and row["issue"] == item["id"] and (uuid(row["actor"]) or row["actor"] is None),
                "scan_incomplete",
            )
            timestamp(row["created_at"])
            if name == "activities":
                require({"verb", "field"} <= row.keys(), "projection_incomplete")
            else:
                require(keys <= row.keys(), "projection_incomplete")
            if name == "comments":
                require(
                    isinstance(row["comment_html"], str) and row["access"] in ("INTERNAL", "EXTERNAL"),
                    "projection_incomplete",
                )
            if history:
                require(
                    isinstance(row["policy"], dict)
                    and positive(row["policy"].get("policy_revision"))
                    and isinstance(row["after"], dict)
                    and SUMMARY <= row["after"].keys()
                    and row["after"]["revision"] == row["revision"]
                    and text(row["reason"])
                    and (
                        row["before"] is None
                        if row["revision"] == 1
                        else isinstance(row["before"], dict) and row["before"].get("revision") == row["revision"] - 1
                    ),
                    "scan_incomplete",
                )

        rows = scan(
            self.wire,
            path,
            self.policy,
            check,
            population="visible" if visible else "regular",
            head=head,
            order="-revision" if history else "-created_at,-id",
            recheck=decision and not history,
        )
        if history or decision:
            require(self.show(item["id"], visible=visible) == item, "scan_incomplete")
        result = [take(row, base | keys) for row in rows]
        if history:
            for event in result:
                event["policy"] = take(
                    event["policy"],
                    {"policy_revision", "phase_ref", "development_phase", "rules_version", "priority_mode", "schema"},
                )
                for side in ("before", "after"):
                    if event[side] is not None:
                        event[side] = take(event[side], SUMMARY | FACTS)
        return result

    def search(
        self, query: str, *, related: list[str] | None = None, wrapper: bool = False, discussions: bool = False
    ) -> tuple[list[Data], Data]:
        require(text(query) and all(map(text, related or [])))
        if re.fullmatch(r"[A-Za-z0-9_-]+-[1-9][0-9]*", query):
            self.number(query)
        if wrapper:
            result = self.wire.get(
                self.workspace + "work-items/search/",
                {"workspace_search": "false", "project_id": self.profile["project_id"], "search": query},
                allow_legacy=self.legacy,
            )
            candidates = result.get("issues")
            require(isinstance(candidates, list), "scan_incomplete")
            if len(candidates) >= 10:
                self.warnings.add("possibly_truncated")
            coverage = {"population": "regular", "candidate_only": True}
            for row in candidates:
                require(
                    row.get("workspace__slug") == self.profile["workspace"]
                    and row.get("project_id") == self.profile["project_id"]
                    and row.get("project__identifier") == self.profile["identifier"]
                    and uuid(row.get("id")),
                    "target_mismatch",
                )
        else:
            self.need("read", "stable")
            rows, coverage = self.listing(visible=True, all_states=True, decision=True)
            terms = {normalized(q) for q in [query, *(related or [])]}
            require("" not in terms)

            def matches(row: Data) -> bool:
                if str(row["sequence_id"]) in terms or normalized(self.ref(row)) in terms:
                    return True
                name = normalized(row["name"])
                return any(term in name for term in terms)

            candidates = [row for row in rows if matches(row)]
        hydrated = []
        for row in candidates:
            item = self.show(row["id"], visible=not wrapper)
            require(item["sequence_id"] == row.get("sequence_id"), "target_mismatch")
            if not wrapper:
                require(all(item.get(k) == row[k] for k in ITEM) and revision(item) == revision(row), "scan_incomplete")
            if discussions:
                item["comments"] = self.stream(item, "comments", visible=not wrapper, decision=True)
            hydrated.append(item)
        if not wrapper:
            self.guard()
        return hydrated, coverage
