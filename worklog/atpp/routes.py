# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.


"""Run with the original checkout and the candidate, using their own test URL configurations."""

import sys
from uuid import uuid4

import django
from django.urls import Resolver404, resolve

django.setup()
mode = sys.argv[1]
assert mode in ("old", "new")
count = 0
for namespace in ("api", "api/v1"):
    prefix = f"/{namespace}/workspaces/sandbox/projects/{uuid4()}/atpp/v1/"
    for alias in ("issues", "work-items"):
        for part, method in [("", "post"), (f"{uuid4()}/", "patch"), (f"{uuid4()}/comments/", "post")]:
            try:
                route = resolve(f"{prefix}{alias}/{part}")
            except Resolver404:
                assert mode == "old"
            else:
                assert mode == "new" and method in route.func.initkwargs["http_method_names"]
                assert route.func.cls.atpp_endpoint and not route.func.cls.use_read_replica
            count += 1
print(mode, count, "checked")
