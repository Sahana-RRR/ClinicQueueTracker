"""Seed script creating realistic multispecialty multi-branch data for demos."""

from app.database import Base, SessionLocal, engine
from app.models.domain_models import User
from app.repositories.clinic_repositories import UserRepository
from app.schemas.api_schemas import (
    BranchCreate,
    DoctorCreate,
    DoctorScheduleCreate,
    RegisterRequest,
)
from app.services.auth_service import AuthService
from app.services.branch_patient_doctor_service import BranchService, DoctorService
from app.utils.security import hash_password


def run_seed() -> None:
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        user_repo = UserRepository(db)
        if user_repo.get_by_email("admin@clinic.com") is not None:
            print("Database already seeded.")
            return

        # 1. Create Admin user directly
        admin = User(
            name="Clinic Admin",
            email="admin@clinic.com",
            password_hash=hash_password("Admin@123"),
            role="ADMIN",
            is_active=True,
        )
        user_repo.create(admin)
        db.commit()

        # 2. Create 2 Multispecialty Hospital Branches
        b_svc = BranchService(db)
        b_main = b_svc.create_branch(
            BranchCreate(
                branch_code="BLR-MAIN",
                branch_name="Main Multispecialty Hospital",
                address="100 MG Road, Bengaluru",
            )
        )
        b_east = b_svc.create_branch(
            BranchCreate(
                branch_code="BLR-EAST",
                branch_name="East Wing Multispecialty Branch",
                address="45 Whitefield Main Rd, Bengaluru",
            )
        )

        # 3. Create Receptionist
        auth_svc = AuthService(db)
        auth_svc.register(
            RegisterRequest(
                name="Priya Receptionist",
                email="reception@clinic.com",
                password="Recep@123",
                role="RECEPTIONIST",
                home_branch_id=b_main["branchId"],
            ),
            actor=admin,
        )

        # 4. Create Split-Shift Cardiologist (Morning Main Branch, Afternoon East Branch)
        doc_svc = DoctorService(db)
        dr_kumar = doc_svc.register_doctor(
            DoctorCreate(
                name="Dr. Kumar",
                email="kumar@clinic.com",
                password="Doctor@123",
                specialization="Cardiology",
                consultation_duration_mins=15,
                branch_id=b_main["branchId"],
                start_time="09:00",
                end_time="13:00",
            ),
            actor_id=admin.id,
        )
        day = 0
        while day <= 5:
            doc_svc.add_schedule(
                dr_kumar["doctorId"],
                DoctorScheduleCreate(
                    branch_id=b_east["branchId"],
                    day_of_week=day,
                    start_time="14:00",
                    end_time="18:00",
                ),
                actor_id=admin.id,
            )
            day = day + 1

        # 5. Create Second Cardiologist at East Branch & Dermatologist at Main Branch
        doc_svc.register_doctor(
            DoctorCreate(
                name="Dr. Meera Nair",
                email="meera@clinic.com",
                password="Doctor@123",
                specialization="Cardiology",
                consultation_duration_mins=20,
                branch_id=b_east["branchId"],
                start_time="09:00",
                end_time="13:00",
            ),
            actor_id=admin.id,
        )
        doc_svc.register_doctor(
            DoctorCreate(
                name="Dr. Arjun Rao",
                email="arjun@clinic.com",
                password="Doctor@123",
                specialization="Dermatology",
                consultation_duration_mins=15,
                branch_id=b_main["branchId"],
                start_time="09:00",
                end_time="17:00",
            ),
            actor_id=admin.id,
        )

        # 6. Create Sample Patients
        auth_svc.register(
            RegisterRequest(
                name="Meenakshi Iyer",
                email="meenakshi@patient.com",
                password="Patient@123",
                role="PATIENT",
                phone="+919876543210",
                age=29,
                home_branch_id=b_main["branchId"],
            )
        )
        auth_svc.register(
            RegisterRequest(
                name="Rohan Verma",
                email="rohan@patient.com",
                password="Patient@123",
                role="PATIENT",
                phone="+919876500001",
                age=42,
                home_branch_id=b_east["branchId"],
            )
        )

        print("Seed completed:")
        print(f"  Main Branch ID: {b_main['branchId']}")
        print(f"  East Branch ID: {b_east['branchId']}")
        print("  Logins -> admin@clinic.com / Admin@123 | reception@clinic.com / Recep@123 | kumar@clinic.com / Doctor@123 | meenakshi@patient.com / Patient@123")
    finally:
        db.close()


if __name__ == "__main__":
    run_seed()
