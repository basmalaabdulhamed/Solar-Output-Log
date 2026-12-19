import datetime
import os
import re
import sys
import types
import unittest
from werkzeug.security import generate_password_hash


class _MockCursor:
    def __init__(self, rows):
        self._rows = rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class _MockConn:
    def __init__(self, users_by_name):
        self.users_by_name = users_by_name
        self.users_by_id = {u["id"]: u for u in users_by_name.values()}
        self.closed = False
        self.committed = False
        self.queries = []

    def execute(self, sql, params=()):
        self.queries.append((sql.strip(), params))
        if "INSERT INTO readings" in sql:
            return _MockCursor([])
        if "FROM users" in sql and "WHERE username = %s" in sql:
            u = self.users_by_name.get(params[0])
            if not u:
                return _MockCursor([])
            return _MockCursor([(u["id"], u["username"], u["password_hash"], u["role"], u["is_active"])])

        if "FROM users" in sql and "WHERE id = %s" in sql:
            u = self.users_by_id.get(params[0])
            if not u:
                return _MockCursor([])
            return _MockCursor([(u["id"], u["username"], u["role"], u["is_active"])])

        if "WITH plant_counts AS" in sql:
            return _MockCursor([(1, "Upper Egypt", 1, 1, 60.0, 60.0)])
        if "WITH plant_readings AS" in sql:
            return _MockCursor([(1, "Benban 1", "Upper Egypt", 1, 60.0, 60.0)])
        if "FILTER (WHERE region_id IS NULL" in sql:
            return _MockCursor([(0, 0.0, 1, 60.0, 60.0)])
        if "SELECT 1" in sql:
            return _MockCursor([(1,)])
        if "COALESCE(SUM(daily_total), 0)" in sql:
            return _MockCursor([(100.0, 50.0)])
        if "COALESCE(SUM(output_kwh), 0)" in sql:
            return _MockCursor([(100.0,)])
        if "COALESCE(AVG(daily_total), 0)" in sql and "COUNT(*)" in sql:
            return _MockCursor([(50.0, 2)])
        if "COALESCE(AVG(daily_total), 0)" in sql:
            return _MockCursor([(50.0,)])
        if "COUNT(DISTINCT panel_name)" in sql:
            return _MockCursor([(2,)])
        if "COALESCE(MAX(daily_total), 0)" in sql:
            return _MockCursor([(60.0,)])
        if "LIMIT 7" in sql:
            return _MockCursor([(datetime.date(2026, 12, 6), 60.0)])
        if "LIMIT 5" in sql:
            return _MockCursor([(datetime.date(2026, 12, 6), "INV-1", 60.0)])
        if "DATE_TRUNC('month', MAX(reading_date))" in sql:
            return _MockCursor([(datetime.date(2026, 12, 1),)])
        if "ORDER BY daily_total DESC" in sql:
            return _MockCursor([(datetime.date(2026, 12, 6), 60.0)])
        if "ORDER BY daily_total ASC" in sql:
            return _MockCursor([(datetime.date(2026, 12, 5), 40.0)])
        if "SELECT id FROM regions WHERE id = %s" in sql:
            return _MockCursor([(params[0],)] if params[0] == 1 else [])
        if "SELECT id, region_id FROM plants WHERE id = %s" in sql:
            return _MockCursor([(params[0], 1)] if params[0] == 1 else [])
        if "FROM regions r" in sql and "LEFT JOIN plants p" in sql:
            return _MockCursor([(1, "Upper Egypt", datetime.date(2026, 12, 1), 1)])
        if "FROM plants p" in sql and "JOIN regions r" in sql:
            return _MockCursor([(1, "Benban 1", 1, "Upper Egypt", datetime.date(2026, 12, 1))])
        if "SELECT DISTINCT panel_name" in sql:
            return _MockCursor([("INV-1",)])
        if "SELECT COUNT(*)" in sql:
            return _MockCursor([(1,)])
        if "LIMIT %s OFFSET %s" in sql:
            return _MockCursor([(datetime.date(2026, 12, 6), "INV-1", 60.0, "OK", 22.0, 35.0, 0.6, 0.9, 10, 1, 1, "Upper Egypt", "Benban 1")])
        if "DATE_TRUNC('month', reading_date)" in sql:
            return _MockCursor([(datetime.date(2026, 12, 1), 100.0)])
        if "GROUP BY panel_name" in sql:
            return _MockCursor([("INV-1", 60.0, 1, 60.0)])
        return _MockCursor([(0,)])

    def commit(self):
        self.committed = True

    def close(self):
        self.closed = True


def _extract_csrf(html: str) -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert m, "CSRF token not found in HTML"
    return m.group(1)


class AuthAndRbacTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["SECRET_KEY"] = "test-secret-key-for-unit-tests-only"
        os.environ.pop("PREVIEW_MODE", None)
        import app as app_pkg
        cls.app_pkg = app_pkg
        cls.app = app_pkg.app

    def setUp(self):
        os.environ.pop("PREVIEW_MODE", None)
        self.users = {
            "alice": {
                "id": 10,
                "username": "alice",
                "password_hash": generate_password_hash("StrongPass!1"),
                "role": "user",
                "is_active": True,
            },
            "boss": {
                "id": 11,
                "username": "boss",
                "password_hash": generate_password_hash("AdminPass!2"),
                "role": "admin",
                "is_active": True,
            },
            "disabled_user": {
                "id": 12,
                "username": "disabled_user",
                "password_hash": generate_password_hash("DisabledPass!3"),
                "role": "user",
                "is_active": False,
            },
        }
        fake_db = types.ModuleType("app.db")
        fake_db.get_db_connection = lambda: _MockConn(self.users)
        sys.modules["app.db"] = fake_db
        self.client = self.app.test_client()

    def _login(self, username: str, password: str):
        r_get = self.client.get("/login")
        token = _extract_csrf(r_get.get_data(as_text=True))
        return self.client.post(
            "/login",
            data={"username": username, "password": password, "csrf_token": token},
            follow_redirects=False,
        )

    def test_requires_secret_key_outside_preview_mode(self):
        from flask import Flask
        prev_secret = os.environ.pop("SECRET_KEY", None)
        prev_preview = os.environ.pop("PREVIEW_MODE", None)
        try:
            with self.assertRaises(RuntimeError):
                self.app_pkg._configure_session_security(Flask("test"))
        finally:
            if prev_secret is not None:
                os.environ["SECRET_KEY"] = prev_secret
            if prev_preview is not None:
                os.environ["PREVIEW_MODE"] = prev_preview

    def test_anonymous_redirects_to_login_but_health_is_public(self):
        for path in ("/", "/readings", "/analytics", "/system-health"):
            res = self.client.get(path)
            self.assertEqual(res.status_code, 302)
            self.assertIn(f"/login?next={path}", res.headers["Location"])

        health_res = self.client.get("/health")
        self.assertEqual(health_res.status_code, 200)
        self.assertEqual(health_res.get_json()["status"], "healthy")

    def test_invalid_password_and_unknown_user_return_generic_error(self):
        res_bad_pw = self._login("alice", "WrongPass")
        self.assertEqual(res_bad_pw.status_code, 401)
        body1 = res_bad_pw.get_data(as_text=True)

        res_unknown = self._login("nobody", "StrongPass!1")
        self.assertEqual(res_unknown.status_code, 401)
        body2 = res_unknown.get_data(as_text=True)

        self.assertIn("Invalid username or password.", body1)
        self.assertIn("Invalid username or password.", body2)
        self.assertNotIn("pbkdf2", body1)
        self.assertNotIn("scrypt", body1)

    def test_inactive_user_rejected(self):
        res = self._login("disabled_user", "DisabledPass!3")
        self.assertEqual(res.status_code, 401)
        self.assertIn("Invalid username or password.", res.get_data(as_text=True))
        self.assertEqual(self.client.get("/").status_code, 302)

    def test_user_role_restrictions_and_logout(self):
        res = self._login("alice", "StrongPass!1")
        self.assertEqual(res.status_code, 302)

        dash = self.client.get("/")
        self.assertEqual(dash.status_code, 200)
        dash_html = dash.get_data(as_text=True)
        self.assertIn("alice", dash_html)
        self.assertNotIn('href="/analytics"', dash_html)
        self.assertNotIn('href="/system-health"', dash_html)

        self.assertEqual(self.client.get("/readings").status_code, 200)
        self.assertEqual(self.client.get("/analytics").status_code, 403)
        self.assertEqual(self.client.get("/system-health").status_code, 403)

        # Deactivating user mid-session revokes access on next request
        self.users["alice"]["is_active"] = False
        self.assertEqual(self.client.get("/").status_code, 302)

        # Re-activate and test logout
        self.users["alice"]["is_active"] = True
        self._login("alice", "StrongPass!1")
        csrf = _extract_csrf(self.client.get("/").get_data(as_text=True))
        logout_res = self.client.post("/logout", data={"csrf_token": csrf})
        self.assertEqual(logout_res.status_code, 302)
        self.assertIn("/login", logout_res.headers["Location"])
        self.assertEqual(self.client.get("/").status_code, 302)

    def test_admin_can_access_all_pages(self):
        res = self._login("boss", "AdminPass!2")
        self.assertEqual(res.status_code, 302)

        for path in ("/", "/readings", "/analytics", "/system-health"):
            page = self.client.get(path)
            self.assertEqual(page.status_code, 200, f"{path} failed for admin")

    def test_csrf_rejects_missing_or_invalid_token(self):
        res = self.client.post("/login", data={"username": "alice", "password": "StrongPass!1"})
        self.assertEqual(res.status_code, 403)

        self._login("alice", "StrongPass!1")
        res_logout = self.client.post("/logout", data={"csrf_token": "tampered"})
        self.assertEqual(res_logout.status_code, 403)

    def test_safe_redirect_targets(self):
        from app.auth import is_safe_redirect_target

        for valid in ("/", "/readings", "/analytics", "/readings?page=2"):
            self.assertTrue(is_safe_redirect_target(valid), f"Expected valid: {valid}")

        for unsafe in (
            "//evil.com",
            "https://evil.com",
            "/\\evil.com",
            "/readings\r\nLocation: https://evil.com",
            "/readings\x00",
            "http://localhost/readings",
            "///evil.com",
            "",
            None,
        ):
            self.assertFalse(is_safe_redirect_target(unsafe), f"Expected unsafe: {unsafe!r}")

        # Verify /login ignores unsafe ?next= targets and falls back to /
        for unsafe_next in ("//evil.com", "https://evil.com", "/\\evil.com"):
            client = self.app.test_client()
            r_get = client.get(f"/login?next={unsafe_next}")
            token = _extract_csrf(r_get.get_data(as_text=True))
            res = client.post(
                f"/login?next={unsafe_next}",
                data={"username": "alice", "password": "StrongPass!1", "csrf_token": token},
                follow_redirects=False,
            )
            self.assertEqual(res.status_code, 302)
            self.assertEqual(res.headers["Location"], "/")

        # Verify /login honors valid local ?next=/readings
        client_ok = self.app.test_client()
        r_get = client_ok.get("/login?next=/readings")
        token = _extract_csrf(r_get.get_data(as_text=True))
        res_ok = client_ok.post(
            "/login?next=/readings",
            data={"username": "boss", "password": "AdminPass!2", "csrf_token": token},
            follow_redirects=False,
        )
        self.assertEqual(res_ok.status_code, 302)
        self.assertEqual(res_ok.headers["Location"], "/readings")

    def test_authenticated_post_readings_and_csrf_protection(self):
        conns = []

        def make_conn():
            c = _MockConn(self.users)
            conns.append(c)
            return c

        sys.modules["app.db"].get_db_connection = make_conn

        self._login("alice", "StrongPass!1")
        r_readings = self.client.get("/readings")
        self.assertEqual(r_readings.status_code, 200)
        csrf = _extract_csrf(r_readings.get_data(as_text=True))

        # Missing CSRF token -> 403
        r_no_csrf = self.client.post(
            "/readings",
            data={"reading_date": "2026-12-19", "panel_name": "INV-1", "output_kwh": "15.5"},
        )
        self.assertEqual(r_no_csrf.status_code, 403)

        # Invalid CSRF token -> 403
        r_bad_csrf = self.client.post(
            "/readings",
            data={
                "csrf_token": "invalid-token",
                "reading_date": "2026-12-19",
                "panel_name": "INV-1",
                "output_kwh": "15.5",
            },
        )
        self.assertEqual(r_bad_csrf.status_code, 403)

        # Valid CSRF token -> 302 redirect and mocked INSERT committed
        r_ok = self.client.post(
            "/readings",
            data={
                "csrf_token": csrf,
                "reading_date": "2026-12-19",
                "panel_name": "INV-1",
                "output_kwh": "15.5",
                "region_id": "1",
                "plant_id": "1",
            },
            follow_redirects=False,
        )
        self.assertEqual(r_ok.status_code, 302)
        self.assertIn("saved=1", r_ok.headers["Location"])
        self.assertTrue(
            any(c.committed and any("INSERT INTO readings" in q for q, _ in c.queries) for c in conns)
        )

    def test_preview_mode_auth_without_db(self):
        os.environ["PREVIEW_MODE"] = "true"
        sys.modules.pop("app.db", None)
        try:
            res = self._login("admin", "preview-admin")
            self.assertEqual(res.status_code, 302)
            for path in ("/", "/readings", "/analytics", "/system-health", "/health"):
                self.assertEqual(self.client.get(path).status_code, 200)
            self.assertNotIn("app.db", sys.modules)
        finally:
            os.environ.pop("PREVIEW_MODE", None)


if __name__ == "__main__":
    unittest.main()
