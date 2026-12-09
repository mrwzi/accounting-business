"""Non-destructive snapshot and persistent-path guards for production rollout."""

import hashlib
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path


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

    def test_database_outside_persistent_root_blocks_deployment(self):
        outside = self.root.parent / f"outside-{self.root.name}.db"
        with sqlite3.connect(self.master) as conn:
            conn.execute("UPDATE businesses SET database_path = ?", (str(outside),))
        try:
            with self.assertRaisesRegex(RuntimeError, "outside"):
                backup_databases.database_paths()
        finally:
            outside.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
