from __future__ import annotations

from contextlib import asynccontextmanager
import logging
import re

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .auth import CurrentUser
from .catalog import router as catalog_router
from .db import DatabaseError
from .educator import router as educator_router
from .realtime import RealtimeEngine
from .realtime_routes import router as realtime_router


@asynccontextmanager
async def lifespan(application: FastAPI):
    # Start the HTTP service even before the database schema is installed.
    # Routes that need Supabase report dependency errors until migrations run.
    engine = RealtimeEngine()
    application.state.realtime = engine
    await engine.start_background()
    try:
        yield
    finally:
        await engine.shutdown()


app = FastAPI(title="VERA API", docs_url=None, redoc_url=None, lifespan=lifespan)
logger = logging.getLogger("vera.api")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
)


@app.middleware("http")
async def private_api_headers(request: Request, call_next):
    response = await call_next(request)
    path = request.url.path
    sensitive = (
        path == "/api/auth/me"
        or path.startswith(("/api/classes", "/api/modules", "/api/students", "/api/conversations", "/api/realtime/"))
        or re.fullmatch(r"/api/assignments/[0-9]+/(context|instructions|conversations)", path) is not None
    )
    if sensitive:
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(HTTPException)
async def http_error(_: Request, exc: HTTPException):
    headers = {"Cache-Control": "no-store"}
    if exc.status_code == 401:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(status_code=exc.status_code, content={"error": str(exc.detail)}, headers=headers)


@app.exception_handler(RequestValidationError)
async def invalid_request(_: Request, exc: RequestValidationError):
    return JSONResponse(status_code=400, content={"error": "Invalid request"})


@app.exception_handler(DatabaseError)
async def database_error(_: Request, exc: DatabaseError):
    if exc.code == "PGRST205":
        return JSONResponse(status_code=503, content={
            "error": "Supabase database schema is not initialized. Apply the project migrations."
        })
    return JSONResponse(status_code=503, content={"error": "Unable to complete the request. Please try again."})


@app.exception_handler(Exception)
async def unexpected_error(_: Request, exc: Exception):
    # Avoid returning upstream bodies, credentials, or sensitive patient data.
    logger.error("Unhandled request failure (%s)", type(exc).__name__)
    return JSONResponse(status_code=500, content={"error": "Unable to complete the request. Please try again."})


@app.get("/api/health")
async def health():
    return {"status": "ok"}


@app.get("/api/auth/me")
async def who_am_i(user: CurrentUser):
    return {"id": user.id, "role": user.role}


app.include_router(catalog_router)
app.include_router(educator_router)
app.include_router(realtime_router)
