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


class _Phase5MockConn:
    def __init__(self, state):
        self.state = state
        self.queries = []
        self.closed = False

    def _date_filtered_readings(self, sql, params):
        rows = list(self.state["readings"])
        p_idx = 0
        if "reading_date::date >= %s" in sql:
            start_d = params[p_idx]
            p_idx += 1
            rows = [r for r in rows if r["reading_date"] >= start_d]
        if "reading_date::date <= %s" in sql:
            end_d = params[p_idx]
            p_idx += 1
            rows = [r for r in rows if r["reading_date"] <= end_d]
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

        # Daily stats
        if "WITH daily_totals AS" in s and "COALESCE(AVG(daily_total), 0)" in s:
            rows = self._date_filtered_readings(s, params)
            daily = {}
            for r in rows:
                daily[r["reading_date"]] = daily.get(r["reading_date"], 0.0) + r["output_kwh"]
            if not daily:
                return _MockCursor([(0.0, 0)])
            return _MockCursor([(sum(daily.values()) / len(daily), len(daily))])

        if "ORDER BY daily_total DESC" in s:
            rows = self._date_filtered_readings(s, params)
            daily = {}
            for r in rows:
                daily[r["reading_date"]] = daily.get(r["reading_date"], 0.0) + r["output_kwh"]
            best = max(daily.items(), key=lambda kv: (kv[1], kv[0]))
            return _MockCursor([best])

        if "ORDER BY daily_total ASC" in s:
            rows = self._date_filtered_readings(s, params)
            daily = {}
            for r in rows:
                daily[r["reading_date"]] = daily.get(r["reading_date"], 0.0) + r["output_kwh"]
            low = min(daily.items(), key=lambda kv: (kv[1], kv[0]))
            return _MockCursor([low])

        if "DATE_TRUNC('month', reading_date)" in s:
            rows = self._date_filtered_readings(s, params)
            monthly = {}
            for r in rows:
                m = r["reading_date"].replace(day=1)
                monthly[m] = monthly.get(m, 0.0) + r["output_kwh"]
            return _MockCursor(sorted(monthly.items()))

        if "GROUP BY panel_name" in s:
            rows = self._date_filtered_readings(s, params)
            inv = {}
            for r in rows:
                d = inv.setdefault(r["panel_name"], {"total": 0.0, "count": 0, "days": set()})
                d["total"] += r["output_kwh"]
                d["count"] += 1
                d["days"].add(r["reading_date"])
            result = [
                (name, d["total"], d["count"], d["total"] / len(d["days"]))
                for name, d in sorted(inv.items(), key=lambda kv: (-kv[1]["total"], kv[0]))
            ]
            return _MockCursor(result)

        # Regional analytics CTE query
        if "WITH plant_counts AS" in s:
            rows = self._date_filtered_readings(s, params)
            result = []
            for reg in self.state["regions"]:
                p_count = sum(1 for p in self.state["plants"] if p["region_id"] == reg["id"])
                r_rows = [
                    r for r in rows
                    if r["region_id"] == reg["id"] and r["plant_id"] is not None
                ]
                total = sum(r["output_kwh"] for r in r_rows)
                avg = total / len(r_rows) if r_rows else 0.0
                result.append((reg["id"], reg["name"], p_count, len(r_rows), total, avg))
            result.sort(key=lambda x: (-x[4], x[1]))
            return _MockCursor(result)

        # Plant analytics CTE query
        if "WITH plant_readings AS" in s:
            rows = self._date_filtered_readings(s, params)
            reg_map = {reg["id"]: reg["name"] for reg in self.state["regions"]}
            result = []
            for p in self.state["plants"]:
                p_rows = [
                    r for r in rows
                    if r["plant_id"] == p["id"] and r["region_id"] is not None
                ]
                total = sum(r["output_kwh"] for r in p_rows)
                avg = total / len(p_rows) if p_rows else 0.0
                result.append((p["id"], p["name"], reg_map[p["region_id"]], len(p_rows), total, avg))
            result.sort(key=lambda x: (-x[4], x[2], x[1]))
            return _MockCursor(result)

        # Unassigned vs assigned summary
        if "FILTER (WHERE region_id IS NULL OR plant_id IS NULL)" in s:
            rows = self._date_filtered_readings(s, params)
            unassigned = [r for r in rows if r["region_id"] is None or r["plant_id"] is None]
            assigned = [r for r in rows if r["region_id"] is not None and r["plant_id"] is not None]
            return _MockCursor([(
                len(unassigned),
                sum(r["output_kwh"] for r in unassigned),
                len(assigned),
                sum(r["output_kwh"] for r in assigned),
                sum(r["output_kwh"] for r in rows),
            )])

        return _MockCursor([(0,)])

    def close(self):
        self.closed = True


