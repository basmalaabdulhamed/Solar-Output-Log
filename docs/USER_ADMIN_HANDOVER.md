# Solar Output Log (Solar Tech) — Multi-User / Admin Handover

**Branch:** `feature/user-admin-system`
**Status:** Code & unit tests complete (mocked DB). **Live PostgreSQL migration & deployment tests have NOT been executed yet.**

---

## 1. New Application Features
- **Authentication & Sessions:** `/login` (`GET`, `POST`) and `/logout` (`POST`) with Werkzeug password hashing, session fixation protection (`session.clear()`), per-session CSRF protection on all `POST` routes, open-redirect hardening (`is_safe_redirect_target()`), and immediate session invalidation for deactivated users.
- **Admin Management (Admin-only):**
  - `/admin/users` (`GET`, `POST`) & `/admin/users/<id>/toggle-active` (`POST`): Create users, list users (never exposes `password_hash`), activate/deactivate accounts with self-deactivation protection and transactional last-active-admin protection (`SELECT ... FOR UPDATE`).
  - `/admin/regions` (`GET`, `POST`) & `/admin/regions/<id>/delete` (`POST`): Manage regions with case-insensitive uniqueness and delete protection when referenced by plants or readings.
  - `/admin/plants` (`GET`, `POST`) & `/admin/plants/<id>/delete` (`POST`): Manage plants assigned to valid regions with per-region case-insensitive uniqueness and delete protection when referenced by readings.
- **Reading Ownership & Location Assignment:**
  - `/readings` (`GET`, `POST`): Requires valid `region_id` and `plant_id` (verified to belong to that region), forces `user_id` strictly from the authenticated session, scopes regular users to their own rows in SQL, and displays historical `NULL`-FK rows to admins labeled **Historical / Unassigned**.
  - `/` (Dashboard): Scopes all KPIs, charts, monthly summary, and recent readings to `user_id` for regular users; admins see all rows.
- **Regional & Plant Analytics (Admin-only):**
  - `/analytics` (`GET`): Adds CTE-based Regional Performance and Solar Plant Analytics (chart + table + active highest/lowest plant highlights) and **Assigned vs. Historical / Unassigned** breakdown, strictly disjoint (`region_id IS NOT NULL AND plant_id IS NOT NULL` vs. `IS NULL`).

---

## 2. Roles & Permissions (Enforced Server-Side)
| Route | Anonymous | `user` | `admin` |
| :--- | :--- | :--- | :--- |
| `/health` | Public (`200`/`503`) | Public | Public |
| `/login` | Allowed | Redirect `/` | Redirect `/` |
| `/logout` (`POST`) | Redirect `/login` | Allowed (CSRF) | Allowed (CSRF) |
| `/` | Redirect `/login` | Own readings only | All readings |
| `/readings` (`GET`/`POST`) | Redirect `/login` | Own rows; new rows assigned to self | All rows incl. Historical / Unassigned |
| `/analytics` | Redirect `/login` | `403 Forbidden` | Allowed |
| `/system-health` | Redirect `/login` | `403 Forbidden` | Allowed |
| `/admin/users*`, `/admin/regions*`, `/admin/plants*` | Redirect `/login` | `403 Forbidden` | Allowed |

---

## 3. Database Schema Changes & Migration Order
Execute **in order** after taking a backup:
1. `migrations/001_user_admin_schema.sql` — Creates `users`, `regions`, `plants`; adds nullable `user_id`, `region_id`, `plant_id` columns, FKs, and indexes to `readings`. **All existing historical readings remain intact with `NULL` values.**
2. `migrations/002_case_insensitive_unique_indexes.sql` — Adds `LOWER(...)` unique indexes (`uq_users_username_lower`, `uq_regions_name_lower`, `uq_plants_region_name_lower`).

Rollbacks (destructive for post-Phase-1 data in `001`; guarded by `app.confirm_destructive_rollback = 'YES'`):
- `migrations/002_case_insensitive_unique_indexes_rollback.sql`
- `migrations/001_user_admin_schema_rollback.sql`

