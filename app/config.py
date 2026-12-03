import os


def _bool(name, default=False):
    v = os.environ.get(name)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-change-me")
    # Supabase Postgres connection string (Project settings > Database > Connection string, URI).
    # Falls back to a local SQLite file for development.
    SQLALCHEMY_DATABASE_URI = os.environ.get("DATABASE_URL", "sqlite:///defendme-dev.db").replace(
        "postgres://", "postgresql://", 1
    )
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}
    MAX_CONTENT_LENGTH = 60 * 1024 * 1024  # hard ceiling; the 25 MB PDF rule is checked in code

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _bool("SECURE_COOKIES", False)
    REMEMBER_COOKIE_SECURE = SESSION_COOKIE_SECURE
    WTF_CSRF_TIME_LIMIT = None

    BASE_URL = os.environ.get("BASE_URL", "http://localhost:5000")

    # AI
    ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
    CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")
    PROMPT_VERSION = os.environ.get("PROMPT_VERSION", "v2")
    # When no API key is set, questions and feedback come from built-in samples so the app can be clicked through.
    AI_MOCK = _bool("AI_MOCK", not os.environ.get("ANTHROPIC_API_KEY"))

    # Transcription (OpenAI speech-to-text API). Leave blank to mock.
    OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
    TRANSCRIBE_MODEL = os.environ.get("TRANSCRIBE_MODEL", "whisper-1")

    # Storage: Supabase Storage (private bucket). Leave SUPABASE_URL blank to store files on local disk.
    SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
    SUPABASE_SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_KEY", "")
    STORAGE_BUCKET = os.environ.get("STORAGE_BUCKET", "defendme")
    LOCAL_STORAGE_DIR = os.environ.get("LOCAL_STORAGE_DIR", "instance/storage")
    SIGNED_URL_SECONDS = 15 * 60

    # Email (Resend). Leave blank to print emails to the log instead.
    RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "")
    EMAIL_FROM = os.environ.get("EMAIL_FROM", "DefendMe <defendme@vantedgeorg.com>")
    # The Vantedge website. The login and sign-up pages show its menu. Set to "" once DefendMe is merged into the site.
    SITE_URL = os.environ.get("SITE_URL", "https://vantedgeorg.com").rstrip("/")
    ADMIN_ALERT_EMAIL = os.environ.get("ADMIN_ALERT_EMAIL", "")

    # Comma-separated emails that get admin access on sign-up / login.
    ADMIN_EMAILS = [e.strip().lower() for e in os.environ.get("ADMIN_EMAILS", "").split(",") if e.strip()]

    # Run the background worker inside the web process (fine for 10 test students). Set to false
    # and run `python worker.py` as a separate process for production scale.
    INLINE_WORKER = _bool("INLINE_WORKER", True)

    # Cost estimates for the admin dashboard (US$ per million tokens / per minute of audio).
    # Defaults match Claude Sonnet 5.5 ($2 in / $10 out) and OpenAI whisper-1 ($0.006/min), Dec 2026.
    COST_IN_PER_MTOK = float(os.environ.get("COST_IN_PER_MTOK", "2"))
    COST_OUT_PER_MTOK = float(os.environ.get("COST_OUT_PER_MTOK", "10"))
    COST_TRANSCRIBE_PER_MIN = float(os.environ.get("COST_TRANSCRIBE_PER_MIN", "0.006"))


# Work types (PRD 6.2). Personas live here, not in prompt code.
WORK_TYPES = [
    {"id": "er", "label": "Equity research report", "desc": "Initiation, earnings note or sector report",
     "persona": "an equity research analyst"},
    {"id": "pitch", "label": "Stock pitch", "desc": "A buy or sell recommendation you wrote",
     "persona": "an equity research analyst or hedge fund analyst"},
    {"id": "deal", "label": "M&A or deal analysis", "desc": "A transaction you worked on, studied or reviewed",
     "persona": "an M&A VP at an investment bank"},
    {"id": "industry", "label": "Industry or market research", "desc": "Sector reports, market or macro notes",
     "persona": "a research director"},
    {"id": "credit", "label": "Credit analysis", "desc": "Credit, bond or DCM work",
     "persona": "a credit analyst / DCM VP"},
    {"id": "memo", "label": "Investment memo", "desc": "A PE or VC memo or investment thesis",
     "persona": "a PE or VC associate"},
    {"id": "model", "label": "Financial model (as PDF)", "desc": "DCF, LBO, merger model or comps",
     "persona": "an investment banking VP"},
    {"id": "project", "label": "Internship project", "desc": "Analysis you did at work",
     "persona": "the student's line manager at a finance firm"},
    {"id": "comp", "label": "Case competition", "desc": "A submission you worked on",
     "persona": "an investment banking VP judging the case"},
    {"id": "cv", "label": "My CV", "desc": "Get questioned on every line, as in a first round",
     "persona": "a first-round interviewer"},
    {"id": "other", "label": "Other finance work", "desc": "Anything else, with a one-line description",
     "persona": "a general finance interviewer"},
    {"id": "case", "label": "Starter case", "desc": "No work yet? Pick a ready-made case",
     "persona": "an investment banking VP who set the case"},
]
WORK_TYPE_BY_ID = {w["id"]: w for w in WORK_TYPES}

# Case library (from the DefendMe prototype). Sample cases: real ones will be written with practitioners.
# A student works the case, uploads their answer as a PDF and defends it ("Starter case" work type above).
CASES = [
    {"title": "Value a UK supermarket chain", "track": "DCF", "minutes": 30, "level": "Analyst"},
    {"title": "LBO paper test: a software business", "track": "LBO", "minutes": 20, "level": "Analyst"},
    {"title": "Is this acquisition accretive?", "track": "M&A", "minutes": 25, "level": "Analyst"},
    {"title": "Pitch a stock in 10 minutes", "track": "Equity research", "minutes": 15, "level": "Intern"},
    {"title": "Should a retailer sell its property?", "track": "M&A", "minutes": 25, "level": "Intern"},
    {"title": "Price a growth-stage SaaS round", "track": "DCF", "minutes": 30, "level": "Analyst"},
]

ROLES = ["IB / M&A", "Private equity", "Venture capital", "Equity research", "Corporate finance", "Asset management"]
FIRM_TYPES = ["Bulge bracket", "Elite boutique", "Mid-market", "Big 4 deals", "Buy side"]
LOCATIONS = ["London", "New York", "Hong Kong", "Singapore", "Kuala Lumpur", "Other"]
YEARS = ["First year", "Second year", "Final year", "Master's", "Graduate"]
SOURCES = ["Waitlist email", "LinkedIn", "Friend", "University society", "Search", "Other"]
