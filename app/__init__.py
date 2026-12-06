from flask import Flask, render_template
from app.db import get_db_connection

app = Flask(__name__)


@app.route("/")
def home():
    return render_template("index.html")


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
