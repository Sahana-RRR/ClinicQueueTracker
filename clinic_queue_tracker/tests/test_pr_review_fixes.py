"""Regression tests covering every blocker, major finding, and test gap from the PR review."""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from app.config import Settings
from app.models.domain_models import Appointment, DoctorSchedule, FollowUpRecommendation
from tests.conftest import auth_headers


def _complete_walk_in_consultation(
    client, recep_headers, doctor_headers, patient_id, doctor_id, branch_id, outcome_notes
) -> str:
    walk_in = client.post(
        "/api/queue/walk-in",
        headers=recep_headers,
        json={"patient_id": patient_id, "doctor_id": doctor_id, "branch_id": branch_id},
    ).json()
    assert walk_in["queuePosition"] == 1
    cid = client.post(
        f"/api/doctors/{doctor_id}/consultations/start",
        headers=doctor_headers,
        json={"branch_id": branch_id},
    ).json()["consultationId"]
    client.post(
        f"/api/consultations/{cid}/complete",
        headers=doctor_headers,
        json={"outcome_notes": outcome_notes},
    )
    return cid


def _book_slot(client, token, patient_id, doctor_id, branch_id, date_str, time_str):
    return client.post(
        "/api/appointments",
        headers=auth_headers(token),
        json={
            "patient_id": patient_id,
            "doctor_id": doctor_id,
            "branch_id": branch_id,
            "appointment_date": date_str,
            "appointment_time": time_str,
        },
    )


def test_checkin_at_10_00_local_succeeds_on_server_time(clinic_setup):
    client = clinic_setup["client"]
    rh = auth_headers(clinic_setup["recep_token"])
    target_date = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")

    booked = _book_slot(
        client,
        clinic_setup["p1_token"],
        clinic_setup["p1"]["patientId"],
        clinic_setup["dr_kumar"]["doctorId"],
        clinic_setup["branch_a"]["branchId"],
        target_date,
        "10:00",
    )
    assert booked.status_code == 201, booked.text
    appt_id = booked.json()["appointmentId"]

    local_10 = datetime.strptime(f"{target_date} 10:00:00", "%Y-%m-%d %H:%M:%S")
    with patch("app.services.appointment_service.clinic_now_naive", return_value=local_10):
        ci = client.post(
            f"/api/appointments/{appt_id}/check-in",
            headers=rh,
            json={"checkin_branch_id": clinic_setup["branch_a"]["branchId"]},
        )
    assert ci.status_code == 200, ci.text
    assert ci.json()["queuePosition"] == 1
    assert ci.json()["isLateArrival"] is False


