
import datetime
import math
import os
import secrets
from dotenv import load_dotenv
from flask import Flask, abort, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from app.auth import (
    VALID_ROLES,
    get_csrf_token,
    is_safe_redirect_target,
    login_required,
    roles_required,
    validate_csrf_token,
)

load_dotenv()

app = Flask(__name__)

READINGS_PER_PAGE = 10


def _is_preview_mode() -> bool:
    return os.getenv("PREVIEW_MODE", "").strip().lower() == "true"


def _configure_session_security(flask_app: Flask) -> None:
    secret_key = os.getenv("SECRET_KEY", "").strip()
    if not secret_key:
        if _is_preview_mode():
            # Ephemeral in-memory key for isolated local preview mode only
            secret_key = secrets.token_hex(32)
        else:
            raise RuntimeError(
                "SECRET_KEY environment variable must be set when PREVIEW_MODE is not enabled."
            )

    flask_app.config["SECRET_KEY"] = secret_key
    flask_app.config["SESSION_COOKIE_HTTPONLY"] = True
    flask_app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    flask_app.config["SESSION_COOKIE_SECURE"] = (
        os.getenv("SESSION_COOKIE_SECURE", "").strip().lower() == "true"
    )


_configure_session_security(app)

_PREVIEW_USERS: dict[int, dict] | None = None


def _get_preview_users() -> dict[int, dict]:
    """Return isolated demo users for PREVIEW_MODE=true only."""
    global _PREVIEW_USERS
    if _PREVIEW_USERS is None:
        _PREVIEW_USERS = {
            1: {
                "id": 1,
                "username": "admin",
                "password_hash": generate_password_hash("preview-admin"),
                "role": "admin",
                "is_active": True,
            },
            2: {
                "id": 2,
                "username": "user",
                "password_hash": generate_password_hash("preview-user"),
                "role": "user",
                "is_active": True,
            },
        }
    return _PREVIEW_USERS


@app.context_processor
def inject_auth_context():
    return {
        "csrf_token": get_csrf_token,
        "current_user": getattr(g, "current_user", None),
    }


@app.before_request
def load_current_user_and_protect_csrf():
    if request.method == "POST" and app.config.get("CSRF_ENABLED", True):
        if not validate_csrf_token():
            abort(403)

    g.current_user = None
    if request.endpoint in ("static", "health"):
        return

    user_id = session.get("user_id")
    if user_id is None:
        return

    if _is_preview_mode():
        demo_user = _get_preview_users().get(user_id)
        if demo_user and demo_user.get("is_active"):
            g.current_user = {
                "id": demo_user["id"],
                "username": demo_user["username"],
                "role": demo_user["role"],
                "is_active": True,
            }
        else:
            session.clear()
        return

    from app.db import get_db_connection

    conn = None
    try:
        conn = get_db_connection()
        row = conn.execute(
            """
            SELECT id, username, role, is_active
            FROM users
            WHERE id = %s
            """,
            (user_id,),
        ).fetchone()
        if row and row[3]:
            g.current_user = {
                "id": row[0],
                "username": row[1],
                "role": row[2],
                "is_active": bool(row[3]),
            }
        else:
            session.clear()
    except Exception:
        g.current_user = None
    finally:
        if conn is not None:
            conn.close()


def _get_preview_context_for_user(user: dict | None) -> dict:
    """Return clearly labeled demo dashboard data scoped to the logged-in preview user."""
    all_rows = _get_preview_readings()
    if user and user.get("role") != "admin":
        rows = [row for row in all_rows if row[8] == user.get("id")]
    else:
        rows = list(all_rows)

    if not rows:
        return {
            "total": 0.0,
            "average": 0.0,
            "inverter_count": 0,
            "best": 0.0,
            "chart_data": [],
            "recent_readings": [],
            "monthly_summary": None,
            "preview_mode": True,
        }

    total = sum(float(r[2]) for r in rows)
    daily_totals: dict[datetime.date, float] = {}
    for r in rows:
        daily_totals[r[0]] = daily_totals.get(r[0], 0.0) + float(r[2])

    average = sum(daily_totals.values()) / len(daily_totals)
    inverter_count = len({r[1] for r in rows})
    best = max(daily_totals.values())

    recent_days = sorted(daily_totals.items(), key=lambda kv: kv[0])[-7:]
    max_daily = max(v for _, v in recent_days)
    chart_data = [
        {
            "day": day.strftime("%a"),
            "value": val,
            "height": max(5, round(val / max_daily * 100)) if max_daily > 0 else 0,
        }
        for day, val in recent_days
    ]

    sorted_rows = sorted(rows, key=lambda r: (r[0], float(r[2])), reverse=True)
    recent_readings = [(r[0], r[1], float(r[2])) for r in sorted_rows[:5]]

    latest_month_start = max(r[0] for r in rows).replace(day=1)
    month_daily = {d: v for d, v in daily_totals.items() if d.replace(day=1) == latest_month_start}
    best_day, best_output = max(month_daily.items(), key=lambda kv: (kv[1], kv[0]))
    monthly_summary = {
        "month_label": f"{latest_month_start.strftime('%B %Y')} (Demo)",
        "total": sum(month_daily.values()),
        "average": sum(month_daily.values()) / len(month_daily),
        "best_day": best_day.strftime("%Y-%m-%d"),
        "best_output": best_output,
    }

    return {
        "total": total,
        "average": average,
        "inverter_count": inverter_count,
        "best": best,
        "chart_data": chart_data,
        "recent_readings": recent_readings,
        "monthly_summary": monthly_summary,
        "preview_mode": True,
    }


def _get_preview_context() -> dict:
    """Return clearly labeled demo data for local UI preview without PostgreSQL."""
    return _get_preview_context_for_user(getattr(g, "current_user", None))


@app.route("/login", methods=["GET", "POST"])
def login():
    if getattr(g, "current_user", None) is not None:
        return redirect(url_for("home"))

    next_url = request.args.get("next", "")
    if not is_safe_redirect_target(next_url):
        next_url = ""

    error = None
    username = ""
    status_code = 200
    preview = _is_preview_mode()

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        if not username or not password:
            error = "Invalid username or password."
            status_code = 401
        elif preview:
            matched = next(
                (u for u in _get_preview_users().values() if u["username"] == username),
                None,
            )
            if matched and matched.get("is_active") and check_password_hash(matched["password_hash"], password):
                session.clear()
                session["user_id"] = matched["id"]
                return redirect(next_url or url_for("home"))
            error = "Invalid username or password."
            status_code = 401
        else:
            from app.db import get_db_connection

            conn = None
            try:
                conn = get_db_connection()
                row = conn.execute(
                    """
                    SELECT id, username, password_hash, role, is_active
                    FROM users
                    WHERE username = %s
                    """,
                    (username,),
                ).fetchone()
                if row and row[4] and check_password_hash(row[2], password):
                    session.clear()
                    session["user_id"] = row[0]
                    return redirect(next_url or url_for("home"))
                error = "Invalid username or password."
                status_code = 401
            except Exception:
                error = "Unable to connect to the authentication database right now. Please try again shortly."
                status_code = 503
            finally:
                if conn is not None:
                    conn.close()

    return render_template(
        "login.html",
        error=error,
        username=username,
        next_url=next_url,
        preview_mode=preview,
    ), status_code


