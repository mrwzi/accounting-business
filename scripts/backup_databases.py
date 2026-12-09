#!/usr/bin/env python3
"""Create consistent SQLite snapshots without touching the source databases."""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path


DATA_ROOT = Path(os.environ.get("ACCOUNTING_DATA_ROOT", "/var/lib/accounting")).resolve()
MASTER_DB = Path(os.environ.get("ACCOUNTING_MASTER_DB_PATH", DATA_ROOT / "master.sqlite")).resolve()
BUSINESS_DIR = Path(os.environ.get("ACCOUNTING_BUSINESS_DB_DIR", DATA_ROOT / "businesses")).resolve()
PROJECT_DIR = Path(os.environ.get("ACCOUNTING_PROJECT_DIR", "/opt/accounting/current")).resolve()
DB_SUFFIXES = {".db", ".sqlite", ".sqlite3"}
def _inside_data_root(path: Path) -> Path:
    resolved = path.resolve()
    try:
        relative = resolved.relative_to(DATA_ROOT)
    except ValueError as exc:
        raise RuntimeError(
            f"Database {resolved} is outside {DATA_ROOT}; migrate it to persistent storage before deployment."
        ) from exc
    if not relative.parts:
        raise RuntimeError("The database path cannot be the data directory itself.")
    return relative


def database_paths():
    paths = set()
    if MASTER_DB.exists():
        paths.add(MASTER_DB)

    if BUSINESS_DIR.exists():
        paths.update(path.resolve() for path in BUSINESS_DIR.rglob("*") if path.is_file() and path.suffix.lower() in DB_SUFFIXES)

    if MASTER_DB.exists():
        try:
            with sqlite3.connect(f"{MASTER_DB.as_uri()}?mode=ro", uri=True) as conn:
                exists = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='businesses'"
                ).fetchone()
                if exists:
                    for (stored_path,) in conn.execute("SELECT database_path FROM businesses"):
                        if not stored_path:
                            continue
                        stored = Path(stored_path)
                        resolved = stored if stored.is_absolute() else PROJECT_DIR / stored
                        if not resolved.is_file():
                            raise RuntimeError(
                                f"Workspace database {resolved} is missing; deployment stopped to protect workspace access."
                            )
                        paths.add(resolved.resolve())
        except sqlite3.DatabaseError as exc:
            raise RuntimeError(f"Cannot inspect workspace registry at {MASTER_DB}.") from exc

    for path in paths:
        _inside_data_root(path)
    return sorted(paths)


def _table_counts(path: Path):
    with sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True) as conn:
        tables = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )]
        counts = {}
        for name in tables:
            quoted_name = '"' + name.replace('"', '""') + '"'
            counts[name] = conn.execute(f"SELECT COUNT(*) FROM {quoted_name}").fetchone()[0]
        return counts


def _sha256(path: Path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def create_backup(destination: Path):
    destination = destination.resolve()
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    database_dir = destination / "databases"
    database_dir.mkdir(mode=0o700)
    manifest = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "data_root": str(DATA_ROOT),
        "databases": [],
    }
    try:
        for source in database_paths():
            relative = _inside_data_root(source)
            backup_file = database_dir / relative
            backup_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with sqlite3.connect(source, timeout=30) as source_conn:
                with sqlite3.connect(backup_file) as backup_conn:
                    source_conn.backup(backup_conn)
            manifest["databases"].append({
                "path": str(source),
                "relative_path": relative.as_posix(),
                "sha256": _sha256(backup_file),
                "counts": _table_counts(backup_file),
            })
        (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        os.chmod(destination / "manifest.json", 0o600)
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    return manifest


def clone_snapshot(snapshot: Path, destination: Path):
    snapshot, destination = snapshot.resolve(), destination.resolve()
    if destination.exists():
        raise RuntimeError(f"Migration preflight directory already exists: {destination}")
    manifest_path = snapshot / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    database_dir = snapshot / "databases"
    destination.mkdir(mode=0o700, parents=True)
    try:
        for entry in manifest["databases"]:
            relative = Path(entry["relative_path"])
            if relative.is_absolute() or ".." in relative.parts:
                raise RuntimeError("Backup manifest contains an unsafe path.")
            source = database_dir / relative
            if _sha256(source) != entry["sha256"]:
                raise RuntimeError(f"Backup integrity check failed for {relative}.")
            target = destination / relative
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copy2(source, target)
        os.chmod(destination, 0o755)
    except Exception:
        shutil.rmtree(destination, ignore_errors=True)
        raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--clone-from", type=Path)
    args = parser.parse_args()
    if args.clone_from:
        clone_snapshot(args.clone_from, args.destination)
    else:
        manifest = create_backup(args.destination)
        print(f"Backed up {len(manifest['databases'])} SQLite database(s) to {args.destination}")


if __name__ == "__main__":
    main()
