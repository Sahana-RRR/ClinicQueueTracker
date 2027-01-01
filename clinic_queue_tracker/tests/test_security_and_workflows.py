"""Security, RBAC, and workflow regression tests covering recent CareQueue features."""

from datetime import timedelta

from app.models.domain_models import Appointment, NotificationRecord
from app.utils.time_utils import clinic_now_naive
from tests.conftest import auth_headers


def _next_working_date(days_ahead: int) -> str:
    target = clinic_now_naive().date() + timedelta(days=days_ahead)
    if target.weekday() == 6:
        target = target + timedelta(days=1)
    return target.isoformat()


def _book_slot(client, token, patient_id, doctor_id, branch_id, appt_date, appt_time):
    return client.post(
        "/api/appointments",
        headers=auth_headers(token),
        json={
            "patient_id": patient_id,
            "doctor_id": doctor_id,
            "branch_id": branch_id,
            "appointment_date": appt_date,
            "appointment_time": appt_time,
        },
    )


def test_schedule_and_override_endpoints_require_doctor_self_or_admin(clinic_setup):
    client = clinic_setup["client"]
    dk = clinic_setup["dr_kumar"]["doctorId"]
    p1h = auth_headers(clinic_setup["p1_token"])
    rh = auth_headers(clinic_setup["recep_token"])
    mh = auth_headers(clinic_setup["meera_token"])
    kh = auth_headers(clinic_setup["kumar_token"])
    ah = auth_headers(clinic_setup["admin_token"])

    assert client.get(f"/api/doctors/{dk}/schedules").status_code == 401
    assert client.get(f"/api/doctors/{dk}/schedules", headers=p1h).status_code == 403
    assert client.get(f"/api/doctors/{dk}/schedules", headers=rh).status_code == 403
    assert client.get(f"/api/doctors/{dk}/schedules", headers=mh).status_code == 403
    assert client.get(f"/api/doctors/{dk}/schedules", headers=kh).status_code == 200
    assert client.get(f"/api/doctors/{dk}/schedules", headers=ah).status_code == 200

    assert client.get(f"/api/doctors/{dk}/schedule-overrides").status_code == 401
    assert client.get(f"/api/doctors/{dk}/schedule-overrides", headers=mh).status_code == 403
    assert client.get(f"/api/doctors/{dk}/schedule-overrides", headers=kh).status_code == 200
    assert client.get(f"/api/doctors/{dk}/schedule-overrides", headers=ah).status_code == 200


def test_staff_day_and_upcoming_appointments_block_patients(clinic_setup):
    client = clinic_setup["client"]
    ba = clinic_setup["branch_a"]["branchId"]
    today = clinic_now_naive().date().isoformat()
    p1h = auth_headers(clinic_setup["p1_token"])
    rh = auth_headers(clinic_setup["recep_token"])

    assert client.get(f"/api/appointments?date={today}&branchId={ba}", headers=p1h).status_code == 403
    assert client.get(f"/api/appointments/upcoming?days=7&branchId={ba}", headers=p1h).status_code == 403
    assert client.get(f"/api/appointments?date={today}&branchId={ba}", headers=rh).status_code == 200
    assert client.get(f"/api/appointments/upcoming?days=7&branchId={ba}", headers=rh).status_code == 200


