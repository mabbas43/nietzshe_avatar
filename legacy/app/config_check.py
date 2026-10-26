"""Startup validation of settings.

Every credential in ``app/config.py`` defaults to an empty string, so without
this the first sign of a missing key is a 500 from whichever endpoint needed
it -- possibly days after deploy. This turns that into one loud report at boot.

Errors are fatal when ``ENVIRONMENT`` is production-like; elsewhere they are
logged so a developer can still boot with half the integrations unconfigured.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)

PRODUCTION_LIKE = {"production", "prod", "staging"}
DEVELOPMENT_LIKE = {"development", "dev", "test", "local"}


@dataclass(frozen=True)
class Problem:
    setting: str
    message: str
    fatal: bool = True

    def __str__(self) -> str:
        return f"{'ERROR' if self.fatal else 'WARN '} {self.setting}: {self.message}"


def check_settings(settings: Settings | None = None) -> list[Problem]:
    """Everything wrong with the current configuration, worst first."""
    settings = settings or get_settings()
    production = settings.environment.lower() in PRODUCTION_LIKE
    problems: list[Problem] = []

    def add(setting: str, message: str, fatal: bool = True) -> None:
        problems.append(Problem(setting, message, fatal))

    # --- signing -----------------------------------------------------------
    if not settings.session_token_secret:
        add("SESSION_TOKEN_SECRET",
            "not set -- POST /session/claim cannot issue tokens, and no voice "
            "call can be booked. Generate one with: openssl rand -hex 32")
    elif len(settings.session_token_secret) < 32:
        add("SESSION_TOKEN_SECRET", "shorter than 32 characters", fatal=production)

    # --- email -------------------------------------------------------------
    # A paying customer who comes back on another device gets in by clicking a
    # link we mail them. With the console sender that link is written to the
    # log instead, so in production the recovery path is simply broken.
    sender = (settings.email_sender or "console").strip().lower()
    if sender == "console":
        add("EMAIL_SENDER",
            "is 'console', so verification links are logged rather than sent. "
            "Nobody can recover a paid interview on a new device. Set "
            "EMAIL_SENDER=smtp with SMTP_HOST and EMAIL_FROM.",
            fatal=production)
    elif sender == "smtp":
        missing = [
            name for name, value in (
                ("SMTP_HOST", settings.smtp_host),
                ("EMAIL_FROM", settings.email_from),
            ) if not value
        ]
        if missing:
            add("EMAIL_SENDER", f"is 'smtp' but {', '.join(missing)} not set")
    else:
        add("EMAIL_SENDER", f"unknown sender {sender!r}; expected 'console' or 'smtp'")

    # --- pack delivery -----------------------------------------------------
    # The pack is the deliverable. Written and never sent, it exists only as
    # rows in Postgres behind an endpoint nobody has been told to open, and the
    # first sign of it is an operator wondering why an interview went quiet.
    if settings.pack_email_enabled and not settings.operator_email:
        add("OPERATOR_EMAIL",
            "not set while PACK_EMAIL_ENABLED is on, so every finished pack is "
            "written and then goes nowhere. Set it to the address that should "
            "receive them, or set PACK_EMAIL_ENABLED=false to say the operator "
            "queue is the only channel on purpose.",
            fatal=production)
    elif not settings.pack_email_enabled:
        add("PACK_EMAIL_ENABLED",
            "is off -- finished packs are stored but never mailed. They are "
            "only reachable through /operator.",
            fatal=False)

    # --- the lead's own note ----------------------------------------------
    # The only mail that reaches a third party without a human reading it
    # first, so every check here is about not surprising someone.
    if settings.client_email_enabled:
        if sender == "console":
            add("CLIENT_EMAIL_ENABLED",
                "is on while EMAIL_SENDER is 'console', so the note to the lead "
                "is only logged. Leads hear nothing after their call.",
                fatal=production)
        if not settings.client_email_from_name:
            add("CLIENT_EMAIL_FROM_NAME",
                "not set, so the note to the lead goes out unsigned, which "
                "reads as automated. Set it to the name they expect to hear "
                "from.",
                fatal=False)
        if not settings.client_email_reply_to:
            add("CLIENT_EMAIL_REPLY_TO",
                "not set, so the note asks the lead to reply with corrections "
                f"and those replies go to EMAIL_FROM ({settings.email_from or 'unset'}), "
                "which is usually a no-reply address. Inviting a reply nobody "
                "reads is worse than not asking.",
                fatal=False)
        if not settings.client_email_require_proven_address:
            add("CLIENT_EMAIL_REQUIRE_PROVEN_ADDRESS",
                "is off, so a free taster -- which needs only a typed-in email "
                "-- will send mail to whatever address was entered. That is a "
                "way to have this service mail a stranger.",
                fatal=production)
    else:
        add("CLIENT_EMAIL_ENABLED",
            "is off -- leads hear nothing after their interview until you "
            "write to them yourself.",
            fatal=False)

    # --- model -------------------------------------------------------------
    from graph.llm import resolve_provider

    provider = resolve_provider(settings)
    if provider == "stub":
        add("LLM_PROVIDER",
            "resolves to the offline stub -- every PRD will be a fixture. "
            "Set ANTHROPIC_API_KEY or OPENAI_API_KEY.",
            fatal=production)
    elif provider == "openai":
        if not settings.openai_api_key:
            add("OPENAI_API_KEY", "LLM_PROVIDER=openai but no key is set")
        if settings.llm_model.startswith("claude"):
            add("LLM_MODEL",
                f"{settings.llm_model!r} is a Claude model but the provider is OpenAI")
    elif provider == "anthropic":
        if not settings.anthropic_api_key:
            add("ANTHROPIC_API_KEY", "LLM_PROVIDER=anthropic but no key is set")
        if settings.llm_model.startswith(("gpt-", "o1", "o3", "o4")):
            add("LLM_MODEL",
                f"{settings.llm_model!r} is an OpenAI model but the provider is Anthropic")
    elif provider not in {"anthropic", "openai", "stub"}:
        add("LLM_PROVIDER", f"unknown value {settings.llm_provider!r}")

    # --- voice interview ---------------------------------------------------
    # The only way a lead is interviewed, so an unconfigured one is not a
    # degraded feature -- it is the product being shut.
    if not settings.voice_enabled:
        add("VOICE_ENABLED",
            "is off -- the voice interview is the only interview channel, so "
            "no lead can be interviewed at all",
            fatal=production)
    else:
        if not settings.openai_api_key:
            add("OPENAI_API_KEY",
                "not set while VOICE_ENABLED is on -- POST /voice/session "
                "answers 503 and no interview can be held",
                fatal=production)
        if not settings.openai_realtime_model.startswith("gpt-realtime"):
            add("OPENAI_REALTIME_MODEL",
                f"{settings.openai_realtime_model!r} is not a realtime model. "
                "Only the gpt-realtime family speaks on the /v1/realtime "
                "endpoint; a chat model there fails at connect time.",
                fatal=False)
        if settings.openai_realtime_reasoning_effort not in {
            "", "minimal", "low", "medium", "high", "xhigh"
        }:
            add("OPENAI_REALTIME_REASONING_EFFORT",
                f"{settings.openai_realtime_reasoning_effort!r} is not one of "
                "minimal/low/medium/high/xhigh; the session falls back to its "
                "reduced configuration",
                fatal=False)

    # --- tavily search -------------------------------------------------------
    if settings.tavily_search_enabled and not settings.tavily_api_key:
        add("TAVILY_API_KEY",
            "not set -- the Tavily MCP server will refuse every query, so every "
            "search raises. Nothing else breaks; set TAVILY_SEARCH_ENABLED=false "
            "to say that is deliberate.",
            fatal=False)
    if settings.tavily_search_depth not in {"basic", "advanced"}:
        add("TAVILY_SEARCH_DEPTH",
            f"{settings.tavily_search_depth!r} is not 'basic' or 'advanced'",
            fatal=False)

    # --- paddle ------------------------------------------------------------
    if not settings.payments_enabled:
        # Off is a legitimate local mode, so skip the credential checks -- but
        # only those. The commercial-data and deployment checks below apply
        # either way, and returning here used to hide them.
        add("PAYMENTS_ENABLED",
            "is off -- /checkout waives the fee and unlocks every lead for free. "
            "Local development only.",
            fatal=production)
        problems.extend(_data_and_deployment_problems(settings, production))
        problems.sort(key=lambda p: not p.fatal)
        return problems

    if not settings.paddle_api_key:
        add("PADDLE_API_KEY", "not set -- checkout cannot create a transaction",
            fatal=production)
    if not settings.paddle_webhook_secret:
        add("PADDLE_WEBHOOK_SECRET",
            "not set -- POST /paddle/webhook returns 500 for every request, "
            "so no payment can ever unlock a full interview")
    if not settings.paddle_client_token:
        add("PADDLE_CLIENT_TOKEN",
            "not set -- the browser cannot open the Paddle overlay", fatal=production)

    # Credentials are per-environment: a live key against sandbox-api.paddle.com
    # (or the reverse) authenticates as nobody and every call comes back 403
    # "You aren't permitted to perform this request."
    env = settings.paddle_environment.lower()
    key_env = _paddle_env_of(settings.paddle_api_key, "pdl_sdbx_", "pdl_live_")
    if key_env and env in {"sandbox", "production"} and key_env != env:
        add("PADDLE_API_KEY",
            f"is a {key_env} key while PADDLE_ENVIRONMENT is {env} -- Paddle "
            f"will 403 every request. Use a {env} key, or switch "
            f"PADDLE_ENVIRONMENT to {key_env}.",
            fatal=production)

    token_env = _paddle_env_of(settings.paddle_client_token, "test_", "live_")
    if token_env and env in {"sandbox", "production"} and token_env != env:
        add("PADDLE_CLIENT_TOKEN",
            f"is a {token_env} token while PADDLE_ENVIRONMENT is {env} -- "
            "Paddle.js will refuse to open the overlay.",
            fatal=production)

    if settings.paddle_price_id:
        if not settings.paddle_price_id.startswith("pri_"):
            add("PADDLE_PRICE_ID",
                f"{settings.paddle_price_id!r} is not a price id. Paddle price ids "
                "start with 'pri_'; 'pro_' is a product. Create a price under the "
                "product and use its id.")
    elif settings.paddle_product_id:
        if not settings.paddle_product_id.startswith("pro_"):
            add("PADDLE_PRODUCT_ID",
                f"{settings.paddle_product_id!r} does not look like a product id "
                "(expected 'pro_...')")
    else:
        add("PADDLE_PRICE_ID",
            "neither PADDLE_PRICE_ID nor PADDLE_PRODUCT_ID is set, so checkout "
            "cannot build a line item", fatal=production)

    if settings.paddle_environment.lower() not in {"sandbox", "production"}:
        add("PADDLE_ENVIRONMENT",
            f"{settings.paddle_environment!r} is not 'sandbox' or 'production'")
    if production and settings.paddle_environment.lower() == "sandbox":
        add("PADDLE_ENVIRONMENT",
            "still 'sandbox' while ENVIRONMENT is production -- no real money "
            "will be taken")

    problems.extend(_data_and_deployment_problems(settings, production))

    problems.sort(key=lambda p: not p.fatal)
    return problems


def _data_and_deployment_problems(settings: Settings, production: bool) -> list[Problem]:
    """Checks that hold regardless of whether payments are switched on."""
    problems: list[Problem] = []

    def add(setting: str, message: str, fatal: bool = True) -> None:
        problems.append(Problem(setting, message, fatal))

    # --- commercial data -------------------------------------------------
    # Every price the system quotes comes off the rate card, so shipping the
    # sample numbers means quoting fictional money.
    try:
        from mcp_servers import store

        if not store.rate_card_reviewed():
            card = store.rate_card()
            add("data/rate_card.json",
                f"still the shipped sample ({card['currency']} "
                f"{card['day_rate_low']}-{card['day_rate_high']}/day). Every price "
                "quoted is fictional until these are your numbers. "
                'Set "reviewed": true once they are.',
                fatal=production)
        if not store.case_studies_reviewed():
            add("data/case_studies.json",
                "still the shipped sample. These are cited by name in the PRD "
                'sent to leads. Set "reviewed": true once they are real.',
                fatal=False)
    except Exception as exc:  # never let a data-file problem stop startup
        add("data/rate_card.json", f"could not be read: {exc}")

    # --- deployment --------------------------------------------------------
    if production:
        if "localhost" in settings.database_url or "127.0.0.1" in settings.database_url:
            add("DATABASE_URL", "points at localhost in a production environment")
        if "localhost" in settings.public_base_url:
            add("PUBLIC_BASE_URL", "still points at localhost")
        if "localhost" in settings.cors_origins:
            add("CORS_ORIGINS", "still allows localhost", fatal=False)

    return problems


def enforce(settings: Settings | None = None) -> list[Problem]:
    """Log every problem; raise if any fatal one is present.

    Called once at startup. Returns the problems so a health endpoint can
    report them without re-deriving.
    """
    settings = settings or get_settings()
    problems = check_settings(settings)

    if not problems:
        logger.info("configuration OK (environment=%s)", settings.environment)
        return problems

    fatal = [p for p in problems if p.fatal]
    for problem in problems:
        (logger.error if problem.fatal else logger.warning)("config: %s", problem)

    if fatal and settings.environment.lower() in PRODUCTION_LIKE:
        raise RuntimeError(
            f"{len(fatal)} fatal configuration problem(s); refusing to start in "
            f"environment={settings.environment!r}:\n  "
            + "\n  ".join(str(p) for p in fatal)
        )

    if fatal:
        logger.error(
            "%d fatal configuration problem(s). Booting anyway because "
            "ENVIRONMENT=%s, but these paths will fail at runtime.",
            len(fatal), settings.environment,
        )
    return problems


def _paddle_env_of(value: str, sandbox_prefix: str, production_prefix: str) -> str | None:
    """Which Paddle environment a credential belongs to, by prefix.

    Returns None for anything unrecognised (older keys carry no prefix), so an
    unknown format is never reported as a mismatch.
    """
    if value.startswith(sandbox_prefix):
        return "sandbox"
    if value.startswith(production_prefix):
        return "production"
    return None
