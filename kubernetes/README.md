
# Stage 3 - Kubernetes Deployment

## Project Overview

Solar Output Log is a Flask web application used to
monitor and record solar energy production.

In this stage, the application and PostgreSQL database
are deployed using Kubernetes and Minikube.

## Environment

- VMware Workstation
- Ubuntu
- RAM: 6 GB
- CPU: 4 cores
- Virtual Disk: 50.5 GB
- Docker: 29.1.3
- Minikube: v1.39.0
- kubectl: v1.37.3
- Python: 3.12
- PostgreSQL: 16

## Architecture

Browser -> NodePort Service -> Flask Pods
-> PostgreSQL Service -> PostgreSQL Pod -> PVC

## Kubernetes Resources

- Application Deployment: solar-app
- Application Service: solar-service
- Database Deployment: postgres
- Database Service: postgres-service
- Persistent Volume Claim: postgres-pvc
- Database Secret: postgres-secret
- Initial application replicas: 2
- Application container port: 8000
- Application NodePort: 30080
- PostgreSQL port: 5432
- Persistent storage: 2 GiB

## Deployment Steps

Run the following commands from the project root.

### 1. Start Minikube

    minikube start --driver=docker --cpus=2 --memory=3072
    kubectl get nodes
    kubectl get pods -A

### 2. Build the Application Image

    minikube image build -t solar-output-log:v1 .
    minikube image ls

### 3. Create Persistent Storage

    kubectl apply -f kubernetes/pvc.yaml
    kubectl get pvc

### 4. Create Database Secret

For a new deployment, create the secret once.

    kubectl create secret generic postgres-secret \
      --from-literal=POSTGRES_DB=solar_db \
      --from-literal=POSTGRES_USER=solar_user \
      --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 16)"

Do not commit database passwords to GitHub.
Do not recreate the secret for an existing database
without coordinating the password change.

### 5. Deploy PostgreSQL

    kubectl apply -f kubernetes/postgres.yaml
    kubectl apply -f kubernetes/postgres-service.yaml
    kubectl rollout status deployment/postgres --timeout=300s

### 6. Create Database Schema

    kubectl exec -i deployment/postgres -- psql \
      -U solar_user -d solar_db -v ON_ERROR_STOP=1 \
      < kubernetes/schema.sql

### 7. Import Dataset

The dataset contains 748 solar energy readings
from 22 inverters.

Check the record count before importing:

    kubectl exec deployment/postgres -- psql \
      -U solar_user -d solar_db \
      -c "SELECT COUNT(*) FROM readings;"

Import only into an empty readings table.

    kubectl exec -i deployment/postgres -- psql \
      -U solar_user -d solar_db -v ON_ERROR_STOP=1 \
      -c "\copy readings (reading_date, panel_name, output_kwh, ambient_temperature_avg_c, module_temperature_avg_c, irradiation_avg, irradiation_max) FROM STDIN WITH (FORMAT csv, HEADER true)" \
      < kubernetes/data/solar_plant1_daily_ready.csv

Expected result: COPY 748

### 8. Deploy the Flask Application

    kubectl apply -f kubernetes/deployment.yaml
    kubectl apply -f kubernetes/service.yaml
    kubectl rollout status deployment/solar-app --timeout=180s
    kubectl get deployments
    kubectl get pods

### 9. Access the Application

    minikube service solar-service --url

Open the returned URL in the browser.
Use the /health endpoint to verify the application
and database connection.

## Scaling Test

The application was successfully scaled from
2 replicas to 4 replicas.

    kubectl scale deployment solar-app --replicas=4
    kubectl rollout status deployment/solar-app --timeout=180s
    kubectl get pods -l app=solar-app

Result: 4/4 replicas ready.

## Self-healing Test

One application Pod was manually deleted.

    kubectl get pods -l app=solar-app
    kubectl delete pod <current-application-pod-name>
    kubectl rollout status deployment/solar-app --timeout=180s
    kubectl get pods -l app=solar-app

Kubernetes automatically created a replacement Pod.

Result: 4/4 replicas ready after recovery.

## Data Persistence Test

The PostgreSQL Pod was deleted and automatically
recreated while keeping the Persistent Volume Claim.

Records before deletion: 748
Records after recovery: 748

Result: Passed.

## Database Read and Write Test

A new reading was added through the web application.

Initial records: 748
Records after insertion: 749
Records after test record removal: 748

Result: Passed.

## Test Results

| Test | Result |
|---|---|
| Minikube Cluster | Passed |
| Application Image Build | Passed |
| Application Deployment | Passed |
| NodePort Service | Passed |
| PostgreSQL Deployment | Passed |
| Database Connectivity | Passed |
| Dataset Import | Passed |
| Two Replicas | Passed |
| Scaling from 2 to 4 | Passed |
| Self-healing | Passed |
| Data Persistence | Passed |
| Database Read and Write | Passed |

## Evidence

Command outputs and test results are saved in
the kubernetes/evidence directory.

## Limitations

This deployment uses a single-node Minikube cluster
and local persistent storage.

Deleting the PVC or Minikube cluster may cause
data loss. Pod recovery does not guarantee recovery
from complete node or storage failure.

## Conclusion

The Solar Output Log application was successfully
deployed on Kubernetes using Minikube.

Application scaling, automatic Pod recovery,
database connectivity, persistent storage, and
database read/write operations were tested successfully.
