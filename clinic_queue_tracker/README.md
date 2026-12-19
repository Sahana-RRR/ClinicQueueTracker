# Doctor Appointment & Clinic Queue Tracker

A layered, SOLID-compliant **multispecialty, multi-branch clinic scheduling, follow-up lifecycle, and priority queue tracking backend** built with Python 3.14, FastAPI, SQLAlchemy 2.0, SQLite/PostgreSQL, and Pytest.

## Key Engineering Highlights
- **Explicit Domain Algorithms (No Built-In Shortcuts):** `app/utils/custom_algorithms.py` implements `CustomPriorityQueue`, `custom_sort_by_key()`, `calculate_waiting_times_manual()`, `has_interval_overlap()`, `custom_sum()`, `custom_mean()`, `custom_abs()`, `custom_min()`, `custom_max()`, and string normalization without relying on `sorted()`, `heapq`, `sum()`, `min()`, `max()`, `abs()`, `any()`, `all()`, or `filter()`.
- **Separate Follow-Up Lifecycle (`FollowUpRecommendation`):** Tracks recommendations independently of booked appointments (`RECOMMENDED` -> `BOOKED` -> `MISSED` / `COMPLETED` / `NOT_REQUIRED`).
- **Multispecialty & Multi-Branch Support:** Supports split-shift doctors across branches, `409 BRANCH_MISMATCH` wrong-branch check-in protection, atomic `transfer-branch`, 60-minute cross-branch travel buffer, and emergency wrong-branch override.
- **SOLID & Dependency Inversion:** Business services depend on `INotificationService` (`ConsoleNotificationService`, `EmailNotificationService`, `SMSNotificationService`, `CompositeNotificationService`).

## Quick Start

```powershell
# 1. Seed initial multi-branch data
python seed_data.py

# 2. Run interactive Console CLI
python cli.py

# 3. Start REST API server (Swagger UI at http://127.0.0.1:8000/docs)
uvicorn app.main:app --reload

# 4. Run full unit & integration test suite
pytest -v
```
