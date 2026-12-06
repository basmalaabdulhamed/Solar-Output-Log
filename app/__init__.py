
import datetime
import math
import os
from flask import Flask, redirect, render_template, request, url_for

app = Flask(__name__)

READINGS_PER_PAGE = 10


def _is_preview_mode() -> bool:
    return os.getenv("PREVIEW_MODE", "").strip().lower() == "true"


def _get_preview_context() -> dict:
    """Return clearly labeled demo data for local UI preview without PostgreSQL."""
    weekly_demo = [
        ("Mon", 24.40),
        ("Tue", 31.20),
        ("Wed", 28.75),
        ("Thu", 36.50),
        ("Fri", 19.80),
        ("Sat", 42.80),
        ("Sun", 34.15),
    ]
    max_daily = max(val for _, val in weekly_demo)
    chart_data = [
        {
            "day": day,
            "value": val,
            "height": max(5, round(val / max_daily * 100)) if max_daily > 0 else 0,
        }
        for day, val in weekly_demo
    ]

    recent_readings = [
        (datetime.date(2026, 12, 6), "Inverter-A (Demo)", 14.20),
        (datetime.date(2026, 12, 6), "Inverter-B (Demo)", 11.65),
        (datetime.date(2026, 12, 6), "Inverter-C (Demo)", 8.30),
        (datetime.date(2026, 12, 5), "Inverter-A (Demo)", 16.40),
        (datetime.date(2026, 12, 5), "Inverter-B (Demo)", 14.90),
    ]

    monthly_summary = {
        "month_label": "December 2026 (Demo)",
        "total": 418.60,
        "average": 29.90,
        "best_day": "2026-12-05",
        "best_output": 42.80,
    }

    return {
        "total": 418.60,
        "average": 29.90,
        "inverter_count": 3,
        "best": 42.80,
        "chart_data": chart_data,
        "recent_readings": recent_readings,
        "monthly_summary": monthly_summary,
        "preview_mode": True,
    }


@app.route("/")
def home():
    if _is_preview_mode():
        return render_template("index.html", **_get_preview_context())

    conn = None

    try:
        from app.db import get_db_connection

        conn = get_db_connection()

        # Total production
        total = conn.execute("""
            SELECT COALESCE(SUM(output_kwh), 0)
            FROM readings
        """).fetchone()[0]

        # Average daily production
        average = conn.execute("""
            SELECT COALESCE(AVG(daily_total), 0)
            FROM (
                SELECT reading_date::date AS day, SUM(output_kwh) AS daily_total
                FROM readings
                GROUP BY reading_date::date
            ) AS daily
        """).fetchone()[0]

        # Number of monitored inverters
        inverter_count = conn.execute("""
            SELECT COUNT(DISTINCT panel_name)
            FROM readings
        """).fetchone()[0]

        # Best daily production
        best = conn.execute("""
            SELECT COALESCE(MAX(daily_total), 0)
            FROM (
                SELECT reading_date::date AS day, SUM(output_kwh) AS daily_total
                FROM readings
                GROUP BY reading_date::date
            ) AS daily
        """).fetchone()[0]

        # Last 7 days for chart
        weekly_rows = conn.execute("""
            SELECT reading_date::date AS day, SUM(output_kwh) AS daily_total
            FROM readings
            GROUP BY reading_date::date
            ORDER BY day DESC
            LIMIT 7
        """).fetchall()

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
        recent_readings = conn.execute("""
            SELECT reading_date, panel_name, output_kwh
            FROM readings
            ORDER BY reading_date DESC, output_kwh DESC
            LIMIT 5
        """).fetchall()

        # Monthly summary for the latest available month
        latest_month_start = conn.execute("""
            SELECT DATE_TRUNC('month', MAX(reading_date))::date
            FROM readings
        """).fetchone()[0]

        monthly_summary = None
        if latest_month_start is not None:
            monthly_totals = conn.execute("""
                WITH daily_totals AS (
                    SELECT
                        reading_date::date AS day,
                        SUM(output_kwh) AS daily_total
                    FROM readings
                    WHERE reading_date >= %s
                      AND reading_date < (%s::date + INTERVAL '1 month')
                    GROUP BY reading_date::date
                )
                SELECT
                    COALESCE(SUM(daily_total), 0),
                    COALESCE(AVG(daily_total), 0)
                FROM daily_totals
            """, (latest_month_start, latest_month_start)).fetchone()

            best_day_row = conn.execute("""
                SELECT
                    reading_date::date AS day,
                    SUM(output_kwh) AS daily_total
                FROM readings
                WHERE reading_date >= %s
                  AND reading_date < (%s::date + INTERVAL '1 month')
                GROUP BY reading_date::date
                ORDER BY daily_total DESC, day DESC
                LIMIT 1
            """, (latest_month_start, latest_month_start)).fetchone()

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
        "ambient_temperature_avg_c": ambient_temperature_avg_c,
        "module_temperature_avg_c": module_temperature_avg_c,
        "irradiation_avg": irradiation_avg,
        "irradiation_max": irradiation_max,
    }
    return cleaned, errors


