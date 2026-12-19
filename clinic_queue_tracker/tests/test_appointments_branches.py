"""Tests for Appointment booking, overlap rules, multi-branch mismatch, and branch transfer."""

from tests.conftest import auth_headers


def test_double_booking_and_slot_release_on_cancel(clinic_setup):
    client = clinic_setup["client"]
    p1h = auth_headers(clinic_setup["p1_token"])
    p2h = auth_headers(clinic_setup["p2_token"])
    branch_a = clinic_setup["branch_a"]["branchId"]
    kumar_id = clinic_setup["dr_kumar"]["doctorId"]

    b1 = client.post(
        "/api/appointments",
        headers=p1h,
        json={
            "patient_id": clinic_setup["p1"]["patientId"],
            "doctor_id": kumar_id,
            "branch_id": branch_a,
            "appointment_date": "2026-12-15",
            "appointment_time": "09:30",
        },
    )
    assert b1.status_code == 201
    appt_id = b1.json()["appointmentId"]

    # Second patient tries same slot -> 409
    b2 = client.post(
        "/api/appointments",
        headers=p2h,
        json={
            "patient_id": clinic_setup["p2"]["patientId"],
            "doctor_id": kumar_id,
            "branch_id": branch_a,
            "appointment_date": "2026-12-15",
            "appointment_time": "09:30",
        },
    )
    assert b2.status_code == 409

    # Cancel releases slot immediately
    c_res = client.patch(
        f"/api/appointments/{appt_id}/cancel",
        headers=p1h,
        json={"reason": "Change of plans"},
    )
    assert c_res.status_code == 200
    assert c_res.json()["status"] == "CANCELLED"

    # Now second patient succeeds
    b2_retry = client.post(
        "/api/appointments",
        headers=p2h,
        json={
            "patient_id": clinic_setup["p2"]["patientId"],
            "doctor_id": kumar_id,
            "branch_id": branch_a,
            "appointment_date": "2026-12-15",
            "appointment_time": "09:30",
        },
    )
    assert b2_retry.status_code == 201


def test_multispecialty_same_branch_vs_cross_branch_travel_buffer(clinic_setup):
    client = clinic_setup["client"]
    p1h = auth_headers(clinic_setup["p1_token"])
    p1_id = clinic_setup["p1"]["patientId"]
    branch_a = clinic_setup["branch_a"]["branchId"]
    branch_b = clinic_setup["branch_b"]["branchId"]

    # 1. Book Cardiology at Branch A (10:00 - 10:15)
    r1 = client.post(
        "/api/appointments",
        headers=p1h,
        json={
            "patient_id": p1_id,
            "doctor_id": clinic_setup["dr_kumar"]["doctorId"],
            "branch_id": branch_a,
            "appointment_date": "2026-12-15",
            "appointment_time": "10:00",
        },
    )
    assert r1.status_code == 201

    # 2. Overlapping Dermatology at Branch A (10:00) -> 409 PATIENT_OVERLAP_CONFLICT
    r_overlap = client.post(
        "/api/appointments",
        headers=p1h,
        json={
            "patient_id": p1_id,
            "doctor_id": clinic_setup["dr_skin"]["doctorId"],
            "branch_id": branch_a,
            "appointment_date": "2026-12-15",
            "appointment_time": "10:00",
        },
    )
    assert r_overlap.status_code == 409
    assert r_overlap.json()["errorCode"] == "PATIENT_OVERLAP_CONFLICT"

    # 3. Adjacent Dermatology at SAME Branch A (10:15) -> 201 Allowed
    r_same_branch = client.post(
        "/api/appointments",
        headers=p1h,
        json={
            "patient_id": p1_id,
            "doctor_id": clinic_setup["dr_skin"]["doctorId"],
            "branch_id": branch_a,
            "appointment_date": "2026-12-15",
            "appointment_time": "10:15",
        },
    )
    assert r_same_branch.status_code == 201

    # 4. Cardiology at Branch B at 10:45 (< 60-min cross-branch travel buffer from 10:30) -> 409
    r_cross_fail = client.post(
        "/api/appointments",
        headers=p1h,
        json={
            "patient_id": p1_id,
            "doctor_id": clinic_setup["dr_meera"]["doctorId"],
            "branch_id": branch_b,
            "appointment_date": "2026-12-15",
            "appointment_time": "10:45",
        },
    )
    assert r_cross_fail.status_code == 409
    assert r_cross_fail.json()["errorCode"] == "CROSS_BRANCH_TRAVEL_BUFFER_CONFLICT"

    # 5. Split-shift Dr. Kumar at Branch B at 14:00 -> 201 Allowed (> 60-min buffer)
    r_cross_ok = client.post(
        "/api/appointments",
        headers=p1h,
        json={
            "patient_id": p1_id,
            "doctor_id": clinic_setup["dr_kumar"]["doctorId"],
            "branch_id": branch_b,
            "appointment_date": "2026-12-15",
            "appointment_time": "14:00",
        },
    )
    assert r_cross_ok.status_code == 201


def test_wrong_branch_arrival_mismatch_and_atomic_transfer(clinic_setup):
    client = clinic_setup["client"]
    p1h = auth_headers(clinic_setup["p1_token"])
    rh = auth_headers(clinic_setup["recep_token"])
    branch_a = clinic_setup["branch_a"]["branchId"]
    branch_b = clinic_setup["branch_b"]["branchId"]
    kumar_id = clinic_setup["dr_kumar"]["doctorId"]

    # Patient books Branch A 11:00
    booked = client.post(
        "/api/appointments",
        headers=p1h,
        json={
            "patient_id": clinic_setup["p1"]["patientId"],
            "doctor_id": kumar_id,
            "branch_id": branch_a,
            "appointment_date": "2026-12-16",
            "appointment_time": "11:00",
        },
    )
    assert booked.status_code == 201
    appt_id = booked.json()["appointmentId"]

    # Patient shows up at Branch B -> NOT valid for check-in -> 409 BRANCH_MISMATCH
    mismatch = client.post(
        f"/api/appointments/{appt_id}/check-in",
        headers=rh,
        json={"checkin_branch_id": branch_b, "arrival_timestamp": "2026-12-16T10:55:00"},
    )
    assert mismatch.status_code == 409
    assert mismatch.json()["errorCode"] == "BRANCH_MISMATCH"

    # Receptionist transfers patient to Branch B Cardiology (Dr. Meera) as walk-in
    trf = client.post(
        f"/api/appointments/{appt_id}/transfer-branch",
        headers=rh,
        json={"target_branch_id": branch_b, "as_walk_in": True, "reason": "Patient walked into Branch B"},
    )
    assert trf.status_code == 200
    assert trf.json()["targetBranchId"] == branch_b
    assert trf.json()["queuePosition"] == 1

    # Original Branch A appointment is TRANSFERRED_OUT, freeing Branch A 11:00 for Patient 2
    orig = client.get(f"/api/appointments/{appt_id}", headers=rh).json()
    assert orig["status"] == "TRANSFERRED_OUT"

    rebook_a = client.post(
        "/api/appointments",
        headers=auth_headers(clinic_setup["p2_token"]),
        json={
            "patient_id": clinic_setup["p2"]["patientId"],
            "doctor_id": kumar_id,
            "branch_id": branch_a,
            "appointment_date": "2026-12-16",
            "appointment_time": "11:00",
        },
    )
    assert rebook_a.status_code == 201
