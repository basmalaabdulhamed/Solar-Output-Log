import datetime
import os
import re
import sys
import types
import unittest
from werkzeug.security import check_password_hash, generate_password_hash


class UniqueViolation(Exception):
    pass


class ForeignKeyViolation(Exception):
    pass


class _MockCursor:
    def __init__(self, rows, rowcount=None):
        self._rows = rows
        self.rowcount = len(rows) if rowcount is None else rowcount

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class _AdminMockConn:
    def __init__(self, state):
        self.state = state
        self.closed = False
        self.committed = False
        self.rollback_count = 0
        self.queries = []

    def execute(self, sql, params=()):
        s = " ".join(sql.split())
        self.queries.append((s, params))

        raise_map = self.state.get("raise_on_sql", {})
        for pattern, exc in raise_map.items():
            if pattern in s:
                raise exc

        if "FROM users WHERE username = %s" in s:
            u = next((x for x in self.state["users"].values() if x["username"] == params[0]), None)
            if not u:
                return _MockCursor([])
            return _MockCursor([(u["id"], u["username"], u["password_hash"], u["role"], u["is_active"])])

        if "FROM users WHERE id = %s FOR UPDATE" in s:
            u = self.state["users"].get(params[0])
            return _MockCursor([(u["id"], u["role"], u["is_active"])] if u else [])

        if "SELECT id FROM users WHERE role = 'admin' AND is_active = TRUE FOR UPDATE" in s:
            rows = [
                (u["id"],)
                for u in self.state["users"].values()
                if u["role"] == "admin" and u["is_active"]
            ]
            return _MockCursor(rows)

        if "FROM users WHERE id = %s" in s:
            u = self.state["users"].get(params[0])
            if not u:
                return _MockCursor([])
            return _MockCursor([(u["id"], u["username"], u["role"], u["is_active"])])

        if "SELECT 1 FROM users WHERE LOWER(username) = LOWER(%s)" in s:
            exists = any(u["username"].lower() == params[0].lower() for u in self.state["users"].values())
            return _MockCursor([(1,)] if exists else [])

        if "INSERT INTO users" in s:
            new_id = max(self.state["users"].keys(), default=0) + 1
            self.state["users"][new_id] = {
                "id": new_id,
                "username": params[0],
                "password_hash": params[1],
                "role": params[2],
                "is_active": True,
                "created_at": datetime.date(2026, 12, 19),
            }
            return _MockCursor([])

        if "UPDATE users SET is_active = NOT is_active WHERE id = %s" in s:
            u = self.state["users"][params[0]]
            u["is_active"] = not u["is_active"]
            return _MockCursor([])

        if "SELECT id, username, role, is_active, created_at FROM users" in s:
            rows = [
                (u["id"], u["username"], u["role"], u["is_active"], u["created_at"])
                for u in self.state["users"].values()
            ]
            return _MockCursor(rows)

        if "SELECT 1 FROM regions WHERE LOWER(name) = LOWER(%s)" in s:
            exists = any(r["name"].lower() == params[0].lower() for r in self.state["regions"].values())
            return _MockCursor([(1,)] if exists else [])

        if "INSERT INTO regions (name)" in s:
            new_id = max(self.state["regions"].keys(), default=0) + 1
            self.state["regions"][new_id] = {
                "id": new_id,
                "name": params[0],
                "created_at": datetime.date(2026, 12, 19),
            }
            return _MockCursor([])

        if "SELECT id FROM regions WHERE id = %s" in s:
            r = self.state["regions"].get(params[0])
            return _MockCursor([(r["id"],)] if r else [])

        if "FROM regions r LEFT JOIN plants p" in s:
            rows = []
            for r in sorted(self.state["regions"].values(), key=lambda x: x["name"]):
                p_count = sum(1 for p in self.state["plants"].values() if p["region_id"] == r["id"])
                rows.append((r["id"], r["name"], r["created_at"], p_count))
            return _MockCursor(rows)

        if "SELECT EXISTS(SELECT 1 FROM plants WHERE region_id = %s)" in s:
            exists = any(p["region_id"] == params[0] for p in self.state["plants"].values())
            return _MockCursor([(exists,)])

        if "SELECT EXISTS(SELECT 1 FROM readings WHERE region_id = %s)" in s:
            exists = params[0] in self.state["reading_region_ids"]
            return _MockCursor([(exists,)])

        if "DELETE FROM regions WHERE id = %s" in s:
            removed = self.state["regions"].pop(params[0], None)
            return _MockCursor([], rowcount=1 if removed is not None else 0)

        if "SELECT 1 FROM plants WHERE region_id = %s AND LOWER(name) = LOWER(%s)" in s:
            exists = any(
                p["region_id"] == params[0] and p["name"].lower() == params[1].lower()
                for p in self.state["plants"].values()
            )
            return _MockCursor([(1,)] if exists else [])

        if "INSERT INTO plants (region_id, name)" in s:
            new_id = max(self.state["plants"].keys(), default=0) + 1
            self.state["plants"][new_id] = {
                "id": new_id,
                "region_id": params[0],
                "name": params[1],
                "created_at": datetime.date(2026, 12, 19),
            }
            return _MockCursor([])

        if "FROM plants p JOIN regions r" in s:
            rows = []
            for p in self.state["plants"].values():
                r_name = self.state["regions"][p["region_id"]]["name"]
                rows.append((p["id"], p["name"], p["region_id"], r_name, p["created_at"]))
            return _MockCursor(rows)

        if "SELECT EXISTS(SELECT 1 FROM readings WHERE plant_id = %s)" in s:
            exists = params[0] in self.state["reading_plant_ids"]
            return _MockCursor([(exists,)])

        if "DELETE FROM plants WHERE id = %s" in s:
            removed = self.state["plants"].pop(params[0], None)
            return _MockCursor([], rowcount=1 if removed is not None else 0)

        return _MockCursor([(0,)])

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rollback_count += 1

    def close(self):
        self.closed = True