def test_admin_only_controls_and_inactive_doctor_visibility(clinic_setup):
    client = clinic_setup["client"]
    dk = clinic_setup["dr_kumar"]["doctorId"]
    p1h = auth_headers(clinic_setup["p1_token"])
    rh = auth_headers(clinic_setup["recep_token"])
    ah = auth_headers(clinic_setup["admin_token"])

    assert client.get("/api/audit-logs", headers=rh).status_code == 403
    assert client.delete(f"/api/doctors/{dk}", headers=rh).status_code == 403
    assert client.patch(f"/api/doctors/{dk}/reactivate", headers=rh).status_code == 403

    me = client.get("/api/auth/me", headers=ah).json()
    self_deact = client.delete(f"/api/auth/users/{me['userId']}", headers=ah)
    assert self_deact.status_code == 400
    assert self_deact.json()["errorCode"] == "CANNOT_DEACTIVATE_SELF"

    future_date = _next_working_date(2)
    booked = _book_slot(
        client,
        clinic_setup["p1_token"],
        clinic_setup["p1"]["patientId"],
        dk,
        clinic_setup["branch_a"]["branchId"],
        future_date,
        "10:00",
    )
    assert booked.status_code == 201
    appt_id = booked.json()["appointmentId"]

    deact = client.delete(f"/api/doctors/{dk}", headers=ah)
    assert deact.status_code == 200
    assert deact.json()["flaggedAppointments"] == 1
    assert client.get(f"/api/appointments/{appt_id}", headers=rh).json()["status"] == "REQUIRES_REASSIGNMENT"

    # Existing doctor JWT is rejected immediately once deactivated
    kh = auth_headers(clinic_setup["kumar_token"])
    assert client.get("/api/auth/me", headers=kh).status_code == 401

    # Hidden from public and patients even with includeInactive=true
    public_ids = [d["doctorId"] for d in client.get("/api/doctors").json()]
    assert dk not in public_ids
    pat_ids = [d["doctorId"] for d in client.get("/api/doctors?includeInactive=true", headers=p1h).json()]
    assert dk not in pat_ids
    adm_ids = [d["doctorId"] for d in client.get("/api/doctors?includeInactive=true", headers=ah).json()]
    assert dk in adm_ids

    # Reactivation restores active status and login
    react = client.patch(f"/api/doctors/{dk}/reactivate", headers=ah)
    assert react.status_code == 200
    assert client.get("/api/auth/me", headers=kh).status_code == 200


def test_cross_user_notification_delete_is_isolated(clinic_setup):
    client = clinic_setup["client"]
    p1h = auth_headers(clinic_setup["p1_token"])
    p2h = auth_headers(clinic_setup["p2_token"])

    db = clinic_setup["SessionLocal"]()
    try:
        rec = NotificationRecord(
            patient_id=clinic_setup["p1"]["patientId"],
            notification_type="APPOINTMENT_CONFIRMED",
            channel="CONSOLE",
            message="Test notification",
        )
        db.add(rec)
        db.commit()
        notif_id = rec.id
    finally:
        db.close()

    assert client.delete(f"/api/notifications/me/{notif_id}", headers=p2h).status_code == 404
    assert client.delete(f"/api/notifications/me/{notif_id}", headers=p1h).status_code == 200


def test_past_date_booking_rejected_and_reschedule_cutoff_enforced(clinic_setup):
    client = clinic_setup["client"]
    now = clinic_now_naive()
    yesterday = (now.date() - timedelta(days=1)).isoformat()
    tomorrow = (now.date() + timedelta(days=1)).isoformat()
    dk = clinic_setup["dr_kumar"]["doctorId"]
    ba = clinic_setup["branch_a"]["branchId"]
    p1_id = clinic_setup["p1"]["patientId"]

    past_res = _book_slot(client, clinic_setup["p1_token"], p1_id, dk, ba, yesterday, "10:00")
    assert past_res.status_code == 400
    assert past_res.json()["errorCode"] == "PAST_APPOINTMENT_SLOT"

    # Seed an appointment whose slot + grace period already passed
    past_slot_dt = now - timedelta(minutes=90)
    db = clinic_setup["SessionLocal"]()
    try:
        appt = Appointment(
            appointment_code="APT-CUTOFF-TEST",
            patient_id=p1_id,
            doctor_id=dk,
            branch_id=ba,
            appointment_date=past_slot_dt.strftime("%Y-%m-%d"),
            appointment_time=past_slot_dt.strftime("%H:%M"),
            expected_duration_mins=15,
            booking_type="SCHEDULED",
            status="SCHEDULED",
        )
        db.add(appt)
        db.commit()
        appt_id = appt.id
    finally:
        db.close()

    resched = client.patch(
        f"/api/appointments/{appt_id}/reschedule",
        headers=auth_headers(clinic_setup["p1_token"]),
        json={"appointment_date": tomorrow, "appointment_time": "10:00"},
    )
    assert resched.status_code == 403
    assert resched.json()["errorCode"] == "RESCHEDULE_CUTOFF_PASSED"


