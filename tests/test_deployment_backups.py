"""Non-destructive snapshot and persistent-path guards for production rollout."""

import hashlib
import os
import sqlite3
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timedelta, timezone


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import backup_databases  # noqa: E402


class DeploymentBackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="accounting-backup-test-")
        self.root = Path(self.tmp.name)
        self.master = self.root / "master.sqlite"
        self.businesses = self.root / "businesses"
        self.businesses.mkdir()
        self.tenant = self.businesses / "private.db"
        with sqlite3.connect(self.master) as conn:
            conn.execute("CREATE TABLE businesses (id INTEGER PRIMARY KEY, name TEXT, database_path TEXT)")
            conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT)")
            conn.execute("CREATE TABLE custom_customer_metadata (id INTEGER PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO users VALUES (1, 'owner')")
            conn.execute("INSERT INTO custom_customer_metadata VALUES (1, 'keep me')")
            conn.execute("INSERT INTO businesses VALUES (1, 'Private Books', ?)", (str(self.tenant),))
        with sqlite3.connect(self.tenant) as conn:
            conn.execute("CREATE TABLE revenue (id INTEGER PRIMARY KEY, amount TEXT)")
            conn.execute("INSERT INTO revenue VALUES (1, '250.00')")

        backup_databases.DATA_ROOT = self.root.resolve()
        backup_databases.MASTER_DB = self.master.resolve()
        backup_databases.BUSINESS_DIR = self.businesses.resolve()
        backup_databases.PROJECT_DIR = self.root.resolve()

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def test_backup_and_preflight_clone_leave_original_databases_unchanged(self):
        original_digests = {path: self._digest(path) for path in (self.master, self.tenant)}
        snapshot = self.root / "backups" / "snapshot"
        manifest = backup_databases.create_backup(snapshot)
        master_counts = next(item["counts"] for item in manifest["databases"] if item["path"] == str(self.master))
        self.assertEqual(master_counts["custom_customer_metadata"], 1)
        clone = self.root / "migration-copy"
        backup_databases.clone_snapshot(snapshot, clone)

        self.assertEqual({path: self._digest(path) for path in original_digests}, original_digests)
        self.assertEqual((clone / "master.sqlite").is_file(), True)
        self.assertEqual((clone / "businesses" / "private.db").is_file(), True)
        with sqlite3.connect(clone / "businesses" / "private.db") as conn:
            self.assertEqual(conn.execute("SELECT amount FROM revenue WHERE id=1").fetchone()[0], "250.00")
        cli_clone = self.root / "migration-copy-cli"
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "backup_databases.py"), "--clone-from", str(snapshot), "--destination", str(cli_clone)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((cli_clone / "businesses" / "private.db").is_file())

    def test_database_outside_persistent_root_blocks_deployment(self):
        outside = self.root.parent / f"outside-{self.root.name}.db"
        with sqlite3.connect(self.master) as conn:
            conn.execute("UPDATE businesses SET database_path = ?", (str(outside),))
        try:
            with self.assertRaisesRegex(RuntimeError, "outside"):
                backup_databases.database_paths()
        finally:
            outside.unlink(missing_ok=True)

    def test_failed_migration_recovery_restores_all_databases_from_snapshot(self):
        snapshot = self.root / "backups" / (
            "20261209T092517.000000000Z-" + "a" * 40
        )
        backup_databases.create_backup(snapshot)

        with sqlite3.connect(self.master) as conn:
            conn.execute("UPDATE custom_customer_metadata SET value = 'partially migrated'")
            conn.execute("DROP TABLE users")
        with sqlite3.connect(self.tenant) as conn:
            conn.execute("DELETE FROM revenue")
            conn.execute("CREATE TABLE failed_migration_marker (value TEXT)")

        restored = backup_databases.restore_snapshot(snapshot)
        self.assertEqual(set(restored), {str(self.master), str(self.tenant)})
        with sqlite3.connect(self.master) as conn:
            self.assertEqual(conn.execute("SELECT value FROM custom_customer_metadata").fetchone()[0], "keep me")
            self.assertIsNotNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='users'").fetchone())
        with sqlite3.connect(self.tenant) as conn:
            self.assertEqual(conn.execute("SELECT amount FROM revenue WHERE id=1").fetchone()[0], "250.00")
            self.assertIsNone(conn.execute("SELECT 1 FROM sqlite_master WHERE name='failed_migration_marker'").fetchone())

    def test_deployment_backups_are_bounded_by_count_and_age(self):
        backup_root = self.root / "retained-backups"
        backup_root.mkdir()
        now = datetime(2026, 12, 9, tzinfo=timezone.utc)
        snapshots = []
        for days_ago in range(12):
            stamp = now - timedelta(days=days_ago)
            name = stamp.strftime("%Y%m%dT%H%M%S") + f".{stamp.microsecond * 1000:09d}Z-{'%040x' % days_ago}"
            path = backup_root / name
            path.mkdir()
            timestamp = stamp.timestamp()
            os.utime(path, (timestamp, timestamp))
            snapshots.append(path)
        unrelated = backup_root / "do-not-remove"
        unrelated.mkdir()

        removed = backup_databases.prune_backups(backup_root, keep_last=10, max_age_days=30, now=now.timestamp())
        self.assertEqual(len(removed), 2)
        self.assertTrue(all(path.is_dir() for path in snapshots[:10]))
        self.assertTrue(all(not path.exists() for path in snapshots[10:]))
        self.assertTrue(unrelated.is_dir())

        too_old = backup_root / ("20261020T000000.000000000Z-" + "f" * 40)
        too_old.mkdir()
        old_time = (now - timedelta(days=50)).timestamp()
        os.utime(too_old, (old_time, old_time))
        removed_old = backup_databases.prune_backups(backup_root, keep_last=10, max_age_days=30, now=now.timestamp())
        self.assertEqual(removed_old, [too_old])

    def test_deployment_restores_snapshot_before_restarting_after_migration_failure(self):
        deploy_script = (ROOT / "scripts" / "accounting-deploy").read_text(encoding="utf-8")
        self.assertIn("live_migration_started && ! live_migration_complete", deploy_script)
        self.assertIn('--restore-from "$snapshot"', deploy_script)
        self.assertIn("restart_safe=0", deploy_script)
        self.assertIn("restart_safe=1", deploy_script)
        self.assertIn("if (( was_active && ! deployment_complete && restart_safe )); then", deploy_script)

    def test_migration_rehearsal_uses_disk_and_a_bounded_memory_limit(self):
        deploy_script = (ROOT / "scripts" / "accounting-deploy").read_text(encoding="utf-8")
        self.assertIn('preflight_dir="/var/tmp/accounting-preflight-', deploy_script)
        self.assertIn("--memory=384m", deploy_script)
        self.assertNotIn('preflight_dir="/run/accounting-preflight-', deploy_script)


if __name__ == "__main__":
    unittest.main()