def _get_preview_readings() -> list[tuple]:
    """Return demo readings aligned with (reading_date, panel_name, output_kwh, note, ambient_temperature_avg_c, module_temperature_avg_c, irradiation_avg, irradiation_max)."""
    return [
        (datetime.date(2026, 12, 6), "Inverter-A (Demo)", 14.20, "Clear sky", 24.5, 41.2, 0.62, 0.89),
        (datetime.date(2026, 12, 6), "Inverter-B (Demo)", 11.65, "Peak noon", 24.5, 40.8, 0.61, 0.88),
        (datetime.date(2026, 12, 6), "Inverter-C (Demo)", 8.30, None, 24.5, 39.4, 0.59, 0.85),
        (datetime.date(2026, 12, 5), "Inverter-A (Demo)", 16.40, "Optimal output", 23.1, 39.8, 0.68, 0.94),
        (datetime.date(2026, 12, 5), "Inverter-B (Demo)", 14.90, None, 23.1, 39.5, 0.67, 0.92),
        (datetime.date(2026, 12, 5), "Inverter-C (Demo)", 11.50, None, 23.1, 38.9, 0.65, 0.90),
        (datetime.date(2026, 12, 4), "Inverter-A (Demo)", 9.80, "Light cloud", 21.4, 34.0, 0.42, 0.71),
        (datetime.date(2026, 12, 4), "Inverter-B (Demo)", 10.00, None, 21.4, 34.2, 0.43, 0.72),
        (datetime.date(2026, 12, 3), "Inverter-A (Demo)", 13.50, None, 22.8, 37.5, 0.58, 0.84),
        (datetime.date(2026, 12, 3), "Inverter-B (Demo)", 12.10, None, 22.8, 37.1, 0.57, 0.82),
        (datetime.date(2026, 12, 2), "Inverter-C (Demo)", 10.90, "Routine check", 22.0, 36.4, 0.55, 0.80),
        (datetime.date(2026, 12, 1), "Inverter-A (Demo)", 15.10, None, 23.6, 38.7, 0.64, 0.91),
    ]


@app.route("/readings", methods=["GET", "POST"])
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

    if _is_preview_mode():
        if request.method == "POST":
            cleaned, form_errors = _validate_reading_form(request.form)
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
        inverters = sorted({row[1] for row in all_rows})
        filtered = [
            row for row in all_rows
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
                conn.execute("""
                    INSERT INTO readings (
                        reading_date,
                        panel_name,
                        output_kwh,
                        note,
                        ambient_temperature_avg_c,
                        module_temperature_avg_c,
                        irradiation_avg,
                        irradiation_max
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """, (
                    cleaned["reading_date"],
                    cleaned["panel_name"],
                    cleaned["output_kwh"],
                    cleaned["note"],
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

        inverter_rows = conn.execute("""
            SELECT DISTINCT panel_name
            FROM readings
            ORDER BY panel_name ASC
        """).fetchall()
        inverters = [row[0] for row in inverter_rows if row[0]]

        conditions: list[str] = []
        params: list = []
        if panel_filter:
            conditions.append("panel_name = %s")
            params.append(panel_filter)
        if start_date is not None:
            conditions.append("reading_date::date >= %s")
            params.append(start_date)
        if end_date is not None:
            conditions.append("reading_date::date <= %s")
            params.append(end_date)

        where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""

        total_count = conn.execute(
            f"SELECT COUNT(*) FROM readings {where_sql}",
            tuple(params),
        ).fetchone()[0]

        total_pages = max(1, (total_count + READINGS_PER_PAGE - 1) // READINGS_PER_PAGE)
        page = min(page, total_pages)
        offset = (page - 1) * READINGS_PER_PAGE

        page_rows = conn.execute(
            f"""
            SELECT
                reading_date,
                panel_name,
                output_kwh,
                note,
                ambient_temperature_avg_c,
                module_temperature_avg_c,
                irradiation_avg,
                irradiation_max
            FROM readings
            {where_sql}
            ORDER BY reading_date DESC, output_kwh DESC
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
        return render_template(
            "readings.html",
            readings=[],
            inverters=[],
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


def _get_preview_analytics(start_date: datetime.date | None, end_date: datetime.date | None) -> dict:
    """Compute preview-mode analytics strictly from demo readings without PostgreSQL."""
    rows = [
        row for row in _get_preview_readings()
        if (start_date is None or row[0] >= start_date)
        and (end_date is None or row[0] <= end_date)
    ]

    if not rows:
        return {
            "inverter_stats": [],
            "monthly_chart": [],
            "daily_summary": None,
            "insights": [],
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
    }


@app.route("/analytics")
def analytics():
    raw_start = request.args.get("start_date", "").strip()
    raw_end = request.args.get("end_date", "").strip()
    start_date, start_ok = _parse_optional_date(raw_start)
    end_date, end_ok = _parse_optional_date(raw_end)

    filter_warning = None
    if not start_ok or not end_ok:
        filter_warning = "Invalid date filter ignored. Use YYYY-MM-DD format."
        start_date = start_date if start_ok else None
        end_date = end_date if end_ok else None
    elif start_date is not None and end_date is not None and start_date > end_date:
        filter_warning = "Start date is after end date; no readings match this range."

    filters = {
        "start_date": raw_start if start_ok else "",
        "end_date": raw_end if end_ok else "",
    }

    if _is_preview_mode():
        data = _get_preview_analytics(start_date, end_date)
        return render_template(
            "analytics.html",
            filters=filters,
            filter_warning=filter_warning,
            preview_mode=True,
            db_error=None,
            **data,
        )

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

        insights = _build_analytics_insights(inverter_stats, monthly_chart, daily_summary)

        return render_template(
            "analytics.html",
            filters=filters,
            filter_warning=filter_warning,
            inverter_stats=inverter_stats,
            monthly_chart=monthly_chart,
            daily_summary=daily_summary,
            insights=insights,
            preview_mode=False,
            db_error=None,
        )

    except Exception:
        return render_template(
            "analytics.html",
            filters=filters,
            filter_warning=filter_warning,
            inverter_stats=[],
            monthly_chart=[],
            daily_summary=None,
            insights=[],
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

