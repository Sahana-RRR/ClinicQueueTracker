# CareQueue — Doctor Appointment & Clinic Queue Tracker

A layered, SOLID-compliant **multispecialty, multi-branch clinic scheduling, follow-up lifecycle, and priority queue tracking platform** built with **Python 3.14, FastAPI, SQLAlchemy 2.0, PostgreSQL (`psycopg` v3)**, a **CareQueue Web UI** (`app/static/`), and an interactive **Console CLI** (`cli.py`).

## Key Features
- **CareQueue Web UI (Zero Build Step):** Served directly from FastAPI at `http://127.0.0.1:8000` with dedicated dashboards for **Admin**, **Receptionist**, **Doctor**, and **Patient** roles (live slot picker, all-doctors branch queue view, consultation lifecycle, branch mismatch redirect & transfer, follow-up booking/referrals, reports, and audit logs).
- **Explicit Domain Algorithms (No Built-In Shortcuts):** `app/utils/custom_algorithms.py` implements `CustomPriorityQueue`, `custom_sort_by_key()`, `calculate_waiting_times_manual()`, `has_interval_overlap()`, `custom_sum()`, `custom_mean()`, `custom_abs()`, `custom_min()`, `custom_max()`, and string normalization without relying on `sorted()`, `heapq`, `sum()`, `min()`, `max()`, `abs()`, `any()`, `all()`, or `filter()`.
- **Separate Follow-Up Lifecycle (`FollowUpRecommendation`):** Tracks recommendations independently of booked appointments (`RECOMMENDED` → `BOOKED` → `MISSED` / `COMPLETED` / `NOT_REQUIRED`), supports validity extension (`PATCH /api/follow-ups/{id}/extend`), same-specialization alternative doctor guard, walk-in follow-up linkage, and **cross-specialty internal referrals across branches**.
- **Multispecialty & Multi-Branch Support:** Supports split-shift doctors across branches, `409 BRANCH_MISMATCH` wrong-branch protection with grace-period & split-shift slot hints, atomic `transfer-branch` with notifications, 60-minute cross-branch travel buffer, wrong-branch emergency override (releasing pending branch bookings/queues), **doctor transit-delay propagation**, and **unexpected single-branch closure**.
- **Smart Rules, Queue Engine & Waiting Time:** Enforces `EMERGENCY > HIGH > NORMAL > WALK_IN` priority ordering, active consultation preemption protection, auto-delay flagging with 3-minute positive floor clamping, notifications on wait delta **or** queue position change, same-day single rejoin, no-show sweeps, and strict RBAC across queue/follow-up/staff endpoints.
- **SOLID & Dependency Inversion:** Business services depend on `INotificationService` (`ConsoleNotificationService`, `EmailNotificationService`, `SMSNotificationService`, `CompositeNotificationService`) with opt-out handling and error isolation.
- **Staff & Validation Management:** Admin endpoints to register/list/deactivate both **doctors** and **receptionists** (`GET/DELETE /api/auth/users`), plus strict phone validation (10 digits or `+` country code with 11–13 digits).
- **Date-Range Reporting & Audit Trail:** `GET /api/reports/follow-ups?from=YYYY-MM-DD&to=YYYY-MM-DD`, daily clinic metrics, doctor performance summaries, and immutable `audit_logs`.

## Database Configuration
Configured for **PostgreSQL** by default via `DATABASE_URL` in `.env` (using SQLAlchemy 2.0 + `psycopg[binary]` with connection pooling and `pool_pre_ping=True`). `postgres://` and `postgresql://` URLs are automatically normalized to `postgresql+psycopg://` in `app/database.py`.

SQLite is still supported as an optional fallback if you explicitly set `DATABASE_URL=sqlite:///./clinic_tracker.db`.

## Quick Start

From `clinic_queue_tracker/`:

```powershell
# 1. Install dependencies (includes psycopg[binary] for PostgreSQL)
pip install -r requirements.txt

# 2. Create the PostgreSQL database (once)
psql -U postgres -c "CREATE DATABASE clinic_tracker;"

# 3. Create a .env file in clinic_queue_tracker/ with your PostgreSQL URL
# (URL-encode special characters inside the password, e.g., '@' -> '%40')
#   DATABASE_URL=postgresql+psycopg://postgres:YOUR_PASSWORD@localhost:5432/clinic_tracker
#   APP_ENV=development
#   CLINIC_TIMEZONE=Asia/Kolkata
#   JWT_SECRET_KEY=<generate-a-strong-random-secret>
#   JWT_ALGORITHM=HS256
#   JWT_EXPIRE_MINUTES=60
#   SMTP_ENABLED=false

# 4. Create all 13 tables & seed initial multi-branch data
python seed_data.py

# 5. Start the server (Web UI + REST API)
uvicorn app.main:app --reload

# 6. Run automated tests
python -B -m pytest -v
```

- **CareQueue Web UI:** `http://127.0.0.1:8000`
- **Swagger API Docs:** `http://127.0.0.1:8000/docs`
- **Health Check:** `http://127.0.0.1:8000/health`
- **Interactive Console CLI:** `python cli.py`

## Default Seed Accounts (`seed_data.py`)

| Role | Email | Password |
|---|---|---|
| Admin | `admin@clinic.com` | `Admin@123` |
| Receptionist | `reception@clinic.com` | `Recep@123` |
| Doctor (Dr. Kumar — Cardiology) | `kumar@clinic.com` | `Doctor@123` |
| Doctor (Dr. Meera Nair — Cardiology) | `meera@clinic.com` | `Doctor@123` |
| Doctor (Dr. Arjun Rao — Dermatology) | `arjun@clinic.com` | `Doctor@123` |
| Patient (Meenakshi Iyer) | `meenakshi@patient.com` | `Patient@123` |
| Patient (Rohan Verma) | `rohan@patient.com` | `Patient@123` |
