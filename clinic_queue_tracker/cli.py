"""Interactive Console CLI Runner sharing the same service layer as the REST API."""

import sys

from pydantic import ValidationError

from app.database import Base, SessionLocal, engine
from app.models.domain_models import User
from app.repositories.clinic_repositories import (
    AppointmentRepository,
    DoctorRepository,
    PatientRepository,
)
from app.schemas.api_schemas import (
    AppointmentCreate,
    CheckInRequest,
    ConsultationCompleteRequest,
    ConsultationDelayRequest,
    EmergencyQueueRequest,
    LoginRequest,
    RegisterRequest,
    WalkInRequest,
)
from app.services.appointment_service import AppointmentService
from app.services.auth_service import AuthService
from app.services.branch_patient_doctor_service import BranchService, DoctorService, PatientService
from app.services.consultation_service import ConsultationService
from app.services.notification_service import CompositeNotificationService, ConsoleNotificationService
from app.services.queue_service import QueueManagementService
from app.services.report_service import ReportService
from app.utils.custom_algorithms import custom_trim
from app.utils.exceptions import AppException


def get_notifier(db):
    return CompositeNotificationService(db, [ConsoleNotificationService(db)])


def prompt_input(label: str) -> str:
    return custom_trim(input(label))


def print_validation_errors(prefix: str, exc: ValidationError) -> None:
    errs = exc.errors()
    print(f"[{prefix}] Please fix the following:")
    idx = 0
    while idx < len(errs):
        err = errs[idx]
        loc = err.get("loc", ())
        field = str(loc[0]) if len(loc) > 0 else "input"
        msg = err.get("msg", "Invalid value")
        print(f"  - {field}: {msg}")
        idx = idx + 1


def run_admin_menu(db, user: User) -> None:
    while True:
        print("\n--- ADMIN DASHBOARD ---")
        print("1. List Branches")
        print("2. List Doctors")
        print("3. Follow-Up Compliance Report")
        print("4. Daily Clinic Report")
        print("5. Doctor Performance Summary")
        print("0. Logout")
        choice = prompt_input("Select option: ")
        try:
            if choice == "1":
                branches = BranchService(db).list_branches()
                idx = 0
                while idx < len(branches):
                    b = branches[idx]
                    print(f"- {b.branch_code}: {b.branch_name} (ID: {b.id})")
                    idx = idx + 1
            elif choice == "2":
                docs = DoctorService(db).list_doctors()
                idx = 0
                while idx < len(docs):
                    d = docs[idx]
                    print(f"- {d.full_name} [{d.specialization}] Status={d.availability_status} ID={d.id}")
                    idx = idx + 1
            elif choice == "3":
                print(ReportService(db).get_follow_up_compliance_report())
            elif choice == "4":
                dt = prompt_input("Enter date (YYYY-MM-DD): ")
                print(ReportService(db).get_daily_report(dt))
            elif choice == "5":
                print(ReportService(db).get_doctor_performance())
            elif choice == "0":
                return
        except AppException as exc:
            print(f"[ERROR {exc.error_code}] {exc.message}")


def run_doctor_menu(db, user: User) -> None:
    doc = DoctorRepository(db).get_by_user_id(user.id)
    if doc is None:
        print("No doctor profile linked to this account.")
        return
    notifier = get_notifier(db)
    while True:
        print(f"\n--- DOCTOR DASHBOARD ({doc.full_name}) ---")
        print("1. View Active Queue")
        print("2. Start Next Consultation")
        print("3. Record Delay on Active Consultation")
        print("4. Complete Active Consultation")
        print("0. Logout")
        choice = prompt_input("Select option: ")
        try:
            if choice == "1":
                branch_id = prompt_input("Branch ID: ")
                q = QueueManagementService(db, notifier).get_doctor_queue(branch_id, doc.id)
                print(q)
            elif choice == "2":
                branch_id = prompt_input("Branch ID: ")
                res = ConsultationService(db, notifier).start_next_consultation(doc.id, branch_id, user)
                print("Started consultation:", res)
            elif choice == "3":
                cid = prompt_input("Consultation ID: ")
                mins = int(prompt_input("Extra delay mins: "))
                res = ConsultationService(db, notifier).record_delay(
                    cid, ConsultationDelayRequest(extra_delay_mins=mins), user
                )
                print("Delay recorded:", res)
            elif choice == "4":
                cid = prompt_input("Consultation ID: ")
                notes = prompt_input("Outcome notes: ")
                res = ConsultationService(db, notifier).complete_consultation(
                    cid, ConsultationCompleteRequest(outcome_notes=notes), user
                )
                print("Completed:", res)
            elif choice == "0":
                return
        except (AppException, ValueError) as exc:
            print(f"[ERROR] {exc}")


