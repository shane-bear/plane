# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Isolated actors. No test talks to a real tracker or uses a member's environment."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from django.db import connections
from rest_framework.exceptions import APIException
from rest_framework.test import APIClient

from plane.atpp.core import PRIMARY
from plane.atpp.execution_policy import STATES, configure
from plane.db.models import ExecutionEvent, Issue, IssueRelation, Project, ProjectMember, State, User, WorkspaceMember

pytestmark = [
    pytest.mark.contract,
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("mock_celery", "mock_redis"),
]


def client(user):
    c = APIClient()
    c.force_authenticate(user=user)
    c.credentials(HTTP_PLANE_READ=PRIMARY)
    return c


class Pilot:
    def __init__(self, project, users):
        self.p = project
        self.users = users
        self.ids = [str(u.pk) for u in users]
        self.root = f"/api/workspaces/{project.workspace.slug}/projects/{project.pk}/atpp/v1/work-items/"
        self.url = self.root + "TRN-1/execution/"

    def create(self, who=0, state="Submitted", status=201):
        data = {
            "if_policy_revision": self.p.policy_revision,
            "name": "Transit test",
            "state": str(State.objects.get(project=self.p, name=state).pk),
            "atpp": {
                "kind": "bug",
                "severity": "S1",
                "probability": "P1",
                "direct_requirement": False,
                "evidence": "run:A",
                "tr": {"untested": True},
            },
        }
        response = client(self.users[who]).post(self.root, data, format="json")
        assert response.status_code == status, response.data
        return response.json()

    def read(self):
        response = client(self.users[0]).get(self.url)
        assert response.status_code == 200, response.data
        return response.json()

    def body(self, action, **data):
        return {"action": action, "guard": self.read()["guard"], "request_id": str(uuid4()), "data": data}

    def send(self, who, body, status=200):
        response = client(self.users[who]).patch(self.url, body, format="json")
        assert response.status_code == status, (body, response.data)
        return response.json()

    def do(self, who, action, status=200, **data):
        body = self.body(action, **data)
        # For every positive operation also try an ordinary worker without the required duty.
        if status == 200 and action != "submit":
            assert client(self.users[7]).patch(self.url, body, format="json").status_code in (403, 409)
            assert self.read()["guard"] == body["guard"]
        return self.send(who, body, status)

    def approve(self, n=2, signer=0, play=False):
        self.do(
            1,
            "approve",
            consensus="decision:1",
            scope="one route",
            criteria="control",
            stop="stop:1",
            design_ref="spec:1",
            estimate_basis="one transition",
            points=3,
            max_rounds=n,
            signer=self.ids[signer],
            playtest=play,
            human_required=signer == 0,
        )

    def assign(self, lead=3, validator=4, observer=5, reason="initial", status=200, collaborators=()):
        return self.do(
            2,
            "assign",
            status,
            lead=self.ids[lead],
            validator=self.ids[validator],
            observers=[self.ids[observer]],
            collaborators=[self.ids[i] for i in collaborators],
            group_ref="manual:1",
            write_scope="route",
            handover=reason,
        )

    def deliver(self, version="build:1", lead=3):
        self.do(lead, "accept", reason="ready")
        self.do(lead, "estimate", points=5, reason="extra input")
        self.do(
            lead,
            "deliver",
            candidate=version,
            changes="input",
            reproduce="replay:1",
            self_test="log:1",
            authors=[self.ids[lead]],
            playable=True,
            costs="work=1 wait=0 redo=0",
        )

    def first(self, n=2, signer=0, play=False):
        self.create()
        self.approve(n, signer, play)
        self.do(2, "claim", reason="ready")
        self.assign()
        self.deliver()


@pytest.fixture
def pilot(workspace, create_user):
    project = Project.objects.create(
        workspace=workspace,
        name="Transit",
        identifier="TRN",
        priority_mode="atpp",
        development_phase="Explore",
        phase_ref="policy:1",
    )
    users = [create_user]
    for i in range(1, 8):
        u = User.objects.create(username=str(uuid4()), email=f"{uuid4()}@invalid.test")
        WorkspaceMember.objects.create(workspace=workspace, member=u, role=15)
        users.append(u)
    for u in users:
        ProjectMember.objects.create(project=project, member=u, role=15)
    for name, group in STATES.items():
        State.objects.create(project=project, name=name, group=group, default=name == "Backlog")
    project.refresh_from_db()
    p = Pilot(project, users)
    roster = dict(
        owner=p.ids[0],
        producer=p.ids[1],
        pm=p.ids[2],
        workers=p.ids[3:],
        people=p.ids[:1],
        signers=p.ids[:1],
        max_rounds=3,
        human_only=False,
    )
    configure(project.pk, project.policy_revision, roster, "grant:1")
    project.refresh_from_db()
    return p


