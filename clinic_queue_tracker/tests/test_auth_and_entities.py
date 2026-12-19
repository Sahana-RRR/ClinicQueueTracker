"""Tests for Authentication, RBAC, Patient deduplication, and Doctor management."""

from tests.conftest import auth_headers


def test_auth_case_insensitive_duplicate_and_role_escalation(clinic_setup):
    client = clinic_setup["client"]

    # Case-insensitive duplicate email
    dup = client.post(
        "/api/auth/register",
        json={
            "name": "Meenakshi Dup",
            "email": "MEENAKSHI@TEST.COM",
            "password": "Password123",
            "role": "PATIENT",
            "phone": "+919999999999",
            "age": 25,
        },
    )
    assert dup.status_code == 409
    assert dup.json()["errorCode"] == "EMAIL_EXISTS"

    # Patient/public trying to register as ADMIN -> 403
    esc = client.post(
        "/api/auth/register",
        json={
            "name": "Fake Admin",
            "email": "fake@clinic.com",
            "password": "Password123",
            "role": "ADMIN",
        },
    )
    assert esc.status_code == 403


def test_patient_deduplication_and_invalid_id(clinic_setup):
    client = clinic_setup["client"]
    rh = auth_headers(clinic_setup["recep_token"])

    # Duplicate phone rejected
    dup_phone = client.post(
        "/api/patients",
        headers=rh,
        json={"full_name": "Walkin Dup", "age": 30, "phone": "+919876543210"},
    )
    assert dup_phone.status_code == 409
    assert dup_phone.json()["errorCode"] == "DUPLICATE_PATIENT"

    # Invalid patient ID
    missing = client.get("/api/patients/non-existent-id", headers=rh)
    assert missing.status_code == 404

    # Cross-patient access denied
    p2_id = clinic_setup["p2"]["patientId"]
    forbidden = client.get(f"/api/patients/{p2_id}", headers=auth_headers(clinic_setup["p1_token"]))
    assert forbidden.status_code == 403


def test_doctor_breaks_slots_and_soft_deactivation(clinic_setup):
    client = clinic_setup["client"]
    ah = auth_headers(clinic_setup["admin_token"])
    kumar_id = clinic_setup["dr_kumar"]["doctorId"]
    branch_a = clinic_setup["branch_a"]["branchId"]

    # Add lunch break 10:00-11:00 on 2026-12-14
    br = client.post(
        f"/api/doctors/{kumar_id}/breaks",
        headers=ah,
        json={
            "branch_id": branch_a,
            "leave_date": "2026-12-14",
            "start_time": "10:00",
            "end_time": "11:00",
            "reason": "Team review",
        },
    )
    assert br.status_code == 201

    slots_res = client.get(f"/api/doctors/{kumar_id}/slots?branchId={branch_a}&date=2026-12-14")
    slots = slots_res.json()["availableSlots"]
    assert "09:45" in slots
    assert "10:00" not in slots
    assert "10:45" not in slots
    assert "11:00" in slots

    # Deactivate doctor retains history & invalidates JWT
    deact = client.delete(f"/api/doctors/{kumar_id}", headers=ah)
    assert deact.status_code == 200
    assert deact.json()["historicalRecordsRetained"] is True

    # Deactivated doctor token is now rejected on protected routes
    me_res = client.get("/api/auth/me", headers=auth_headers(clinic_setup["kumar_token"]))
    assert me_res.status_code == 401
