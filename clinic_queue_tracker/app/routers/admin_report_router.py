"""Endpoints for Notifications, Rule Engine Sweeps, Reporting, and Audit Logs."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user, get_notification_service, require_roles
from app.interfaces.notification_interface import INotificationService
from app.models.domain_models import User
from app.repositories.clinic_repositories import NotificationRepository, PatientRepository
from app.schemas.api_schemas import NoShowSweepRequest
from app.services.audit_service import AuditLogService
from app.services.report_service import ReportService
from app.services.rule_engine import RuleEngineService
from app.utils.constants import ADMIN_ONLY_LIST, ADMIN_RECEPTIONIST_LIST, STAFF_LIST
from app.utils.exceptions import NotFoundError

router = APIRouter(prefix="/api", tags=["Rules, Notifications, Reports & Audit"])


@router.get("/notifications/me")
def get_my_notifications(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    patient = PatientRepository(db).get_by_user_id(user.id)
    pid = patient.id if patient is not None else None
    rows = NotificationRepository(db).list_for_user(user.id, patient_id=pid)
    out: list[dict] = []
    idx = 0
    while idx < len(rows):
        n = rows[idx]
        out.append(
            {
                "notificationId": n.id,
                "type": n.notification_type,
                "channel": n.channel,
                "message": n.message,
                "deliveryStatus": n.delivery_status,
                "createdAt": n.created_at.isoformat(),
            }
        )
        idx = idx + 1
    return out


@router.delete("/notifications/me/{notification_id}")
def delete_my_notification(
    notification_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    patient = PatientRepository(db).get_by_user_id(user.id)
    pid = patient.id if patient is not None else None
    deleted = NotificationRepository(db).delete_for_user(notification_id, user.id, patient_id=pid)
    if not deleted:
        raise NotFoundError("Notification not found", "NOTIFICATION_NOT_FOUND")
    db.commit()
    return {"notificationId": notification_id, "deleted": True}


@router.delete("/notifications/me")
def clear_my_notifications(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    patient = PatientRepository(db).get_by_user_id(user.id)
    pid = patient.id if patient is not None else None
    count = NotificationRepository(db).clear_for_user(user.id, patient_id=pid)
    db.commit()
    return {"deletedCount": count}


@router.post("/admin/rules/no-show-sweep")
def run_no_show_sweep(
    req: NoShowSweepRequest,
    db: Session = Depends(get_db),
    staff: User = Depends(require_roles(ADMIN_RECEPTIONIST_LIST)),
    notifier: INotificationService = Depends(get_notification_service),
):
    return RuleEngineService(db, notifier).run_no_show_sweep(
        actor_id=staff.id,
        branch_id=req.branch_id,
        reference_timestamp=req.reference_timestamp,
        actor_role=staff.role,
    )


@router.post("/admin/rules/detect-delays")
def run_delay_detection(
    db: Session = Depends(get_db),
    staff: User = Depends(require_roles(STAFF_LIST)),
    notifier: INotificationService = Depends(get_notification_service),
):
    return RuleEngineService(db, notifier).detect_overtime_consultations(actor_id=staff.id)


@router.get("/reports/daily")
def get_daily_report(
    date: str = Query(),
    branch_id: str | None = Query(default=None, alias="branchId"),
    db: Session = Depends(get_db),
    _staff: User = Depends(require_roles(STAFF_LIST)),
):
    return ReportService(db).get_daily_report(date, branch_id=branch_id)


@router.get("/reports/doctors/performance")
def get_doctor_performance(
    db: Session = Depends(get_db),
    _staff: User = Depends(require_roles(ADMIN_ONLY_LIST)),
):
    return ReportService(db).get_doctor_performance()


@router.get("/reports/follow-ups")
def get_follow_up_compliance_report(
    from_date: str | None = Query(default=None, alias="from"),
    to_date: str | None = Query(default=None, alias="to"),
    db: Session = Depends(get_db),
    _staff: User = Depends(require_roles(STAFF_LIST)),
):
    return ReportService(db).get_follow_up_compliance_report(
        from_date=from_date, to_date=to_date
    )


@router.get("/audit-logs")
def get_audit_logs(
    entity_type: str | None = Query(default=None, alias="entityType"),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _admin: User = Depends(require_roles(ADMIN_ONLY_LIST)),
):
    return AuditLogService(db).list_recent_enriched(entity_type=entity_type, limit=limit)
