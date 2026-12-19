"""Pytest fixtures providing isolated per-test SQLite databases and seeded actors."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import app
from app.models.domain_models import User
from app.utils.security import hash_password


@pytest.fixture()
def test_context():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)
    Base.metadata.create_all(bind=engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db

    # Seed Admin directly
    db = TestingSessionLocal()
    admin = User(
        name="Test Admin",
        email="admin@clinic.com",
        password_hash=hash_password("Admin@123"),
        role="ADMIN",
        is_active=True,
    )
    db.add(admin)
    db.commit()
    admin_id = admin.id
    db.close()

    client = TestClient(app)
    yield {"client": client, "SessionLocal": TestingSessionLocal, "admin_id": admin_id}
    client.close()

    app.dependency_overrides.clear()
    engine.dispose()


def login_token(client: TestClient, email: str, password: str) -> str:
    res = client.post("/api/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["token"]


def auth_headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def clinic_setup(test_context):
    """Create 2 branches, receptionist, split-shift cardiologist, second cardiologist, dermatologist, and 2 patients."""
    client: TestClient = test_context["client"]
    admin_tok = login_token(client, "admin@clinic.com", "Admin@123")
    ah = auth_headers(admin_tok)

    b_main = client.post(
        "/api/branches",
        headers=ah,
        json={"branch_code": "BR-A", "branch_name": "Main Branch", "address": "MG Road"},
    ).json()
    b_east = client.post(
        "/api/branches",
        headers=ah,
        json={"branch_code": "BR-B", "branch_name": "East Branch", "address": "Whitefield"},
    ).json()

    rec = client.post(
        "/api/auth/register",
        headers=ah,
        json={
            "name": "Priya Recep",
            "email": "recep@clinic.com",
            "password": "Password123",
            "role": "RECEPTIONIST",
            "home_branch_id": b_main["branchId"],
        },
    ).json()

    # Split-shift Dr. Kumar: morning BR-A (09:00-13:00), afternoon BR-B (14:00-18:00)
    dr_kumar = client.post(
        "/api/doctors",
        headers=ah,
        json={
            "name": "Dr. Kumar",
            "email": "kumar@clinic.com",
            "password": "Password123",
            "specialization": "Cardiology",
            "consultation_duration_mins": 15,
            "branch_id": b_main["branchId"],
            "start_time": "09:00",
            "end_time": "13:00",
        },
    ).json()
    day = 0
    while day <= 6:
        client.post(
            f"/api/doctors/{dr_kumar['doctorId']}/schedules",
            headers=ah,
            json={
                "branch_id": b_east["branchId"],
                "day_of_week": day,
                "start_time": "14:00",
                "end_time": "18:00",
                "is_working_day": True,
            },
        )
        day = day + 1

    # Second cardiologist at East Branch (morning)
    dr_meera = client.post(
        "/api/doctors",
        headers=ah,
        json={
            "name": "Dr. Meera",
            "email": "meera@clinic.com",
            "password": "Password123",
            "specialization": "Cardiology",
            "consultation_duration_mins": 15,
            "branch_id": b_east["branchId"],
            "start_time": "09:00",
            "end_time": "13:00",
        },
    ).json()

    # Dermatologist at Main Branch
    dr_skin = client.post(
        "/api/doctors",
        headers=ah,
        json={
            "name": "Dr. Skin",
            "email": "skin@clinic.com",
            "password": "Password123",
            "specialization": "Dermatology",
            "consultation_duration_mins": 15,
            "branch_id": b_main["branchId"],
            "start_time": "09:00",
            "end_time": "17:00",
        },
    ).json()

    p1 = client.post(
        "/api/auth/register",
        json={
            "name": "Meenakshi",
            "email": "meenakshi@test.com",
            "password": "Password123",
            "role": "PATIENT",
            "phone": "+919876543210",
            "age": 28,
        },
    ).json()
    p2 = client.post(
        "/api/auth/register",
        json={
            "name": "Rohan",
            "email": "rohan@test.com",
            "password": "Password123",
            "role": "PATIENT",
            "phone": "+919876500001",
            "age": 40,
        },
    ).json()

    return {
        "client": client,
        "SessionLocal": test_context["SessionLocal"],
        "admin_token": admin_tok,
        "recep_token": login_token(client, "recep@clinic.com", "Password123"),
        "kumar_token": login_token(client, "kumar@clinic.com", "Password123"),
        "meera_token": login_token(client, "meera@clinic.com", "Password123"),
        "p1_token": login_token(client, "meenakshi@test.com", "Password123"),
        "p2_token": login_token(client, "rohan@test.com", "Password123"),
        "branch_a": b_main,
        "branch_b": b_east,
        "recep_user_id": rec["userId"],
        "dr_kumar": dr_kumar,
        "dr_meera": dr_meera,
        "dr_skin": dr_skin,
        "p1": p1,
        "p2": p2,
    }
