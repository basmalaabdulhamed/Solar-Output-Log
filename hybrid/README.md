# Stage 4 - Hybrid deployment

```text
Browser -> solar-service -> Flask pods -> PostgreSQL on the Ubuntu VM
```

The Hybrid deployment uses the Stage 3 application image and readiness check. It runs in the `solar-hybrid` namespace and gets its database host and port from the `hybrid-db` ConfigMap. The database name, user and password come from the `postgres-secret` in that namespace.

## 1. Prepare PostgreSQL on the VM

Use an Ubuntu VM address that the Minikube pods can reach. Check the current address on the VM with `ip -br addr`. If PostgreSQL is not installed yet, install it with `sudo apt install postgresql`.

Create a database and login for this stage. Run the first two commands once and enter the password when prompted. From the repository root on the VM, apply the same schema used for Stage 3.

```bash
sudo -u postgres createuser --pwprompt solar_hybrid
sudo -u postgres createdb --owner=solar_hybrid solar_hybrid_db
psql -h 127.0.0.1 -U solar_hybrid -d solar_hybrid_db -v ON_ERROR_STOP=1 \
  -f kubernetes/schema.sql
```

Add the VM's private address to PostgreSQL's `listen_addresses` and keep `localhost` for the local schema command. In `pg_hba.conf`, allow the Minikube source IP or subnet as seen by the VM using a narrow rule such as `host solar_hybrid_db solar_hybrid <client-cidr> scram-sha-256`. If the VM has a firewall, allow TCP 5432 from that same source. Restart PostgreSQL after changing `listen_addresses`. [Connection settings](https://www.postgresql.org/docs/current/runtime-config-connection.html) · [Client authentication](https://www.postgresql.org/docs/current/auth-pg-hba-conf.html)

## 2. Deploy the app

Run these commands from the repository root in Bash, on the machine that has access to Minikube. Check that `kubectl config current-context` points to the team's cluster. Build the image if `solar-output-log:v1` is not already loaded into Minikube.

```bash
minikube image build -t solar-output-log:v1 .

kubectl create namespace solar-hybrid --dry-run=client -o yaml | kubectl apply -f -

read -r -p 'Private PostgreSQL VM address: ' vm_host
kubectl -n solar-hybrid create configmap hybrid-db \
  --from-literal=DB_HOST="${vm_host:?VM address is required}" \
  --from-literal=DB_PORT=5432 --dry-run=client -o yaml | kubectl apply -f -

read -r -s -p 'Password for solar_hybrid: ' db_password
printf '\n'
printf '%s\n' 'POSTGRES_DB=solar_hybrid_db' 'POSTGRES_USER=solar_hybrid' \
  "POSTGRES_PASSWORD=${db_password:?Database password is required}" |
  kubectl -n solar-hybrid create secret generic postgres-secret \
    --from-env-file=/dev/stdin --dry-run=client -o yaml | kubectl apply -f -
unset db_password

kubectl patch --local -f kubernetes/deployment.yaml --type=strategic \
  --patch-file hybrid/deployment-patch.yaml -o yaml |
  kubectl -n solar-hybrid apply -f -
kubectl -n solar-hybrid apply -f hybrid/service.yaml
kubectl -n solar-hybrid rollout status deployment/solar-app --timeout=180s
```

After changing the ConfigMap or Secret, restart the deployment so the pods load the new environment variables. If the pods stay unready, check the configured VM address, PostgreSQL authentication, the route from Minikube and whether the image tag is available in Minikube.

```bash
kubectl -n solar-hybrid rollout restart deployment/solar-app
kubectl -n solar-hybrid rollout status deployment/solar-app --timeout=180s
```

## 3. Verify reading and writing

Run the test below against the Hybrid test database. It checks the PostgreSQL endpoint, submits a uniquely named reading through Flask, confirms it in PostgreSQL, opens a fresh readings page and removes the test row.

```bash
kubectl -n solar-hybrid get pods,svc
kubectl -n solar-hybrid exec -i deployment/solar-app -- python - < hybrid/smoke_test.py
kubectl -n solar-hybrid port-forward service/solar-service 8000:8000
```

Open `http://localhost:8000/system-health` to see **Hybrid** and the database connection status. For the submission, capture the pod status, the test output and the System Health page.
