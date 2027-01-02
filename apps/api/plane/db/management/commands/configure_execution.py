# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Local operator provisioning, never a public role-assignment endpoint."""

import json
from pathlib import Path
from uuid import UUID

from django.core.management.base import BaseCommand

from plane.atpp.execution_policy import configure


class Command(BaseCommand):
    help = "Apply a project owner's approved execution roster to an isolated nine-state ATPP project"

    def add_arguments(self, parser):
        parser.add_argument("project", type=UUID)
        parser.add_argument("revision", type=int)
        parser.add_argument("roster", type=Path)
        parser.add_argument("decision_ref")

    def handle(self, project, revision, roster, decision_ref, **options):
        configure(project, revision, json.loads(roster.read_text(encoding="utf8")), decision_ref)
