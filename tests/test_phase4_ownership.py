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


class _Phase4MockConn:
    def __init__(self, state):
        self.state = state
        self.queries = []
        self.committed = False
        self.rolled_back = False
        self.closed = False

    def _filter_readings(self, s, params):
        rows = list(self.state["readings"])
        idx = 0
        if "user_id = %s" in s:
            uid = params[idx]
            idx += 1
            rows = [r for r in rows if r["user_id"] == uid]
        if "r.panel_name = %s" in s:
            pnl = params[idx]
            idx += 1
            rows = [r for r in rows if r["panel_name"] == pnl]
        return rows

    def execute(self, sql, params=()):
        s = " ".join(sql.split())
        self.queries.append((s, params))

        if "FROM users WHERE username = %s" in s:
            u = next((x for x in self.state["users"].values() if x["username"] == params[0]), None)
            if not u:
                return _MockCursor([])
            return _MockCursor([(u["id"], u["username"], u["password_hash"], u["role"], u["is_active"])])

        if "FROM users WHERE id = %s" in s:
            u = self.state["users"].get(params[0])
            if not u:
                return _MockCursor([])
            return _MockCursor([(u["id"], u["username"], u["role"], u["is_active"])])

        if "SELECT id FROM regions WHERE id = %s" in s:
            r = self.state["regions"].get(params[0])
            return _MockCursor([(r["id"],)] if r else [])

        if "SELECT id, region_id FROM plants WHERE id = %s" in s:
            p = self.state["plants"].get(params[0])
            return _MockCursor([(p["id"], p["region_id"])] if p else [])

        if "FROM regions r LEFT JOIN plants p" in s:
            rows = [
                (r["id"], r["name"], r["created_at"], sum(1 for p in self.state["plants"].values() if p["region_id"] == r["id"]))
                for r in sorted(self.state["regions"].values(), key=lambda x: x["name"])
            ]
            return _MockCursor(rows)

        if "FROM plants p JOIN regions r" in s:
            rows = [
                (p["id"], p["name"], p["region_id"], self.state["regions"][p["region_id"]]["name"], p["created_at"])
                for p in self.state["plants"].values()
            ]
            return _MockCursor(rows)

        if "INSERT INTO readings" in s:
            self.state["inserted"].append((s, params))
            return _MockCursor([])

        if "SELECT DISTINCT panel_name FROM readings" in s:
            rows = list(self.state["readings"])
            if "WHERE user_id = %s" in s:
                rows = [r for r in rows if r["user_id"] == params[0]]
            return _MockCursor([(name,) for name in sorted({r["panel_name"] for r in rows})])

        if "SELECT COUNT(*) FROM readings r" in s:
            return _MockCursor([(len(self._filter_readings(s, params)),)])

        if "LIMIT %s OFFSET %s" in s:
            rows = self._filter_readings(s, params)
            result = []
            for r in rows:
                reg_name = self.state["regions"][r["region_id"]]["name"] if r["region_id"] else None
                plant_name = self.state["plants"][r["plant_id"]]["name"] if r["plant_id"] else None
                result.append((
                    r["reading_date"], r["panel_name"], r["output_kwh"], r["note"],
                    r["ambient"], r["module"], r["irr_avg"], r["irr_max"],
                    r["user_id"], r["region_id"], r["plant_id"], reg_name, plant_name,
                ))
            return _MockCursor(result)

        # Dashboard queries (scoped when user_id = %s is present)
        if "SELECT COALESCE(SUM(output_kwh), 0) FROM readings" in s:
            rows = [r for r in self.state["readings"] if "user_id = %s" not in s or r["user_id"] == params[0]]
            return _MockCursor([(sum(r["output_kwh"] for r in rows),)])

        if "SELECT COALESCE(AVG(daily_total), 0)" in s:
            rows = [r for r in self.state["readings"] if "user_id = %s" not in s or r["user_id"] == params[0]]
            daily = {}
            for r in rows:
                daily[r["reading_date"]] = daily.get(r["reading_date"], 0.0) + r["output_kwh"]
            return _MockCursor([(sum(daily.values()) / len(daily) if daily else 0.0,)])

        if "SELECT COUNT(DISTINCT panel_name) FROM readings" in s:
            rows = [r for r in self.state["readings"] if "user_id = %s" not in s or r["user_id"] == params[0]]
            return _MockCursor([(len({r["panel_name"] for r in rows}),)])

        if "SELECT COALESCE(MAX(daily_total), 0)" in s:
            rows = [r for r in self.state["readings"] if "user_id = %s" not in s or r["user_id"] == params[0]]
            daily = {}
            for r in rows:
                daily[r["reading_date"]] = daily.get(r["reading_date"], 0.0) + r["output_kwh"]
            return _MockCursor([(max(daily.values()) if daily else 0.0,)])

        if "LIMIT 7" in s:
            rows = [r for r in self.state["readings"] if "user_id = %s" not in s or r["user_id"] == params[0]]
            daily = {}
            for r in rows:
                daily[r["reading_date"]] = daily.get(r["reading_date"], 0.0) + r["output_kwh"]
            return _MockCursor(sorted(daily.items(), reverse=True)[:7])

        if "LIMIT 5" in s:
            rows = [r for r in self.state["readings"] if "user_id = %s" not in s or r["user_id"] == params[0]]
            return _MockCursor([(r["reading_date"], r["panel_name"], r["output_kwh"]) for r in rows[:5]])

        if "DATE_TRUNC('month', MAX(reading_date))" in s:
            rows = [r for r in self.state["readings"] if "user_id = %s" not in s or r["user_id"] == params[0]]
            if not rows:
                return _MockCursor([(None,)])
            return _MockCursor([(max(r["reading_date"] for r in rows).replace(day=1),)])

        if "WITH daily_totals AS" in s:
            uid_filter = params[2] if "AND user_id = %s" in s else None
            rows = [r for r in self.state["readings"] if uid_filter is None or r["user_id"] == uid_filter]
            total = sum(r["output_kwh"] for r in rows)
            return _MockCursor([(total, total)])

        if "ORDER BY daily_total DESC, day DESC LIMIT 1" in s:
            uid_filter = params[2] if "AND user_id = %s" in s else None
            rows = [r for r in self.state["readings"] if uid_filter is None or r["user_id"] == uid_filter]
            if not rows:
                return _MockCursor([])
            best = max(rows, key=lambda r: r["output_kwh"])
            return _MockCursor([(best["reading_date"], best["output_kwh"])])

        return _MockCursor([(0,)])

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


