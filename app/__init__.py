
from flask import Flask, render_template
from app.db import get_db_connection

app = Flask(__name__)


@app.route("/")
def home():
    conn = get_db_connection()

    try:
        # Total production
        total = conn.execute("""
            SELECT COALESCE(SUM(output_kwh), 0)
            FROM readings
        """).fetchone()[0]

        # Average daily production
        average = conn.execute("""
            SELECT COALESCE(AVG(daily_total), 0)
            FROM (
                SELECT reading_date, SUM(output_kwh) AS daily_total
                FROM readings
                GROUP BY reading_date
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
                SELECT reading_date, SUM(output_kwh) AS daily_total
                FROM readings
                GROUP BY reading_date
            ) AS daily
        """).fetchone()[0]

        # Last 7 days for chart
        weekly_rows = conn.execute("""
            SELECT reading_date, SUM(output_kwh) AS daily_total
            FROM readings
            GROUP BY reading_date
            ORDER BY reading_date DESC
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

        return render_template(
            "index.html",
            total=total,
            average=average,
            inverter_count=inverter_count,
            best=best,
            chart_data=chart_data,
            recent_readings=recent_readings
        )

    finally:
        conn.close()


@app.route("/health")
def health():
    try:
        conn = get_db_connection()
        conn.execute("SELECT 1")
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

