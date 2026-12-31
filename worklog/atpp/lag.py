# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""B12: use only a seeded loopback test instance with a frozen pre-activation replica."""

import json
import os
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

from studio_atpp import run
from studio_atpp.config import resolve
from studio_atpp.wire import MARKER, request


def probe():
    binding = resolve(Path(os.environ["STUDIO_ATPP_CONFIG"]), binding="RIDE")
    if (
        not binding.origin.startswith("http://127.0.0.1:")
        or binding.profile["project_id"] != "10000000-0000-4000-8000-000000000001"
        or binding.profile["workspace"] != "sandbox"
    ):
        raise ValueError("isolated RIDE fixture required")
    project = binding.origin + "/api/v1/workspaces/sandbox/projects/" + binding.profile["project_id"] + "/"
    legacy = request("GET", project, {"X-API-Key": binding.credential()}, None, 5)
    assert legacy.status == 200 and legacy.data["priority_mode"] == "standard", legacy.status
    audit = []

    def drop(method, url, headers, body, timeout):
        assert headers["Plane-Read"] == MARKER
        result = request(method, url, headers, body, timeout)
        headers = {k.lower(): v for k, v in result.headers.items()}
        assert headers["plane-read"] == MARKER and "no-store" in headers["cache-control"]
        audit.append([method, urlsplit(url).path.split("/")[-2], result.status])
        if method != "GET":
            raise TimeoutError("Discard the committed response in the transport.")
        return result

    doctor = run(binding, "doctor", transport=drop)
    assert doctor["ok"] and doctor["priority_mode"] == "atpp" and doctor["phase"]["agreement"]
    print(
        json.dumps(
            dict(
                ordinary=legacy.data["priority_mode"], primary=doctor["priority_mode"], policy=doctor["policy_revision"]
            )
        )
    )
    key = "lag:falcon"
    payload = {
        "name": "Falcon",
        "external_id": key,
        "atpp": {
            "kind": "bug",
            "severity": "S1",
            "probability": "P2",
            "tr": {"untested": True},
            "evidence": "run:lag1",
        },
    }
    update = {"atpp": {"probability": "P1", "change_reason": "Observed on all paths", "evidence": "run:lag2"}}
    reference = None
    for op, data, grade, revision in [("add", payload, "ATPP-04", 1), ("regrade", update, "ATPP-02", 2)]:
        audit.clear()
        opts = {"ref": reference, "data": data, "transport": drop}
        preview = run(binding, op, mode="dry-run", **opts)
        assert preview["ok"] and preview["action"] == "preview" and all(a[0] == "GET" for a in audit)
        approved = replace(
            binding,
            authorize=lambda name, intent: {"operation": op, "mandate_ref": "local:acceptance"}
            if name == op and intent == preview["intent"]
            else None,
        )
        result = run(approved, op, mode="write", operation_id=preview["operation_id"], intent=preview["intent"], **opts)
        assert not result["ok"] and result["write_effect"] == "unknown" and result["observed_match"]
        recovered = run(binding, "recover", operation_id=preview["operation_id"], transport=drop)
        assert not recovered["ok"] and recovered["write_effect"] == "unknown" and recovered["observed_match"]
        rows = run(binding, "lookup", ref=key, transport=drop)
        item = rows["item"]
        reference = item["id"]
        assert (
            item["assessment"]["code"] == grade
            and item["assessment"]["revision"] == revision
            and item["state_revision"] == 1
        )
        mutations = [a for a in audit if a[0] != "GET"]
        assert len(mutations) == 1 and mutations[0][2] == (201 if op == "add" else 200)
        print(
            json.dumps(
                dict(
                    op=op,
                    dispatch=mutations,
                    id=reference,
                    grade=grade,
                    revision=revision,
                    receipt=result["write_effect"],
                    recovery=recovered["write_effect"],
                    reads=len(audit) - 1,
                )
            )
        )


if __name__ == "__main__":
    probe()
