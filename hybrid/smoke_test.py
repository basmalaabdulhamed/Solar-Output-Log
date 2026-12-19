import json
import os
import socket
from datetime import date
from urllib.parse import urlencode
from urllib.request import urlopen
from uuid import uuid4

from app.db import get_db_connection


app_url = "http://127.0.0.1:8000"
panel = f"hybrid-test-{uuid4().hex}"
note = f"Test reading for {panel}"

if os.environ.get("DEPLOYMENT_MODE", "").lower() != "hybrid":
    raise SystemExit("Run this check in the Hybrid application pod.")

db_host = os.environ["DB_HOST"]
expected_ips = {item[4][0] for item in socket.getaddrinfo(db_host, None)}

with urlopen(f"{app_url}/health", timeout=15) as response:
    if json.load(response).get("database") != "connected":
        raise SystemExit("Health check did not confirm a PostgreSQL connection.")

with get_db_connection() as db:
    address, database = db.execute(
        "SELECT host(inet_server_addr()), current_database()"
    ).fetchone()
    if address not in expected_ips or database != os.environ["DB_NAME"]:
        raise SystemExit(f"Unexpected database endpoint: {address}/{database}")
    print(f"Connected to PostgreSQL at {address}/{database}")

    try:
        form = urlencode({
            "reading_date": date.today().isoformat(),
            "panel_name": panel,
            "output_kwh": "1.25",
            "note": note,
        }).encode()
        with urlopen(f"{app_url}/readings", data=form, timeout=15) as response:
            if "saved=1" not in response.url:
                raise RuntimeError("The app did not confirm that it saved the reading.")

        row = db.execute(
            "SELECT output_kwh, note FROM readings WHERE panel_name = %s",
            (panel,),
        ).fetchone()
        if row != (1.25, note):
            raise RuntimeError("The saved reading was not found in PostgreSQL.")
        print("Write OK: the app saved the test reading in PostgreSQL.")

        query = urlencode({"panel_name": panel})
        with urlopen(f"{app_url}/readings?{query}", timeout=15) as response:
            if note not in response.read().decode():
                raise RuntimeError("The app did not show the saved reading.")
        print("Read OK: the app displayed the reading in a new request.")
    finally:
        db.rollback()
        db.execute("DELETE FROM readings WHERE panel_name = %s AND note = %s", (panel, note))
        db.commit()
        print("Test reading cleanup finished.")