### Controlled Backup & Migration Procedure (Not Yet Executed)
```bash
# 1. Backup first
pg_dump -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -Fc "$DB_NAME" > backup_before_user_admin.dump

# 2. Apply migration 001
psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -v ON_ERROR_STOP=1 \
  -f migrations/001_user_admin_schema.sql

# 3. Apply migration 002 (after confirming zero case-insensitive duplicates)
psql -h "$DB_HOST" -p "$DB_PORT" -U "$DB_USER" -d "$DB_NAME" -v ON_ERROR_STOP=1 \
  -f migrations/002_case_insensitive_unique_indexes.sql
```

*(Bootstrap the first admin account securely via a one-off Python command using `werkzeug.security.generate_password_hash()` — do not hardcode passwords in Git.)*

---

## 4. Environment Variables
| Variable | Required | Purpose |
| :--- | :--- | :--- |
| `SECRET_KEY` | **Yes** (outside `PREVIEW_MODE`) | Flask session signing & CSRF protection. App raises `RuntimeError` if missing when `PREVIEW_MODE != true`. |
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` | Yes (real DB mode) | PostgreSQL connection parameters (`connect_timeout=5`). |
| `SESSION_COOKIE_SECURE` | Optional (`false` default) | Set `true` behind HTTPS/TLS; keep `false` for plain HTTP local/NodePort testing. |
| `DEPLOYMENT_MODE` | Optional | Shown on `/system-health`: `VM`, `Docker`, `Kubernetes`, or `Hybrid`. |
| `PREVIEW_MODE` | Optional (`false` default) | When `true`, enables isolated demo mode without importing `app.db`. **Must be unset/`false` in production.** |

---

## 5. Local Run Instructions (PowerShell)
**Preview Mode (no PostgreSQL required):**
```powershell
$env:PREVIEW_MODE = "true"
.\.venv\Scripts\python.exe -m flask --app app run --host=127.0.0.1 --port=5000
```
Demo accounts (preview mode only): `admin` / `preview-admin` and `user` / `preview-user`.

**Unit Tests:**
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

---

## 6. Deployment Update Checklist (All 4 Models)
*Note: `Dockerfile`, `docker-compose.yml`, and Kubernetes manifests are not stored in this Windows repository working tree, so they were not modified.*

1. **Ubuntu VM:** Add `SECRET_KEY` to `.env`, run migrations `001` & `002`, bootstrap initial admin user, add `gunicorn` to `requirements.txt` if building from it, restart Gunicorn + verify via Nginx.
2. **Docker / Docker Compose:** Rebuild image with updated `app/` and `requirements.txt`, pass shared `SECRET_KEY` (and `DEPLOYMENT_MODE=Docker`, `PREVIEW_MODE=false`) via env/env_file, verify `/health` stays public.
3. **Minikube Kubernetes:** Add `SECRET_KEY` to Kubernetes `Secret`, set `DEPLOYMENT_MODE=Kubernetes`, ensure `SESSION_COOKIE_SECURE=false` on HTTP NodePort (or `true` behind TLS Ingress), verify liveness/readiness probes against `/health`.
4. **Hybrid (K8s App → Ubuntu PostgreSQL):** Ensure Ubuntu PostgreSQL has migrations `001` & `002` applied, K8s `Secret` holds shared `SECRET_KEY` and Ubuntu DB credentials, and set `DEPLOYMENT_MODE=Hybrid`.

---

## 7. Known Limitations
- All unit tests (including `tests/test_phase5_analytics.py`) use **in-memory mocked database connections**. Live PostgreSQL behavior (`SELECT ... FOR UPDATE` multi-connection concurrency, `LOWER(...)` unique indexes, `COUNT/SUM FILTER`, and `LEFT JOIN` on real Kaggle rows) must be verified after applying migrations to a dev/staging PostgreSQL database.
- `gunicorn` is not yet pinned in `requirements.txt`.
