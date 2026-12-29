"""Reporting and analytics service using explicit accumulators (no sum/min/max/statistics)."""

from sqlalchemy.orm import Session

from app.repositories.clinic_repositories import (
    AppointmentRepository,
    ConsultationRepository,
    DoctorRepository,
    FollowUpRepository,
    QueueRepository,
)
from app.utils.custom_algorithms import custom_mean


class ReportService:
    def __init__(self, db: Session) -> None:
        self.appt_repo = AppointmentRepository(db)
        self.cons_repo = ConsultationRepository(db)
        self.doc_repo = DoctorRepository(db)
        self.fu_repo = FollowUpRepository(db)
        self.queue_repo = QueueRepository(db)

    def get_daily_report(self, target_date: str, branch_id: str | None = None) -> dict:
        appts = self.appt_repo.list_by_date(target_date, branch_id=branch_id)
        total = len(appts)
        completed = 0
        cancelled = 0
        no_shows = 0
        emergencies = 0
        walk_ins = 0
        transferred = 0

        waits: list[int | float] = []
        idx = 0
        while idx < len(appts):
            a = appts[idx]
            if a.status == "COMPLETED":
                completed = completed + 1
            elif a.status == "CANCELLED":
                cancelled = cancelled + 1
            elif a.status == "NO_SHOW":
                no_shows = no_shows + 1
            elif a.status == "TRANSFERRED_OUT":
                transferred = transferred + 1
            if a.booking_type == "EMERGENCY":
                emergencies = emergencies + 1
            elif a.booking_type == "WALK_IN":
                walk_ins = walk_ins + 1
            q_entry = self.queue_repo.get_by_appointment(a.id)
            if q_entry is not None:
                cons_for_appt = self.cons_repo.get_by_appointment(a.id)
                if cons_for_appt is not None:
                    actual_wait = (cons_for_appt.started_at - q_entry.arrival_time).total_seconds() / 60.0
                    waits.append(actual_wait if actual_wait >= 0 else 0.0)
                else:
                    waits.append(q_entry.estimated_wait_mins)
            idx = idx + 1

        all_cons = self.cons_repo.list_all()
        durations: list[int | float] = []
        delays: list[int | float] = []
        c_idx = 0
        while c_idx < len(all_cons):
            c = all_cons[c_idx]
            if c.started_at.strftime("%Y-%m-%d") == target_date and (
                branch_id is None or c.branch_id == branch_id
            ):
                if c.actual_duration_mins is not None:
                    durations.append(c.actual_duration_mins)
                delays.append(c.delay_mins)
            c_idx = c_idx + 1

        return {
            "date": target_date,
            "branchId": branch_id,
            "totalAppointments": total,
            "completed": completed,
            "cancelled": cancelled,
            "noShows": no_shows,
            "transferredOut": transferred,
            "emergencies": emergencies,
            "walkIns": walk_ins,
            "avgConsultationDurationMins": round(custom_mean(durations), 2),
            "avgRecordedDelayMins": round(custom_mean(delays), 2),
            "avgWaitMins": round(custom_mean(waits), 2),
        }

    def get_doctor_performance(self) -> list[dict]:
        doctors = self.doc_repo.list_doctors(include_inactive=True)
        report: list[dict] = []
        d_idx = 0
        while d_idx < len(doctors):
            doc = doctors[d_idx]
            cons_list = self.cons_repo.list_by_doctor(doc.id)
            completed_count = 0
            delayed_count = 0
            durations: list[int | float] = []
            c_idx = 0
            while c_idx < len(cons_list):
                c = cons_list[c_idx]
                if c.status == "COMPLETED":
                    completed_count = completed_count + 1
                    if c.actual_duration_mins is not None:
                        durations.append(c.actual_duration_mins)
                if c.delay_mins > 0:
                    delayed_count = delayed_count + 1
                c_idx = c_idx + 1

            report.append(
                {
                    "doctorId": doc.id,
                    "doctorName": doc.full_name,
                    "specialization": doc.specialization,
                    "isActive": doc.is_active,
                    "completedConsultations": completed_count,
                    "delayedConsultations": delayed_count,
                    "avgActualDurationMins": round(custom_mean(durations), 2),
                }
            )
            d_idx = d_idx + 1
        return report

    def get_follow_up_compliance_report(
        self, from_date: str | None = None, to_date: str | None = None
    ) -> dict:
        all_fu = self.fu_repo.list_all()
        filtered_fu = []
        f_idx = 0
        while f_idx < len(all_fu):
            fu = all_fu[f_idx]
            if from_date is not None and fu.recommended_date < from_date:
                f_idx = f_idx + 1
                continue
            if to_date is not None and fu.recommended_date > to_date:
                f_idx = f_idx + 1
                continue
            filtered_fu.append(fu)
            f_idx = f_idx + 1

        total = len(filtered_fu)
        recommended = 0
        booked = 0
        completed = 0
        missed = 0
        not_required = 0

        idx = 0
        while idx < len(filtered_fu):
            st = filtered_fu[idx].status
            if st in ("RECOMMENDED", "PENDING"):
                recommended = recommended + 1
            elif st == "BOOKED":
                booked = booked + 1
            elif st == "COMPLETED":
                completed = completed + 1
            elif st == "MISSED":
                missed = missed + 1
            elif st == "NOT_REQUIRED":
                not_required = not_required + 1
            idx = idx + 1

        eligible_denominator = total - not_required
        compliance_pct = 0.0
        if eligible_denominator > 0:
            compliance_pct = round((float(completed) / float(eligible_denominator)) * 100.0, 2)

        return {
            "fromDate": from_date,
            "toDate": to_date,
            "totalRecommendations": total,
            "pendingOrRecommended": recommended,
            "booked": booked,
            "completed": completed,
            "missed": missed,
            "notRequired": not_required,
            "complianceRatePercent": compliance_pct,
        }
