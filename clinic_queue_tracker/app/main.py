"""FastAPI application entrypoint with Swagger/OpenAPI docs and centralized error handling."""

import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.config import settings
from app.database import Base, SessionLocal, engine
from app.dependencies import get_notification_service
from app.routers import (
    admin_report_router,
    appointment_followup_router,
    auth_router,
    branch_patient_doctor_router,
    queue_consultation_router,
)
from app.services.rule_engine import RuleEngineService
from app.utils.exceptions import AppException


def _run_scheduled_no_show_sweep() -> None:
    db = SessionLocal()
    try:
        notifier = get_notification_service(db)
        RuleEngineService(db, notifier).run_no_show_sweep(actor_id=None, actor_role="ADMIN")
    except Exception as exc:
        print(f"[AUTO_NO_SHOW_SWEEP ERROR] {exc}")
    finally:
        db.close()


async def _background_no_show_loop(interval_seconds: int) -> None:
    while True:
        await asyncio.to_thread(_run_scheduled_no_show_sweep)
        await asyncio.sleep(interval_seconds)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    sweep_task = None
    if settings.auto_no_show_sweep_seconds > 0:
        sweep_task = asyncio.create_task(
            _background_no_show_loop(settings.auto_no_show_sweep_seconds)
        )
    try:
        yield
    finally:
        if sweep_task is not None:
            sweep_task.cancel()
            with suppress(asyncio.CancelledError):
                await sweep_task


app = FastAPI(
    title="Doctor Appointment & Clinic Queue Tracker",
    description=(
        "Backend-driven multispecialty, multi-branch clinic scheduling, follow-up lifecycle, "
        "priority queue management, and dynamic waiting-time tracking system."
    ),
    version="1.0.0",
    lifespan=lifespan,
)


@app.exception_handler(AppException)
async def handle_app_exception(_request: Request, exc: AppException) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "errorCode": exc.error_code,
            "message": exc.message,
            "details": exc.details,
        },
    )


@app.get("/health", tags=["Health"])
def health_check():
    return {"status": "UP", "service": "Doctor Appointment & Clinic Queue Tracker"}


@app.middleware("http")
async def disable_static_cache(request: Request, call_next):
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response


STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_ui():
    return FileResponse(
        str(STATIC_DIR / "index.html"),
        headers={"Cache-Control": "no-store"},
    )


app.include_router(auth_router.router)
app.include_router(branch_patient_doctor_router.router)
app.include_router(appointment_followup_router.router)
app.include_router(queue_consultation_router.router)
app.include_router(admin_report_router.router)
