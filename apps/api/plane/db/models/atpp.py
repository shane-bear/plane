# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Current fact and independent, immutable-at-write event snapshots."""

from uuid import uuid4

from django.conf import settings
from django.db import models


class IssueAssessment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    issue = models.OneToOneField("db.Issue", related_name="assessment", on_delete=models.CASCADE)
    inputs = models.JSONField()
    kind = models.CharField(max_length=12, db_index=True)
    code = models.CharField(max_length=7, null=True, db_index=True)
    status = models.CharField(max_length=24, db_index=True)
    direct_requirement = models.BooleanField(default=False, db_index=True)
    rules_version = models.CharField(max_length=32, default="ATPP-1.1")
    revision = models.PositiveBigIntegerField(default=1)
    review_required = models.BooleanField(default=False, db_index=True)

    class Meta:
        db_table = "issue_assessments"


class AuditEvent(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    revision = models.PositiveBigIntegerField()

    class Meta:
        abstract = True


class AssessmentEvent(AuditEvent):
    issue = models.ForeignKey("db.Issue", on_delete=models.CASCADE, related_name="assessment_events")
    before = models.JSONField(null=True)
    after = models.JSONField()
    previous_priority = models.CharField(max_length=30)
    reason = models.TextField(blank=True)
    evidence = models.TextField(blank=True)
    policy = models.JSONField()

    class Meta:
        db_table = "issue_assessment_events"
        constraints = [models.UniqueConstraint(fields=["issue", "revision"], name="assessment_revision_unique")]


class BandEvent(AuditEvent):
    issue = models.ForeignKey("db.Issue", on_delete=models.CASCADE, related_name="band_events")
    before = models.CharField(max_length=30)
    after = models.CharField(max_length=30)

    class Meta:
        db_table = "issue_band_events"
        ordering = ("created_at", "id")


class PolicyEvent(AuditEvent):
    project = models.ForeignKey("db.Project", on_delete=models.CASCADE, related_name="policy_events")
    before = models.JSONField()
    after = models.JSONField()
    decision_ref = models.TextField()

    class Meta:
        db_table = "project_policy_events"
        constraints = [models.UniqueConstraint(fields=["project", "revision"], name="policy_revision_unique")]


class ExecutionPolicy(models.Model):
    """Opt-in only. Provisioned for a new isolated project, never inferred from its state names."""

    project = models.OneToOneField("db.Project", primary_key=True, on_delete=models.CASCADE)
    roster = models.JSONField()
    states = models.JSONField()
    decision_ref = models.TextField()


class ExecutionEvent(AuditEvent):
    """The last accepted snapshot is current. Receipts survive later rounds and changes of mandate."""

    project = models.ForeignKey("db.Project", on_delete=models.CASCADE)
    issue = models.ForeignKey("db.Issue", on_delete=models.CASCADE)
    request_id = models.UUIDField()
    command = models.JSONField()
    snapshot = models.JSONField()
    late = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "actor", "request_id"], name="execution_request_once"),
            models.UniqueConstraint(
                fields=["issue", "revision"], condition=models.Q(late=False), name="execution_version_once"
            ),
        ]
