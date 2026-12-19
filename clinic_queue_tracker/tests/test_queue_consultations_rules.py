"""Tests for Queue priority, Emergency preemption protection, Delays, Leave/Rejoin, and Reports."""

from tests.conftest import auth_headers


def test_emergency_preemption_protection_delays_and_reports(clinic_setup):
    client = clinic_setup["client"]
    p1h = auth_headers(clinic_setup["p1_token"])
    p2h = auth_headers(clinic_setup["p2_token"])
    rh = auth_headers(clinic_setup["recep_token"])
    kh = auth_headers(clinic_setup["kumar_token"])
    ah = auth_headers(clinic_setup["admin_token"])

    branch_a = clinic_setup["branch_a"]["branchId"]
    kumar_id = clinic_setup["dr_kumar"]["doctorId"]

    # Register 3rd walk-in patient for emergency test
    p3 = client.post(
        "/api/patients",
        headers=rh,
        json={"full_name": "Emergency Patient", "age": 55, "phone": "+919111111111"},
    ).json()

    # Book P1 (09:00) and P2 (09:15) at Branch A
    a1 = client.post(
        "/api/appointments",
        headers=p1h,
        json={
            "patient_id": clinic_setup["p1"]["patientId"],
            "doctor_id": kumar_id,
            "branch_id": branch_a,
            "appointment_date": "2026-12-18",
            "appointment_time": "09:00",
        },
    ).json()
    a2 = client.post(
        "/api/appointments",
        headers=p2h,
        json={
            "patient_id": clinic_setup["p2"]["patientId"],
            "doctor_id": kumar_id,
            "branch_id": branch_a,
            "appointment_date": "2026-12-18",
            "appointment_time": "09:15",
        },
    ).json()

    # Too-early check-in (> 30 mins early) rejected
    early = client.post(
        f"/api/appointments/{a1['appointmentId']}/check-in",
        headers=rh,
        json={"checkin_branch_id": branch_a, "arrival_timestamp": "2026-12-18T08:00:00"},
    )
    assert early.status_code == 400
    assert early.json()["errorCode"] == "EARLY_CHECK_IN_WINDOW"

    # P1 arrives on time, P2 arrives 5 mins late (within 15-min grace period)
    client.post(
        f"/api/appointments/{a1['appointmentId']}/check-in",
        headers=rh,
        json={"checkin_branch_id": branch_a, "arrival_timestamp": "2026-12-18T08:55:00"},
    )
    ci2 = client.post(
        f"/api/appointments/{a2['appointmentId']}/check-in",
        headers=rh,
        json={"checkin_branch_id": branch_a, "arrival_timestamp": "2026-12-18T09:20:00"},
    )
    assert ci2.status_code == 200
    assert ci2.json()["isLateArrival"] is True

    # Doctor starts P1 consultation -> P1 is IN_CONSULTATION
    c1 = client.post(
        f"/api/doctors/{kumar_id}/consultations/start",
        headers=kh,
        json={"branch_id": branch_a},
    ).json()

    # Receptionist tries emergency WITHOUT clinical confirmation -> 403
    unauth_emg = client.post(
        "/api/queue/emergency",
        headers=rh,
        json={
            "patient_id": p3["patientId"],
            "doctor_id": kumar_id,
            "branch_id": branch_a,
            "reason": "Chest pain",
        },
    )
    assert unauth_emg.status_code == 403

    # Doctor inserts Emergency P3 -> P1 stays IN_CONSULTATION, P3 goes to position #1 ahead of P2!
    emg = client.post(
        "/api/queue/emergency",
        headers=kh,
        json={
            "patient_id": p3["patientId"],
            "doctor_id": kumar_id,
            "branch_id": branch_a,
            "reason": "Acute chest pain",
        },
    )
    assert emg.status_code == 201
    assert emg.json()["queuePosition"] == 1
    assert emg.json()["activeConsultationPreempted"] is False

    # Verify P2 is now at position #2
    p2_status = client.get(f"/api/appointments/{a2['appointmentId']}/queue-status", headers=p2h).json()
    assert p2_status["queuePosition"] == 2
    assert p2_status["patientsAhead"] == 1

    # Record 10-min consultation delay on active P1 consultation -> P3 and P2 wait times increase
    delay = client.patch(
        f"/api/consultations/{c1['consultationId']}/delay",
        headers=kh,
        json={"extra_delay_mins": 10, "reason": "Extended ECG"},
    )
    assert delay.status_code == 200
    assert delay.json()["totalDelayMins"] == 10

    # Complete P1 consultation and correct outcome notes with audit trail
    client.post(
        f"/api/consultations/{c1['consultationId']}/complete",
        headers=kh,
        json={"outcome_notes": "Initial notes", "actual_duration_mins": 22},
    )
    corr = client.patch(
        f"/api/consultations/{c1['consultationId']}/correct",
        headers=kh,
        json={"outcome_notes": "Updated ECG findings", "reason": "Typo fix"},
    )
    assert corr.status_code == 200
    assert corr.json()["correctionCount"] == 1

    # Audit logs & Reports check
    logs = client.get("/api/audit-logs", headers=ah).json()
    assert len(logs) > 0
    perf = client.get("/api/reports/doctors/performance", headers=ah).json()
    assert perf[0]["completedConsultations"] >= 1


def test_leave_rejoin_and_manual_reorder(clinic_setup):
    client = clinic_setup["client"]
    rh = auth_headers(clinic_setup["recep_token"])
    kh = auth_headers(clinic_setup["kumar_token"])
    branch_a = clinic_setup["branch_a"]["branchId"]
    kumar_id = clinic_setup["dr_kumar"]["doctorId"]

    w1 = client.post(
        "/api/queue/walk-in",
        headers=rh,
        json={"patient_id": clinic_setup["p1"]["patientId"], "doctor_id": kumar_id, "branch_id": branch_a},
    ).json()
    w2 = client.post(
        "/api/queue/walk-in",
        headers=rh,
        json={"patient_id": clinic_setup["p2"]["patientId"], "doctor_id": kumar_id, "branch_id": branch_a},
    ).json()

    # P1 leaves queue temporarily
    lv = client.post(
        f"/api/queue/{w1['queueEntryId']}/leave",
        headers=rh,
        json={"reason": "Stepped out for lab test"},
    )
    assert lv.status_code == 200
    assert lv.json()["status"] == "LEFT_WITHOUT_CONSULTATION"

    # P1 rejoins once (allowed)
    rj = client.post(f"/api/queue/{w1['queueEntryId']}/rejoin", headers=rh)
    assert rj.status_code == 200
    assert rj.json()["rejoinCount"] == 1

    # Manual reorder by Doctor with audit reason moves w2 to position 1
    reordered = client.patch(
        f"/api/queue/{w2['queueEntryId']}/reorder",
        headers=kh,
        json={"new_position": 1, "reason": "Doctor clinical priority adjustment"},
    )
    assert reordered.status_code == 200
    assert reordered.json()[0]["queueEntryId"] == w2["queueEntryId"]
