"""Process settings read from the environment once at import."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")


def _bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _read_version() -> str:
    env = os.getenv("APP_VERSION", "").strip()
    if env:
        return env
    render_commit = os.getenv("RENDER_GIT_COMMIT", "").strip()
    if render_commit:
        return render_commit[:7]
    version_file = PROJECT_ROOT / "VERSION"
    if version_file.exists():
        return version_file.read_text(encoding="utf-8").strip() or "dev"
    return "dev"


@dataclass(frozen=True)
class Settings:
    openai_api_key: str = field(default_factory=lambda: os.getenv("OPENAI_API_KEY", "").strip())
    model: str = field(default_factory=lambda: os.getenv("MODEL", "gpt-5").strip() or "gpt-5")
    fallback_model: str = field(default_factory=lambda: os.getenv("FALLBACK_MODEL", "gpt-4o").strip() or "gpt-4o")
    base_url: str = field(default_factory=lambda: os.getenv("BASE_URL", "https://api.openai.com/v1").strip())
    llm_mock: bool = field(default_factory=lambda: _bool("LLM_MOCK", False))
    llm_timeout_s: float = field(default_factory=lambda: float(os.getenv("LLM_TIMEOUT_S", "300")))
    reasoning_effort: str = field(default_factory=lambda: os.getenv("LLM_REASONING_EFFORT", "low").strip().lower())
    database_url: str = field(
        default_factory=lambda: os.getenv("DATABASE_URL", f"sqlite:///{PROJECT_ROOT / 'data' / 'catalyst.db'}").strip()
    )
    cors_origins: list[str] = field(
        default_factory=lambda: [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()]
    )
    sec_user_agent: str = field(
        default_factory=lambda: os.getenv("SEC_USER_AGENT", "catalyst-researcher (contact: ryan@barzion.net)").strip()
    )
    api_token: str = field(default_factory=lambda: os.getenv("API_TOKEN", "").strip())
    max_jobs_per_day: int = field(default_factory=lambda: int(os.getenv("MAX_JOBS_PER_DAY", "120")))
    job_timeout_s: int = field(default_factory=lambda: int(os.getenv("JOB_TIMEOUT_S", "900")))
    job_ttl_s: int = field(default_factory=lambda: int(os.getenv("JOB_TTL_S", "7200")))
    version: str = field(default_factory=_read_version)
    on_render: bool = field(default_factory=lambda: bool(os.getenv("RENDER")))
    data_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "data")

    @property
    def llm_configured(self) -> bool:
        return self.llm_mock or bool(self.openai_api_key)


settings = Settings()
