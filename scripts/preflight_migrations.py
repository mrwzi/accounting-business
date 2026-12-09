#!/usr/bin/env python3
"""Apply current additive SQLite migrations to every workspace and verify integrity."""

import json
import os
import sqlite3
from pathlib import Path

import app


def _check(path: Path):
    with sqlite3.connect(path) as conn:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()
        if not integrity or integrity[0] != "ok":
            raise RuntimeError(f"SQLite integrity check failed for {path}.")
        foreign_keys = conn.execute("PRAGMA foreign_key_check").fetchall()
        if foreign_keys:
            raise RuntimeError(f"Foreign key check failed for {path}.")


def main():
    manifest_path = os.environ.get("ACCOUNTING_PREFLIGHT_MANIFEST")
    before = {}
    if manifest_path:
        manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        before = {entry["path"]: entry["counts"] for entry in manifest["databases"]}

    app.db.init_db()
    master = app.db.master_connect()
    try:
        business_paths = [row[0] for row in master.execute(
            "SELECT database_path FROM businesses WHERE database_path <> ''"
        ).fetchall()]
    finally:
        master.close()

    paths = {app.db.DB_PATH.resolve()}
    for value in business_paths:
        stored = Path(value)
        resolved = stored if stored.is_absolute() else app.PROJECT_DIR / stored
        paths.add(resolved.resolve())

    for path in sorted(paths):
        if not path.is_file():
            raise RuntimeError(f"Workspace database is missing during migration preflight: {path}")
        token = app.db.set_active_database(path)
        try:
            app.db.init_db()
        finally:
            app.db.reset_active_database(token)
        _check(path)

        old_counts = before.get(str(path), {})
        with sqlite3.connect(path) as conn:
            for table, old_count in old_counts.items():
                quoted_table = '"' + table.replace('"', '""') + '"'
                new_count = conn.execute(f"SELECT COUNT(*) FROM {quoted_table}").fetchone()[0]
                if new_count < old_count:
                    raise RuntimeError(
                        f"Migration removed rows from {table} in {path}; deployment stopped."
                    )
    print(f"Migration preflight passed for {len(paths)} database(s).")


if __name__ == "__main__":
    main()
