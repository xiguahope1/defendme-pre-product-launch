import uuid
from datetime import datetime, timezone

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()


def uid():
    return str(uuid.uuid4())


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# Columns added after launch. create_all() makes new tables but never changes existing ones,
# so these are added by hand on startup if the live database doesn't have them yet.
NEW_COLUMNS = [
    ("profiles", "linkedin_url", "VARCHAR(300)"),
    ("attempts", "summary", "JSON"),
    ("feedback", "example", "TEXT"),
]


def init_db():
    """Create any missing tables, then add any missing columns from NEW_COLUMNS. Safe to run on every start."""
    from sqlalchemy import inspect, text

    db.create_all()
    insp = inspect(db.engine)
    for table, col, sqltype in NEW_COLUMNS:
        if table in insp.get_table_names() and col not in {c["name"] for c in insp.get_columns(table)}:
            with db.engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col} {sqltype}"))


class Base(db.Model):
    __abstract__ = True
    id = db.Column(db.String(36), primary_key=True, default=uid)
    created_at = db.Column(db.DateTime, default=now, nullable=False)
    updated_at = db.Column(db.DateTime, default=now, onupdate=now, nullable=False)


class User(Base, UserMixin):
    __tablename__ = "users"
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    email_verified_at = db.Column(db.DateTime)
    terms_accepted_at = db.Column(db.DateTime)
    contact_ok = db.Column(db.Boolean, default=False)  # "Vantedge may contact me about my experience"
    is_admin = db.Column(db.Boolean, default=False, nullable=False)
    onboarded = db.Column(db.Boolean, default=False, nullable=False)
    referral_code = db.Column(db.String(16), unique=True, default=lambda: uuid.uuid4().hex[:8])
    last_active_at = db.Column(db.DateTime)
    deleted_at = db.Column(db.DateTime)

    profile = db.relationship("Profile", uselist=False, backref="user", cascade="all, delete-orphan")
    files = db.relationship("File", backref="user", cascade="all, delete-orphan")
    defences = db.relationship("Defence", backref="user", cascade="all, delete-orphan",
                               order_by="Defence.created_at.desc()")
    events = db.relationship("Event", backref="user", cascade="all, delete-orphan")
    acquisition = db.relationship("Acquisition", uselist=False, backref="user", cascade="all, delete-orphan",
                                  foreign_keys="Acquisition.user_id")
    tokens = db.relationship("Token", backref="user", cascade="all, delete-orphan")

    @property
    def first_name(self):
        if self.profile and self.profile.full_name:
            return self.profile.full_name.split()[0]
        return "there"


