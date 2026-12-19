# Verification & Step-by-Step Testing Guide

## 1. Verify Built-In Function Policy (Zero Shortcut Built-Ins)
Run this Python AST check to confirm zero calls to `sorted()`, `.sort()`, `sum()`, `min()`, `max()`, `abs()`, `any()`, `all()`, `filter()`, `map()`, `enumerate()`, `zip()`, `reversed()`, `.strip()`, `.lower()`, or `.upper()` across all `.py` files:

```powershell
python -c "import ast, pathlib; root = pathlib.Path('.'); fc={'sorted','sum','min','max','abs','any','all','filter','map','enumerate','zip','reversed'}; fa={'sort','reverse','strip','lstrip','rstrip','lower','upper'}; print([(str(p),n.lineno) for p in root.rglob('*.py') for n in ast.walk(ast.parse(p.read_text(encoding='utf-8'))) if isinstance(n,ast.Call) and ((isinstance(n.func,ast.Name) and n.func.id in fc) or (isinstance(n.func,ast.Attribute) and n.func.attr in fa))])"
```
Expected output: `[]`

## 2. Run Automated Unit & Integration Tests (`pytest`)
```powershell
python -B -m pytest -v
```
This tests all 14 end-to-end scenarios across 5 test files:
- `tests/test_custom_algorithms.py` — custom math, string normalization, sorting, interval overlap + travel buffer, `CustomPriorityQueue`, positive floor wait-time calculation.
- `tests/test_auth_and_entities.py` — case-insensitive duplicate email, role escalation block, phone deduplication, invalid patient ID, cross-patient access denial, doctor break slot exclusion, soft deactivation + JWT invalidation.
- `tests/test_appointments_branches.py` — concurrent double-booking prevention, slot release on cancel, same-branch adjacent multispecialty booking, 60-min cross-branch travel buffer enforcement, `409 BRANCH_MISMATCH` on wrong-branch arrival, atomic `transfer-branch` releasing Branch A slot.
- `tests/test_followup_walkthrough.py` — full **Dec 1 -> Dec 16 Missed (`NO_SHOW` + `MISSED`) -> Dec 18 Rescheduled -> Dec 22 Completion -> Follow-Up Compliance Report**, plus alternative doctor approval guard & `NOT_REQUIRED` closure.
- `tests/test_queue_consultations_rules.py` — early check-in block, 15-min grace period late arrival, receptionist emergency clinical confirmation guard, emergency preemption protection, delay recalculation, audited consultation correction, `LEFT_WITHOUT_CONSULTATION` + single rejoin, manual reorder audit, and reports.

## 3. Manual Testing via Swagger UI (REST APIs)
1. Seed database: `python -B seed_data.py`
2. Start server: `uvicorn app.main:app --reload`
3. Open `http://127.0.0.1:8000/docs` in your browser.
4. Login via `POST /api/auth/login` (`admin@clinic.com` / `Admin@123`, `reception@clinic.com` / `Recep@123`, `kumar@clinic.com` / `Doctor@123`, `meenakshi@patient.com` / `Patient@123`), click **Authorize**, and paste `Bearer <token>` (or just `<token>` in HTTPBearer).
5. Test Branch listing (`GET /api/branches`), Slot availability (`GET /api/doctors/{id}/slots?branchId=...&date=2026-12-15`), Booking (`POST /api/appointments`), Wrong-branch check-in (`POST /api/appointments/{id}/check-in`), Transfer (`POST /api/appointments/{id}/transfer-branch`), Emergency (`POST /api/queue/emergency`), Consultation Start/Delay/Complete, Follow-Up Recommend/Book, No-Show Sweep (`POST /api/admin/rules/no-show-sweep`), and Reports (`GET /api/reports/follow-ups`, `GET /api/reports/daily`, `GET /api/audit-logs`).

## 4. Manual Testing via Console CLI (`cli.py`)
Run `python -B cli.py`, test Sign Up (option 2), Login (option 1) across Admin, Receptionist, Doctor, and Patient accounts, and Exit (option 3).
