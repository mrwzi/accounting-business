"""Deployment-oriented checks for signup controls and tenant isolation."""

import os
import re
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_IMPORT_DATA = tempfile.TemporaryDirectory(prefix="accounting-deploy-test-import-")
os.environ["ACCOUNTING_MASTER_DB_PATH"] = str(Path(_IMPORT_DATA.name) / "master.sqlite")
os.environ["ACCOUNTING_BUSINESS_DB_DIR"] = str(Path(_IMPORT_DATA.name) / "businesses")
os.environ["SECRET_KEY"] = "deployment-tests-only-key-4920e1f406e1a55b-7b2d74afc6d1442d8d0f"
os.environ["ALLOW_SIGNUPS"] = "0"
os.environ["TRUST_PROXY"] = "0"

import app as accounting_app  # noqa: E402


class DeploymentGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="accounting-deploy-test-")
        root = Path(self.tmp.name)
        accounting_app.db.DB_PATH = root / "master.sqlite"
        accounting_app.BUSINESS_DB_DIR = root / "businesses"
        accounting_app.db.init_db()
        accounting_app._init_business_registry()
        accounting_app.app.config.update(TESTING=True)
        self.client = accounting_app.app.test_client()
        self.client.get("/setup")
        self._create_owner()

    def tearDown(self):
        os.environ["ALLOW_SIGNUPS"] = "0"
        self.tmp.cleanup()

    def _csrf(self, client, path):
        response = client.get(path)
        match = re.search(rb'name="csrf_token" value="([^"]+)"', response.data)
        self.assertIsNotNone(match, f"CSRF token missing from {path}")
        return match.group(1).decode()

    def _create_owner(self):
        token = self._csrf(self.client, "/setup")
        response = self.client.post("/setup", data={
            "csrf_token": token,
            "username": "deployment-owner",
            "business_name": "Deployment Owner Books",
            "reporting_currency": "USD",
            "password": "OwnerDeploymentPassword-4920!",
            "confirm_password": "OwnerDeploymentPassword-4920!",
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)

    def _rows(self, sql, params=()):
        conn = accounting_app.db.master_connect()
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def test_health_check_is_public_and_does_not_leak_workspace_data(self):
        response = self.client.get("/healthz")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"status": "ok"})
        self.assertNotIn(b"master.sqlite", response.data)

    def test_public_signup_is_disabled_by_default(self):
        os.environ["ALLOW_SIGNUPS"] = "0"
        response = self.client.get("/signup")
        self.assertIn(b"Sign-ups are disabled", response.data)
        self.assertNotIn(b"name=\"password\"", response.data)
        # Even a direct POST must not create an account when signup is off.
        response = self.client.post("/signup", data={
            "username": "uninvited-user",
            "password": "UninvitedAccountPassword-4920!",
            "confirm_password": "UninvitedAccountPassword-4920!",
        }, follow_redirects=True)
        self.assertIn(response.status_code, {200, 400})
        self.assertEqual(self._rows("SELECT id FROM users WHERE username = ?", ("uninvited-user",)), [])

    def test_new_workspace_has_a_separate_ledger(self):
        token = self._csrf(self.client, "/businesses/new")
        response = self.client.post("/businesses/new", data={
            "csrf_token": token,
            "name": "Private Books",
            "reporting_currency": "USD",
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)

        row = self._rows("SELECT id, database_path FROM businesses WHERE name = ?", ("Private Books",))[0]
        tenant_path = Path(row["database_path"])
        self.assertTrue(tenant_path.is_file())
        self.assertNotEqual(tenant_path.resolve(), accounting_app.db.DB_PATH.resolve())

        token = accounting_app.db.set_active_database(tenant_path)
        try:
            accounting_app.db.add_product("Private-only service")
            tenant_products = accounting_app.db.fetch_products()
        finally:
            accounting_app.db.reset_active_database(token)
        self.assertEqual([product["name"] for product in tenant_products], ["Private-only service"])
        self.assertEqual(accounting_app.db.fetch_products(), [])

    def test_public_signup_creates_an_independent_owner_workspace(self):
        workspace_token = self._csrf(self.client, "/businesses/new")
        created = self.client.post("/businesses/new", data={
            "csrf_token": workspace_token,
            "name": "Owner private books",
            "reporting_currency": "USD",
        }, follow_redirects=True)
        self.assertEqual(created.status_code, 200)
        private_workspace = self._rows(
            "SELECT id FROM businesses WHERE name = ?", ("Owner private books",)
        )[0]["id"]

        os.environ["ALLOW_SIGNUPS"] = "1"
        member_client = accounting_app.app.test_client()
        token = self._csrf(member_client, "/signup")
        response = member_client.post("/signup", data={
            "csrf_token": token,
            "username": "new-member",
            "business_name": "New Member Books",
            "reporting_currency": "USD",
            "password": "NewMemberAccountPassword-4920!",
            "confirm_password": "NewMemberAccountPassword-4920!",
        }, follow_redirects=True)
        self.assertEqual(response.status_code, 200)
        role = self._rows(
            """SELECT bm.role, bm.business_id, b.name, b.database_path FROM business_members bm
               JOIN businesses b ON b.id = bm.business_id JOIN users u ON u.id = bm.user_id
               WHERE u.username = ?""", ("new-member",)
        )
        self.assertEqual([row["role"] for row in role], ["owner"])
        self.assertEqual(role[0]["name"], "New Member Books")
        self.assertNotEqual(int(role[0]["business_id"]), int(private_workspace))
        new_ledger = Path(role[0]["database_path"])
        self.assertTrue(new_ledger.is_file())
        token = self._csrf(member_client, "/tools")
        denied = member_client.post(
            f"/businesses/{private_workspace}/select",
            data={"csrf_token": token},
        )
        self.assertEqual(denied.status_code, 404)
        self.assertIsNone(accounting_app._business_for_user("new-member", private_workspace))
        self.assertEqual(member_client.get("/tools").status_code, 200)

    def test_first_admin_setup_is_atomic_under_parallel_requests(self):
        conn = accounting_app.db.master_connect()
        try:
            conn.execute("DELETE FROM business_members")
            conn.execute("DELETE FROM businesses")
            conn.execute("DELETE FROM users")
            conn.commit()
        finally:
            conn.close()

        clients = [accounting_app.app.test_client(), accounting_app.app.test_client()]
        tokens = [self._csrf(client, "/setup") for client in clients]

        def submit(index):
            return clients[index].post("/setup", data={
                "csrf_token": tokens[index],
                "username": f"first-owner-{index}",
                "business_name": f"First Business {index}",
                "reporting_currency": "USD",
                "password": f"FirstAdminPassword-{index}-4920!",
                "confirm_password": f"FirstAdminPassword-{index}-4920!",
            })

        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(submit, range(2)))
        self.assertTrue(all(response.status_code in {302, 400} for response in responses))
        users = self._rows("SELECT username, is_owner FROM users")
        self.assertEqual(len(users), 1)
        self.assertEqual(sum(int(row["is_owner"]) for row in users), 1)
        roles = self._rows("SELECT role FROM business_members")
        self.assertEqual([row["role"] for row in roles], ["owner"])


if __name__ == "__main__":
    unittest.main()
