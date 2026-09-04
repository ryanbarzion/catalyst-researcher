import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from api.core.config import PROJECT_ROOT, settings
from api.core.database import init_db
from api.routers import catalysts, health, jobs, research, watchlist
from api.services import tickers

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

WEB_DIR = PROJECT_ROOT / "web"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    load_snapshot = getattr(tickers, "load_snapshot", None)
    if load_snapshot:
        load_snapshot()
    asyncio.create_task(asyncio.to_thread(tickers.ensure_loaded))
    logger.info("catalyst-researcher %s starting (model=%s, mock=%s)", settings.version, settings.model, settings.llm_mock)
    yield


app = FastAPI(title="Catalyst Researcher API", version=settings.version, lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

_OPEN_PATHS = ("/health", "/docs", "/openapi.json", "/redoc")


@app.middleware("http")
async def require_token(request: Request, call_next):
    """Optional single-user auth: when API_TOKEN is set, every API call needs X-API-Token."""
    if settings.api_token and request.method != "OPTIONS":
        path = request.url.path
        is_api = any(path.startswith(p) for p in ("/catalysts", "/watchlist", "/research", "/jobs"))
        if is_api and not path.startswith(_OPEN_PATHS) and request.headers.get("x-api-token") != settings.api_token:
            return JSONResponse({"detail": "API token required"}, status_code=401)
    return await call_next(request)


app.include_router(health.router)
app.include_router(jobs.router)
app.include_router(catalysts.router)
app.include_router(research.router)
app.include_router(watchlist.router)

if WEB_DIR.is_dir():
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")
