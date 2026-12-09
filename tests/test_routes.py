import re
import unittest

from app import create_app
from app.config import TestingConfig
from app.extensions import db
from app.services.seed import seed_database


class TestRoutesAndWorkflows(unittest.TestCase):
    def setUp(self):
        self.app = create_app(TestingConfig)
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()
        seed_database(reset=True, actor="RouteTest")
        self.client = self.app.test_client()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        self.ctx.pop()

    def _get_csrf(self, html_text: str) -> str:
        match = re.search(r'name="csrf_token"\s+value="([^"]+)"', html_text)
        return match.group(1) if match else ""

    def _demo_login(self, role="admin"):
        resp = self.client.get("/login")
        token = self._get_csrf(resp.get_data(as_text=True))
        return self.client.post(
            "/login",
            data={"csrf_token": token, "role_key": role},
            follow_redirects=True,
        )

    def test_csrf_blocks_unauthenticated_post_without_token(self):
        resp = self.client.post("/login", data={"role_key": "admin"})
        self.assertEqual(resp.status_code, 403)

    def test_all_core_pages_and_csv_downloads(self):
        login_resp = self._demo_login("admin")
        self.assertEqual(login_resp.status_code, 200)
        self.assertIn(b"MediGuard AI", login_resp.data)

        pages = [
            "/",
            "/facilities",
            "/facilities/1",
            "/inventory",
            "/medicines/1",
            "/predictions",
            "/expiry",
            "/redistribution",
            "/procurement",
            "/ai-center",
            "/reports",
            "/settings",
            "/api/dashboard-charts",
            "/api/medicine/1/chart",
            "/api/batches/1",
        ]
        for url in pages:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, f"Failed on {url}")

        for rtype in ["inventory", "predictions", "expiry", "redistribution", "procurement", "audit"]:
            r = self.client.get(f"/reports/download/{rtype}")
            self.assertEqual(r.status_code, 200)
            self.assertIn("text/csv", r.content_type)

    def test_end_to_end_ui_workflows_and_demo_reset(self):
        self._demo_login("admin")

        # 1. Inspect Redistribution page & approve/complete first pending proposal
        r = self.client.get("/redistribution")
        self.assertEqual(r.status_code, 200)
        token = self._get_csrf(r.get_data(as_text=True))

        from app.models import TransferProposal

        prop = TransferProposal.query.filter_by(status="pending").first()
        self.assertIsNotNone(prop)

        approve_resp = self.client.post(
            f"/redistribution/{prop.id}/status",
            data={"csrf_token": token, "status": "approved", "note": "Approved in test"},
            follow_redirects=True,
        )
        self.assertEqual(approve_resp.status_code, 200)
        self.assertIn(b"updated to approved", approve_resp.data)

        complete_resp = self.client.post(
            f"/redistribution/{prop.id}/status",
            data={"csrf_token": token, "status": "completed", "note": "Completed in test"},
            follow_redirects=True,
        )
        self.assertEqual(complete_resp.status_code, 200)
        self.assertIn(b"updated to completed", complete_resp.data)

        # 2. Reset Demo Scenario via POST
        reset_resp = self.client.post(
            "/demo-reset",
            data={"csrf_token": token, "next": "/"},
            follow_redirects=True,
        )
        self.assertEqual(reset_resp.status_code, 200)
        self.assertIn(b"Demo Scenario reset successfully", reset_resp.data)

        # 3. Verify Read-Only Auditor cannot mutate
        self._demo_login("viewer")
        r_view = self.client.get("/settings")
        v_token = self._get_csrf(r_view.get_data(as_text=True))
        blocked = self.client.post(
            "/demo-reset",
            data={"csrf_token": v_token},
            follow_redirects=True,
        )
        self.assertEqual(blocked.status_code, 200)
        self.assertIn(b"Read-Only Auditor demo role cannot modify", blocked.data)


if __name__ == "__main__":
    unittest.main()