def test_future_reference_timestamp_cannot_drive_no_show_sweep(clinic_setup):
    client = clinic_setup["client"]
    ah = auth_headers(clinic_setup["admin_token"])
    rh = auth_headers(clinic_setup["recep_token"])
    target_date = (datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")

    booked = _book_slot(
        client,
        clinic_setup["p1_token"],
        clinic_setup["p1"]["patientId"],
        clinic_setup["dr_kumar"]["doctorId"],
        clinic_setup["branch_a"]["branchId"],
        target_date,
        "10:00",
    )
    assert booked.status_code == 201
    appt_id = booked.json()["appointmentId"]

    future_ts = (datetime.now() + timedelta(days=10)).strftime("%Y-%m-%dT12:00:00")

    # Receptionist cannot supply reference_timestamp
    rec_res = client.post(
        "/api/admin/rules/no-show-sweep",
        headers=rh,
        json={"branch_id": clinic_setup["branch_a"]["branchId"], "reference_timestamp": future_ts},
    )
    assert rec_res.status_code == 403

    # Admin also cannot supply a future reference_timestamp
    adm_res = client.post(
        "/api/admin/rules/no-show-sweep",
        headers=ah,
        json={"branch_id": clinic_setup["branch_a"]["branchId"], "reference_timestamp": future_ts},
    )
    assert adm_res.status_code == 400
    assert adm_res.json()["errorCode"] == "FUTURE_REFERENCE_TIMESTAMP"

    # Appointment remains SCHEDULED
    assert client.get(f"/api/appointments/{appt_id}", headers=rh).json()["status"] == "SCHEDULED"


def test_same_doctor_cannot_be_booked_at_two_branches_overlapping(clinic_setup):
    client = clinic_setup["client"]
    ah = auth_headers(clinic_setup["admin_token"])
    target_dt = datetime.now() + timedelta(days=3)
    target_date = target_dt.strftime("%Y-%m-%d")
    dow = target_dt.weekday()
    dk = clinic_setup["dr_kumar"]["doctorId"]
    ba = clinic_setup["branch_a"]["branchId"]
    bb = clinic_setup["branch_b"]["branchId"]

    # 1. API blocks overlapping shifts and shifts with < 60-min gap across branches
    overlap_res = client.post(
        f"/api/doctors/{dk}/schedules",
        headers=ah,
        json={
            "branch_id": bb,
            "day_of_week": dow,
            "start_time": "10:00",
            "end_time": "18:00",
            "is_working_day": True,
        },
    )
    assert overlap_res.status_code == 409
    assert overlap_res.json()["errorCode"] == "CROSS_BRANCH_SHIFT_CONFLICT"

    short_gap_res = client.post(
        f"/api/doctors/{dk}/schedules",
        headers=ah,
        json={
            "branch_id": bb,
            "day_of_week": dow,
            "start_time": "13:30",
            "end_time": "18:00",
            "is_working_day": True,
        },
    )
    assert short_gap_res.status_code == 409
    assert short_gap_res.json()["errorCode"] == "CROSS_BRANCH_SHIFT_CONFLICT"

    # 2. Even with legacy overlapping shift rows in DB, booking still blocks cross-branch overlap
    db = clinic_setup["SessionLocal"]()
    try:
        db.add(
            DoctorSchedule(
                doctor_id=dk,
                branch_id=bb,
                day_of_week=dow,
                start_time="09:00",
                end_time="18:00",
                is_working_day=True,
            )
        )
        db.commit()
    finally:
        db.close()

    first = _book_slot(
        client,
        clinic_setup["p1_token"],
        clinic_setup["p1"]["patientId"],
        dk,
        ba,
        target_date,
        "10:00",
    )
    assert first.status_code == 201

    second = _book_slot(
        client,
        clinic_setup["p2_token"],
        clinic_setup["p2"]["patientId"],
        dk,
        bb,
        target_date,
        "10:00",
    )
    assert second.status_code == 409
    assert second.json()["errorCode"] == "DOCTOR_OVERLAP_CONFLICT"


def test_second_book_on_booked_follow_up_is_refused(clinic_setup):
    client = clinic_setup["client"]
    p1h = auth_headers(clinic_setup["p1_token"])
    rh = auth_headers(clinic_setup["recep_token"])
    kh = auth_headers(clinic_setup["kumar_token"])
    ba = clinic_setup["branch_a"]["branchId"]
    dk = clinic_setup["dr_kumar"]["doctorId"]

    cid = _complete_walk_in_consultation(
        client, rh, kh, clinic_setup["p1"]["patientId"], dk, ba, "Initial review"
    )

    fu_date = (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d")
    fu = client.post(
        f"/api/consultations/{cid}/follow-up",
        headers=kh,
        json={"recommended_date": fu_date, "notes": "Check BP"},
    ).json()
    fuid = fu["followUpId"]

    b1 = client.post(
        f"/api/follow-ups/{fuid}/book",
        headers=p1h,
        json={"branch_id": ba, "appointment_date": fu_date, "appointment_time": "10:00"},
    )
    assert b1.status_code == 201, b1.text

    b2 = client.post(
        f"/api/follow-ups/{fuid}/book",
        headers=p1h,
        json={"branch_id": ba, "appointment_date": fu_date, "appointment_time": "10:30"},
    )
    assert b2.status_code == 409
    assert b2.json()["errorCode"] == "FOLLOW_UP_ALREADY_BOOKED"

    # Cancelling the booked follow-up appointment reopens recommendation to RECOMMENDED
    cancel_res = client.patch(
        f"/api/appointments/{b1.json()['appointmentId']}/cancel",
        headers=rh,
        json={"reason": "Reschedule later"},
    )
    assert cancel_res.status_code == 200
    db = clinic_setup["SessionLocal"]()
    reloaded = db.get(FollowUpRecommendation, fuid)
    assert reloaded.status == "RECOMMENDED"
    assert reloaded.booked_appointment_id is None
    db.close()


def test_manual_reorder_survives_next_check_in(clinic_setup):
    client = clinic_setup["client"]
    rh = auth_headers(clinic_setup["recep_token"])
    kh = auth_headers(clinic_setup["kumar_token"])
    ba = clinic_setup["branch_a"]["branchId"]
    dk = clinic_setup["dr_kumar"]["doctorId"]

    w1 = client.post(
        "/api/queue/walk-in",
        headers=rh,
        json={"patient_id": clinic_setup["p1"]["patientId"], "doctor_id": dk, "branch_id": ba},
    ).json()
    w2 = client.post(
        "/api/queue/walk-in",
        headers=rh,
        json={"patient_id": clinic_setup["p2"]["patientId"], "doctor_id": dk, "branch_id": ba},
    ).json()

    reordered = client.patch(
        f"/api/queue/{w2['queueEntryId']}/reorder",
        headers=kh,
        json={"new_position": 1, "reason": "Doctor clinical priority"},
    )
    assert reordered.status_code == 200
    assert reordered.json()[0]["queueEntryId"] == w2["queueEntryId"]

    # Register a 3rd patient as walk-in -> existing manual order [w2, w1] must remain intact
    p3 = client.post(
        "/api/patients",
        headers=rh,
        json={"full_name": "Third Walkin", "age": 35, "phone": "9876512345"},
    ).json()
    w3 = client.post(
        "/api/queue/walk-in",
        headers=rh,
        json={"patient_id": p3["patientId"], "doctor_id": dk, "branch_id": ba},
    ).json()

    queue_after = client.get(f"/api/doctors/{dk}/queue?branchId={ba}", headers=rh).json()
    ids = [q["queueEntryId"] for q in queue_after]
    assert ids == [w2["queueEntryId"], w1["queueEntryId"], w3["queueEntryId"]], ids


def test_full_day_leave_flags_existing_booked_appointment(clinic_setup):
    client = clinic_setup["client"]
    ah = auth_headers(clinic_setup["admin_token"])
    rh = auth_headers(clinic_setup["recep_token"])
    ba = clinic_setup["branch_a"]["branchId"]
    dk = clinic_setup["dr_kumar"]["doctorId"]
    target_date = (datetime.now() + timedelta(days=4)).strftime("%Y-%m-%d")

    booked = _book_slot(
        client,
        clinic_setup["p1_token"],
        clinic_setup["p1"]["patientId"],
        dk,
        ba,
        target_date,
        "10:00",
    )
    assert booked.status_code == 201
    appt_id = booked.json()["appointmentId"]

    lv = client.post(
        f"/api/doctors/{dk}/breaks",
        headers=ah,
        json={"branch_id": ba, "leave_date": target_date, "reason": "Full day leave"},
    )
    assert lv.status_code == 201, lv.text
    assert lv.json()["flaggedAppointments"] == 1
    assert client.get(f"/api/appointments/{appt_id}", headers=rh).json()["status"] == "REQUIRES_REASSIGNMENT"


def test_note_privacy_and_cross_doctor_rbac_and_avg_wait(clinic_setup):
    client = clinic_setup["client"]
    rh = auth_headers(clinic_setup["recep_token"])
    kh = auth_headers(clinic_setup["kumar_token"])
    mh = auth_headers(clinic_setup["meera_token"])
    p1h = auth_headers(clinic_setup["p1_token"])
    ba = clinic_setup["branch_a"]["branchId"]
    dk = clinic_setup["dr_kumar"]["doctorId"]
    p1_id = clinic_setup["p1"]["patientId"]

    cid = _complete_walk_in_consultation(
        client, rh, kh, p1_id, dk, ba, "Confidential cardiac note"
    )

    # Receptionist history must NOT contain outcomeNotes
    rec_hist = client.get(f"/api/patients/{p1_id}/history", headers=rh).json()
    assert "outcomeNotes" not in rec_hist["consultations"][0]

    # Patient & treating doctor DO see outcomeNotes
    pat_hist = client.get(f"/api/patients/{p1_id}/history", headers=p1h).json()
    assert pat_hist["consultations"][0]["outcomeNotes"] == "Confidential cardiac note"
    doc_hist = client.get(f"/api/patients/{p1_id}/history", headers=kh).json()
    assert doc_hist["consultations"][0]["outcomeNotes"] == "Confidential cardiac note"

    # Unrelated doctor (Dr. Meera) cannot see Dr. Kumar's notes or correct them
    meera_hist = client.get(f"/api/patients/{p1_id}/history", headers=mh).json()
    assert "outcomeNotes" not in meera_hist["consultations"][0]
    bad_corr = client.patch(
        f"/api/consultations/{cid}/correct",
        headers=mh,
        json={"outcome_notes": "Tampered", "reason": "Unauthorized edit"},
    )
    assert bad_corr.status_code == 403

    # Cross-doctor schedule, leave, and availability edits blocked
    assert (
        client.post(
            f"/api/doctors/{dk}/schedules",
            headers=mh,
            json={"branch_id": ba, "day_of_week": 1, "start_time": "10:00", "end_time": "12:00"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/doctors/{dk}/breaks",
            headers=mh,
            json={"leave_date": "2027-01-10", "reason": "Unauthorized"},
        ).status_code
        == 403
    )
    assert (
        client.patch(
            f"/api/doctors/{dk}/availability",
            headers=mh,
            json={"availability_status": "UNAVAILABLE"},
        ).status_code
        == 403
    )

    # Daily report includes avgWaitMins
    db = clinic_setup["SessionLocal"]()
    appt_date = db.query(Appointment).first().appointment_date
    db.close()
    daily = client.get(f"/api/reports/daily?date={appt_date}", headers=rh).json()
    assert "avgWaitMins" in daily
    assert daily["avgWaitMins"] >= 0


def test_production_requires_jwt_secret_env(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    monkeypatch.setattr(Settings, "_load_env_file", lambda self, path: None)
    with pytest.raises(RuntimeError):
        Settings()
