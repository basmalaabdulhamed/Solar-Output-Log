# Solar Output Log

A cloud-based web application for recording, managing, and analyzing solar panel energy production.

## Project Overview

Solar Output Log allows users to record daily solar energy readings and monitor solar plant performance through a web dashboard. The system includes role-based access for regular users and administrators, with analytics and management features.

## Main Features

- User authentication and session management.
- Role-based access control (Admin and User).
- Solar production readings management.
- User-specific reading ownership and access.
- Plant and region management.
- Analytics and date-based reporting.
- System health information.
- PostgreSQL database integration.

## Technology Stack

- **Backend:** Python / Flask
- **Database:** PostgreSQL
- **Application Server:** Gunicorn
- **Containerization:** Docker
- **Container Orchestration:** Kubernetes
- **Virtualization:** Ubuntu Virtual Machine

## Deployment Architectures

The same application is deployed using four cloud deployment approaches:

1. **Virtual Machine (VM):** The Flask application runs on an Ubuntu virtual machine and connects to PostgreSQL.
2. **Docker:** The application runs inside a Docker container.
3. **Kubernetes:** The application is deployed as Kubernetes Pods with service access and replica scaling.
4. **Hybrid Cloud:** The application runs in Kubernetes while the PostgreSQL database runs separately on the VM.

## Project Structure

```text
Solar-Output-Log/
├── app/
├── migrations/
├── tests/
├── vm/
├── kubernetes/
├── Dockerfile
├── compose.yaml
├── requirements.txt
└── README.md
```

## Prerequisites

- Python 3
- PostgreSQL
- Git
- Docker and Docker Compose
- Ubuntu VM
- Kubernetes and Minikube (for local Kubernetes deployment)

## Getting Started

### 1. Clone the Repository

```bash
git clone https://github.com/basmalaabdulhamed/Solar-Output-Log.git
cd Solar-Output-Log
```

### 2. Install Python Dependencies

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 3. Configure Environment Variables

Create a local environment configuration containing the required database connection settings and a secure application secret key.

Do not commit `.env` files, passwords, or secret keys to GitHub.

### 4. Run the Application

Configure PostgreSQL and apply the database migrations before starting the application.

For VM-specific setup, follow the instructions in the `vm/` directory.

## Deployment Guides

Deployment configuration files are available in the repository:

| Deployment | Files |
|---|---|
| VM | `vm/` |
| Docker | `Dockerfile`, `compose.yaml` |
| Kubernetes | `kubernetes/` |
| Hybrid | Kubernetes configuration and external PostgreSQL configuration |

Follow the corresponding deployment instructions and configure environment variables and database credentials locally.

## Testing

The project includes automated tests covering:

- Authentication
- User and administrator access
- Reading ownership and isolation
- Analytics functionality

Run the test suite using:

```bash
pytest
```

## Security Notes

- Passwords are stored as hashes.
- Role-based authorization protects administrative functionality.
- CSRF protection is enabled for supported forms.
- Secrets and database credentials must be configured outside source control.

## Project Goal

The goal of this project is to compare four deployment approaches for the same cloud application and evaluate their deployment process, resource usage, scalability, and operational behavior.

## Repository

[GitHub – Solar Output Log](https://github.com/basmalaabdulhamed/Solar-Output-Log)
