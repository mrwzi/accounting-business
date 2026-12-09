#!/usr/bin/env python3
"""Create consistent SQLite snapshots without touching the source databases."""

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


DATA_ROOT = Path(os.environ.get("ACCOUNTING_DATA_ROOT", "/var/lib/accounting")).resolve()
MASTER_DB = Path(os.environ.get("ACCOUNTING_MASTER_DB_PATH", DATA_ROOT / "master.sqlite")).resolve()
BUSINESS_DIR = Path(os.environ.get("ACCOUNTING_BUSINESS_DB_DIR", DATA_ROOT / "businesses")).resolve()
PROJECT_DIR = Path(os.environ.get("ACCOUNTING_PROJECT_DIR", "/opt/accounting/current")).resolve()
DB_SUFFIXES = {".db", ".sqlite", ".sqlite3"}
SNAPSHOT_NAME = re.compile(r"^[0-9]{8}T[0-9]{6}\.[0-9]{9}Z-[0-9a-f]{40}$")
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


def _snapshot_manifest(snapshot: Path):
    snapshot = snapshot.resolve()
    manifest_path = snapshot / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Cannot read deployment backup manifest at {manifest_path}.") from exc
    if not isinstance(manifest.get("databases"), list):
        raise RuntimeError("Deployment backup manifest has no database list.")
    return snapshot, manifest


def restore_snapshot(snapshot: Path):
    """Atomically restore each database from a verified pre-migration snapshot."""
    snapshot, manifest = _snapshot_manifest(snapshot)
    database_dir = snapshot / "databases"
    restored = []
    for entry in manifest["databases"]:
        relative = Path(entry["relative_path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise RuntimeError("Backup manifest contains an unsafe path.")
        target = (DATA_ROOT / relative).resolve()
        try:
            target.relative_to(DATA_ROOT)
        except ValueError as exc:
            raise RuntimeError("Backup restore target is outside persistent storage.") from exc
        if str(target) != str(Path(entry["path"]).resolve()):
            raise RuntimeError("Backup manifest path does not match its persistent relative path.")
        source = database_dir / relative
        if not source.is_file() or _sha256(source) != entry["sha256"]:
            raise RuntimeError(f"Backup integrity check failed for {relative}.")
        with sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True) as conn:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()
            if not integrity or integrity[0] != "ok":
                raise RuntimeError(f"Backup SQLite integrity check failed for {relative}.")
        if _table_counts(source) != entry.get("counts", {}):
            raise RuntimeError(f"Backup table-count check failed for {relative}.")

        missing_parents = []
        parent = target.parent
        while parent != DATA_ROOT and not parent.exists():
            missing_parents.append(parent)
            parent = parent.parent
        if parent != DATA_ROOT and DATA_ROOT not in parent.parents:
            raise RuntimeError("Backup restore target has an invalid parent directory.")
        target.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
        temp_path = target.with_name(f".{target.name}.restore-{uuid4().hex}")
        try:
            shutil.copyfile(source, temp_path)
            os.chmod(temp_path, stat.S_IRUSR | stat.S_IWUSR)
            if target.exists():
                owner = target.stat()
                os.chown(temp_path, owner.st_uid, owner.st_gid)
            else:
                os.chown(temp_path, 10001, 10001)
            if _sha256(temp_path) != entry["sha256"]:
                raise RuntimeError(f"Restored copy verification failed for {relative}.")
            with temp_path.open("rb+") as stream:
                os.fsync(stream.fileno())
            # The service is stopped during this recovery. The snapshot already
            # includes committed WAL content, so stale failed-migration sidecars
            # must not be replayed onto the restored database.
            Path(f"{target}-wal").unlink(missing_ok=True)
            Path(f"{target}-shm").unlink(missing_ok=True)
            os.replace(temp_path, target)
            directory_fd = os.open(target.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            temp_path.unlink(missing_ok=True)
        for directory in missing_parents:
            os.chmod(directory, 0o750)
            os.chown(directory, 10001, 10001)
        restored.append(str(target))
    return restored


def prune_backups(backup_root: Path, keep_last: int = 10, max_age_days: int = 30, now=None):
    """Keep at most the newest snapshots from the last retention window."""
    if keep_last < 1 or max_age_days < 1:
        raise ValueError("Backup retention limits must be positive.")
    root = backup_root.resolve()
    if not root.exists():
        return []
    if not root.is_dir():
        raise RuntimeError(f"Backup root is not a directory: {root}")
    current_time = float(now if now is not None else datetime.now(timezone.utc).timestamp())
    snapshots = [
        path for path in root.iterdir()
        if not path.is_symlink() and path.is_dir() and SNAPSHOT_NAME.fullmatch(path.name)
    ]
    snapshots.sort(key=lambda path: (path.stat().st_mtime_ns, path.name), reverse=True)
    max_age_seconds = max_age_days * 24 * 60 * 60
    removed = []
    for index, path in enumerate(snapshots):
        too_many = index >= keep_last
        too_old = current_time - path.stat().st_mtime > max_age_seconds
        if too_many or too_old:
            shutil.rmtree(path)
            removed.append(path)
    return removed


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--destination", type=Path)
    parser.add_argument("--clone-from", type=Path)
    mode.add_argument("--restore-from", type=Path)
    mode.add_argument("--prune-backups", action="store_true")
    parser.add_argument("--backup-root", type=Path)
    parser.add_argument("--keep-last", type=int, default=10)
    parser.add_argument("--max-age-days", type=int, default=30)
    args = parser.parse_args()
    if args.clone_from:
        if not args.destination:
            parser.error("--clone-from requires --destination")
        clone_snapshot(args.clone_from, args.destination)
    elif args.restore_from:
        restored = restore_snapshot(args.restore_from)
        print(f"Restored {len(restored)} SQLite database(s) from {args.restore_from}")
    elif args.prune_backups:
        if not args.backup_root:
            parser.error("--prune-backups requires --backup-root")
        removed = prune_backups(args.backup_root, args.keep_last, args.max_age_days)
        print(f"Pruned {len(removed)} expired deployment backup(s)")
    else:
        if not args.destination:
            parser.error("--destination is required to create a backup")
        manifest = create_backup(args.destination)
        print(f"Backed up {len(manifest['databases'])} SQLite database(s) to {args.destination}")


if __name__ == "__main__":
    main()