def test_retry_concurrency_and_late_ack(pilot, api_token):
    p = pilot
    p.create(3)
    p.approve()
    claim = p.body("claim", reason="go")
    receipt = p.send(2, claim)
    assert p.send(2, claim) == receipt
    p.send(2, {**claim, "data": {"reason": "changed"}}, 409)
    p.assign()
    ack = p.body("accept", reason="late")
    p.deliver()
    p.do(3, "verify", 403, candidate="build:1", result="passed", evidence="self")
    p.do(4, "verify", candidate="build:1", result="failed", evidence="run:1")
    p.do(0, "sign", 409, candidate="build:1", evidence="bad")
    p.assign(validator=6, reason="replace:failed", status=409)
    p.do(2, "reopen", candidate="build:1", evidence="run:1")
    assert p.read()["approval"]["budget"]["rounds_used"] == 1
    body = p.body("claim", reason="retry")
    barrier = Barrier(2)

    def race(_):
        try:
            c = client(p.users[2])
            barrier.wait(10)
            return c.patch(p.url, {**body, "request_id": str(uuid4())}, format="json").status_code
        finally:
            connections.close_all()

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(race, range(2))) == [200, 409]
    assert p.send(2, claim) == receipt
    p.assign(reason="closed:1")
    old = p.body("accept", reason="old")
    p.assign(lead=6, reason="transfer:1")
    assert p.send(3, ack)["late"] and p.send(3, old)["late"]
    p.assign(lead=6, validator=3, reason="transfer:2", status=403)
    p.deliver("build:2", 6)
    p.do(4, "verify", candidate="build:2", result="passed", evidence="run:2")
    p.do(0, "sign", candidate="build:2", evidence="accepted:2")
    now = p.read()
    assert (
        now["state"]["name"] == "Done"
        and now["approval"]["budget"]["rounds_used"] == 2
        and now["approval"]["revision"] == 1
    )
    assert now["estimate"]["original_points"] == 3 and now["estimate"]["points"] == 5
    assert any(x["data"].get("result") == "failed" for x in now["history"])
    external = APIClient()
    external.credentials(HTTP_X_API_KEY=api_token.token, HTTP_PLANE_READ=PRIMARY)
    assert external.get(p.url.replace("/api/", "/api/v1/")).json()["guard"] == now["guard"]


@pytest.mark.parametrize("signer", [0, 1])
def test_signed_reopen(pilot, signer):
    p = pilot
    p.first(signer=signer)
    p.do(4, "verify", candidate="build:1", result="passed", evidence="check")
    p.do(signer, "sign", candidate="build:1", evidence="approved")
    p.do(2, "reopen", 403, candidate="build:1", evidence="new")
    p.do(0, "terminate", 409, cause="Will Not Fix", evidence="end", revisit="never")
    p.do(signer, "reopen", candidate="build:1", evidence="replay:2")
    assert p.read()["state"]["name"] == "Reopen"


def test_holds_mandate_and_budget(pilot):
    p = pilot
    p.first(n=1)
    p.do(4, "verify", candidate="build:1", result="failed", evidence="check")
    p.do(2, "reopen", 409, candidate="build:1", evidence="check")
    p.do(1, "reconsider", evidence="more")
    p.approve(n=2)
    assert p.read()["approval"]["budget"]["rounds_used"] == 1
    before = p.body("claim", reason="old")
    before["guard"]["budget_revision"] -= 1
    p.send(2, before, 409)
    p.do(1, "hold", kind="Deferred", owner=p.ids[1], reason="time", condition="tomorrow")
    p.do(2, "claim", 409, reason="now")
    p.do(2, "release", 403, kind="Deferred", evidence="now")
    p.do(1, "release", kind="Deferred", evidence="now")
    old = p.body("claim", reason="go")
    p.do(0, "reconsider", evidence="revoke")
    p.send(2, old, 409)
    p.do(0, "terminate", cause="Inconclusive", evidence="end", revisit="new evidence")
    assert p.read()["resolution"]["cause"] == "Inconclusive"
    p.do(1, "reconsider", evidence="new evidence")
    assert p.read()["state"]["name"] == "Submitted"


