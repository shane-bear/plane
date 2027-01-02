# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import argparse
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

from . import COMMANDS, READS, WRITES, envelope, error, legacy_result, portfolio, run
from .config import Data, Problem, canonical, load, require, resolve
from .grade import FILTERS


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise Problem("invalid_arguments")


class Once(argparse.Action):
    def __call__(
        self, parser: Parser, namespace: argparse.Namespace, values: Any, option_string: str | None = None
    ) -> None:
        require(not hasattr(namespace, self.dest), "invalid_arguments")
        setattr(namespace, self.dest, values)


def parse(argv: list[str]) -> Data:
    parser = Parser(prog="plane", add_help=False, allow_abbrev=False, argument_default=argparse.SUPPRESS)
    parser.add_argument("operation", choices=sorted(COMMANDS))
    parser.add_argument("ref", nargs="?")
    parser.add_argument("--binding", action="append")
    parser.add_argument("--checkout", type=Path, action=Once)
    parser.add_argument("--format", choices=("agent-v1", "legacy"), action=Once)
    parser.add_argument("--related", action="append")
    parser.add_argument("--per-page", type=int, action=Once)
    parser.add_argument("--input", type=Path, action=Once)
    for opt in ("fields", "operation-id", "intent", *(k.replace("_", "-") for k in FILTERS)):
        parser.add_argument("--" + opt, action=Once)
    for opt in ("managed", "visible", "comments", "activities", "history", "wrapper", "discussions", "legacy"):
        parser.add_argument("--" + opt, action="store_true")
    parser.add_argument("--all", action="store_true", dest="all_states")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--write", action="store_const", const="write", dest="mode")
    modes.add_argument("--dry-run", action="store_const", const="dry-run", dest="mode")
    args = vars(parser.parse_args(argv))
    filters = {k: args.pop(k) for k in FILTERS if k in args}
    if filters:
        args["filters"] = filters
    return args


def main(argv: list[str] | None = None) -> int:
    operation = "unknown"
    legacy = False
    try:
        args = parse(sys.argv[1:] if argv is None else argv)
        operation = args.pop("operation")
        legacy = args.pop("format", "agent-v1") == "legacy"
        if legacy:
            require(
                operation in READS - {"overview"} and not {"history", "activities", "discussions"} & args.keys(),
                "invalid_arguments",
            )
            require(operation == "show" or "comments" not in args, "invalid_arguments")
            if operation == "show":
                args["comments"] = True
        require(os.environ.get("STUDIO_ATPP_CONFIG"), "binding_required")
        config = Path(os.environ["STUDIO_ATPP_CONFIG"])
        names = args.pop("binding", [])
        checkout = args.pop("checkout", None)
        active = os.environ.get("STUDIO_ATPP_CHECKOUT")
        if active:
            require(checkout is None or checkout.resolve() == Path(active).resolve(), "target_mismatch")
            checkout = Path(active)
        if operation == "portfolio":
            require(not args and names and not checkout and len(set(names)) == len(names), "invalid_arguments")
            contexts = []
            for name in names:
                try:
                    contexts.append(resolve(config, binding=name))
                except (Problem, OSError, KeyError, TypeError, ValueError):
                    contexts.append(Problem("binding_required"))
            result = portfolio(contexts)
            for name, project in zip(names, result["projects"], strict=True):
                project["binding"] = name
        else:
            require(len(names) <= 1, "target_mismatch")
            binding = resolve(config, binding=names[0] if names else None, checkout=checkout)
            if "input" in args:
                require(operation in WRITES - {"resume", "recover"}, "invalid_arguments")
                args["data"] = load(args.pop("input"))
            result = run(binding, operation, **args)
    except (
        Problem,
        OSError,
        sqlite3.Error,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
        RecursionError,
    ) as exc:
        result = error(envelope(operation), exc if isinstance(exc, Problem) else Problem("invalid_input"))
    print(canonical(legacy_result(result) if legacy else result))
    return 0 if result["ok"] else 1
