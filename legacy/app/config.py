"""Application settings, loaded from the environment / .env file."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- app ---
    app_name: str = "digital-twin-agent"
    environment: str = "development"
    debug: bool = False
    log_level: str = "INFO"

    # --- model ---
    # "auto" uses Anthropic when a key is present, the offline stub otherwise.
    # "auto" prefers Anthropic, falls back to OpenAI, then the offline stub.
    llm_provider: str = "auto"  # auto | anthropic | openai | stub
    llm_model: str = "claude-opus-5"
    anthropic_api_key: str = ""
    openai_api_key: str = ""

    # --- voice interview (OpenAI Realtime) ---
    # The voice interviewer is a server-side relay: the browser talks to us over
    # a WebSocket, we talk to OpenAI. The API key never reaches the browser, and
    # the transcript is captured here rather than being reported by the client.
    voice_enabled: bool = True
    openai_realtime_url: str = "wss://api.openai.com/v1/realtime"
    openai_realtime_model: str = "gpt-realtime-2"
    # alloy | ash | ballad | coral | echo | sage | shimmer | verse | marin | cedar
    openai_realtime_voice: str = "marin"
    # Transcribes the *lead* -- the assistant's own words come back as a
    # transcript alongside its audio.
    openai_realtime_transcription_model: str = "gpt-live-transcribe"
    # minimal | low | medium | high | xhigh. Low is the recommended starting
    # point for a voice agent: higher settings buy reasoning with latency.
    openai_realtime_reasoning_effort: str = "low"
    # How eagerly the model takes its turn. An interviewer should wait -- the
    # second half of an answer is usually the useful half.
    openai_realtime_vad_eagerness: str = "low"
    # Seconds of remaining time at which the agent is told to start wrapping up
    # and play the scope back. Clamped to a third of the room's cap.
    voice_wrap_up_seconds: int = 90

    # --- client pack ---
    # Ten documents written from each finished interview, one model call each.
    # Runs after the proposal is stored and the operator is alerted, so a slow
    # or failed pack never delays the thing a human is waiting for.
    pack_enabled: bool = True
    # Concurrent document generations. Ten at once is a good way to be rate
    # limited; the pack is not waiting on anyone.
    pack_max_concurrency: int = 3
    # Extra attempts for a document whose model call failed, before the pack is
    # stored. Most failures here are a rate limit or a dropped connection, not
    # anything about the evidence, so one retry recovers nearly all of them.
    pack_retries: int = 1

    # --- pack delivery ---
    # The finished pack is mailed to the operator: a readable summary in the
    # body, the whole thing as one self-contained HTML page, and the ten
    # documents as Markdown in a zip. Without this the pack exists only as rows
    # in Postgres behind /operator, which nobody is watching at 2am.
    pack_email_enabled: bool = True
    # Where it goes. Empty means nowhere -- delivery is skipped and said so,
    # rather than being quietly dropped.
    operator_email: str = ""
    # Drop the attachments above this total and send the summary alone. Gmail
    # and most hosts refuse a message over ~25MB outright, and a refused
    # message loses the summary too; 20MB leaves room for encoding overhead,
    # which inflates an attachment by roughly a third.
    pack_email_max_attachment_bytes: int = 20_000_000

    # --- the lead's own note ---
    # A short "thanks, here is what I understood" sent to the lead after the
    # call, so a misunderstanding is caught while it is still free to fix. It
    # carries no price, no scope and no commitment -- the estimate reaches
    # nobody until a human has approved it.
    #
    # This is the only mail in the system that reaches a third party without a
    # human reading it first, so it is off unless switched on deliberately.
    client_email_enabled: bool = False
    # Where a reply goes. Empty falls back to EMAIL_FROM, which for most setups
    # is a no-reply address -- set this if you want to hear the corrections the
    # note is asking for.
    client_email_reply_to: str = ""
    # Signed off with this name. Empty means the note goes out unsigned, which
    # reads as automated -- set it.
    client_email_from_name: str = ""
    # The one commitment the note makes, in words rather than a date: "you'll
    # hear back within $turnaround". Deliberately vague and deliberately
    # code-owned, so the model cannot promise a Tuesday.
    client_email_turnaround: str = "two business days"
    # Send only to an address that was proven (a clicked verification link) or
    # paid for (a full interview). A free taster needs only a typed-in email,
    # so without this the taster is a way to make us mail a stranger.
    client_email_require_proven_address: bool = True

    # --- tavily search (MCP) ---
    # The only integration that reaches the open web. Every query is billed, and
    # nothing in the product breaks without it.
    tavily_search_enabled: bool = True
    tavily_api_key: str = ""
    # Tavily's hosted MCP server. The key is added to the query string, which is
    # what this endpoint authenticates with. Clear it to spawn a local server
    # over stdio instead (needs Node on the host).
    tavily_mcp_url: str = "https://mcp.tavily.com/mcp/"
    tavily_mcp_command: str = "npx"
    tavily_mcp_args: str = "-y tavily-mcp"
    tavily_search_count: int = 5
    # basic is one credit a query; advanced digs further for two.
    tavily_search_depth: str = "basic"  # basic | advanced
    tavily_search_timeout: float = 45.0

    # --- elevenlabs (voice) ---
    elevenlabs_api_key: str = ""

    # --- database ---
    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/digital_twin"

    # --- paddle (merchant of record) ---
    # Off means no Paddle call is ever made: /checkout waives the fee and
    # unlocks the lead directly. For local work without Paddle credentials --
    # config_check refuses to boot production with it off.
    payments_enabled: bool = True
    paddle_api_key: str = ""
    # Secret of the notification destination, from Paddle > Developer tools.
    paddle_webhook_secret: str = ""
    paddle_environment: str = "sandbox"  # sandbox | production
    # Public, and meant to be shipped to the browser to open Paddle.js.
    paddle_client_token: str = ""
    # Either point at an existing Price (pri_...), or set the product below and
    # let the app build an inline line item from INTERVIEW_FEE_CENTS. An inline
    # price still needs a product, because Paddle needs its tax category.
    paddle_price_id: str = ""
    paddle_product_id: str = ""
    # Overrides the URL derived from paddle_environment. Tests point this at a
    # mock transport.
    paddle_api_base: str = ""
    interview_fee_cents: int = 25000
    interview_fee_currency: str = "usd"
    interview_fee_label: str = "AI solutions consultation - full interview"

    # --- entry gate ---
    # The taster cap is enforced server-side, by the clock in
    # app/services/voice.py. A browser cannot raise it.
    taster_max_seconds: int = 180
    taster_absent_timeout: int = 60
    taster_left_timeout: int = 20
    # How many taster calls one lead may ever start.
    taster_max_per_lead: int = 1

    full_max_seconds: int = 2700
    full_absent_timeout: int = 300
    full_left_timeout: int = 60
    # How many full interviews one payment buys. A booked room that was never
    # connected to does not count, so a failed join can be retried.
    full_max_per_lead: int = 1

    # --- email verification ---
    # Paying identifies a card, not an inbox. Claiming a *stored* entitlement
    # -- a returning browser, a new device -- requires proving control of the
    # address, because the address is all that links a person to their lead.
    # The taster deliberately does not: it is free, short, and rate limited,
    # and an inbox round-trip before the free sample costs more than it saves.
    email_sender: str = "console"  # console | smtp
    email_from: str = ""
    verification_ttl_seconds: int = 1800
    # A checkout token is handed to the browser that opened the overlay and is
    # what lets it claim the result. Long enough to survive a slow card flow.
    checkout_token_ttl_seconds: int = 7200

    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_use_starttls: bool = True
    smtp_use_ssl: bool = False
    smtp_timeout: float = 15.0

    # Per IP, per hour. Sending mail to an address someone else typed is the
    # one endpoint that can be used to harass a third party, so it is the
    # tightest limit in the system.
    rate_limit_verify_per_hour: int = 5

    # Signs the access token handed out after payment. Change it and all
    # outstanding tokens stop working.
    session_token_secret: str = ""
    session_token_ttl_seconds: int = 86400

    public_base_url: str = "http://localhost:3000"
    cors_origins: str = "http://localhost:3000"

    # --- operator ---
    # Bearer token for /operator/*. These endpoints expose every lead's PRD and
    # price, so an empty token disables the routes entirely rather than leaving
    # them open.
    operator_token: str = ""

    # On boot, re-queue interviews whose background run never finished (a crash
    # or a redeploy mid-pipeline). Nothing re-delivers a finished call, so
    # without this the interview is lost.
    recover_stalled_on_startup: bool = True
    recover_stalled_limit: int = 25
    # The same sweep for the client pack, which is written last and so is the
    # likeliest part of an interview to be lost. Its own limit because each
    # interview here is up to ten model calls rather than five.
    recover_packs_limit: int = 10

    # --- rate limits (per client IP, per hour; 0 disables) ---
    # Both endpoints cost money downstream: a call is billable, a transaction
    # is a Paddle API call. The taster quota binds to an unverified email, so
    # these are what stop it being farmed with fresh addresses.
    rate_limit_conversation_per_hour: int = 10
    rate_limit_checkout_per_hour: int = 20

    # --- operator notifications ---
    # An incoming webhook (Slack, Discord, anything taking a JSON POST). The
    # simplest channel that actually reaches a human.
    operator_webhook_url: str = ""
    # WhatsApp Cloud API. All three are needed for that channel to be used.
    whatsapp_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_recipient: str = ""

    # --- langfuse (tracing) ---
    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_host: str = "https://cloud.langfuse.com"


@lru_cache
def get_settings() -> Settings:
    return Settings()
