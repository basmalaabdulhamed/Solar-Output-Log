# Solar Output Log — VM

## Overview
Solar Output Log is a team project for logging and monitoring solar energy production. This README covers the current Virtual Machine (VM) setup.

The project compares four deployment approaches: VM, Docker, Kubernetes, and Hybrid.

> **Current limitation:** The dashboard currently displays illustrative placeholder values. It is not yet connected to real solar panels or a database. Any generated readings must be labeled as simulated.

## VM Environment
- OS: Ubuntu 24.04.3 LTS
- Virtualization: VMware Workstation
- CPU: 2 virtual cores
- RAM: approximately 4 GB
- Disk: 20 GB
- Network interface: `ens33`
- VM IP observed during setup: `192.168.232.128` (DHCP; may change)

## Installed Software
- Python 3.12.3
- Flask 3.1.3
- Nginx 1.24.0 (installed and active; currently serving its default page on port 80)
- Docker 29.1.3 (installed and active)
- Git 2.43.0
- PostgreSQL: not installed at the last environment check

## Project Structure
```text
Solar-Output-Log/
├── app/
│   ├── __init__.py
│   ├── templates/
│   │   └── index.html
│   └── static/
│       └── style.css
├── vm/
│   └── README.md
├── .gitignore
└── .venv/   # local only; ignored by Git
```

## Application Routes
- `GET /` — renders the dashboard.
- `GET /health` — returns a JSON health response.

The dashboard currently contains placeholder summary values and an illustrative chart. These values are not live production measurements.

## Run Locally on the VM
From the repository root:

```bash
source .venv/bin/activate
flask --app app run --host=0.0.0.0 --port=5000
```

Open:
- On the VM: `http://localhost:5000`
- From the host: `http://192.168.232.128:5000` (only while the VM keeps this IP)

Stop the development server with `Ctrl+C`.

The Flask development server is for development/testing. Configure Gunicorn and Nginx reverse proxy for a production-style deployment.

## GitHub
Repository: https://github.com/basmalaabdulhamed/Solar-Output-Log  
Main branch: `main`

Check pending changes with:

```bash
git status
```

Do not commit `.venv/`, `.env`, passwords, or access tokens.

## Remaining VM Tasks
1. Add and maintain `requirements.txt`.
2. Confirm the database design with the team.
3. Install/configure PostgreSQL if it is part of the agreed VM scope.
4. Connect Flask to PostgreSQL and replace placeholders with database-backed values.
5. Use clearly labeled simulated readings if real sensor data is unavailable.
6. Configure Gunicorn.
7. Configure Nginx as a reverse proxy to Gunicorn.
8. Test access from the host and record final network settings.
9. Measure startup time, disk usage, idle memory, failure behavior, and scaling effort.

## Handover Notes
- Review `app/__init__.py`, `app/templates/index.html`, and `app/static/style.css` before modifying the app.
- Coordinate the final database schema and remaining task ownership with the team.
- The VM IP above was assigned through DHCP and may change. Check it with `ip -br addr` if connectivity fails.