def test_no_show_sweep_returns_patient_details_and_surfaces_existing_today(clinic_setup):
    client = clinic_setup["client"]
    rh = auth_headers(clinic_setup["recep_token"])
    ba = clinic_setup["branch_a"]["branchId"]
    dk = clinic_setup["dr_kumar"]["doctorId"]
    p1_id = clinic_setup["p1"]["patientId"]
    now = clinic_now_naive()
    past_slot_dt = now - timedelta(minutes=60)

    db = clinic_setup["SessionLocal"]()
    try:
        appt = Appointment(
            appointment_code="APT-SWEEP-TEST",
            patient_id=p1_id,
            doctor_id=dk,
            branch_id=ba,
            appointment_date=now.strftime("%Y-%m-%d"),
            appointment_time=past_slot_dt.strftime("%H:%M"),
            expected_duration_mins=15,
            booking_type="SCHEDULED",
            status="SCHEDULED",
        )
        db.add(appt)
        db.commit()
    finally:
        db.close()

    sw1 = client.post("/api/admin/rules/no-show-sweep", headers=rh, json={"branch_id": ba})
    assert sw1.status_code == 200
    body1 = sw1.json()
    assert body1["markedNoShowCount"] == 1
    assert body1["markedNoShowDetails"][0]["patientName"] == "Meenakshi"

    sw2 = client.post("/api/admin/rules/no-show-sweep", headers=rh, json={"branch_id": ba})
    assert sw2.status_code == 200
    body2 = sw2.json()
    assert body2["markedNoShowCount"] == 0
    assert len(body2["existingNoShowToday"]) == 1
    assert body2["existingNoShowToday"][0]["patientName"] == "Meenakshi"


def test_cross_branch_shift_override_respects_one_hour_gap(clinic_setup):
    client = clinic_setup["client"]
    ah = auth_headers(clinic_setup["admin_token"])
    dk = clinic_setup["dr_kumar"]["doctorId"]
    ba = clinic_setup["branch_a"]["branchId"]
    bb = clinic_setup["branch_b"]["branchId"]
    target_date = _next_working_date(5)

    # Overlaps Dr. Kumar's recurring Branch A shift (09:00-13:00)
    bad = client.post(
        f"/api/doctors/{dk}/schedule-overrides",
        headers=ah,
        json={
            "branch_id": bb,
            "override_date": target_date,
            "start_time": "12:30",
            "end_time": "17:00",
            "is_working_day": True,
        },
    )
    assert bad.status_code == 409
    assert bad.json()["errorCode"] == "CROSS_BRANCH_SHIFT_CONFLICT"

    # Marking Branch A off for that date allows Branch B to use 12:30-17:00
    off = client.post(
        f"/api/doctors/{dk}/schedule-overrides",
        headers=ah,
        json={"branch_id": ba, "override_date": target_date, "is_working_day": False},
    )
    assert off.status_code == 201
    good = client.post(
        f"/api/doctors/{dk}/schedule-overrides",
        headers=ah,
        json={
            "branch_id": bb,
            "override_date": target_date,
            "start_time": "12:30",
            "end_time": "17:00",
            "is_working_day": True,
        },
    )
    assert good.status_code == 201


def test_audit_logs_and_doctor_queue_expose_human_readable_names(clinic_setup):
    client = clinic_setup["client"]
    ah = auth_headers(clinic_setup["admin_token"])
    rh = auth_headers(clinic_setup["recep_token"])
    dk = clinic_setup["dr_kumar"]["doctorId"]
    ba = clinic_setup["branch_a"]["branchId"]
    p1_id = clinic_setup["p1"]["patientId"]

    wi = client.post(
        "/api/queue/walk-in",
        headers=rh,
        json={"patient_id": p1_id, "doctor_id": dk, "branch_id": ba},
    )
    assert wi.status_code == 201

    queue = client.get(f"/api/doctors/{dk}/queue?branchId={ba}", headers=rh).json()
    assert len(queue) == 1
    assert queue[0]["patientName"] == "Meenakshi"

    logs = client.get("/api/audit-logs?limit=25", headers=ah).json()
    assert len(logs) > 0
    idx = 0
    while idx < len(logs):
        entry = logs[idx]
        assert "{" not in entry["changeSummary"]
        assert len(entry["actionLabel"]) > 0
        assert len(entry["actorName"]) > 0
        idx = idx + 1
