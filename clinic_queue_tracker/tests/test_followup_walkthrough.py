"""End-to-end tests for the complete Dec 1 -> Dec 16 Missed -> Dec 22 Follow-Up Walkthrough."""

from tests.conftest import auth_headers


def test_complete_follow_up_walkthrough_and_compliance(clinic_setup):
    client = clinic_setup["client"]
    p1h = auth_headers(clinic_setup["p1_token"])
    rh = auth_headers(clinic_setup["recep_token"])
    kh = auth_headers(clinic_setup["kumar_token"])
    ah = auth_headers(clinic_setup["admin_token"])

    p1_id = clinic_setup["p1"]["patientId"]
    kumar_id = clinic_setup["dr_kumar"]["doctorId"]
    branch_a = clinic_setup["branch_a"]["branchId"]

    # 1. First visit Dec 1: Book, Check-in, Start, Complete C-101
    a1 = client.post(
        "/api/appointments",
        headers=p1h,
        json={
            "patient_id": p1_id,
            "doctor_id": kumar_id,
            "branch_id": branch_a,
            "appointment_date": "2026-12-01",
            "appointment_time": "10:00",
        },
    ).json()
    ci1 = client.post(
        f"/api/appointments/{a1['appointmentId']}/check-in",
        headers=rh,
        json={"checkin_branch_id": branch_a, "arrival_timestamp": "2026-12-01T09:55:00"},
    )
    assert ci1.status_code == 200

    c1 = client.post(
        f"/api/doctors/{kumar_id}/consultations/start",
        headers=kh,
        json={"branch_id": branch_a},
    ).json()
    comp1 = client.post(
        f"/api/consultations/{c1['consultationId']}/complete",
        headers=kh,
        json={"outcome_notes": "Initial cardiac checkup; review BP in 15 days", "actual_duration_mins": 14},
    )
    assert comp1.status_code == 200

    # 2. Doctor recommends follow-up after 15 days (Dec 16) -> FU-01 (RECOMMENDED)
    fu1 = client.post(
        f"/api/consultations/{c1['consultationId']}/follow-up",
        headers=kh,
        json={"recommended_date": "2026-12-16", "notes": "15-day BP check"},
    )
    assert fu1.status_code == 201
    fu1_id = fu1.json()["followUpId"]
    assert fu1.json()["status"] == "RECOMMENDED"

    # 3. Dec 10: Patient books Dec 16 against FU-01 -> BOOKED
    b_fu1 = client.post(
        f"/api/follow-ups/{fu1_id}/book",
        headers=p1h,
        json={
            "branch_id": branch_a,
            "appointment_date": "2026-12-16",
            "appointment_time": "10:00",
        },
    )
    assert b_fu1.status_code == 201
    apt2_id = b_fu1.json()["appointmentId"]
    assert b_fu1.json()["bookingType"] == "FOLLOW_UP"
    assert b_fu1.json()["isOutsideRecommendedWindow"] is False

    # 4. Dec 16: Patient never arrives -> sweep past grace period marks NO_SHOW & FU-01 = MISSED
    sweep = client.post(
        "/api/admin/rules/no-show-sweep",
        headers=ah,
        json={"branch_id": branch_a, "reference_timestamp": "2026-12-16T10:20:00"},
    )
    assert sweep.status_code == 200
    assert apt2_id in sweep.json()["markedNoShowIds"]
    assert fu1_id in sweep.json()["markedMissedFollowUpIds"]

    # Idempotency check: second sweep marks 0
    sweep2 = client.post(
        "/api/admin/rules/no-show-sweep",
        headers=ah,
        json={"branch_id": branch_a, "reference_timestamp": "2026-12-16T10:25:00"},
    )
    assert sweep2.json()["markedNoShowCount"] == 0

    # 5. Dec 18: Patient contacts clinic to rebook missed follow-up for Dec 22 -> flagged late window
    b_fu2 = client.post(
        f"/api/follow-ups/{fu1_id}/book",
        headers=rh,
        json={
            "branch_id": branch_a,
            "appointment_date": "2026-12-22",
            "appointment_time": "10:30",
        },
    )
    assert b_fu2.status_code == 201
    apt3_id = b_fu2.json()["appointmentId"]
    assert b_fu2.json()["isOutsideRecommendedWindow"] is True

    # 6. Dec 22: Patient checks in and Dr. Kumar starts C-102 -> sees C-101 history & FU-01 context!
    ci3 = client.post(
        f"/api/appointments/{apt3_id}/check-in",
        headers=rh,
        json={"checkin_branch_id": branch_a, "arrival_timestamp": "2026-12-22T10:25:00"},
    )
    assert ci3.status_code == 200

    c2 = client.post(
        f"/api/doctors/{kumar_id}/consultations/start",
        headers=kh,
        json={"branch_id": branch_a},
    ).json()
    assert c2["linkedFollowUpContext"]["followUpId"] == fu1_id
    assert c2["linkedFollowUpContext"]["isOutsideRecommendedWindow"] is True
    assert len(c2["previousConsultations"]) == 1
    assert c2["previousConsultations"][0]["consultationId"] == c1["consultationId"]

    # 7. Complete C-102 -> FU-01 transitions to COMPLETED; create second 30-day follow-up FU-02
    client.post(
        f"/api/consultations/{c2['consultationId']}/complete",
        headers=kh,
        json={"outcome_notes": "BP stabilized", "actual_duration_mins": 15},
    )
    fu_list = client.get(f"/api/patients/{p1_id}/follow-ups", headers=p1h).json()
    assert fu_list[0]["status"] == "COMPLETED"

    fu2 = client.post(
        f"/api/consultations/{c2['consultationId']}/follow-up",
        headers=kh,
        json={"recommended_date": "2027-01-21", "notes": "30-day routine review"},
    )
    assert fu2.status_code == 201

    # Compliance report reflects 1 completed out of 2 total recommendations (50%)
    rep = client.get("/api/reports/follow-ups", headers=ah).json()
    assert rep["totalRecommendations"] == 2
    assert rep["completed"] == 1
    assert rep["complianceRatePercent"] == 50.0