@app.route("/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_required
def home():
    if _is_preview_mode():
        return render_template("index.html", **_get_preview_context())

    conn = None

    try:
        from app.db import get_db_connection

        conn = get_db_connection()

        current = getattr(g, "current_user", None)
        is_admin = bool(current and current.get("role") == "admin")
        if is_admin:
            user_where = ""
            user_and = ""
            user_params: tuple = ()
        else:
            current_uid = current["id"] if current else -1
            user_where = "WHERE user_id = %s"
            user_and = "AND user_id = %s"
            user_params = (current_uid,)

        # Total production
        total = conn.execute(f"""
            SELECT COALESCE(SUM(output_kwh), 0)
            FROM readings
            {user_where}
        """, user_params).fetchone()[0]

        # Average daily production
        average = conn.execute(f"""
            SELECT COALESCE(AVG(daily_total), 0)
            FROM (
                SELECT reading_date::date AS day, SUM(output_kwh) AS daily_total
                FROM readings
                {user_where}
                GROUP BY reading_date::date
            ) AS daily
        """, user_params).fetchone()[0]

        # Number of monitored inverters
        inverter_count = conn.execute(f"""
            SELECT COUNT(DISTINCT panel_name)
            FROM readings
            {user_where}
        """, user_params).fetchone()[0]

        # Best daily production
        best = conn.execute(f"""
            SELECT COALESCE(MAX(daily_total), 0)
            FROM (
                SELECT reading_date::date AS day, SUM(output_kwh) AS daily_total
                FROM readings
                {user_where}
                GROUP BY reading_date::date
            ) AS daily
        """, user_params).fetchone()[0]

        # Last 7 days for chart
        weekly_rows = conn.execute(f"""
            SELECT reading_date::date AS day, SUM(output_kwh) AS daily_total
            FROM readings
            {user_where}
            GROUP BY reading_date::date
            ORDER BY day DESC
            LIMIT 7
        """, user_params).fetchall()

        weekly_rows.reverse()

        max_daily = max(
            (float(row[1]) for row in weekly_rows),
            default=0
        )

        chart_data = []

        for date, value in weekly_rows:
            height = (
                max(5, round(float(value) / max_daily * 100))
                if max_daily > 0 else 0
            )

            chart_data.append({
                "day": date.strftime("%a"),
                "value": float(value),
                "height": height
            })

        # Latest readings
        recent_readings = conn.execute(f"""
            SELECT reading_date, panel_name, output_kwh
            FROM readings
            {user_where}
            ORDER BY reading_date DESC, output_kwh DESC
            LIMIT 5
        """, user_params).fetchall()

        # Monthly summary for the latest available month
        latest_month_start = conn.execute(f"""
            SELECT DATE_TRUNC('month', MAX(reading_date))::date
            FROM readings
            {user_where}
        """, user_params).fetchone()[0]

        monthly_summary = None
        if latest_month_start is not None:
            monthly_params = (latest_month_start, latest_month_start) + user_params
            monthly_totals = conn.execute(f"""
                WITH daily_totals AS (
                    SELECT
                        reading_date::date AS day,
                        SUM(output_kwh) AS daily_total
                    FROM readings
                    WHERE reading_date >= %s
                      AND reading_date < (%s::date + INTERVAL '1 month')
                      {user_and}
                    GROUP BY reading_date::date
                )
                SELECT
                    COALESCE(SUM(daily_total), 0),
                    COALESCE(AVG(daily_total), 0)
                FROM daily_totals
            """, monthly_params).fetchone()

            best_day_row = conn.execute(f"""
                SELECT
                    reading_date::date AS day,
                    SUM(output_kwh) AS daily_total
                FROM readings
                WHERE reading_date >= %s
                  AND reading_date < (%s::date + INTERVAL '1 month')
                  {user_and}
                GROUP BY reading_date::date
                ORDER BY daily_total DESC, day DESC
                LIMIT 1
            """, monthly_params).fetchone()

            monthly_summary = {
                "month_label": latest_month_start.strftime("%B %Y"),
                "total": float(monthly_totals[0]),
                "average": float(monthly_totals[1]),
                "best_day": best_day_row[0].strftime("%Y-%m-%d") if best_day_row else None,
                "best_output": float(best_day_row[1]) if best_day_row else 0.0,
            }

        return render_template(
            "index.html",
            total=total,
            average=average,
            inverter_count=inverter_count,
            best=best,
            chart_data=chart_data,
            recent_readings=recent_readings,
            monthly_summary=monthly_summary,
            preview_mode=False,
            db_error=None
        )

    except Exception:
        return render_template(
            "index.html",
            total=0,
            average=0,
            inverter_count=0,
            best=0,
            chart_data=[],
            recent_readings=[],
            monthly_summary=None,
            preview_mode=False,
            db_error="Unable to connect to the monitoring database right now. Please try again shortly."
        ), 503

    finally:
        if conn is not None:
            conn.close()


def _parse_optional_date(raw: str):
    """Parse an optional YYYY-MM-DD date string."""
    value = raw.strip()
    if not value:
        return None, True
    try:
        return datetime.date.fromisoformat(value), True
    except ValueError:
        return None, False


def _parse_optional_float(raw: str, label: str, errors: list[str]):
    """Parse an optional finite float field."""
    value = raw.strip()
    if not value:
        return None
    try:
        parsed = float(value)
    except ValueError:
        errors.append(f"{label} must be a valid number.")
        return None
    if not math.isfinite(parsed):
        errors.append(f"{label} must be a finite number.")
        return None
    return parsed


def _validate_reading_form(form) -> tuple[dict, list[str]]:
    """Validate Add New Reading form inputs."""
    errors: list[str] = []

    raw_date = form.get("reading_date", "").strip()
    reading_date = None
    if not raw_date:
        errors.append("Reading date is required.")
    else:
        try:
            reading_date = datetime.date.fromisoformat(raw_date)
        except ValueError:
            errors.append("Reading date must be a valid date (YYYY-MM-DD).")

    panel_name = form.get("panel_name", "").strip()
    if not panel_name:
        errors.append("Inverter name is required.")

    raw_output = form.get("output_kwh", "").strip()
    output_kwh = None
    if not raw_output:
        errors.append("Output (kWh) is required.")
    else:
        try:
            output_kwh = float(raw_output)
            if not math.isfinite(output_kwh) or output_kwh < 0:
                errors.append("Output (kWh) must be a valid number greater than or equal to 0.")
        except ValueError:
            errors.append("Output (kWh) must be a valid number.")

    raw_region_id = form.get("region_id", "").strip()
    region_id = None
    if not raw_region_id:
        errors.append("Region is required.")
    else:
        try:
            region_id = int(raw_region_id)
            if region_id <= 0:
                errors.append("Selected region is invalid.")
                region_id = None
        except ValueError:
            errors.append("Selected region is invalid.")

    raw_plant_id = form.get("plant_id", "").strip()
    plant_id = None
    if not raw_plant_id:
        errors.append("Solar plant is required.")
    else:
        try:
            plant_id = int(raw_plant_id)
            if plant_id <= 0:
                errors.append("Selected solar plant is invalid.")
                plant_id = None
        except ValueError:
            errors.append("Selected solar plant is invalid.")

    ambient_temperature_avg_c = _parse_optional_float(form.get("ambient_temp", ""), "Ambient temperature", errors)
    module_temperature_avg_c = _parse_optional_float(form.get("module_temp", ""), "Module temperature", errors)
    irradiation_avg = _parse_optional_float(form.get("avg_irradiation", ""), "Average irradiation", errors)
    irradiation_max = _parse_optional_float(form.get("max_irradiation", ""), "Maximum irradiation", errors)
    note = form.get("note", "").strip() or None

    cleaned = {
        "reading_date": reading_date,
        "panel_name": panel_name,
        "output_kwh": output_kwh,
        "note": note,
        "region_id": region_id,
        "plant_id": plant_id,
        "ambient_temperature_avg_c": ambient_temperature_avg_c,
        "module_temperature_avg_c": module_temperature_avg_c,
        "irradiation_avg": irradiation_avg,
        "irradiation_max": irradiation_max,
    }
    return cleaned, errors


def _get_preview_readings() -> list[tuple]:
    """Return demo readings aligned with:
    (reading_date, panel_name, output_kwh, note,
     ambient_temperature_avg_c, module_temperature_avg_c, irradiation_avg, irradiation_max,
     user_id, region_id, plant_id, region_name, plant_name).
    """
    return [
        # Assigned to demo admin (user_id=1)
        (datetime.date(2026, 12, 6), "Inverter-A (Demo)", 14.20, "Clear sky", 24.5, 41.2, 0.62, 0.89, 1, 1, 1, "Upper Egypt (Demo)", "Benban Station 1 (Demo)"),
        (datetime.date(2026, 12, 5), "Inverter-A (Demo)", 16.40, "Optimal output", 23.1, 39.8, 0.68, 0.94, 1, 1, 1, "Upper Egypt (Demo)", "Benban Station 1 (Demo)"),
        (datetime.date(2026, 12, 4), "Inverter-A (Demo)", 9.80, "Light cloud", 21.4, 34.0, 0.42, 0.71, 1, 1, 2, "Upper Egypt (Demo)", "Kom Ombo Array (Demo)"),
        (datetime.date(2026, 12, 3), "Inverter-A (Demo)", 13.50, None, 22.8, 37.5, 0.58, 0.84, 1, 1, 2, "Upper Egypt (Demo)", "Kom Ombo Array (Demo)"),
        # Assigned to demo regular user (user_id=2)
        (datetime.date(2026, 12, 6), "Inverter-B (Demo)", 11.65, "Peak noon", 24.5, 40.8, 0.61, 0.88, 2, 2, 3, "Red Sea (Demo)", "Zafarana Solar (Demo)"),
        (datetime.date(2026, 12, 5), "Inverter-B (Demo)", 14.90, None, 23.1, 39.5, 0.67, 0.92, 2, 2, 3, "Red Sea (Demo)", "Zafarana Solar (Demo)"),
        (datetime.date(2026, 12, 4), "Inverter-B (Demo)", 10.00, None, 21.4, 34.2, 0.43, 0.72, 2, 2, 3, "Red Sea (Demo)", "Zafarana Solar (Demo)"),
        (datetime.date(2026, 12, 3), "Inverter-B (Demo)", 12.10, None, 22.8, 37.1, 0.57, 0.82, 2, 2, 3, "Red Sea (Demo)", "Zafarana Solar (Demo)"),
        # Historical / Unassigned rows (user_id=None, region_id=None, plant_id=None)
        (datetime.date(2026, 12, 6), "Inverter-C (Demo)", 8.30, None, 24.5, 39.4, 0.59, 0.85, None, None, None, None, None),
        (datetime.date(2026, 12, 5), "Inverter-C (Demo)", 11.50, None, 23.1, 38.9, 0.65, 0.90, None, None, None, None, None),
        (datetime.date(2026, 12, 2), "Inverter-C (Demo)", 10.90, "Routine check", 22.0, 36.4, 0.55, 0.80, None, None, None, None, None),
        (datetime.date(2026, 12, 1), "Inverter-A (Demo)", 15.10, None, 23.6, 38.7, 0.64, 0.91, None, None, None, None, None),
    ]


@app.route("/readings", methods=["GET", "POST"])
@login_required
def readings():
    form_errors: list[str] = []
    form_data: dict = {}
    status_code = 200

    panel_filter = request.args.get("panel_name", "").strip()
    raw_start = request.args.get("start_date", "").strip()
    raw_end = request.args.get("end_date", "").strip()
    start_date, start_ok = _parse_optional_date(raw_start)
    end_date, end_ok = _parse_optional_date(raw_end)

    filter_warning = None
    if not start_ok or not end_ok:
        filter_warning = "Invalid date filter ignored. Use YYYY-MM-DD format."
        start_date = start_date if start_ok else None
        end_date = end_date if end_ok else None

    filters = {
        "panel_name": panel_filter,
        "start_date": raw_start if start_ok else "",
        "end_date": raw_end if end_ok else "",
    }

    page = request.args.get("page", 1, type=int) or 1
    if page < 1:
        page = 1

    current = getattr(g, "current_user", None)
    is_admin = bool(current and current.get("role") == "admin")
    current_user_id = current["id"] if current else -1

    if _is_preview_mode():
        regions, plants = _get_preview_regions_and_plants()
        if request.method == "POST":
            cleaned, form_errors = _validate_reading_form(request.form)
            if not form_errors:
                region_ok = any(r["id"] == cleaned["region_id"] for r in regions)
                plant_match = next((p for p in plants if p["id"] == cleaned["plant_id"]), None)
                if not region_ok:
                    form_errors.append("Selected region does not exist.")
                elif plant_match is None:
                    form_errors.append("Selected solar plant does not exist.")
                elif plant_match["region_id"] != cleaned["region_id"]:
                    form_errors.append("Selected solar plant does not belong to the selected region.")
            if not form_errors:
                return redirect(url_for(
                    "readings",
                    preview_saved="1",
                    saved_date=cleaned["reading_date"].isoformat(),
                    saved_panel=cleaned["panel_name"],
                    saved_output=f"{cleaned['output_kwh']:.2f}",
                ))
            form_data = request.form.to_dict()
            status_code = 400

        saved_summary = None
        if request.args.get("preview_saved") == "1" and request.args.get("saved_panel"):
            saved_summary = {
                "date": request.args.get("saved_date", ""),
                "panel": request.args.get("saved_panel", ""),
                "output": request.args.get("saved_output", ""),
            }

        all_rows = _get_preview_readings()
        scoped_rows = all_rows if is_admin else [row for row in all_rows if row[8] == current_user_id]
        inverters = sorted({row[1] for row in scoped_rows})
        filtered = [
            row for row in scoped_rows
            if (not panel_filter or row[1] == panel_filter)
            and (start_date is None or row[0] >= start_date)
            and (end_date is None or row[0] <= end_date)
        ]
        total_count = len(filtered)
        total_pages = max(1, (total_count + READINGS_PER_PAGE - 1) // READINGS_PER_PAGE)
        page = min(page, total_pages)
        offset = (page - 1) * READINGS_PER_PAGE
        page_rows = filtered[offset:offset + READINGS_PER_PAGE]

        return render_template(
            "readings.html",
            readings=page_rows,
            inverters=inverters,
            regions=regions,
            plants=plants,
            is_admin=is_admin,
            filters=filters,
            filter_warning=filter_warning,
            page=page,
            total_pages=total_pages,
            total_count=total_count,
            form_errors=form_errors,
            form_data=form_data,
            saved=False,
            preview_saved=request.args.get("preview_saved") == "1",
            saved_summary=saved_summary,
            preview_mode=True,
            db_error=None,
        ), status_code

    from app.db import get_db_connection

    conn = None
    try:
        conn = get_db_connection()

        if request.method == "POST":
            cleaned, form_errors = _validate_reading_form(request.form)
            if not form_errors:
                region_row = conn.execute(
                    "SELECT id FROM regions WHERE id = %s",
                    (cleaned["region_id"],),
                ).fetchone()
                plant_row = conn.execute(
                    "SELECT id, region_id FROM plants WHERE id = %s",
                    (cleaned["plant_id"],),
                ).fetchone()
                if not region_row:
                    form_errors.append("Selected region does not exist.")
                elif not plant_row:
                    form_errors.append("Selected solar plant does not exist.")
                elif plant_row[1] != cleaned["region_id"]:
                    form_errors.append("Selected solar plant does not belong to the selected region.")

            if not form_errors:
                # Always force user_id from authenticated server session (never browser input)
                conn.execute("""
                    INSERT INTO readings (
                        reading_date,
                        panel_name,
                        output_kwh,
                        note,
                        user_id,
                        region_id,
                        plant_id,
                        ambient_temperature_avg_c,
                        module_temperature_avg_c,
                        irradiation_avg,
                        irradiation_max
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """, (
                    cleaned["reading_date"],
                    cleaned["panel_name"],
                    cleaned["output_kwh"],
                    cleaned["note"],
                    current_user_id,
                    cleaned["region_id"],
                    cleaned["plant_id"],
                    cleaned["ambient_temperature_avg_c"],
                    cleaned["module_temperature_avg_c"],
                    cleaned["irradiation_avg"],
                    cleaned["irradiation_max"],
                ))
                conn.commit()
                return redirect(url_for(
                    "readings",
                    saved="1",
                    saved_date=cleaned["reading_date"].isoformat(),
                    saved_panel=cleaned["panel_name"],
                    saved_output=f"{cleaned['output_kwh']:.2f}",
                ))
            form_data = request.form.to_dict()
            status_code = 400

        regions = _fetch_regions_list(conn)
        plants = _fetch_plants_list(conn)

        if is_admin:
            inverter_rows = conn.execute("""
                SELECT DISTINCT panel_name
                FROM readings
                ORDER BY panel_name ASC
            """).fetchall()
        else:
            inverter_rows = conn.execute("""
                SELECT DISTINCT panel_name
                FROM readings
                WHERE user_id = %s
                ORDER BY panel_name ASC
            """, (current_user_id,)).fetchall()
        inverters = [row[0] for row in inverter_rows if row[0]]

        conditions: list[str] = []
        params: list = []
        if not is_admin:
            conditions.append("r.user_id = %s")
            params.append(current_user_id)
        if panel_filter:
            conditions.append("r.panel_name = %s")
            params.append(panel_filter)
        if start_date is not None:
            conditions.append("r.reading_date::date >= %s")
            params.append(start_date)
        if end_date is not None:
            conditions.append("r.reading_date::date <= %s")
            params.append(end_date)

        where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""

        total_count = conn.execute(
            f"SELECT COUNT(*) FROM readings r {where_sql}",
            tuple(params),
        ).fetchone()[0]

        total_pages = max(1, (total_count + READINGS_PER_PAGE - 1) // READINGS_PER_PAGE)
        page = min(page, total_pages)
        offset = (page - 1) * READINGS_PER_PAGE

        page_rows = conn.execute(
            f"""
            SELECT
                r.reading_date,
                r.panel_name,
                r.output_kwh,
                r.note,
                r.ambient_temperature_avg_c,
                r.module_temperature_avg_c,
                r.irradiation_avg,
                r.irradiation_max,
                r.user_id,
                r.region_id,
                r.plant_id,
                reg.name AS region_name,
                p.name AS plant_name
            FROM readings r
            LEFT JOIN regions reg ON reg.id = r.region_id
            LEFT JOIN plants p ON p.id = r.plant_id
            {where_sql}
            ORDER BY r.reading_date DESC, r.output_kwh DESC
            LIMIT %s OFFSET %s
            """,
            tuple(params + [READINGS_PER_PAGE, offset]),
        ).fetchall()

        saved_summary = None
        if request.args.get("saved") == "1" and request.args.get("saved_panel"):
            saved_summary = {
                "date": request.args.get("saved_date", ""),
                "panel": request.args.get("saved_panel", ""),
                "output": request.args.get("saved_output", ""),
            }

        return render_template(
            "readings.html",
            readings=page_rows,
            inverters=inverters,
            regions=regions,
            plants=plants,
            is_admin=is_admin,
            filters=filters,
            filter_warning=filter_warning,
            page=page,
            total_pages=total_pages,
            total_count=total_count,
            form_errors=form_errors,
            form_data=form_data,
            saved=request.args.get("saved") == "1",
            preview_saved=False,
            saved_summary=saved_summary,
            preview_mode=False,
            db_error=None,
        ), status_code

    except Exception:
        if conn is not None and hasattr(conn, "rollback"):
            conn.rollback()
        return render_template(
            "readings.html",
            readings=[],
            inverters=[],
            regions=[],
            plants=[],
            is_admin=is_admin,
            filters=filters,
            filter_warning=filter_warning,
            page=1,
            total_pages=1,
            total_count=0,
            form_errors=form_errors,
            form_data=request.form.to_dict() if request.method == "POST" else form_data,
            saved=False,
            preview_saved=False,
            saved_summary=None,
            preview_mode=False,
            db_error="Unable to connect to the monitoring database right now. Please try again shortly.",
        ), 503

    finally:
        if conn is not None:
            conn.close()


def _build_analytics_insights(
    inverter_stats: list[dict],
    monthly_chart: list[dict],
    daily_summary: dict | None,
) -> list[str]:
    """Build factual summary insights strictly from computed query results."""
    insights: list[str] = []
    if inverter_stats:
        top_inv = inverter_stats[0]
        insights.append(
            f"{top_inv['panel_name']} leads production with "
            f"{top_inv['total_output']:.2f} kWh ({top_inv['share_pct']:.1f}% of total output)."
        )
    if daily_summary and daily_summary["day_count"] >= 2:
        spread = daily_summary["best_output"] - daily_summary["lowest_output"]
        insights.append(
            f"Daily output ranged from {daily_summary['lowest_output']:.2f} kWh "
            f"({daily_summary['lowest_day']}) to {daily_summary['best_output']:.2f} kWh "
            f"({daily_summary['best_day']}), a {spread:.2f} kWh spread."
        )
    if len(monthly_chart) >= 2:
        peak_month = max(monthly_chart, key=lambda m: m["value"])
        insights.append(
            f"Highest monthly total was {peak_month['label']} at {peak_month['value']:.2f} kWh."
        )
    return insights


def _compute_plant_highlights(plant_stats: list[dict]) -> tuple[dict | None, dict | None]:
    """Return (highest_plant, lowest_plant) strictly among plants with reading_count > 0."""
    active_plants = [p for p in plant_stats if p["reading_count"] > 0]
    if not active_plants:
        return None, None
    highest = max(active_plants, key=lambda p: (p["total_output"], p["name"]))
    lowest = min(active_plants, key=lambda p: (p["total_output"], p["name"]))
    return highest, lowest


def _build_bar_chart(items: list[dict], label_key: str, value_key: str) -> list[dict]:
    """Build bar-chart items using the existing Solar Tech chart convention."""
    max_val = max((item[value_key] for item in items), default=0.0)
    return [
        {
            "label": item[label_key],
            "value": item[value_key],
            "height": (
                max(5, round(item[value_key] / max_val * 100))
                if max_val > 0 and item[value_key] > 0
                else 0
            ),
        }
        for item in items
    ]


def _get_preview_analytics(start_date: datetime.date | None, end_date: datetime.date | None) -> dict:
    """Compute preview-mode analytics strictly from demo readings without PostgreSQL."""
    regions, plants = _get_preview_regions_and_plants()
    all_rows = _get_preview_readings()
    rows = [
        row for row in all_rows
        if (start_date is None or row[0] >= start_date)
        and (end_date is None or row[0] <= end_date)
    ]

    # Regional stats (include zero-reading regions)
    region_plant_counts: dict[int, int] = {}
    for p in plants:
        region_plant_counts[p["region_id"]] = region_plant_counts.get(p["region_id"], 0) + 1

    reg_acc: dict[int, dict] = {
        r["id"]: {
            "id": r["id"],
            "name": r["name"],
            "plant_count": region_plant_counts.get(r["id"], 0),
            "reading_count": 0,
            "total_output": 0.0,
        }
        for r in regions
    }
    for row in rows:
        rid, pid = row[9], row[10]
        if rid is not None and pid is not None and rid in reg_acc:
            reg_acc[rid]["reading_count"] += 1
            reg_acc[rid]["total_output"] += float(row[2])

    region_stats = []
    for data in sorted(reg_acc.values(), key=lambda x: (-x["total_output"], x["name"])):
        avg_per_reading = (
            data["total_output"] / data["reading_count"]
            if data["reading_count"] > 0 else 0.0
        )
        region_stats.append({
            **data,
            "avg_per_reading": avg_per_reading,
        })

    # Plant stats (include zero-reading plants)
    plant_acc: dict[int, dict] = {
        p["id"]: {
            "id": p["id"],
            "name": p["name"],
            "region_name": p["region_name"],
            "reading_count": 0,
            "total_output": 0.0,
        }
        for p in plants
    }
    for row in rows:
        rid, pid = row[9], row[10]
        if rid is not None and pid is not None and pid in plant_acc:
            plant_acc[pid]["reading_count"] += 1
            plant_acc[pid]["total_output"] += float(row[2])

    plant_stats = []
    for data in sorted(plant_acc.values(), key=lambda x: (-x["total_output"], x["region_name"], x["name"])):
        avg_per_reading = (
            data["total_output"] / data["reading_count"]
            if data["reading_count"] > 0 else 0.0
        )
        plant_stats.append({
            **data,
            "avg_per_reading": avg_per_reading,
        })

    highest_plant, lowest_plant = _compute_plant_highlights(plant_stats)
    region_chart = _build_bar_chart(region_stats, "name", "total_output")
    plant_chart = _build_bar_chart(plant_stats, "name", "total_output")

    # Historical / unassigned summary
    unassigned_rows = [r for r in rows if r[9] is None or r[10] is None]
    assigned_rows = [r for r in rows if r[9] is not None and r[10] is not None]
    unassigned_summary = {
        "reading_count": len(unassigned_rows),
        "total_output": sum(float(r[2]) for r in unassigned_rows),
        "assigned_count": len(assigned_rows),
        "assigned_output": sum(float(r[2]) for r in assigned_rows),
        "overall_output": sum(float(r[2]) for r in rows),
    }

    if not rows:
        return {
            "inverter_stats": [],
            "monthly_chart": [],
            "daily_summary": None,
            "insights": [],
            "region_stats": region_stats,
            "plant_stats": plant_stats,
            "region_chart": region_chart,
            "plant_chart": plant_chart,
            "highest_plant": highest_plant,
            "lowest_plant": lowest_plant,
            "unassigned_summary": unassigned_summary,
        }

    # Aggregate daily totals across all inverters first
    daily_totals: dict[datetime.date, float] = {}
    for row in rows:
        daily_totals[row[0]] = daily_totals.get(row[0], 0.0) + float(row[2])

    best_day, best_output = max(daily_totals.items(), key=lambda kv: (kv[1], kv[0]))
    lowest_day, lowest_output = min(daily_totals.items(), key=lambda kv: (kv[1], kv[0]))
    avg_daily = sum(daily_totals.values()) / len(daily_totals)

    daily_summary = {
        "best_day": best_day.strftime("%Y-%m-%d"),
        "best_output": best_output,
        "lowest_day": lowest_day.strftime("%Y-%m-%d"),
        "lowest_output": lowest_output,
        "average": avg_daily,
        "day_count": len(daily_totals),
    }

    # Monthly production
    monthly_totals: dict[datetime.date, float] = {}
    for row in rows:
        m_start = row[0].replace(day=1)
        monthly_totals[m_start] = monthly_totals.get(m_start, 0.0) + float(row[2])

    max_monthly = max(monthly_totals.values(), default=0.0)
    monthly_chart = [
        {
            "label": m_start.strftime("%b %Y"),
            "value": val,
            "height": max(5, round(val / max_monthly * 100)) if max_monthly > 0 else 0,
        }
        for m_start, val in sorted(monthly_totals.items(), key=lambda kv: kv[0])
    ]

    # Inverter performance
    inv_acc: dict[str, dict] = {}
    for row in rows:
        name = row[1]
        if name not in inv_acc:
            inv_acc[name] = {"total": 0.0, "count": 0, "days": set()}
        inv_acc[name]["total"] += float(row[2])
        inv_acc[name]["count"] += 1
        inv_acc[name]["days"].add(row[0])

    grand_total = sum(v["total"] for v in inv_acc.values())
    inverter_stats = [
        {
            "panel_name": name,
            "total_output": data["total"],
            "reading_count": data["count"],
            "avg_daily": data["total"] / len(data["days"]) if data["days"] else 0.0,
            "share_pct": (data["total"] / grand_total * 100.0) if grand_total > 0 else 0.0,
        }
        for name, data in sorted(inv_acc.items(), key=lambda kv: (-kv[1]["total"], kv[0]))
    ]

    insights = _build_analytics_insights(inverter_stats, monthly_chart, daily_summary)
    return {
        "inverter_stats": inverter_stats,
        "monthly_chart": monthly_chart,
        "daily_summary": daily_summary,
        "insights": insights,
        "region_stats": region_stats,
        "plant_stats": plant_stats,
        "region_chart": region_chart,
        "plant_chart": plant_chart,
        "highest_plant": highest_plant,
        "lowest_plant": lowest_plant,
        "unassigned_summary": unassigned_summary,
    }


@app.route("/analytics")
@roles_required("admin")
def analytics():
    raw_start = request.args.get("start_date", "").strip()
    raw_end = request.args.get("end_date", "").strip()
    start_date, start_ok = _parse_optional_date(raw_start)
    end_date, end_ok = _parse_optional_date(raw_end)

    filter_warning = None
    invalid_range = False
    status_code = 200
    if not start_ok or not end_ok:
        filter_warning = "Invalid date filter. Use YYYY-MM-DD format."
        invalid_range = True
        status_code = 400
    elif start_date is not None and end_date is not None and start_date > end_date:
        filter_warning = "Start date cannot be later than end date."
        invalid_range = True
        status_code = 400

    filters = {
        "start_date": raw_start if start_ok else "",
        "end_date": raw_end if end_ok else "",
    }

    empty_unassigned = {
        "reading_count": 0,
        "total_output": 0.0,
        "assigned_count": 0,
        "assigned_output": 0.0,
        "overall_output": 0.0,
    }

    if invalid_range:
        return render_template(
            "analytics.html",
            filters=filters,
            filter_warning=filter_warning,
            inverter_stats=[],
            monthly_chart=[],
            daily_summary=None,
            insights=[],
            region_stats=[],
            plant_stats=[],
            region_chart=[],
            plant_chart=[],
            highest_plant=None,
            lowest_plant=None,
            unassigned_summary=empty_unassigned,
            preview_mode=_is_preview_mode(),
            db_error=None,
        ), status_code

    if _is_preview_mode():
        data = _get_preview_analytics(start_date, end_date)
        return render_template(
            "analytics.html",
            filters=filters,
            filter_warning=filter_warning,
            preview_mode=True,
            db_error=None,
            **data,
        ), status_code

    from app.db import get_db_connection

    conn = None
    try:
        conn = get_db_connection()

        conditions: list[str] = []
        params: list = []
        if start_date is not None:
            conditions.append("reading_date::date >= %s")
            params.append(start_date)
        if end_date is not None:
            conditions.append("reading_date::date <= %s")
            params.append(end_date)

        where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""
        and_date_sql = f"AND {' AND '.join(conditions)}" if conditions else ""
        sql_params = tuple(params)

        # Daily performance aggregated across all inverters by date
        daily_stats_row = conn.execute(
            f"""
            WITH daily_totals AS (
                SELECT
                    reading_date::date AS day,
                    SUM(output_kwh) AS daily_total
                FROM readings
                {where_sql}
                GROUP BY reading_date::date
            )
            SELECT
                COALESCE(AVG(daily_total), 0),
                COUNT(*)
            FROM daily_totals
            """,
            sql_params,
        ).fetchone()

        day_count = int(daily_stats_row[1]) if daily_stats_row else 0
        daily_summary = None
        if day_count > 0:
            best_row = conn.execute(
                f"""
                SELECT
                    reading_date::date AS day,
                    SUM(output_kwh) AS daily_total
                FROM readings
                {where_sql}
                GROUP BY reading_date::date
                ORDER BY daily_total DESC, day DESC
                LIMIT 1
                """,
                sql_params,
            ).fetchone()

            lowest_row = conn.execute(
                f"""
                SELECT
                    reading_date::date AS day,
                    SUM(output_kwh) AS daily_total
                FROM readings
                {where_sql}
                GROUP BY reading_date::date
                ORDER BY daily_total ASC, day ASC
                LIMIT 1
                """,
                sql_params,
            ).fetchone()

            daily_summary = {
                "best_day": best_row[0].strftime("%Y-%m-%d"),
                "best_output": float(best_row[1]),
                "lowest_day": lowest_row[0].strftime("%Y-%m-%d"),
                "lowest_output": float(lowest_row[1]),
                "average": float(daily_stats_row[0]),
                "day_count": day_count,
            }

        # Monthly production chart
        monthly_rows = conn.execute(
            f"""
            SELECT
                DATE_TRUNC('month', reading_date)::date AS month_start,
                SUM(output_kwh) AS monthly_total
            FROM readings
            {where_sql}
            GROUP BY month_start
            ORDER BY month_start ASC
            """,
            sql_params,
        ).fetchall()

        max_monthly = max((float(row[1]) for row in monthly_rows), default=0.0)
        monthly_chart = [
            {
                "label": row[0].strftime("%b %Y"),
                "value": float(row[1]),
                "height": max(5, round(float(row[1]) / max_monthly * 100)) if max_monthly > 0 else 0,
            }
            for row in monthly_rows
        ]

        # Inverter performance
        inverter_rows = conn.execute(
            f"""
            SELECT
                panel_name,
                SUM(output_kwh) AS total_output,
                COUNT(*) AS reading_count,
                COALESCE(SUM(output_kwh) / NULLIF(COUNT(DISTINCT reading_date::date), 0), 0) AS avg_daily
            FROM readings
            {where_sql}
            GROUP BY panel_name
            ORDER BY total_output DESC, panel_name ASC
            """,
            sql_params,
        ).fetchall()

        grand_total = sum(float(row[1]) for row in inverter_rows)
        inverter_stats = [
            {
                "panel_name": row[0],
                "total_output": float(row[1]),
                "reading_count": int(row[2]),
                "avg_daily": float(row[3]),
                "share_pct": (float(row[1]) / grand_total * 100.0) if grand_total > 0 else 0.0,
            }
            for row in inverter_rows
        ]

        # Regional analytics (CTEs avoid join fan-out; LEFT JOIN keeps zero-reading regions)
        region_rows = conn.execute(
            f"""
            WITH plant_counts AS (
                SELECT region_id, COUNT(*) AS plant_count
                FROM plants
                GROUP BY region_id
            ),
            region_readings AS (
                SELECT
                    region_id,
                    COUNT(*) AS reading_count,
                    COALESCE(SUM(output_kwh), 0) AS total_output,
                    COALESCE(AVG(output_kwh), 0) AS avg_per_reading
                FROM readings
                WHERE region_id IS NOT NULL AND plant_id IS NOT NULL {and_date_sql}
                GROUP BY region_id
            )
            SELECT
                reg.id,
                reg.name,
                COALESCE(pc.plant_count, 0) AS plant_count,
                COALESCE(rr.reading_count, 0) AS reading_count,
                COALESCE(rr.total_output, 0) AS total_output,
                COALESCE(rr.avg_per_reading, 0) AS avg_per_reading
            FROM regions reg
            LEFT JOIN plant_counts pc ON pc.region_id = reg.id
            LEFT JOIN region_readings rr ON rr.region_id = reg.id
            ORDER BY total_output DESC, reg.name ASC
            """,
            sql_params,
        ).fetchall()

        region_stats = [
            {
                "id": row[0],
                "name": row[1],
                "plant_count": int(row[2]),
                "reading_count": int(row[3]),
                "total_output": float(row[4]),
                "avg_per_reading": float(row[5]),
            }
            for row in region_rows
        ]

        # Plant-level analytics (LEFT JOIN keeps zero-reading plants)
        plant_rows = conn.execute(
            f"""
            WITH plant_readings AS (
                SELECT
                    plant_id,
                    COUNT(*) AS reading_count,
                    COALESCE(SUM(output_kwh), 0) AS total_output,
                    COALESCE(AVG(output_kwh), 0) AS avg_per_reading
                FROM readings
                WHERE region_id IS NOT NULL AND plant_id IS NOT NULL {and_date_sql}
                GROUP BY plant_id
            )
            SELECT
                p.id,
                p.name,
                reg.name AS region_name,
                COALESCE(pr.reading_count, 0) AS reading_count,
                COALESCE(pr.total_output, 0) AS total_output,
                COALESCE(pr.avg_per_reading, 0) AS avg_per_reading
            FROM plants p
            JOIN regions reg ON reg.id = p.region_id
            LEFT JOIN plant_readings pr ON pr.plant_id = p.id
            ORDER BY total_output DESC, reg.name ASC, p.name ASC
            """,
            sql_params,
        ).fetchall()

        plant_stats = [
            {
                "id": row[0],
                "name": row[1],
                "region_name": row[2],
                "reading_count": int(row[3]),
                "total_output": float(row[4]),
                "avg_per_reading": float(row[5]),
            }
            for row in plant_rows
        ]

        highest_plant, lowest_plant = _compute_plant_highlights(plant_stats)
        region_chart = _build_bar_chart(region_stats, "name", "total_output")
        plant_chart = _build_bar_chart(plant_stats, "name", "total_output")

        # Historical / Unassigned vs. Assigned breakdown
        unassigned_row = conn.execute(
            f"""
            SELECT
                COUNT(*) FILTER (WHERE region_id IS NULL OR plant_id IS NULL) AS unassigned_count,
                COALESCE(SUM(output_kwh) FILTER (WHERE region_id IS NULL OR plant_id IS NULL), 0) AS unassigned_output,
                COUNT(*) FILTER (WHERE region_id IS NOT NULL AND plant_id IS NOT NULL) AS assigned_count,
                COALESCE(SUM(output_kwh) FILTER (WHERE region_id IS NOT NULL AND plant_id IS NOT NULL), 0) AS assigned_output,
                COALESCE(SUM(output_kwh), 0) AS overall_output
            FROM readings
            {where_sql}
            """,
            sql_params,
        ).fetchone()

        unassigned_summary = {
            "reading_count": int(unassigned_row[0]) if unassigned_row else 0,
            "total_output": float(unassigned_row[1]) if unassigned_row else 0.0,
            "assigned_count": int(unassigned_row[2]) if unassigned_row else 0,
            "assigned_output": float(unassigned_row[3]) if unassigned_row else 0.0,
            "overall_output": float(unassigned_row[4]) if unassigned_row else 0.0,
        }

        insights = _build_analytics_insights(inverter_stats, monthly_chart, daily_summary)

        return render_template(
            "analytics.html",
            filters=filters,
            filter_warning=filter_warning,
            inverter_stats=inverter_stats,
            monthly_chart=monthly_chart,
            daily_summary=daily_summary,
            insights=insights,
            region_stats=region_stats,
            plant_stats=plant_stats,
            region_chart=region_chart,
            plant_chart=plant_chart,
            highest_plant=highest_plant,
            lowest_plant=lowest_plant,
            unassigned_summary=unassigned_summary,
            preview_mode=False,
            db_error=None,
        ), status_code

    except Exception:
        return render_template(
            "analytics.html",
            filters=filters,
            filter_warning=filter_warning,
            inverter_stats=[],
            monthly_chart=[],
            daily_summary=None,
            insights=[],
            region_stats=[],
            plant_stats=[],
            region_chart=[],
            plant_chart=[],
            highest_plant=None,
            lowest_plant=None,
            unassigned_summary=empty_unassigned,
            preview_mode=False,
            db_error="Unable to connect to the monitoring database right now. Please try again shortly.",
        ), 503

    finally:
        if conn is not None:
            conn.close()


SUPPORTED_DEPLOYMENT_MODES = {
    "vm": "VM",
    "docker": "Docker",
    "kubernetes": "Kubernetes",
    "hybrid": "Hybrid",
}


def _get_deployment_mode() -> tuple[str, bool]:
    """Read DEPLOYMENT_MODE and return (display_label, is_configured)."""
    raw = os.getenv("DEPLOYMENT_MODE", "").strip().lower()
    if raw in SUPPORTED_DEPLOYMENT_MODES:
        return SUPPORTED_DEPLOYMENT_MODES[raw], True
    return "Not configured", False


@app.route("/system-health")
@roles_required("admin")
def system_health():
    deployment_mode, deployment_configured = _get_deployment_mode()
    checked_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    if _is_preview_mode():
        return render_template(
            "system_health.html",
            app_status="Responding (Preview)",
            app_state="preview",
            app_note="Flask application is running in local preview mode.",
            db_status="Preview Mode",
            db_state="preview",
            db_note="Database check skipped in preview mode (PostgreSQL not connected).",
            deployment_mode=deployment_mode,
            deployment_configured=deployment_configured,
            checked_at=checked_at,
            check_source_note="Preview / demo check (no database connection).",
            services=[
                {
                    "name": "Flask Application",
                    "detail": "Local preview server responding on /system-health",
                    "status": "Responding (Preview)",
                    "state": "preview",
                },
                {
                    "name": "PostgreSQL Database",
                    "detail": "Skipped while PREVIEW_MODE=true",
                    "status": "Preview Mode",
                    "state": "preview",
                },
            ],
            preview_mode=True,
            db_error=None,
        )

    from app.db import get_db_connection

    conn = None
    db_connected = False
    db_error = None
    try:
        conn = get_db_connection()
        conn.execute("SELECT 1")
        db_connected = True
    except Exception:
        db_error = "Unable to connect to the monitoring database right now. Please try again shortly."
    finally:
        if conn is not None:
            conn.close()

    return render_template(
        "system_health.html",
        app_status="Responding",
        app_state="ok",
        app_note="Flask application is serving requests normally.",
        db_status="Connected" if db_connected else "Unavailable",
        db_state="ok" if db_connected else "offline",
        db_note=(
            "PostgreSQL responded to connectivity check (SELECT 1)."
            if db_connected
            else "Unable to reach PostgreSQL. Verify database service and connection settings."
        ),
        deployment_mode=deployment_mode,
        deployment_configured=deployment_configured,
        checked_at=checked_at,
        check_source_note="Live runtime check.",
        services=[
            {
                "name": "Flask Application",
                "detail": "Web application responding to HTTP requests",
                "status": "Responding",
                "state": "ok",
            },
            {
                "name": "PostgreSQL Database",
                "detail": "Verified via SELECT 1 connectivity check" if db_connected else "Connectivity check failed",
                "status": "Connected" if db_connected else "Unavailable",
                "state": "ok" if db_connected else "offline",
            },
        ],
        preview_mode=False,
        db_error=db_error,
    )


def _format_created_at(value) -> str:
    if value is None:
        return "—"
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d")
    return str(value)


def _get_preview_regions_and_plants() -> tuple[list[dict], list[dict]]:
    regions = [
        {"id": 1, "name": "Upper Egypt (Demo)", "created_at": "2026-12-01", "plant_count": 2},
        {"id": 2, "name": "Red Sea (Demo)", "created_at": "2026-12-01", "plant_count": 1},
        {"id": 3, "name": "Sinai (Demo)", "created_at": "2026-12-04", "plant_count": 1},
    ]
    plants = [
        {"id": 1, "name": "Benban Station 1 (Demo)", "region_id": 1, "region_name": "Upper Egypt (Demo)", "created_at": "2026-12-01"},
        {"id": 2, "name": "Kom Ombo Array (Demo)", "region_id": 1, "region_name": "Upper Egypt (Demo)", "created_at": "2026-12-02"},
        {"id": 3, "name": "Zafarana Solar (Demo)", "region_id": 2, "region_name": "Red Sea (Demo)", "created_at": "2026-12-03"},
        {"id": 4, "name": "El-Arish Array (Demo)", "region_id": 3, "region_name": "Sinai (Demo)", "created_at": "2026-12-04"},
    ]
    return regions, plants


def _fetch_users_list(conn) -> list[dict]:
    rows = conn.execute(
        """
        SELECT id, username, role, is_active, created_at
        FROM users
        ORDER BY created_at DESC, username ASC
        """
    ).fetchall()
    return [
        {
            "id": row[0],
            "username": row[1],
            "role": row[2],
            "is_active": bool(row[3]),
            "created_at": _format_created_at(row[4]),
        }
        for row in rows
    ]


def _fetch_regions_list(conn) -> list[dict]:
    rows = conn.execute(
        """
        SELECT r.id, r.name, r.created_at, COUNT(DISTINCT p.id) AS plant_count
        FROM regions r
        LEFT JOIN plants p ON p.region_id = r.id
        GROUP BY r.id, r.name, r.created_at
        ORDER BY r.name ASC
        """
    ).fetchall()
    return [
        {
            "id": row[0],
            "name": row[1],
            "created_at": _format_created_at(row[2]),
            "plant_count": int(row[3]),
        }
        for row in rows
    ]


def _fetch_plants_list(conn) -> list[dict]:
    rows = conn.execute(
        """
        SELECT p.id, p.name, p.region_id, r.name AS region_name, p.created_at
        FROM plants p
        JOIN regions r ON r.id = p.region_id
        ORDER BY r.name ASC, p.name ASC
        """
    ).fetchall()
    return [
        {
            "id": row[0],
            "name": row[1],
            "region_id": row[2],
            "region_name": row[3],
            "created_at": _format_created_at(row[4]),
        }
        for row in rows
    ]


@app.route("/admin/users", methods=["GET", "POST"])
@roles_required("admin")
def admin_users():
    form_errors: list[str] = []
    form_data: dict = {}
    status_code = 200
    msg_map = {
        "created": "User account created successfully.",
        "toggled": "User account status updated.",
    }
    success_message = msg_map.get(request.args.get("msg", ""))

    if _is_preview_mode():
        users = [
            {
                "id": u["id"],
                "username": u["username"],
                "role": u["role"],
                "is_active": u["is_active"],
                "created_at": "2026-12-01",
            }
            for u in _get_preview_users().values()
        ]
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            role = request.form.get("role", "").strip().lower()
            if not username or len(username) > 80:
                form_errors.append("Username is required and must be 80 characters or fewer.")
            if not password or len(password) < 8:
                form_errors.append("Password is required and must be at least 8 characters.")
            if role not in VALID_ROLES:
                form_errors.append("Role must be either 'admin' or 'user'.")
            if not form_errors and any(u["username"].lower() == username.lower() for u in users):
                form_errors.append("Username already exists.")
            if form_errors:
                form_data = {"username": username, "role": role}
                status_code = 400
            else:
                success_message = "Preview mode: user input is valid (no database changes made)."
        return render_template(
            "admin_users.html",
            users=users,
            form_errors=form_errors,
            form_data=form_data,
            success_message=success_message,
            preview_mode=True,
            db_error=None,
        ), status_code

    from app.db import get_db_connection

    conn = None
    try:
        conn = get_db_connection()

        if request.method == "POST":
            username = request.form.get("username", "").strip()
            password = request.form.get("password", "")
            role = request.form.get("role", "").strip().lower()

            if not username or len(username) > 80:
                form_errors.append("Username is required and must be 80 characters or fewer.")
            if not password or len(password) < 8:
                form_errors.append("Password is required and must be at least 8 characters.")
            if role not in VALID_ROLES:
                form_errors.append("Role must be either 'admin' or 'user'.")

            if not form_errors:
                existing = conn.execute(
                    "SELECT 1 FROM users WHERE LOWER(username) = LOWER(%s)",
                    (username,),
                ).fetchone()
                if existing:
                    form_errors.append("Username already exists.")

            if not form_errors:
                password_hash = generate_password_hash(password)
                try:
                    conn.execute(
                        """
                        INSERT INTO users (username, password_hash, role, is_active)
                        VALUES (%s, %s, %s, TRUE)
                        """,
                        (username, password_hash, role),
                    )
                    conn.commit()
                    return redirect(url_for("admin_users", msg="created"))
                except Exception as exc:
                    if hasattr(conn, "rollback"):
                        conn.rollback()
                    if exc.__class__.__name__ == "UniqueViolation":
                        form_errors.append("Username already exists.")
                    else:
                        raise

            form_data = {"username": username, "role": role}
            status_code = 400

        users = _fetch_users_list(conn)
        return render_template(
            "admin_users.html",
            users=users,
            form_errors=form_errors,
            form_data=form_data,
            success_message=success_message,
            preview_mode=False,
            db_error=None,
        ), status_code

    except Exception:
        return render_template(
            "admin_users.html",
            users=[],
            form_errors=form_errors,
            form_data=form_data,
            success_message=None,
            preview_mode=False,
            db_error="Unable to connect to the monitoring database right now. Please try again shortly.",
        ), 503

    finally:
        if conn is not None:
            conn.close()


@app.route("/admin/users/<int:user_id>/toggle-active", methods=["POST"])
@roles_required("admin")
def admin_toggle_user(user_id: int):
    if _is_preview_mode():
        return redirect(url_for("admin_users", msg="toggled"))

    current = getattr(g, "current_user", None)
    from app.db import get_db_connection

    conn = None
    try:
        conn = get_db_connection()

        if current and user_id == current.get("id"):
            users = _fetch_users_list(conn)
            return render_template(
                "admin_users.html",
                users=users,
                form_errors=["You cannot deactivate your own currently logged-in account."],
                form_data={},
                success_message=None,
                preview_mode=False,
                db_error=None,
            ), 400

        target = conn.execute(
            "SELECT id, role, is_active FROM users WHERE id = %s FOR UPDATE",
            (user_id,),
        ).fetchone()
        if not target:
            if hasattr(conn, "rollback"):
                conn.rollback()
            users = _fetch_users_list(conn)
            return render_template(
                "admin_users.html",
                users=users,
                form_errors=["Selected user account was not found."],
                form_data={},
                success_message=None,
                preview_mode=False,
                db_error=None,
            ), 404

        if target[1] == "admin" and bool(target[2]):
            active_admins = conn.execute(
                """
                SELECT id FROM users
                WHERE role = 'admin' AND is_active = TRUE
                FOR UPDATE
                """
            ).fetchall()
            if len(active_admins) <= 1:
                if hasattr(conn, "rollback"):
                    conn.rollback()
                users = _fetch_users_list(conn)
                return render_template(
                    "admin_users.html",
                    users=users,
                    form_errors=["Cannot deactivate the last active admin account."],
                    form_data={},
                    success_message=None,
                    preview_mode=False,
                    db_error=None,
                ), 400

        conn.execute(
            "UPDATE users SET is_active = NOT is_active WHERE id = %s",
            (user_id,),
        )
        conn.commit()
        return redirect(url_for("admin_users", msg="toggled"))

    except Exception:
        if conn is not None and hasattr(conn, "rollback"):
            conn.rollback()
        return render_template(
            "admin_users.html",
            users=[],
            form_errors=[],
            form_data={},
            success_message=None,
            preview_mode=False,
            db_error="Unable to connect to the monitoring database right now. Please try again shortly.",
        ), 503

    finally:
        if conn is not None:
            conn.close()


@app.route("/admin/regions", methods=["GET", "POST"])
@login_required
def admin_regions():
    form_errors: list[str] = []
    form_data: dict = {}
    status_code = 200
    msg_map = {
        "created": "Region added successfully.",
        "deleted": "Region deleted successfully.",
    }
    success_message = msg_map.get(request.args.get("msg", ""))

    if _is_preview_mode():
        regions, _ = _get_preview_regions_and_plants()
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            if not name or len(name) > 100:
                form_errors.append("Region name is required and must be 100 characters or fewer.")
            elif any(r["name"].lower() == name.lower() for r in regions):
                form_errors.append("A region with this name already exists.")
            if form_errors:
                form_data = {"name": name}
                status_code = 400
            else:
                success_message = "Preview mode: region input is valid (no database changes made)."
        return render_template(
            "admin_regions.html",
            regions=regions,
            form_errors=form_errors,
            form_data=form_data,
            success_message=success_message,
            preview_mode=True,
            db_error=None,
        ), status_code

    from app.db import get_db_connection

    conn = None
    try:
        conn = get_db_connection()

        if request.method == "POST":
            name = request.form.get("name", "").strip()
            if not name or len(name) > 100:
                form_errors.append("Region name is required and must be 100 characters or fewer.")
            else:
                existing = conn.execute(
                    "SELECT 1 FROM regions WHERE LOWER(name) = LOWER(%s)",
                    (name,),
                ).fetchone()
                if existing:
                    form_errors.append("A region with this name already exists.")

            if not form_errors:
                try:
                    conn.execute(
                        "INSERT INTO regions (name) VALUES (%s)",
                        (name,),
                    )
                    conn.commit()
                    return redirect(url_for("admin_regions", msg="created"))
                except Exception as exc:
                    if hasattr(conn, "rollback"):
                        conn.rollback()
                    if exc.__class__.__name__ == "UniqueViolation":
                        form_errors.append("A region with this name already exists.")
                    else:
                        raise

            form_data = {"name": name}
            status_code = 400

        regions = _fetch_regions_list(conn)
        return render_template(
            "admin_regions.html",
            regions=regions,
            form_errors=form_errors,
            form_data=form_data,
            success_message=success_message,
            preview_mode=False,
            db_error=None,
        ), status_code

    except Exception:
        return render_template(
            "admin_regions.html",
            regions=[],
            form_errors=form_errors,
            form_data=form_data,
            success_message=None,
            preview_mode=False,
            db_error="Unable to connect to the monitoring database right now. Please try again shortly.",
        ), 503

    finally:
        if conn is not None:
            conn.close()


@app.route("/admin/regions/<int:region_id>/delete", methods=["POST"])
@roles_required("admin")
def admin_delete_region(region_id: int):
    if _is_preview_mode():
        return redirect(url_for("admin_regions", msg="deleted"))

    from app.db import get_db_connection

    conn = None
    try:
        conn = get_db_connection()

        has_plants = conn.execute(
            "SELECT EXISTS(SELECT 1 FROM plants WHERE region_id = %s)",
            (region_id,),
        ).fetchone()[0]
        has_readings = conn.execute(
            "SELECT EXISTS(SELECT 1 FROM readings WHERE region_id = %s)",
            (region_id,),
        ).fetchone()[0]

        if has_plants or has_readings:
            regions = _fetch_regions_list(conn)
            return render_template(
                "admin_regions.html",
                regions=regions,
                form_errors=["Cannot delete region because it is referenced by existing plants or readings."],
                form_data={},
                success_message=None,
                preview_mode=False,
                db_error=None,
            ), 400

        try:
            cur = conn.execute("DELETE FROM regions WHERE id = %s", (region_id,))
            if getattr(cur, "rowcount", 0) == 0:
                if hasattr(conn, "rollback"):
                    conn.rollback()
                regions = _fetch_regions_list(conn)
                return render_template(
                    "admin_regions.html",
                    regions=regions,
                    form_errors=["Selected region was not found."],
                    form_data={},
                    success_message=None,
                    preview_mode=False,
                    db_error=None,
                ), 404
            conn.commit()
            return redirect(url_for("admin_regions", msg="deleted"))
        except Exception as exc:
            if hasattr(conn, "rollback"):
                conn.rollback()
            if exc.__class__.__name__ == "ForeignKeyViolation":
                regions = _fetch_regions_list(conn)
                return render_template(
                    "admin_regions.html",
                    regions=regions,
                    form_errors=["Cannot delete region because it is referenced by existing plants or readings."],
                    form_data={},
                    success_message=None,
                    preview_mode=False,
                    db_error=None,
                ), 400
            raise

    except Exception:
        if conn is not None and hasattr(conn, "rollback"):
            conn.rollback()
        return render_template(
            "admin_regions.html",
            regions=[],
            form_errors=[],
            form_data={},
            success_message=None,
            preview_mode=False,
            db_error="Unable to connect to the monitoring database right now. Please try again shortly.",
        ), 503

    finally:
        if conn is not None:
            conn.close()


@app.route("/admin/plants", methods=["GET", "POST"])
@login_required
def admin_plants():
    form_errors: list[str] = []
    form_data: dict = {}
    status_code = 200
    msg_map = {
        "created": "Solar plant added successfully.",
        "deleted": "Solar plant deleted successfully.",
    }
    success_message = msg_map.get(request.args.get("msg", ""))

    if _is_preview_mode():
        regions, plants = _get_preview_regions_and_plants()
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            raw_region_id = request.form.get("region_id", "").strip()
            region_id = None
            if not raw_region_id:
                form_errors.append("Region selection is required.")
            else:
                try:
                    region_id = int(raw_region_id)
                except ValueError:
                    form_errors.append("Selected region is invalid.")
            if not name or len(name) > 120:
                form_errors.append("Plant name is required and must be 120 characters or fewer.")
            if not form_errors and region_id is not None:
                if not any(r["id"] == region_id for r in regions):
                    form_errors.append("Selected region does not exist.")
                elif any(p["region_id"] == region_id and p["name"].lower() == name.lower() for p in plants):
                    form_errors.append("A plant with this name already exists in the selected region.")
            if form_errors:
                form_data = {"name": name, "region_id": raw_region_id}
                status_code = 400
            else:
                success_message = "Preview mode: plant input is valid (no database changes made)."
        return render_template(
            "admin_plants.html",
            plants=plants,
            regions=regions,
            form_errors=form_errors,
            form_data=form_data,
            success_message=success_message,
            preview_mode=True,
            db_error=None,
        ), status_code

    from app.db import get_db_connection

    conn = None
    try:
        conn = get_db_connection()

        if request.method == "POST":
            name = request.form.get("name", "").strip()
            raw_region_id = request.form.get("region_id", "").strip()
            region_id = None

            if not raw_region_id:
                form_errors.append("Region selection is required.")
            else:
                try:
                    region_id = int(raw_region_id)
                except ValueError:
                    form_errors.append("Selected region is invalid.")

            if not name or len(name) > 120:
                form_errors.append("Plant name is required and must be 120 characters or fewer.")

            if not form_errors and region_id is not None:
                region_exists = conn.execute(
                    "SELECT id FROM regions WHERE id = %s",
                    (region_id,),
                ).fetchone()
                if not region_exists:
                    form_errors.append("Selected region does not exist.")
                else:
                    dup = conn.execute(
                        "SELECT 1 FROM plants WHERE region_id = %s AND LOWER(name) = LOWER(%s)",
                        (region_id, name),
                    ).fetchone()
                    if dup:
                        form_errors.append("A plant with this name already exists in the selected region.")

            if not form_errors and region_id is not None:
                try:
                    conn.execute(
                        "INSERT INTO plants (region_id, name) VALUES (%s, %s)",
                        (region_id, name),
                    )
                    conn.commit()
                    return redirect(url_for("admin_plants", msg="created"))
                except Exception as exc:
                    if hasattr(conn, "rollback"):
                        conn.rollback()
                    if exc.__class__.__name__ == "UniqueViolation":
                        form_errors.append("A plant with this name already exists in the selected region.")
                    elif exc.__class__.__name__ == "ForeignKeyViolation":
                        form_errors.append("Selected region does not exist.")
                    else:
                        raise

            form_data = {"name": name, "region_id": raw_region_id}
            status_code = 400

        regions = _fetch_regions_list(conn)
        plants = _fetch_plants_list(conn)
        return render_template(
            "admin_plants.html",
            plants=plants,
            regions=regions,
            form_errors=form_errors,
            form_data=form_data,
            success_message=success_message,
            preview_mode=False,
            db_error=None,
        ), status_code

    except Exception:
        return render_template(
            "admin_plants.html",
            plants=[],
            regions=[],
            form_errors=form_errors,
            form_data=form_data,
            success_message=None,
            preview_mode=False,
            db_error="Unable to connect to the monitoring database right now. Please try again shortly.",
        ), 503

    finally:
        if conn is not None:
            conn.close()


@app.route("/admin/plants/<int:plant_id>/delete", methods=["POST"])
@roles_required("admin")
def admin_delete_plant(plant_id: int):
    if _is_preview_mode():
        return redirect(url_for("admin_plants", msg="deleted"))

    from app.db import get_db_connection

    conn = None
    try:
        conn = get_db_connection()

        has_readings = conn.execute(
            "SELECT EXISTS(SELECT 1 FROM readings WHERE plant_id = %s)",
            (plant_id,),
        ).fetchone()[0]

        if has_readings:
            regions = _fetch_regions_list(conn)
            plants = _fetch_plants_list(conn)
            return render_template(
                "admin_plants.html",
                plants=plants,
                regions=regions,
                form_errors=["Cannot delete plant because it is referenced by existing readings."],
                form_data={},
                success_message=None,
                preview_mode=False,
                db_error=None,
            ), 400

        try:
            cur = conn.execute("DELETE FROM plants WHERE id = %s", (plant_id,))
            if getattr(cur, "rowcount", 0) == 0:
                if hasattr(conn, "rollback"):
                    conn.rollback()
                regions = _fetch_regions_list(conn)
                plants = _fetch_plants_list(conn)
                return render_template(
                    "admin_plants.html",
                    plants=plants,
                    regions=regions,
                    form_errors=["Selected solar plant was not found."],
                    form_data={},
                    success_message=None,
                    preview_mode=False,
                    db_error=None,
                ), 404
            conn.commit()
            return redirect(url_for("admin_plants", msg="deleted"))
        except Exception as exc:
            if hasattr(conn, "rollback"):
                conn.rollback()
            if exc.__class__.__name__ == "ForeignKeyViolation":
                regions = _fetch_regions_list(conn)
                plants = _fetch_plants_list(conn)
                return render_template(
                    "admin_plants.html",
                    plants=plants,
                    regions=regions,
                    form_errors=["Cannot delete plant because it is referenced by existing readings."],
                    form_data={},
                    success_message=None,
                    preview_mode=False,
                    db_error=None,
                ), 400
            raise

    except Exception:
        if conn is not None and hasattr(conn, "rollback"):
            conn.rollback()
        return render_template(
            "admin_plants.html",
            plants=[],
            regions=[],
            form_errors=[],
            form_data={},
            success_message=None,
            preview_mode=False,
            db_error="Unable to connect to the monitoring database right now. Please try again shortly.",
        ), 503

    finally:
        if conn is not None:
            conn.close()


@app.errorhandler(403)
def forbidden(_error):
    return render_template(
        "error.html",
        status_code=403,
        title="Access Denied",
        message="You do not have permission to access this page."
    ), 403


@app.errorhandler(404)
def page_not_found(_error):
    return render_template(
        "error.html",
        status_code=404,
        title="Page Not Found",
        message="The page you requested could not be found."
    ), 404


@app.errorhandler(500)
def internal_server_error(_error):
    return render_template(
        "error.html",
        status_code=500,
        title="Unexpected Error",
        message="Something went wrong while loading Solar Tech. Please try again shortly."
    ), 500


@app.route("/health")
def health():
    if _is_preview_mode():
        return {
            "status": "healthy",
            "database": "preview-mode"
        }, 200

    try:
        from app.db import get_db_connection

        conn = get_db_connection()
        try:
            conn.execute("SELECT 1")
        finally:
            conn.close()

        return {
            "status": "healthy",
            "database": "connected"
        }, 200

    except Exception:
        return {
            "status": "unhealthy",
            "database": "disconnected"
        }, 503