def test_play_and_guarded_writers(pilot):
    p = pilot
    p.create(3, "Backlog", 403)
    p.create(1, "Done", 403)
    row = p.create(0, "Backlog")
    p.do(3, "submit", 403, reason="go")
    issue = Issue.objects.get(pk=row["id"])
    issue.state = State.objects.get(project=p.p, name="Done")
    with pytest.raises(APIException):
        issue.save()
    legacy = {
        "if_policy_revision": p.p.policy_revision,
        "if_state_revision": 1,
        "if_state": row["state"],
        "state": str(issue.state_id),
    }
    assert client(p.users[0]).patch(p.root + row["id"] + "/", legacy, format="json").status_code == 409
    p.do(0, "submit", reason="go")
    p.approve(play=True)
    p.do(2, "claim", reason="go")
    p.assign(observer=4, status=403)
    p.assign()
    p.deliver()
    p.do(4, "verify", candidate="build:1", result="passed", evidence="check")
    p.do(2, "playtest", candidate="build:1", reason="input")
    p.do(0, "sign", 409, candidate="build:1", evidence="early")
    p.do(5, "observe", candidate="build:1", result="passed", evidence="play:1")
    sign = p.body("sign", candidate="build:1", evidence="ok")
    peer = p.create()
    IssueRelation.objects.create(project=p.p, issue_id=peer["id"], related_issue_id=row["id"])
    assert p.read()["complete"] is False
    p.send(0, sign, 409)
    assert not ExecutionEvent.objects.filter(command__action="sign").exists()


@pytest.mark.parametrize("member", [3, 4, 5, 6], ids=["lead", "validator", "observer", "collaborator"])
def test_inactive_assignment_member_blocks_overview_and_write(pilot, member):
    p = pilot
    p.create()
    p.approve()
    p.do(2, "claim", reason="ready")
    p.assign(collaborators=(6,))
    before = p.read()
    assert before["complete"] and before["next"]["action"] == "accept"

    ProjectMember.objects.filter(project=p.p, member=p.users[member]).update(is_active=False)
    after = p.read()
    assert after["complete"] is False and after["gap"] == "invalid_member"
    assert not after["dispatch"]["eligible"] and after["dispatch"]["reasons"] == ["invalid_member"]
    assert after["next"] == {"action": "review_blockers", "owner": "pm"}
    rejected = p.assign(collaborators=(6,), reason="handover", status=409)
    assert rejected["code"] == "invalid_member" and p.read()["guard"] == before["guard"]


def test_out_of_phase_not_dispatched(pilot):
    p = pilot
    row = p.create()
    grade = {"revision": 1, "change_reason": "new sample", "evidence": "run:B", "probability": "P2"}
    response = client(p.users[1]).patch(
        p.root + row["id"] + "/", {"if_policy_revision": p.p.policy_revision, "atpp": grade}, format="json"
    )
    assert response.status_code == 200, response.data
    p.approve()
    assert "grade_required" in p.read()["dispatch"]["reasons"]
    p.do(2, "claim", 409, reason="blocked")


@pytest.mark.parametrize("relation", ["parent", "child", "outgoing", "incoming"])
def test_relation_added_between_read_and_claim(pilot, relation):
    p = pilot
    row = p.create()
    p.approve()
    claim = p.body("claim", reason="go")
    peer = p.create()
    left, right = row["id"], peer["id"]
    if relation in ("child", "incoming"):
        left, right = right, left
    if relation in ("parent", "child"):
        Issue.objects.filter(pk=left).update(parent_id=right)
    else:
        IssueRelation.objects.create(project=p.p, issue_id=left, related_issue_id=right)
    p.send(2, claim, 409)
    after = p.read()
    assert not after["complete"] and after["dependencies"] is None and after["hierarchy"] is None
    assert not after["dispatch"]["eligible"] and peer["id"] not in str(after)


def test_playtest_and_withdrawal(pilot):
    p = pilot
    p.first(play=True)
    p.do(4, "verify", candidate="build:1", result="passed", evidence="check")
    p.do(2, "playtest", candidate="build:1", reason="input")
    p.do(5, "observe", candidate="build:1", result="passed", evidence="play:1")
    p.do(0, "sign", candidate="build:1", evidence="approved")
    p.do(1, "reconsider", 403, evidence="new")
    p.do(0, "reconsider", evidence="new")
    assert not p.read()["approval"]["valid"] and p.read()["state"]["name"] == "Submitted"
