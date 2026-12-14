"""Small regression suite for setup, wallet mapping, and backup recovery."""

import io
import os
import re
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_IMPORT_DATA = tempfile.TemporaryDirectory(prefix="accounting-test-import-")
os.environ["ACCOUNTING_MASTER_DB_PATH"] = str(Path(_IMPORT_DATA.name) / "master.sqlite")
os.environ["ACCOUNTING_BUSINESS_DB_DIR"] = str(Path(_IMPORT_DATA.name) / "businesses")
os.environ["SECRET_KEY"] = "test-only-accounting-key-8d81b6ae42fc92d4c0d016c1f"
os.environ["ALLOW_SIGNUPS"] = "0"

import app as accounting_app  # noqa: E402


class AccountingWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="accounting-test-")
        base = Path(self.tmp.name)
        accounting_app.db.DB_PATH = base / "master.sqlite"
        accounting_app.BUSINESS_DB_DIR = base / "businesses"
        accounting_app.db.init_db()
        accounting_app.app.config.update(TESTING=True)
        self.client = accounting_app.app.test_client()
        self.client.get("/setup")
        self._create_owner()

    def tearDown(self):
        self.tmp.cleanup()

    def _csrf(self, path="/tools"):
        response = self.client.get(path)
        match = re.search(rb'name="csrf_token" value="([^"]+)"', response.data)
        self.assertIsNotNone(match, f"CSRF token missing from {path}")
        return match.group(1).decode()

    def _create_owner(self):
        token = self._csrf("/setup")
        response = self.client.post("/setup", data={
            "csrf_token": token,
            "username": "test-owner",
            "business_name": "Northwind Books",
            "reporting_currency": "USD",
            "password": "TestOwnerPassword-481!",
            "confirm_password": "TestOwnerPassword-481!",
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)

    def _rows(self, sql, params=()):
        conn = accounting_app.db.master_connect()
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def _add_income(self, key="test-income"):
        token = self._csrf("/revenue/new")
        return self.client.post("/revenue/new", data={
            "csrf_token": token,
            "idempotency_key": key,
            "entry_date": "2026-12-06",
            "amount_original": "250",
            "profit_kept_amount": "250",
            "currency": "USD",
            "fx_to_usd": "1",
            "collected_by": "Owner",
            "product": "general_income",
            "payment_method": "Cash",
            "note": "Test consulting income",
        }, follow_redirects=True)

    def test_setup_captures_business_name_without_demo_product_seed(self):
        businesses = self._rows("SELECT name FROM businesses")
        self.assertEqual([row["name"] for row in businesses], ["Northwind Books"])
        self.assertEqual(accounting_app.db.fetch_products(include_archived=True), [])
        response = self.client.get("/revenue/new")
        self.assertIn(b"General income", response.data)
        self.assertNotIn(b"Avast Pro Antivirus", response.data)

    def test_new_income_and_expense_start_with_today(self):
        today = date.today().isoformat().encode()
        income_path = next(rule.rule for rule in accounting_app.app.url_map.iter_rules("new_revenue") if "GET" in rule.methods)
        expense_path = next(rule.rule for rule in accounting_app.app.url_map.iter_rules("new_expense") if "GET" in rule.methods)
        income = self.client.get(income_path)
        expense = self.client.get(expense_path)
        self.assertIn(b'name="entry_date" type="date" value="' + today + b'" required', income.data)
        self.assertIn(b'name="entry_date" type="date" value="' + today + b'" required', expense.data)

    def test_logout_requires_post_and_csrf(self):
        self.assertEqual(self.client.get("/logout").status_code, 405)
        self.assertEqual(self.client.post("/logout").status_code, 403)
        token = self._csrf("/")
        response = self.client.post("/logout", data={"csrf_token": token})
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response.headers["Location"])
        self.assertEqual(self.client.get("/").status_code, 302)

    def test_accounting_has_no_external_payment_ingest_route(self):
        response = self.client.get("/api/integrations/confirmed-payment")
        self.assertEqual(response.status_code, 404)

    def test_business_name_can_be_changed_in_settings(self):
        response = self.client.post("/tools", data={
            "csrf_token": self._csrf("/tools"),
            "action": "profile",
            "business_name": "Northwind Studio",
        }, follow_redirects=True)
        self.assertIn(b"Business name saved.", response.data)
        self.assertEqual(self._rows("SELECT name FROM businesses")[0]["name"], "Northwind Studio")

    def test_wallet_payment_methods_are_unique_and_visible(self):
        token = self._csrf("/accounts")
        response = self.client.post("/accounts", data={
            "csrf_token": token,
            "action": "add",
            "account_type": "wallet",
            "name": "Main Bank",
            "starting_balance": "500",
            "starting_balance_date": "2026-12-06",
        }, follow_redirects=True)
        self.assertIn(b"Main Bank&#39; added.", response.data)
        bank = next(row for row in accounting_app.db.fetch_accounts() if row["name"] == "Main Bank")
        self.assertEqual(set(bank["payment_method"].split(",")), {"Card", "Other"})
        with self.assertRaisesRegex(ValueError, "already tracked by Main Bank"):
            accounting_app.db.insert_account("Second Card", "Card", 0, "2026-12-06")
        inactive = accounting_app.db.insert_account("Old Cash Wallet", "Cash", 0, "2026-12-06")
        accounting_app.db.set_account_active(inactive, False, "test-owner")
        accounting_app.db.insert_account("Current Cash Wallet", "Cash", 0, "2026-12-06")
        with self.assertRaisesRegex(ValueError, "already tracked by Current Cash Wallet"):
            accounting_app.db.set_account_active(inactive, True, "test-owner")
        page = self.client.get("/accounts")
        self.assertIn(b"Main Bank", page.data)
        self.assertIn(b"Stripe balance / clearing", page.data)
        self.assertIn(b"Tracks", page.data)

    def test_restore_replaces_ledger_but_preserves_user_and_workspace(self):
        self._add_income("backup-income")
        backup = self.client.get("/export/backup-db")
        self.assertEqual(backup.status_code, 200)
        backup_bytes = backup.data
        backup.close()
        self.assertGreater(len(backup_bytes), 1000)
        self._add_income("later-income")
        self.assertEqual(len(self._rows("SELECT id FROM revenue WHERE status='posted'")), 2)

        token = self._csrf("/tools")
        response = self.client.post("/tools", data={
            "csrf_token": token,
            "action": "restore_backup",
            "confirm_restore": "RESTORE",
            "backup_file": (io.BytesIO(backup_bytes), "business-accounting-backup.db"),
        }, content_type="multipart/form-data", follow_redirects=True)
        self.assertIn(b"Workspace backup restored.", response.data)
        self.assertEqual(len(self._rows("SELECT id FROM revenue WHERE status='posted'")), 1)
        self.assertEqual(len(self._rows("SELECT id FROM users WHERE username='test-owner'")), 1)
        self.assertEqual(self._rows("SELECT COUNT(*) AS total FROM business_members")[0]["total"], 1)
        self.assertTrue(self.client.get("/").status_code == 200)
        self.assertGreater(self._rows("SELECT COUNT(*) AS total FROM audit_log WHERE event_type='restore'")[0]["total"], 0)

    def test_invalid_backup_does_not_change_records(self):
        self._add_income("protected-income")
        before = len(self._rows("SELECT id FROM revenue WHERE status='posted'"))
        token = self._csrf("/tools")
        unconfirmed = self.client.post("/tools", data={
            "csrf_token": token,
            "action": "restore_backup",
            "confirm_restore": "restore",
        }, follow_redirects=True)
        self.assertIn(b"Type RESTORE exactly to confirm", unconfirmed.data)
        self.assertEqual(len(self._rows("SELECT id FROM revenue WHERE status='posted'")), before)
        response = self.client.post("/tools", data={
            "csrf_token": token,
            "action": "restore_backup",
            "confirm_restore": "RESTORE",
            "backup_file": (io.BytesIO(b"not a database"), "broken.db"),
        }, content_type="multipart/form-data", follow_redirects=True)
        self.assertIn(b"not a valid Accounting workspace backup", response.data)
        self.assertEqual(len(self._rows("SELECT id FROM revenue WHERE status='posted'")), before)


if __name__ == "__main__":
    unittest.main()
