from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import EmailStr, Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# Local dev keeps one .env at the repo root; in Docker the vars come from the environment.
_ROOT_ENV = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    # env_ignore_empty: blank keys in .env (e.g. NOTIFY_EMAIL=) fall back to the defaults.
    model_config = SettingsConfigDict(env_file=_ROOT_ENV, env_ignore_empty=True, extra="ignore")

    # LLM. Models are "<provider>:<model>", e.g. "deepseek:deepseek-chat" or "openai:gpt-4o".
    openai_api_key: str = ""
    deepseek_api_key: str = ""
    llm_chat_model: str = "deepseek:deepseek-chat"
    llm_doc_model: str = "deepseek:deepseek-chat"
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

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
