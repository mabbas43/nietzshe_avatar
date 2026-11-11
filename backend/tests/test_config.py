import pytest

from app.config import Settings


@pytest.mark.parametrize(
    "url",
    [
        "postgres://u:p@host:5432/db",
        "postgresql://u:p@host:5432/db",
        "postgresql+asyncpg://u:p@host:5432/db",
    ],
)
def test_database_url_gets_the_async_driver(url: str) -> None:
    assert Settings(database_url=url).database_url == "postgresql+asyncpg://u:p@host:5432/db"


def test_production_problems_lists_what_is_missing() -> None:
    settings = Settings(
        deepseek_api_key="",
        llm_chat_model="deepseek:deepseek-chat",
        llm_doc_model="openai:gpt-4o",
        openai_api_key="sk-x",
        resend_api_key="",
        ip_hash_salt="",
        allowed_origins="http://localhost:3000",
    )
    problems = " | ".join(settings.production_problems())
    assert "DEEPSEEK_API_KEY" in problems
    assert "OPENAI_API_KEY" not in problems
    assert "RESEND_API_KEY" in problems
    assert "IP_HASH_SALT" in problems
    assert "localhost" in problems


def test_complete_production_settings_pass() -> None:
    settings = Settings(
        deepseek_api_key="k",
        llm_chat_model="deepseek:deepseek-chat",
        llm_doc_model="deepseek:deepseek-chat",
        resend_api_key="re_x",
        notify_email="me@example.com",
        from_email="bot@example.com",
        ip_hash_salt="salt",
        allowed_origins="https://example.com,https://www.example.com",
    )
    assert settings.production_problems() == []
