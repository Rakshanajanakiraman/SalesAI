import logging
import threading
import time
from contextlib import asynccontextmanager
from typing import Optional
from fastapi import FastAPI, Request, status, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal, get_db
from app.core.security import get_password_hash
from app.api.router import api_router
from app.db_init import init_db
from app.models.sale import Sale
from app.models.user import User
from app.models.workspace import Workspace
from app.services.sample_generator import seed_sample_dataset

logger = logging.getLogger(__name__)

DEMO_USERS = [
    ("owner@marketmind.ai", "Rajesh Sharma", "business_owner", "+91 9845012345"),
    ("manager@marketmind.ai", "Suresh Iyer", "store_manager", "+91 9845023456"),
    ("sales@marketmind.ai", "Priya Nair", "sales_executive", "+91 9845034567"),
    ("admin@marketmind.ai", "Antigravity Admin", "system_admin", "+91 9845045678"),
]


def _seed_sample_data_in_background(workspace_id: str) -> None:
    db = SessionLocal()
    try:
        seed_sample_dataset(db, workspace_id=workspace_id, force_reset=False)
    except Exception as exc:
        logger.exception("Background sample dataset seeding failed: %s", exc)
    finally:
        db.close()


def _ensure_demo_workspace_and_users(db: Session) -> Optional[str]:
    """Create the default demo workspace and demo accounts if no users exist yet."""
    if db.query(User).first() is not None:
        return None

    workspace = db.query(Workspace).filter(Workspace.name == "MarketMind Retail India").first()
    if not workspace:
        workspace = Workspace(
            name="MarketMind Retail India",
            business_type="Supermarket & Electronics Retail",
            city="Bengaluru",
            state="Karnataka",
            currency="INR",
        )
        db.add(workspace)
        db.flush()

    demo_hash = get_password_hash("Password@123")
    for email, full_name, role_name, phone in DEMO_USERS:
        if not db.query(User).filter(User.email == email).first():
            db.add(
                User(
                    workspace_id=workspace.id,
                    email=email,
                    full_name=full_name,
                    role_name=role_name,
                    phone=phone,
                    hashed_password=demo_hash,
                    is_active=True,
                    onboarding_completed=True,
                )
            )
    db.commit()
    return workspace.id


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Ensure tables, default roles, and demo users exist on fresh deployments."""
    try:
        init_db()
        db = SessionLocal()
        try:
            workspace_id = _ensure_demo_workspace_and_users(db)
            if workspace_id and db.query(Sale).filter(Sale.workspace_id == workspace_id).count() == 0:
                threading.Thread(
                    target=_seed_sample_data_in_background,
                    args=(workspace_id,),
                    daemon=True,
                ).start()
        finally:
            db.close()
    except Exception as exc:
        logger.exception("Database startup initialization failed: %s", exc)
    yield


app = FastAPI(
    title=settings.PROJECT_NAME,
    description="MarketMind AI - Small Business Sales Intelligence Platform API",
    version="1.0.0",
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
    docs_url=f"{settings.API_V1_STR}/docs",
    redoc_url=f"{settings.API_V1_STR}/redoc",
    lifespan=lifespan,
)

# CORS Middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.BACKEND_CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Include API Router
app.include_router(api_router, prefix=settings.API_V1_STR)

@app.middleware("http")
async def add_process_time_header(request: Request, call_next):
    start_time = time.time()
    response = await call_next(request)
    process_time = time.time() - start_time
    response.headers["X-Process-Time"] = f"{process_time:.4f}s"
    return response

@app.get("/")
def root():
    return {
        "platform": settings.PROJECT_NAME,
        "status": "online",
        "documentation": f"{settings.API_V1_STR}/docs",
        "version": "1.0.0"
    }

@app.get(f"{settings.API_V1_STR}/health", tags=["Health"])
def health_check(db: Session = Depends(get_db)):
    try:
        # Check actual database connectivity
        result = db.execute(text("SELECT 1")).scalar()
        db_status = "healthy" if result == 1 else "unhealthy"
    except Exception as e:
        db_status = f"error: {str(e)}"

    return {
        "status": "ok" if db_status == "healthy" else "degraded",
        "database": db_status,
        "environment": settings.ENVIRONMENT,
        "timestamp": time.time()
    }
