import logging
import time
import traceback
import uuid
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path

from arq import create_pool
from arq.connections import RedisSettings
from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.api.chaos import router as chaos_router
from app.api.documents import router as documents_router
from app.api.incidents import router as incidents_router
from app.api.webhooks import router as webhooks_router
from app.config import settings
from app.database import async_session_maker, engine
from app.models import ServiceLog

request_id_ctx_var: ContextVar[str] = ContextVar("request_id", default="-")


class RequestIDFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_ctx_var.get()
        return True


logger = logging.getLogger("nightwatch")
logger.setLevel(logging.DEBUG if settings.DEBUG else logging.INFO)
logger.propagate = False
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(
        logging.Formatter(
            "%(asctime)s | %(levelname)s | request_id=%(request_id)s | %(name)s | %(message)s"
        )
    )
    _handler.addFilter(RequestIDFilter())
    logger.addHandler(_handler)


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
    app.state.arq_pool = await create_pool(RedisSettings.from_dsn(settings.REDIS_URL))
    logger.info("Application started, database and Redis connections verified")
    yield
    await app.state.arq_pool.aclose()
    await engine.dispose()
    logger.info("Database engine and Redis pool disposed")


WEB_DIR = Path(__file__).resolve().parent / "web"

app = FastAPI(
    title=settings.APP_NAME,
    debug=settings.DEBUG,
    lifespan=lifespan,
)
app.include_router(documents_router)
app.include_router(incidents_router)
app.include_router(webhooks_router)
if settings.ENABLE_CHAOS:
    app.include_router(chaos_router)

app.mount("/static", StaticFiles(directory=str(WEB_DIR), check_dir=False), name="static")


@app.middleware("http")
async def request_id_middleware(request: Request, call_next) -> Response:
    req_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    request.state.request_id = req_id
    token = request_id_ctx_var.set(req_id)
    start_time = time.perf_counter()

    try:
        response = await call_next(request)

        duration_ms = (time.perf_counter() - start_time)*1000
        response.headers["X-Request-ID"] = req_id
        response.headers["X-Process-Time-Ms"] = f"{duration_ms:.2f}"
        
        return response

    finally:
        request_id_ctx_var.reset(token)

@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    req_id = getattr(request.state, "request_id", None) or request_id_ctx_var.get()
    tb_text = traceback.format_exc()

    token = request_id_ctx_var.set(req_id)
    try:
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        try:
            async with async_session_maker() as session:
                log_entry = ServiceLog(
                    request_id=req_id,
                    service_name="nightwatch-api",
                    level="ERROR",
                    message=f"{type(exc).__name__}: {exc}",
                    metadata_json={
                        "method": request.method,
                        "path": request.url.path,
                        "traceback": tb_text,
                    },
                )
                session.add(log_entry)
                await session.commit()
        except Exception:
            logger.exception("Failed to persist error log to database")
    finally:
        request_id_ctx_var.reset(token)

    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error", "request_id": req_id},
        headers={"X-Request-ID": req_id},
    )


@app.get("/", include_in_schema=False)
async def console_index() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


@app.get("/api/v1/system/status")
async def system_status() -> dict[str, object]:
    return {
        "app_name": settings.APP_NAME,
        "chaos_enabled": settings.ENABLE_CHAOS,
        "telegram_configured": bool(settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_CHAT_ID),
        "gemini_configured": bool(settings.GEMINI_API_KEY),
        "gemini_model": settings.GEMINI_MODEL,
    }


@app.get("/health")
async def health_check() -> dict[str, str]:
    logger.info("Health check requested")
    return {"status": "ok", "service": settings.APP_NAME}

