"""FastAPI application entrypoint with Swagger/OpenAPI docs and centralized error handling."""

from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.database import Base, engine
from app.routers import (
    admin_report_router,
    appointment_followup_router,
    auth_router,
    branch_patient_doctor_router,
    queue_consultation_router,
)
from app.utils.exceptions import AppException


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    yield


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


STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_ui():
    return FileResponse(str(STATIC_DIR / "index.html"))


app.include_router(auth_router.router)
app.include_router(branch_patient_doctor_router.router)
app.include_router(appointment_followup_router.router)
app.include_router(queue_consultation_router.router)
app.include_router(admin_report_router.router)