def _extract_csrf(html: str) -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert m, "CSRF token not found in HTML"
    return m.group(1)


class Phase4OwnershipTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["SECRET_KEY"] = "test-secret-key-for-phase4"
        os.environ.pop("PREVIEW_MODE", None)
        import app as app_pkg
        cls.app = app_pkg.app

    def setUp(self):
        os.environ.pop("PREVIEW_MODE", None)
        self.state = {
            "users": {
                1: {"id": 1, "username": "boss", "password_hash": generate_password_hash("AdminPass!1"), "role": "admin", "is_active": True},
                2: {"id": 2, "username": "alice", "password_hash": generate_password_hash("AlicePass!1"), "role": "user", "is_active": True},
                3: {"id": 3, "username": "bob", "password_hash": generate_password_hash("BobPass!1"), "role": "user", "is_active": True},
            },
            "regions": {
                1: {"id": 1, "name": "Upper Egypt", "created_at": datetime.date(2026, 12, 1)},
                2: {"id": 2, "name": "Red Sea", "created_at": datetime.date(2026, 12, 1)},
            },
            "plants": {
                1: {"id": 1, "region_id": 1, "name": "Benban 1", "created_at": datetime.date(2026, 12, 1)},
                2: {"id": 2, "region_id": 2, "name": "Zafarana 1", "created_at": datetime.date(2026, 12, 1)},
            },
            "readings": [
                {
                    "reading_date": datetime.date(2026, 12, 6), "panel_name": "ALICE-INV", "output_kwh": 20.0,
                    "note": "Alice row", "ambient": 22.0, "module": 35.0, "irr_avg": 0.6, "irr_max": 0.9,
                    "user_id": 2, "region_id": 1, "plant_id": 1,
                },
                {
                    "reading_date": datetime.date(2026, 12, 6), "panel_name": "BOB-INV", "output_kwh": 35.0,
                    "note": "Bob row", "ambient": 23.0, "module": 36.0, "irr_avg": 0.7, "irr_max": 0.95,
                    "user_id": 3, "region_id": 2, "plant_id": 2,
                },
                {
                    "reading_date": datetime.date(2026, 12, 5), "panel_name": "LEGACY-INV", "output_kwh": 99.0,
                    "note": "Historical Kaggle", "ambient": 20.0, "module": 30.0, "irr_avg": 0.5, "irr_max": 0.8,
                    "user_id": None, "region_id": None, "plant_id": None,
                },
            ],
            "inserted": [],
        }
        fake_db = types.ModuleType("app.db")
        fake_db.get_db_connection = lambda: _Phase4MockConn(self.state)
        sys.modules["app.db"] = fake_db
        self.client = self.app.test_client()

    def _login(self, username: str, password: str) -> str:
        r_get = self.client.get("/login")
        token = _extract_csrf(r_get.get_data(as_text=True))
        res = self.client.post(
            "/login",
            data={"username": username, "password": password, "csrf_token": token},
            follow_redirects=False,
        )
        self.assertEqual(res.status_code, 302)
        return _extract_csrf(self.client.get("/readings").get_data(as_text=True))

    def test_user_creates_reading_forces_authenticated_user_id_and_ignores_spoof(self):
        csrf = self._login("alice", "AlicePass!1")
        res = self.client.post(
            "/readings",
            data={
                "csrf_token": csrf,
                "user_id": "999",  # spoofed - must be ignored
                "reading_date": "2026-12-19",
                "panel_name": "ALICE-INV-2",
                "output_kwh": "18.25",
                "region_id": "1",
                "plant_id": "1",
            },
            follow_redirects=False,
        )
        self.assertEqual(res.status_code, 302)
        self.assertEqual(len(self.state["inserted"]), 1)
        sql, params = self.state["inserted"][0]
        self.assertIn("user_id", sql)
        self.assertIn("region_id", sql)
        self.assertIn("plant_id", sql)
        # user_id is the 5th value in INSERT -> must be Alice (2), not 999
        self.assertEqual(params[4], 2)
        self.assertEqual(params[5], 1)
        self.assertEqual(params[6], 1)

    def test_missing_invalid_and_mismatched_region_plant_rejected(self):
        csrf = self._login("alice", "AlicePass!1")

        # Missing region and plant
        r1 = self.client.post(
            "/readings",
            data={"csrf_token": csrf, "reading_date": "2026-12-19", "panel_name": "INV", "output_kwh": "10"},
        )
        self.assertEqual(r1.status_code, 400)
        b1 = r1.get_data(as_text=True)
        self.assertIn("Region is required.", b1)
        self.assertIn("Solar plant is required.", b1)

        # Invalid region/plant strings
        r2 = self.client.post(
            "/readings",
            data={"csrf_token": csrf, "reading_date": "2026-12-19", "panel_name": "INV", "output_kwh": "10", "region_id": "abc", "plant_id": "-1"},
        )
        self.assertEqual(r2.status_code, 400)

        # Plant 2 belongs to Region 2, not Region 1
        r3 = self.client.post(
            "/readings",
            data={"csrf_token": csrf, "reading_date": "2026-12-19", "panel_name": "INV", "output_kwh": "10", "region_id": "1", "plant_id": "2"},
        )
        self.assertEqual(r3.status_code, 400)
        self.assertIn("does not belong to the selected region", r3.get_data(as_text=True))
        self.assertEqual(len(self.state["inserted"]), 0)

    def test_user_sees_only_own_readings_and_cannot_spoof_filters_or_see_historical(self):
        self._login("alice", "AlicePass!1")

        r = self.client.get("/readings?user_id=3")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("ALICE-INV", html)
        self.assertIn("Upper Egypt", html)
        self.assertIn("Benban 1", html)
        self.assertNotIn("BOB-INV", html)
        self.assertNotIn("LEGACY-INV", html)
        self.assertNotIn("Historical / Unassigned", html)

        # Filtering specifically for Bob's inverter returns no rows
        r_bob = self.client.get("/readings?panel_name=BOB-INV")
        self.assertEqual(r_bob.status_code, 200)
        self.assertNotIn("Bob row", r_bob.get_data(as_text=True))
        self.assertIn("No matching readings", r_bob.get_data(as_text=True))

    def test_admin_sees_all_readings_including_historical_unassigned(self):
        self._login("boss", "AdminPass!1")

        r = self.client.get("/readings")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("ALICE-INV", html)
        self.assertIn("BOB-INV", html)
        self.assertIn("LEGACY-INV", html)
        self.assertIn("Historical / Unassigned", html)
        self.assertIn("Upper Egypt", html)
        self.assertIn("Zafarana 1", html)

    def test_dashboard_totals_scoped_for_user_and_analytics_admin_only(self):
        self._login("alice", "AlicePass!1")
        r_dash = self.client.get("/")
        self.assertEqual(r_dash.status_code, 200)
        dash_html = r_dash.get_data(as_text=True)
        # Alice's own total is 20.00 kWh; must not include Bob (35) or Legacy (99)
        self.assertIn("20.00", dash_html)
        self.assertNotIn("154.00", dash_html)
        self.assertNotIn("BOB-INV", dash_html)
        self.assertNotIn("LEGACY-INV", dash_html)
        # Analytics remains admin-only
        self.assertEqual(self.client.get("/analytics").status_code, 403)

    def test_historical_rows_remain_untouched_and_csrf_enforced(self):
        self._login("alice", "AlicePass!1")
        # Missing CSRF rejected
        r_no_csrf = self.client.post(
            "/readings",
            data={"reading_date": "2026-12-19", "panel_name": "INV", "output_kwh": "10", "region_id": "1", "plant_id": "1"},
        )
        self.assertEqual(r_no_csrf.status_code, 403)
        # Historical row untouched
        legacy = [r for r in self.state["readings"] if r["panel_name"] == "LEGACY-INV"][0]
        self.assertIsNone(legacy["user_id"])
        self.assertIsNone(legacy["region_id"])
        self.assertIsNone(legacy["plant_id"])

    def test_preview_mode_ownership_without_db(self):
        os.environ["PREVIEW_MODE"] = "true"
        sys.modules.pop("app.db", None)
        try:
            # Preview regular user sees only Inverter-B (Demo) (user_id=2)
            r_login = self.client.get("/login")
            token = _extract_csrf(r_login.get_data(as_text=True))
            self.client.post("/login", data={"username": "user", "password": "preview-user", "csrf_token": token})
            r_u = self.client.get("/readings")
            self.assertEqual(r_u.status_code, 200)
            u_html = r_u.get_data(as_text=True)
            self.assertIn("Inverter-B (Demo)", u_html)
            self.assertNotIn("Inverter-A (Demo)", u_html)
            self.assertNotIn("Inverter-C (Demo)", u_html)

            # Preview admin sees all including Historical / Unassigned
            c_admin = self.app.test_client()
            t_a = _extract_csrf(c_admin.get("/login").get_data(as_text=True))
            c_admin.post("/login", data={"username": "admin", "password": "preview-admin", "csrf_token": t_a})
            r_a = c_admin.get("/readings")
            self.assertEqual(r_a.status_code, 200)
            a_html = r_a.get_data(as_text=True)
            self.assertIn("Inverter-A (Demo)", a_html)
            self.assertIn("Inverter-B (Demo)", a_html)
            self.assertIn("Inverter-C (Demo)", a_html)
            self.assertIn("Historical / Unassigned", a_html)
            self.assertNotIn("app.db", sys.modules)
        finally:
            os.environ.pop("PREVIEW_MODE", None)


if __name__ == "__main__":
    unittest.main()