class Token(Base):
    """Single-use tokens for email verification and password reset."""
    __tablename__ = "tokens"
    user_id = db.Column(db.String(36), db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    kind = db.Column(db.String(16), nullable=False)  # verify | reset
    token_hash = db.Column(db.String(128), nullable=False, index=True)
    expires_at = db.Column(db.DateTime, nullable=False)
    used_at = db.Column(db.DateTime)


class Profile(Base):
    __tablename__ = "profiles"
    user_id = db.Column(db.String(36), db.ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False)
    full_name = db.Column(db.String(200))
    university = db.Column(db.String(200))
    year_of_study = db.Column(db.String(40))
    roles = db.Column(db.JSON, default=list)
    firm_types = db.Column(db.JSON, default=list)
    location = db.Column(db.String(60))
    interview_date = db.Column(db.Date)
    cv_file_id = db.Column(db.String(36), db.ForeignKey("files.id", ondelete="SET NULL"))
    linkedin_url = db.Column(db.String(300))


class File(Base):
    __tablename__ = "files"
    user_id = db.Column(db.String(36), db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    storage_key = db.Column(db.String(400), nullable=False)
    original_name = db.Column(db.String(255))
    sha256 = db.Column(db.String(64), index=True)
    size_bytes = db.Column(db.Integer)
    pages = db.Column(db.Integer)
    word_count = db.Column(db.Integer)
    extracted_text = db.Column(db.Text)
    status = db.Column(db.String(20), default="ok")  # ok | rejected
    reject_reason = db.Column(db.String(40))


class Defence(Base):
    __tablename__ = "defences"
    user_id = db.Column(db.String(36), db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    file_id = db.Column(db.String(36), db.ForeignKey("files.id", ondelete="CASCADE"))
    case_id = db.Column(db.String(36))
    work_type = db.Column(db.String(20), nullable=False)
    other_description = db.Column(db.String(300))
    team_sections = db.Column(db.String(500))
    title = db.Column(db.String(200))
    consent_at = db.Column(db.DateTime, nullable=False)

    file = db.relationship("File")
    attempts = db.relationship("Attempt", backref="defence", cascade="all, delete-orphan",
                               order_by="Attempt.number")

    @property
    def latest(self):
        return self.attempts[-1] if self.attempts else None

    @property
    def latest_summary(self):
        """Overall summary from the most recent attempt that has feedback (shown on My defences)."""
        for a in reversed(self.attempts):
            if a.status == "feedback_ready" and a.summary:
                return a.summary
        return None


# Attempt statuses (PRD section 7)
UPLOADING, FILE_REJECTED, GENERATING, IN_PROGRESS, PROCESSING, READY, FAILED, GEN_FAILED = (
    "uploading", "file_rejected", "generating_questions", "in_progress", "processing",
    "feedback_ready", "failed", "generation_failed")


class Attempt(Base):
    __tablename__ = "attempts"
    defence_id = db.Column(db.String(36), db.ForeignKey("defences.id", ondelete="CASCADE"), nullable=False)
    number = db.Column(db.Integer, default=1, nullable=False)
    status = db.Column(db.String(30), default=UPLOADING, nullable=False, index=True)
    prompt_version = db.Column(db.String(20))
    model = db.Column(db.String(80))
    started_at = db.Column(db.DateTime)
    finished_at = db.Column(db.DateTime)
    feedback_ready_at = db.Column(db.DateTime)
    feedback_viewed_at = db.Column(db.DateTime)
    error = db.Column(db.Text)
    job_claimed_at = db.Column(db.DateTime)
    job_tries = db.Column(db.Integer, default=0)
    summary = db.Column(db.JSON)  # overall feedback: verdict, strongest, priority_fix, next_step (prompt v2+)

    questions = db.relationship("Question", backref="attempt", cascade="all, delete-orphan",
                                order_by="Question.n")
    rating = db.relationship("Rating", uselist=False, backref="attempt", cascade="all, delete-orphan")

    def answered_count(self):
        return sum(1 for q in self.questions if q.answer and q.answer.storage_key)


class Question(Base):
    __tablename__ = "questions"
    attempt_id = db.Column(db.String(36), db.ForeignKey("attempts.id", ondelete="CASCADE"), nullable=False)
    n = db.Column(db.Integer, nullable=False)
    text = db.Column(db.Text, nullable=False)
    ref = db.Column(db.String(60))
    angle = db.Column(db.String(60))
    parent_question_id = db.Column(db.String(36), db.ForeignKey("questions.id", ondelete="CASCADE"))  # V2

    answer = db.relationship("Answer", uselist=False, backref="question", cascade="all, delete-orphan")
    feedback = db.relationship("Feedback", uselist=False, backref="question", cascade="all, delete-orphan")
    rating = db.relationship("QuestionRating", uselist=False, backref="question", cascade="all, delete-orphan")


class Answer(Base):
    __tablename__ = "answers"
    question_id = db.Column(db.String(36), db.ForeignKey("questions.id", ondelete="CASCADE"), unique=True)
    storage_key = db.Column(db.String(400))
    mime = db.Column(db.String(60))
    duration_seconds = db.Column(db.Integer)
    rerecord_count = db.Column(db.Integer, default=0)
    transcript = db.Column(db.Text)
    transcript_status = db.Column(db.String(20), default="pending")  # pending | done | unavailable


class Feedback(Base):
    __tablename__ = "feedback"
    question_id = db.Column(db.String(36), db.ForeignKey("questions.id", ondelete="CASCADE"), unique=True)
    worked = db.Column(db.Text)
    fix = db.Column(db.Text)
    rehearse = db.Column(db.Text)
    example = db.Column(db.Text)  # how a strong answer would open (prompt v2+)


class AICall(Base):
    __tablename__ = "ai_calls"
    attempt_id = db.Column(db.String(36), db.ForeignKey("attempts.id", ondelete="SET NULL"))
    kind = db.Column(db.String(20))  # questions | feedback | transcription
    model = db.Column(db.String(80))
    tokens_in = db.Column(db.Integer, default=0)
    tokens_out = db.Column(db.Integer, default=0)
    audio_seconds = db.Column(db.Integer, default=0)
    latency_ms = db.Column(db.Integer)
    success = db.Column(db.Boolean)
    error = db.Column(db.String(300))


class Event(Base):
    __tablename__ = "events"
    user_id = db.Column(db.String(36), db.ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name = db.Column(db.String(60), nullable=False, index=True)
    properties = db.Column(db.JSON, default=dict)


class Rating(Base):
    __tablename__ = "ratings"
    attempt_id = db.Column(db.String(36), db.ForeignKey("attempts.id", ondelete="CASCADE"), unique=True)
    user_id = db.Column(db.String(36), db.ForeignKey("users.id", ondelete="CASCADE"))
    usefulness = db.Column(db.String(10))  # very | somewhat | not
    nps = db.Column(db.Integer)
    comment = db.Column(db.Text)


class QuestionRating(Base):
    __tablename__ = "question_ratings"
    question_id = db.Column(db.String(36), db.ForeignKey("questions.id", ondelete="CASCADE"), unique=True)
    user_id = db.Column(db.String(36), db.ForeignKey("users.id", ondelete="CASCADE"))
    realistic = db.Column(db.Boolean)


class Acquisition(Base):
    __tablename__ = "acquisition"
    user_id = db.Column(db.String(36), db.ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    source = db.Column(db.String(40))
    utm_source = db.Column(db.String(120))
    utm_medium = db.Column(db.String(120))
    utm_campaign = db.Column(db.String(120))
    referral_code = db.Column(db.String(16))
    referred_by_user_id = db.Column(db.String(36), db.ForeignKey("users.id", ondelete="SET NULL"))


class AdminAccess(Base):
    __tablename__ = "admin_access_log"
    user_id = db.Column(db.String(36))
    path = db.Column(db.String(300))


def log_event(user, name, **props):
    db.session.add(Event(user_id=user.id if user else None, name=name, properties=props))