def test_alternative_doctor_approval_and_not_required_closure(clinic_setup):
    client = clinic_setup["client"]
    p1h = auth_headers(clinic_setup["p1_token"])
    rh = auth_headers(clinic_setup["recep_token"])
    kh = auth_headers(clinic_setup["kumar_token"])

    p1_id = clinic_setup["p1"]["patientId"]
    kumar_id = clinic_setup["dr_kumar"]["doctorId"]
    meera_id = clinic_setup["dr_meera"]["doctorId"]
    branch_a = clinic_setup["branch_a"]["branchId"]
    branch_b = clinic_setup["branch_b"]["branchId"]

    a1 = client.post(
        "/api/appointments",
        headers=p1h,
        json={
            "patient_id": p1_id,
            "doctor_id": kumar_id,
            "branch_id": branch_a,
            "appointment_date": "2026-12-02",
            "appointment_time": "09:00",
        },
    ).json()
    client.post(
        f"/api/appointments/{a1['appointmentId']}/check-in",
        headers=rh,
        json={"checkin_branch_id": branch_a, "arrival_timestamp": "2026-12-02T08:55:00"},
    )
    c1 = client.post(
        f"/api/doctors/{kumar_id}/consultations/start",
        headers=kh,
        json={"branch_id": branch_a},
    ).json()
    client.post(
        f"/api/consultations/{c1['consultationId']}/complete",
        headers=kh,
        json={"outcome_notes": "Done"},
    )
    fu = client.post(
        f"/api/consultations/{c1['consultationId']}/follow-up",
        headers=kh,
        json={"recommended_date": "2026-12-17", "notes": "Optional check"},
    ).json()

    # Booking with different doctor (Dr. Meera at Branch B) without approval -> 409
    deny = client.post(
        f"/api/follow-ups/{fu['followUpId']}/book",
        headers=p1h,
        json={
            "branch_id": branch_b,
            "doctor_id": meera_id,
            "appointment_date": "2026-12-17",
            "appointment_time": "10:00",
            "patient_approved_alternative_doctor": False,
        },
    )
    assert deny.status_code == 409

    # With patient approval -> 201
    ok = client.post(
        f"/api/follow-ups/{fu['followUpId']}/book",
        headers=p1h,
        json={
            "branch_id": branch_b,
            "doctor_id": meera_id,
            "appointment_date": "2026-12-17",
            "appointment_time": "10:00",
            "patient_approved_alternative_doctor": True,
        },
    )
    assert ok.status_code == 201

    # Doctor marks another follow-up NOT_REQUIRED
    fu_close = client.post(
        f"/api/consultations/{c1['consultationId']}/follow-up",
        headers=kh,
        json={"recommended_date": "2026-12-20", "notes": "Test"},
    ).json()
    closed = client.patch(
        f"/api/follow-ups/{fu_close['followUpId']}/status",
        headers=kh,
        json={"status": "NOT_REQUIRED", "reason": "Patient recovered fully"},
    )
    assert closed.status_code == 200
    assert closed.json()["status"] == "NOT_REQUIRED"