def run_receptionist_menu(db, user: User) -> None:
    notifier = get_notifier(db)
    while True:
        print("\n--- RECEPTIONIST DASHBOARD ---")
        print("1. Search Patient")
        print("2. Book Appointment")
        print("3. Check-In Appointment")
        print("4. Register Walk-In")
        print("5. Register Emergency")
        print("0. Logout")
        choice = prompt_input("Select option: ")
        try:
            if choice == "1":
                q = prompt_input("Name/Phone/Email: ")
                pts = PatientService(db).search_patients(q)
                idx = 0
                while idx < len(pts):
                    print(f"- {pts[idx].full_name} ({pts[idx].phone}) ID={pts[idx].id}")
                    idx = idx + 1
            elif choice == "2":
                pid = prompt_input("Patient ID: ")
                did = prompt_input("Doctor ID: ")
                bid = prompt_input("Branch ID: ")
                dt = prompt_input("Date (YYYY-MM-DD): ")
                tm = prompt_input("Time (HH:MM): ")
                appt = AppointmentService(db, notifier).book_appointment(
                    AppointmentCreate(
                        patient_id=pid,
                        doctor_id=did,
                        branch_id=bid,
                        appointment_date=dt,
                        appointment_time=tm,
                    ),
                    user,
                )
                print("Booked:", appt.id, appt.appointment_code)
            elif choice == "3":
                aid = prompt_input("Appointment ID: ")
                bid = prompt_input("Check-In Branch ID: ")
                print(AppointmentService(db, notifier).check_in(aid, CheckInRequest(checkin_branch_id=bid), user))
            elif choice == "4":
                pid = prompt_input("Patient ID: ")
                did = prompt_input("Doctor ID: ")
                bid = prompt_input("Branch ID: ")
                print(
                    QueueManagementService(db, notifier).register_walk_in(
                        WalkInRequest(patient_id=pid, doctor_id=did, branch_id=bid), user
                    )
                )
            elif choice == "5":
                pid = prompt_input("Patient ID: ")
                did = prompt_input("Doctor ID: ")
                bid = prompt_input("Branch ID: ")
                conf = prompt_input("Confirming Clinical Staff User ID: ")
                print(
                    QueueManagementService(db, notifier).register_emergency(
                        EmergencyQueueRequest(
                            patient_id=pid,
                            doctor_id=did,
                            branch_id=bid,
                            confirmed_by_staff_id=conf,
                        ),
                        user,
                    )
                )
            elif choice == "0":
                return
        except AppException as exc:
            print(f"[ERROR {exc.error_code}] {exc.message}")


def run_patient_menu(db, user: User) -> None:
    patient = PatientRepository(db).get_by_user_id(user.id)
    if patient is None:
        print("No patient profile linked.")
        return
    notifier = get_notifier(db)
    while True:
        print(f"\n--- PATIENT DASHBOARD ({patient.full_name}) ---")
        print("1. View Available Doctors")
        print("2. View My Appointments & History")
        print("3. View My Follow-Ups")
        print("4. Track Queue Position for Appointment")
        print("0. Logout")
        choice = prompt_input("Select option: ")
        try:
            if choice == "1":
                docs = DoctorService(db).list_doctors()
                idx = 0
                while idx < len(docs):
                    print(f"- {docs[idx].full_name} ({docs[idx].specialization}) ID={docs[idx].id}")
                    idx = idx + 1
            elif choice == "2":
                print(PatientService(db).get_history(patient.id))
            elif choice == "3":
                fus = AppointmentRepository(db)
                _ = fus
                from app.services.follow_up_service import FollowUpService

                rows = FollowUpService(db, notifier).list_patient_follow_ups(patient.id)
                idx = 0
                while idx < len(rows):
                    print(f"- FU {rows[idx].id}: {rows[idx].status} (Rec Date: {rows[idx].recommended_date})")
                    idx = idx + 1
            elif choice == "4":
                aid = prompt_input("Appointment ID: ")
                print(QueueManagementService(db, notifier).get_appointment_queue_status(aid))
            elif choice == "0":
                return
        except AppException as exc:
            print(f"[ERROR {exc.error_code}] {exc.message}")


def main() -> None:
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        while True:
            print("\n=== DOCTOR APPOINTMENT & CLINIC QUEUE TRACKER ===")
            print("1. Login")
            print("2. Sign Up (Patient)")
            print("3. Exit")
            choice = prompt_input("Enter choice: ")
            if choice == "1":
                email = prompt_input("Email: ")
                pw = prompt_input("Password: ")
                try:
                    auth = AuthService(db).login(LoginRequest(email=email, password=pw))
                    from app.repositories.clinic_repositories import UserRepository

                    user = UserRepository(db).get_by_id(auth["userId"])
                    if user is None:
                        continue
                    if user.role == "ADMIN":
                        run_admin_menu(db, user)
                    elif user.role == "DOCTOR":
                        run_doctor_menu(db, user)
                    elif user.role == "RECEPTIONIST":
                        run_receptionist_menu(db, user)
                    else:
                        run_patient_menu(db, user)
                except ValidationError as exc:
                    print_validation_errors("LOGIN FAILED", exc)
                except AppException as exc:
                    print(f"[LOGIN FAILED] {exc.message}")
            elif choice == "2":
                name = prompt_input("Full Name: ")
                email = prompt_input("Email: ")
                pw = prompt_input("Password (min 6 chars): ")
                phone = prompt_input("Phone (10 digits, e.g. 9876543210 or +919876543210): ")
                age_raw = prompt_input("Age: ")
                try:
                    age = int(age_raw)
                    res = AuthService(db).register(
                        RegisterRequest(name=name, email=email, password=pw, phone=phone, age=age)
                    )
                    print("Registered:", res)
                except ValidationError as exc:
                    print_validation_errors("SIGN UP FAILED", exc)
                except ValueError:
                    print("[SIGN UP FAILED] Age must be a valid number.")
                except AppException as exc:
                    print(f"[SIGN UP FAILED] {exc.message}")
            elif choice == "3":
                print("Goodbye!")
                sys.exit(0)
    finally:
        db.close()


if __name__ == "__main__":
    main()
