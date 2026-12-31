# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Local dispatch barrier. A crash in a 'sent' step permits reads only."""

import os
import sqlite3
from contextlib import closing
from pathlib import Path

from .config import Data, Problem, canonical, decode, require, uuid


class Journal:
    def __init__(self, path: Path | None, operation_id: str):
        require(path and path.is_absolute() and not path.is_symlink() and uuid(operation_id), "journal_required")
        if os.name == "posix":
            parent = path.parent.stat()
            require(parent.st_uid == os.getuid() and not parent.st_mode & 0o077, "journal_required")
        self.path = path
        self.id = operation_id

    def reserve(self, plan: Data, authority: str) -> None:
        # The directory is private too, including SQLite rollback files.
        fd = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS actions (id TEXT PRIMARY KEY, plan BLOB NOT NULL, "
                "authority TEXT NOT NULL, stage TEXT NOT NULL, comment_id TEXT, item_id TEXT)"
            )
            try:
                db.execute(
                    "INSERT INTO actions(id,plan,authority,stage) VALUES (?,?,?,'prepared')",
                    (self.id, canonical(plan).encode(), authority),
                )
            except sqlite3.IntegrityError:
                raise Problem("already_dispatched") from None

    def read(self) -> tuple[Data, str, str | None, str | None]:
        require(self.path.is_file(), "journal_required")
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT plan,stage,comment_id,item_id FROM actions WHERE id=?", (self.id,)).fetchone()
        require(row, "journal_required")
        return decode(row[0]), row[1], row[2], row[3]

    def advance(self, old: str, new: str, *, comment_id: str | None = None, item_id: str | None = None) -> None:
        with closing(sqlite3.connect(self.path)) as db, db:
            changed = db.execute(
                "UPDATE actions SET stage=?,comment_id=COALESCE(?,comment_id),item_id=COALESCE(?,item_id) "
                "WHERE id=? AND stage=?",
                (new, comment_id, item_id, self.id, old),
            )
            require(changed.rowcount == 1, "already_dispatched")