def _extract_csrf(html: str) -> str:
    m = re.search(r'name="csrf_token"\s+value="([^"]+)"', html)
    assert m, "CSRF token not found in HTML"
    return m.group(1)


class Phase5AnalyticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ["SECRET_KEY"] = "test-secret-key-for-phase5"
        os.environ.pop("PREVIEW_MODE", None)
        import app as app_pkg
        cls.app = app_pkg.app

    def setUp(self):
        os.environ.pop("PREVIEW_MODE", None)
        self.state = {
            "users": {
                1: {"id": 1, "username": "boss", "password_hash": generate_password_hash("AdminPass!1"), "role": "admin", "is_active": True},
                2: {"id": 2, "username": "alice", "password_hash": generate_password_hash("AlicePass!1"), "role": "user", "is_active": True},
            },
            "regions": [
                {"id": 1, "name": "Upper Egypt"},
                {"id": 2, "name": "Red Sea"},
                {"id": 3, "name": "Empty Region"},
            ],
            "plants": [
                {"id": 1, "region_id": 1, "name": "Benban 1"},
                {"id": 2, "region_id": 2, "name": "Zafarana 1"},
                {"id": 3, "region_id": 3, "name": "Idle Station"},
            ],
            "readings": [
                {"reading_date": datetime.date(2026, 11, 20), "panel_name": "INV-1", "output_kwh": 30.0, "region_id": 1, "plant_id": 1},
                {"reading_date": datetime.date(2026, 12, 10), "panel_name": "INV-1", "output_kwh": 50.0, "region_id": 1, "plant_id": 1},
                {"reading_date": datetime.date(2026, 12, 10), "panel_name": "INV-2", "output_kwh": 20.0, "region_id": 2, "plant_id": 2},
                {"reading_date": datetime.date(2026, 12, 11), "panel_name": "LEGACY", "output_kwh": 40.0, "region_id": None, "plant_id": None},
            ],
        }
        self.conns = []

        def make_conn():
            c = _Phase5MockConn(self.state)
            self.conns.append(c)
            return c

        fake_db = types.ModuleType("app.db")
        fake_db.get_db_connection = make_conn
        sys.modules["app.db"] = fake_db
        self.client = self.app.test_client()

    def _login(self, username: str, password: str):
        token = _extract_csrf(self.client.get("/login").get_data(as_text=True))
        res = self.client.post(
            "/login",
            data={"username": username, "password": password, "csrf_token": token},
            follow_redirects=False,
        )
        self.assertEqual(res.status_code, 302)

    def test_access_control_anonymous_user_and_admin(self):
        self.assertEqual(self.client.get("/analytics").status_code, 302)

        self._login("alice", "AlicePass!1")
        self.assertEqual(self.client.get("/analytics").status_code, 403)

        c_admin = self.app.test_client()
        token = _extract_csrf(c_admin.get("/login").get_data(as_text=True))
        c_admin.post("/login", data={"username": "boss", "password": "AdminPass!1", "csrf_token": token})
        self.assertEqual(c_admin.get("/analytics").status_code, 200)

    def test_regional_plant_and_unassigned_totals_and_zero_reading_entities(self):
        self._login("boss", "AdminPass!1")
        r = self.client.get("/analytics")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)

        # Assigned (100.00) + Unassigned (40.00) = Overall (140.00)
        self.assertIn("100.00", html)
        self.assertIn("40.00", html)
        self.assertIn("140.00", html)

        # Regional totals & zero-reading region visible
        self.assertIn("Upper Egypt", html)
        self.assertIn("80.00", html)
        self.assertIn("Red Sea", html)
        self.assertIn("20.00", html)
        self.assertIn("Empty Region", html)

        # Plant highlights exclude zero-reading Idle Station
        self.assertIn("Benban 1", html)
        self.assertIn("Zafarana 1", html)
        self.assertIn("Idle Station", html)
        self.assertIn("No readings", html)

        # Existing inverter/monthly analytics remain intact
        self.assertIn("Monthly Production", html)
        self.assertIn("Inverter Performance", html)
        self.assertIn("Nov 2026", html)
        self.assertIn("Dec 2026", html)

    def test_date_filtering_parameterization_and_invalid_ranges(self):
        self._login("boss", "AdminPass!1")

        # Valid range: December only (excludes Nov 20 reading of 30.0)
        r = self.client.get("/analytics?start_date=2026-12-01&end_date=2026-12-31")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("110.00", html)  # 50 + 20 + 40
        self.assertIn("70.00", html)   # assigned 50 + 20
        self.assertIn("40.00", html)   # unassigned
        self.assertNotIn("Nov 2026", html)

        # Verify parameterized date filter applied to ALL analytics queries
        all_queries = [q for c in self.conns for q in c.queries]
        for marker in ("WITH plant_counts AS", "WITH plant_readings AS", "FILTER (WHERE region_id IS NULL"):
            matched = [(q, p) for q, p in all_queries if marker in q]
            self.assertTrue(matched, f"Missing query: {marker}")
            q_sql, q_params = matched[-1]
            self.assertIn("reading_date::date >= %s", q_sql)
            self.assertIn("reading_date::date <= %s", q_sql)
            self.assertEqual(q_params, (datetime.date(2026, 12, 1), datetime.date(2026, 12, 31)))

        # Invalid date format -> 400
        r_bad = self.client.get("/analytics?start_date=not-a-date")
        self.assertEqual(r_bad.status_code, 400)
        self.assertIn("Invalid date filter", r_bad.get_data(as_text=True))

        # Start date > end date -> 400
        r_rev = self.client.get("/analytics?start_date=2026-12-31&end_date=2026-12-01")
        self.assertEqual(r_rev.status_code, 400)
        self.assertIn("Start date cannot be later than end date", r_rev.get_data(as_text=True))

    def test_empty_dataset_handled_without_misleading_rankings(self):
        self.state["readings"] = []
        self._login("boss", "AdminPass!1")
        r = self.client.get("/analytics")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("No readings match this date range", html)
        self.assertNotIn("Benban 1", html)

    def test_partial_assignments_disjoint_and_multi_plant_region_no_fanout(self):
        self.state["plants"].append({"id": 4, "region_id": 1, "name": "Benban 2"})
        self.state["readings"].extend([
            # Second plant in Upper Egypt
            {"reading_date": datetime.date(2026, 12, 12), "panel_name": "INV-3", "output_kwh": 25.0, "region_id": 1, "plant_id": 4},
            # Partially assigned rows (must be counted ONLY in unassigned)
            {"reading_date": datetime.date(2026, 12, 12), "panel_name": "PART-A", "output_kwh": 15.0, "region_id": 1, "plant_id": None},
            {"reading_date": datetime.date(2026, 12, 12), "panel_name": "PART-B", "output_kwh": 5.0, "region_id": None, "plant_id": 2},
            # Active plant with 0.00 kWh recorded reading
            {"reading_date": datetime.date(2026, 12, 12), "panel_name": "ZERO-INV", "output_kwh": 0.0, "region_id": 3, "plant_id": 3},
        ])
        self._login("boss", "AdminPass!1")
        r = self.client.get("/analytics")
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)

        # Verify SQL requires BOTH region_id and plant_id non-NULL in region/plant CTEs
        all_queries = [q for c in self.conns for q, _ in c.queries]
        reg_sql = [q for q in all_queries if "WITH plant_counts AS" in q][-1]
        plant_sql = [q for q in all_queries if "WITH plant_readings AS" in q][-1]
        self.assertIn("WHERE region_id IS NOT NULL AND plant_id IS NOT NULL", reg_sql)
        self.assertIn("WHERE region_id IS NOT NULL AND plant_id IS NOT NULL", plant_sql)

        # Assigned: 30 + 50 + 20 + 25 + 0 = 125.00 (PART-A 15 + PART-B 5 excluded!)
        # Unassigned: 40 + 15 + 5 = 60.00
        # Overall: 125 + 60 = 185.00
        self.assertIn("125.00", html)
        self.assertIn("60.00", html)
        self.assertIn("185.00", html)
        # Upper Egypt (2 plants: Benban 1 = 80, Benban 2 = 25) -> 105.00, no fan-out
        self.assertIn("105.00", html)

        # Active zero-output plant (Idle Station) is now eligible as Lowest-Output Plant (Active)
        from app import _compute_plant_highlights
        high, low = _compute_plant_highlights([
            {"name": "Benban 1", "reading_count": 2, "total_output": 80.0},
            {"name": "Idle Station", "reading_count": 1, "total_output": 0.0},
            {"name": "Unrecorded", "reading_count": 0, "total_output": 0.0},
        ])
        self.assertEqual(high["name"], "Benban 1")
        self.assertEqual(low["name"], "Idle Station")

    def test_analytics_db_failure_returns_503_safely(self):
        # First authenticate with healthy mock, then fail DB on /analytics
        self._login("boss", "AdminPass!1")
        orig_conn = sys.modules["app.db"].get_db_connection

        def failing_after_auth():
            c = _Phase5MockConn(self.state)
            orig_exec = c.execute

            def exec_fail(sql, params=()):
                if "WITH daily_totals AS" in sql:
                    raise RuntimeError("secret-db-detail-999")
                return orig_exec(sql, params)

            c.execute = exec_fail
            return c

        sys.modules["app.db"].get_db_connection = failing_after_auth
        try:
            r = self.client.get("/analytics")
            self.assertEqual(r.status_code, 503)
            html = r.get_data(as_text=True)
            self.assertIn("DATABASE UNAVAILABLE", html)
            self.assertNotIn("secret-db-detail-999", html)
        finally:
            sys.modules["app.db"].get_db_connection = orig_conn

    def test_preview_mode_regional_plant_and_unassigned_without_db(self):
        os.environ["PREVIEW_MODE"] = "true"
        sys.modules.pop("app.db", None)
        try:
            c = self.app.test_client()
            token = _extract_csrf(c.get("/login").get_data(as_text=True))
            c.post("/login", data={"username": "admin", "password": "preview-admin", "csrf_token": token})

            r = c.get("/analytics")
            self.assertEqual(r.status_code, 200)
            html = r.get_data(as_text=True)
            self.assertIn("Upper Egypt (Demo)", html)
            self.assertIn("Red Sea (Demo)", html)
            self.assertIn("Sinai (Demo)", html)
            self.assertIn("El-Arish Array (Demo)", html)
            self.assertIn("Historical / Unassigned", html)
            self.assertIn("No readings", html)
            self.assertNotIn("app.db", sys.modules)
        finally:
            os.environ.pop("PREVIEW_MODE", None)


if __name__ == "__main__":
    unittest.main()
