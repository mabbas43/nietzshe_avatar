from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import EmailStr, Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# Local dev keeps one .env at the repo root; in Docker the vars come from the environment.
_ROOT_ENV = Path(__file__).resolve().parents[2] / ".env"

PROVIDERS = ("groq", "gemini", "openai")


def split_models(value: str) -> list[str]:
    """ "a:x, b:y" -> ["a:x", "b:y"], in the order they should be tried."""
    return [spec.strip() for spec in value.split(",") if spec.strip()]


class Settings(BaseSettings):
    # env_ignore_empty: blank keys in .env (e.g. NOTIFY_EMAIL=) fall back to the defaults.
    model_config = SettingsConfigDict(env_file=_ROOT_ENV, env_ignore_empty=True, extra="ignore")

    # LLM. Comma-separated "<provider>:<model>" lists, tried in order; providers without a key
    # are skipped. The defaults are all free. Groq quotas are per model, so chat and doc start
    # on different ones.
    groq_api_key: str = ""
    gemini_api_key: str = ""
    openai_api_key: str = ""
    llm_chat_model: str = "groq:openai/gpt-oss-120b,groq:openai/gpt-oss-20b,gemini:gemini-helium"
    llm_doc_model: str = "groq:qwen/qwen3.8-27b,groq:openai/gpt-oss-120b,gemini:gemini-helium"
    max_tokens_per_conversation: int = 60_000

    # Voice
    stt_provider: str = "deepgram"
    stt_api_key: str = ""
    tts_provider: str = "cartesia"
    tts_api_key: str = ""
    tts_voice_id: str = ""

    # DB
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/intake"

    # Email
    resend_api_key: str = ""
    notify_email: EmailStr | None = None
    from_email: EmailStr | None = None
    # Dev only: where emails are written when Resend isn't configured.
    outbox_dir: str = str(Path(__file__).resolve().parents[1] / "outbox")

    # App
    allowed_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000"]
    )
    env: Literal["dev", "test", "prod"] = "dev"
    # Mixed into the IP hash so stored hashes can't be reversed by hashing every IPv4 address.
    ip_hash_salt: str = ""
    # SPEC section 15: new conversations allowed per IP hash per hour.
    max_conversations_per_ip_per_hour: int = 3

    @field_validator("database_url")
    @classmethod
    def _async_driver(cls, value: str) -> str:
        """Hosts hand out libpq-style postgres:// URLs; make them work with asyncpg.

        asyncpg takes `ssl` rather than `sslmode` and has no `channel_binding`. Neon shows its
        pooled (PgBouncer) host by default; one instance with its own pool wants the direct one,
        because transaction pooling breaks migrations and prepared statements.
        """
        for prefix in ("postgres://", "postgresql://"):
            if value.startswith(prefix):
                value = "postgresql+asyncpg://" + value[len(prefix) :]
        parts = urlsplit(value)
        query = {
            ("ssl" if k == "sslmode" else k): v
            for k, v in parse_qsl(parts.query)
            if k != "channel_binding"
        }
        netloc = parts.netloc
        if (parts.hostname or "").endswith(".neon.tech"):
            netloc = netloc.replace("-pooler.", ".", 1)
        return urlunsplit(parts._replace(netloc=netloc, query=urlencode(query)))

    def llm_api_key(self, provider: str) -> str:
        return {
            "groq": self.groq_api_key,
            "gemini": self.gemini_api_key,
            "openai": self.openai_api_key,
        }.get(provider, "")

    def production_problems(self) -> list[str]:
        """Settings that must be present in prod. Voice is optional (it's disabled if unset)."""
        problems = []
        for role, models in (
            ("LLM_CHAT_MODEL", self.llm_chat_model),
            ("LLM_DOC_MODEL", self.llm_doc_model),
        ):
            providers = [spec.partition(":")[0] for spec in split_models(models)]
            if unknown := [p for p in providers if p not in PROVIDERS]:
                problems.append(f"{role}={models} has unknown provider(s): {', '.join(unknown)}")
            elif not any(self.llm_api_key(p) for p in providers):
                keys = " or ".join(f"{p.upper()}_API_KEY" for p in dict.fromkeys(providers))
                problems.append(f"{role}={models} needs {keys}")
        if not (self.resend_api_key and self.notify_email and self.from_email):
            problems.append("RESEND_API_KEY, NOTIFY_EMAIL and FROM_EMAIL must all be set")
        if not self.ip_hash_salt:
            problems.append("IP_HASH_SALT must be set")
        if any("localhost" in origin for origin in self.allowed_origins):
            problems.append("ALLOWED_ORIGINS still points at localhost")
        return problems

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