def _extract_csrf(html: str) -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert m, "CSRF token not found in HTML"
    return m.group(1)


class AdminManagementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["SECRET_KEY"] = "test-secret-key-for-admin-tests"
        os.environ.pop("PREVIEW_MODE", None)
        import app as app_pkg
        cls.app = app_pkg.app

    def setUp(self):
        os.environ.pop("PREVIEW_MODE", None)
        self.state = {
            "users": {
                1: {
                    "id": 1,
                    "username": "boss",
                    "password_hash": generate_password_hash("AdminPass!1"),
                    "role": "admin",
                    "is_active": True,
                    "created_at": datetime.date(2026, 12, 1),
                },
                2: {
                    "id": 2,
                    "username": "alice",
                    "password_hash": generate_password_hash("UserPass!1"),
                    "role": "user",
                    "is_active": True,
                    "created_at": datetime.date(2026, 12, 2),
                },
            },
            "regions": {
                1: {"id": 1, "name": "Upper Egypt", "created_at": datetime.date(2026, 12, 1)},
                2: {"id": 2, "name": "Delta", "created_at": datetime.date(2026, 12, 1)},
            },
            "plants": {
                1: {"id": 1, "region_id": 1, "name": "Benban 1", "created_at": datetime.date(2026, 12, 1)},
            },
            "reading_region_ids": set(),
            "reading_plant_ids": {1},
        }
        fake_db = types.ModuleType("app.db")
        fake_db.get_db_connection = lambda: _AdminMockConn(self.state)
        sys.modules["app.db"] = fake_db
        self.client = self.app.test_client()

    def _login_as(self, username: str, password: str) -> str:
        r_get = self.client.get("/login")
        token = _extract_csrf(r_get.get_data(as_text=True))
        res = self.client.post(
            "/login",
            data={"username": username, "password": password, "csrf_token": token},
            follow_redirects=False,
        )
        self.assertEqual(res.status_code, 302)
        return _extract_csrf(self.client.get("/").get_data(as_text=True))

    def test_anonymous_redirected_from_all_admin_pages(self):
        for path in ("/admin/users", "/admin/regions", "/admin/plants"):
            res = self.client.get(path)
            self.assertEqual(res.status_code, 302)
            self.assertIn("/login", res.headers["Location"])

    def test_normal_user_gets_403_on_admin_only_routes_and_delete_actions(self):
        csrf = self._login_as("alice", "UserPass!1")

        # User cannot access Users, Analytics, or System Health
        for path in ("/admin/users", "/analytics", "/system-health"):
            self.assertEqual(self.client.get(path).status_code, 403)

        # User cannot manage users or delete regions/plants
        for path, payload in (
            ("/admin/users", {"csrf_token": csrf, "username": "x", "password": "Password123", "role": "user"}),
            ("/admin/users/2/toggle-active", {"csrf_token": csrf}),
            ("/admin/regions/2/delete", {"csrf_token": csrf}),
            ("/admin/plants/1/delete", {"csrf_token": csrf}),
        ):
            self.assertEqual(self.client.post(path, data=payload).status_code, 403)

    def test_user_can_view_and_add_shared_regions_and_plants_and_exact_sidebar_links(self):
        csrf = self._login_as("alice", "UserPass!1")

        # Verify User sidebar: MENU has Dashboard, Readings, Plants, Regions; NO ADMIN section / Analytics / System Health / Users
        dash_html = self.client.get("/").get_data(as_text=True)
        sidebar_html = dash_html.split('<aside class="sidebar">')[1].split("</aside>")[0]
        self.assertIn('href="/"', sidebar_html)
        self.assertIn('href="/readings"', sidebar_html)
        self.assertIn('href="/admin/plants"', sidebar_html)
        self.assertIn('href="/admin/regions"', sidebar_html)
        self.assertNotIn("ADMIN", sidebar_html)
        self.assertNotIn('href="/admin/users"', sidebar_html)
        self.assertNotIn('href="/analytics"', sidebar_html)
        self.assertNotIn('href="/system-health"', sidebar_html)

        # User can view shared regions and does NOT see Delete buttons
        r_reg = self.client.get("/admin/regions")
        self.assertEqual(r_reg.status_code, 200)
        reg_html = r_reg.get_data(as_text=True)
        self.assertIn("Upper Egypt", reg_html)
        self.assertNotIn("/delete", reg_html)

        # User can add a new region (and duplicate is blocked)
        r_dup_reg = self.client.post("/admin/regions", data={"csrf_token": csrf, "name": "upper egypt"})
        self.assertEqual(r_dup_reg.status_code, 400)
        r_add_reg = self.client.post("/admin/regions", data={"csrf_token": csrf, "name": "Sinai"})
        self.assertEqual(r_add_reg.status_code, 302)
        new_rid = max(self.state["regions"].keys())

        # User can view shared plants and does NOT see Delete buttons
        r_pl = self.client.get("/admin/plants")
        self.assertEqual(r_pl.status_code, 200)
        pl_html = r_pl.get_data(as_text=True)
        self.assertIn("Benban 1", pl_html)
        self.assertNotIn("/delete", pl_html)

        # User can add a plant under the new shared region
        r_add_pl = self.client.post(
            "/admin/plants",
            data={"csrf_token": csrf, "region_id": str(new_rid), "name": "El-Arish Array"},
        )
        self.assertEqual(r_add_pl.status_code, 302)

        # Admin sees the newly added shared region and plant, plus ADMIN section & Delete buttons
        c_admin = self.app.test_client()
        t_a = _extract_csrf(c_admin.get("/login").get_data(as_text=True))
        c_admin.post("/login", data={"username": "boss", "password": "AdminPass!1", "csrf_token": t_a})
        admin_sidebar = c_admin.get("/").get_data(as_text=True).split('<aside class="sidebar">')[1].split("</aside>")[0]
        self.assertIn("ADMIN", admin_sidebar)
        for href in ('href="/"', 'href="/readings"', 'href="/admin/plants"', 'href="/admin/regions"', 'href="/admin/users"', 'href="/analytics"', 'href="/system-health"'):
            self.assertIn(href, admin_sidebar)

        admin_pl_html = c_admin.get("/admin/plants").get_data(as_text=True)
        self.assertIn("El-Arish Array", admin_pl_html)
        self.assertIn("/delete", admin_pl_html)

    def test_csrf_required_on_all_admin_post_routes(self):
        self._login_as("boss", "AdminPass!1")
        for path in (
            "/admin/users",
            "/admin/users/2/toggle-active",
            "/admin/regions",
            "/admin/regions/2/delete",
            "/admin/plants",
            "/admin/plants/1/delete",
        ):
            self.assertEqual(self.client.post(path, data={}).status_code, 403)

    def test_admin_user_creation_hashing_role_validation_and_self_deactivate_block(self):
        csrf = self._login_as("boss", "AdminPass!1")
        r_users = self.client.get("/admin/users")
        self.assertEqual(r_users.status_code, 200)
        html = r_users.get_data(as_text=True)
        self.assertNotIn("pbkdf2", html)
        self.assertNotIn("scrypt", html)

        # Invalid role rejected
        r_bad_role = self.client.post(
            "/admin/users",
            data={"csrf_token": csrf, "username": "mallory", "password": "Password123!", "role": "superadmin"},
        )
        self.assertEqual(r_bad_role.status_code, 400)
        self.assertIn("Role must be either", r_bad_role.get_data(as_text=True))

        # Valid user created with hashed password (not plaintext)
        r_ok = self.client.post(
            "/admin/users",
            data={"csrf_token": csrf, "username": "operator1", "password": "OperatorPass!9", "role": "user"},
            follow_redirects=False,
        )
        self.assertEqual(r_ok.status_code, 302)
        created = next(u for u in self.state["users"].values() if u["username"] == "operator1")
        self.assertNotEqual(created["password_hash"], "OperatorPass!9")
        self.assertTrue(check_password_hash(created["password_hash"], "OperatorPass!9"))

        # Admin cannot deactivate own account
        r_self = self.client.post("/admin/users/1/toggle-active", data={"csrf_token": csrf})
        self.assertEqual(r_self.status_code, 400)
        self.assertIn("cannot deactivate your own", r_self.get_data(as_text=True))
        self.assertTrue(self.state["users"][1]["is_active"])

        # Admin can deactivate another user
        r_toggle = self.client.post("/admin/users/2/toggle-active", data={"csrf_token": csrf})
        self.assertEqual(r_toggle.status_code, 302)
        self.assertFalse(self.state["users"][2]["is_active"])

    def test_admin_regions_duplicate_and_referenced_delete_blocked(self):
        csrf = self._login_as("boss", "AdminPass!1")
        self.assertEqual(self.client.get("/admin/regions").status_code, 200)

        # Duplicate region rejected
        r_dup = self.client.post("/admin/regions", data={"csrf_token": csrf, "name": "upper egypt"})
        self.assertEqual(r_dup.status_code, 400)
        self.assertIn("already exists", r_dup.get_data(as_text=True))

        # Referenced region (region 1 has plant 1) cannot be deleted
        r_ref = self.client.post("/admin/regions/1/delete", data={"csrf_token": csrf})
        self.assertEqual(r_ref.status_code, 400)
        self.assertIn("referenced by existing plants or readings", r_ref.get_data(as_text=True))
        self.assertIn(1, self.state["regions"])

        # Unreferenced region (region 2) can be deleted
        r_del = self.client.post("/admin/regions/2/delete", data={"csrf_token": csrf})
        self.assertEqual(r_del.status_code, 302)
        self.assertNotIn(2, self.state["regions"])

    def test_admin_plants_duplicate_and_referenced_delete_blocked(self):
        csrf = self._login_as("boss", "AdminPass!1")
        r_get = self.client.get("/admin/plants")
        self.assertEqual(r_get.status_code, 200)
        self.assertIn("Upper Egypt", r_get.get_data(as_text=True))

        # Duplicate plant in same region rejected
        r_dup = self.client.post(
            "/admin/plants",
            data={"csrf_token": csrf, "region_id": "1", "name": "benban 1"},
        )
        self.assertEqual(r_dup.status_code, 400)
        self.assertIn("already exists in the selected region", r_dup.get_data(as_text=True))

        # Referenced plant (plant 1 in reading_plant_ids) cannot be deleted
        r_ref = self.client.post("/admin/plants/1/delete", data={"csrf_token": csrf})
        self.assertEqual(r_ref.status_code, 400)
        self.assertIn("referenced by existing readings", r_ref.get_data(as_text=True))
        self.assertIn(1, self.state["plants"])

        # Creating valid plant in region 2 and deleting it succeeds
        r_add = self.client.post(
            "/admin/plants",
            data={"csrf_token": csrf, "region_id": "2", "name": "Delta Station"},
        )
        self.assertEqual(r_add.status_code, 302)
        new_id = max(self.state["plants"].keys())
        r_del = self.client.post(f"/admin/plants/{new_id}/delete", data={"csrf_token": csrf})
        self.assertEqual(r_del.status_code, 302)
        self.assertNotIn(new_id, self.state["plants"])

    def test_preview_mode_admin_pages_without_db(self):
        os.environ["PREVIEW_MODE"] = "true"
        sys.modules.pop("app.db", None)
        try:
            csrf = self._login_as("admin", "preview-admin")
            for path in ("/admin/users", "/admin/regions", "/admin/plants"):
                r = self.client.get(path)
                self.assertEqual(r.status_code, 200)
                self.assertIn("PREVIEW MODE", r.get_data(as_text=True))

            # Preview mode now runs real server-side validation
            r_bad_user = self.client.post(
                "/admin/users",
                data={"csrf_token": csrf, "username": "ADMIN", "password": "short", "role": "bad"},
            )
            self.assertEqual(r_bad_user.status_code, 400)
            r_ok_user = self.client.post(
                "/admin/users",
                data={"csrf_token": csrf, "username": "newop", "password": "StrongPassword!1", "role": "user"},
            )
            self.assertEqual(r_ok_user.status_code, 200)
            self.assertIn("no database changes made", r_ok_user.get_data(as_text=True))

            r_bad_reg = self.client.post(
                "/admin/regions",
                data={"csrf_token": csrf, "name": "upper egypt (demo)"},
            )
            self.assertEqual(r_bad_reg.status_code, 400)

            r_bad_plant = self.client.post(
                "/admin/plants",
                data={"csrf_token": csrf, "region_id": "999", "name": "X"},
            )
            self.assertEqual(r_bad_plant.status_code, 400)

            # Preview regular user can view and add shared regions & plants, but gets 403 on admin-only pages
            c_user = self.app.test_client()
            t_u = _extract_csrf(c_user.get("/login").get_data(as_text=True))
            c_user.post("/login", data={"username": "user", "password": "preview-user", "csrf_token": t_u})
            u_sidebar = c_user.get("/").get_data(as_text=True).split('<aside class="sidebar">')[1].split("</aside>")[0]
            self.assertNotIn("ADMIN", u_sidebar)
            self.assertIn('href="/admin/regions"', u_sidebar)
            self.assertIn('href="/admin/plants"', u_sidebar)
            self.assertEqual(c_user.get("/admin/regions").status_code, 200)
            self.assertEqual(c_user.get("/admin/plants").status_code, 200)
            self.assertEqual(c_user.get("/admin/users").status_code, 403)
            self.assertEqual(c_user.get("/analytics").status_code, 403)
            self.assertEqual(c_user.get("/system-health").status_code, 403)
            self.assertNotIn("app.db", sys.modules)
        finally:
            os.environ.pop("PREVIEW_MODE", None)

    def test_last_active_admin_and_two_admin_locking_queries(self):
        conns = []

        def make_conn():
            c = _AdminMockConn(self.state)
            conns.append(c)
            return c

        sys.modules["app.db"].get_db_connection = make_conn
        csrf = self._login_as("boss", "AdminPass!1")

        # Add second admin so boss can test deactivating another admin
        self.state["users"][3] = {
            "id": 3,
            "username": "admin2",
            "password_hash": generate_password_hash("AdminPass!2"),
            "role": "admin",
            "is_active": True,
            "created_at": datetime.date(2026, 12, 3),
        }

        # With 2 active admins, boss can deactivate admin2 and FOR UPDATE query runs
        r_ok = self.client.post("/admin/users/3/toggle-active", data={"csrf_token": csrf})
        self.assertEqual(r_ok.status_code, 302)
        self.assertFalse(self.state["users"][3]["is_active"])
        self.assertTrue(
            any(
                "SELECT id FROM users WHERE role = 'admin' AND is_active = TRUE FOR UPDATE" in q
                for c in conns for q, _ in c.queries
            )
        )

        # Simulate stale/last-admin edge: only admin 3 is active when another admin tries to deactivate it
        self.state["users"][3]["is_active"] = True
        self.state["users"][1]["is_active"] = False
        with self.client.session_transaction() as sess:
            sess["user_id"] = 1
        # Restore boss active in users_by_id check by using admin 4 as caller while mocking active_admins count=1
        self.state["users"][1]["is_active"] = True
        self.state["users"][3]["is_active"] = True
        orig_execute = _AdminMockConn.execute

        def single_admin_execute(self_conn, sql, params=()):
            s = " ".join(sql.split())
            if "WHERE role = 'admin' AND is_active = TRUE FOR UPDATE" in s:
                self_conn.queries.append((s, params))
                return _MockCursor([(3,)])
            return orig_execute(self_conn, sql, params)

        _AdminMockConn.execute = single_admin_execute
        try:
            r_blocked = self.client.post("/admin/users/3/toggle-active", data={"csrf_token": csrf})
            self.assertEqual(r_blocked.status_code, 400)
            self.assertIn("last active admin", r_blocked.get_data(as_text=True))
            self.assertTrue(any(c.rollback_count >= 1 for c in conns))
        finally:
            _AdminMockConn.execute = orig_execute

    def test_case_insensitive_username_duplicate_and_max_lengths(self):
        csrf = self._login_as("boss", "AdminPass!1")

        # Case-insensitive duplicate username
        r_dup = self.client.post(
            "/admin/users",
            data={"csrf_token": csrf, "username": "ALICE", "password": "Password123!", "role": "user"},
        )
        self.assertEqual(r_dup.status_code, 400)
        self.assertIn("Username already exists.", r_dup.get_data(as_text=True))

        # Empty and max-length checks
        r_u_len = self.client.post(
            "/admin/users",
            data={"csrf_token": csrf, "username": "u" * 81, "password": "Password123!", "role": "user"},
        )
        self.assertEqual(r_u_len.status_code, 400)
        r_r_len = self.client.post("/admin/regions", data={"csrf_token": csrf, "name": "r" * 101})
        self.assertEqual(r_r_len.status_code, 400)
        r_p_len = self.client.post("/admin/plants", data={"csrf_token": csrf, "region_id": "1", "name": "p" * 121})
        self.assertEqual(r_p_len.status_code, 400)
        r_p_empty = self.client.post("/admin/plants", data={"csrf_token": csrf, "region_id": "", "name": ""})
        self.assertEqual(r_p_empty.status_code, 400)

    def test_delete_nonexistent_region_plant_and_invalid_region_id(self):
        csrf = self._login_as("boss", "AdminPass!1")

        r_reg_404 = self.client.post("/admin/regions/999/delete", data={"csrf_token": csrf})
        self.assertEqual(r_reg_404.status_code, 404)
        self.assertIn("not found", r_reg_404.get_data(as_text=True))
        self.assertNotIn("deleted successfully", r_reg_404.get_data(as_text=True))

        r_plant_404 = self.client.post("/admin/plants/999/delete", data={"csrf_token": csrf})
        self.assertEqual(r_plant_404.status_code, 404)
        self.assertIn("not found", r_plant_404.get_data(as_text=True))
        self.assertNotIn("deleted successfully", r_plant_404.get_data(as_text=True))

        r_bad_rid = self.client.post("/admin/plants", data={"csrf_token": csrf, "region_id": "abc", "name": "Test"})
        self.assertEqual(r_bad_rid.status_code, 400)
        self.assertIn("invalid", r_bad_rid.get_data(as_text=True))

        r_missing_rid = self.client.post("/admin/plants", data={"csrf_token": csrf, "region_id": "999", "name": "Test"})
        self.assertEqual(r_missing_rid.status_code, 400)
        self.assertIn("does not exist", r_missing_rid.get_data(as_text=True))

        # Region referenced ONLY by readings (no plants) cannot be deleted
        self.state["reading_region_ids"].add(2)
        r_ref_readings = self.client.post("/admin/regions/2/delete", data={"csrf_token": csrf})
        self.assertEqual(r_ref_readings.status_code, 400)
        self.assertIn("referenced by existing plants or readings", r_ref_readings.get_data(as_text=True))
        self.assertIn(2, self.state["regions"])

    def test_db_unique_and_fk_violation_rollback_paths(self):
        conns = []

        def make_conn():
            c = _AdminMockConn(self.state)
            conns.append(c)
            return c

        sys.modules["app.db"].get_db_connection = make_conn
        csrf = self._login_as("boss", "AdminPass!1")

        # UniqueViolation on INSERT INTO users
        self.state["raise_on_sql"] = {"INSERT INTO users": UniqueViolation("dup user")}
        r_u = self.client.post(
            "/admin/users",
            data={"csrf_token": csrf, "username": "raceuser", "password": "Password123!", "role": "user"},
        )
        self.assertEqual(r_u.status_code, 400)
        self.assertIn("Username already exists.", r_u.get_data(as_text=True))
        self.assertTrue(any(c.rollback_count >= 1 for c in conns))

        # UniqueViolation on INSERT INTO regions
        self.state["raise_on_sql"] = {"INSERT INTO regions": UniqueViolation("dup region")}
        r_r = self.client.post("/admin/regions", data={"csrf_token": csrf, "name": "Sinai"})
        self.assertEqual(r_r.status_code, 400)
        self.assertIn("already exists", r_r.get_data(as_text=True))

        # ForeignKeyViolation on DELETE FROM regions
        self.state["raise_on_sql"] = {"DELETE FROM regions": ForeignKeyViolation("fk")}
        r_rd = self.client.post("/admin/regions/2/delete", data={"csrf_token": csrf})
        self.assertEqual(r_rd.status_code, 400)
        self.assertIn("referenced by existing plants or readings", r_rd.get_data(as_text=True))

        # UniqueViolation on INSERT INTO plants
        self.state["raise_on_sql"] = {"INSERT INTO plants": UniqueViolation("dup plant")}
        r_p = self.client.post("/admin/plants", data={"csrf_token": csrf, "region_id": "2", "name": "NewP"})
        self.assertEqual(r_p.status_code, 400)
        self.assertIn("already exists in the selected region", r_p.get_data(as_text=True))

        # ForeignKeyViolation on DELETE FROM plants
        self.state["reading_plant_ids"] = set()
        self.state["raise_on_sql"] = {"DELETE FROM plants": ForeignKeyViolation("fk")}
        r_pd = self.client.post("/admin/plants/1/delete", data={"csrf_token": csrf})
        self.assertEqual(r_pd.status_code, 400)
        self.assertIn("referenced by existing readings", r_pd.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
