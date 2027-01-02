import os
import shutil
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("REFCLIPS_DATA_DIR", BASE_DIR / "data")).resolve()
DATABASE_URL = os.environ.get("DATABASE_URL", f"sqlite:///{DATA_DIR / 'ref-clips.db'}")

# Set by the Docker image (build-arg REFCLIPS_VERSION); "dev" locally.
VERSION = os.environ.get("REFCLIPS_VERSION", "").strip() or "dev"

# Display timezone (IANA name); the database always stores UTC.
TIMEZONE = os.environ.get("REFCLIPS_TIMEZONE", "").strip() or "Europe/Warsaw"

FFMPEG_PATH = os.environ.get("FFMPEG_PATH", "ffmpeg")
FFPROBE_PATH = os.environ.get("FFPROBE_PATH", "ffprobe")

DEFAULT_MARGIN_BEFORE = 15.0
DEFAULT_MARGIN_AFTER = 15.0
MAX_MARGIN = 120.0

MARKER_DEBOUNCE_SECONDS = 1.0
CUT_OUTSIDE_TOLERANCE = 1.0  # a clip further than this past the end of the recording is an error, not a trim
NOTES_MAX_CHARS = 20_000
NOTES_MAX_LINES = 300

TEXT_MAX_CHARS = 5000

SHEET_RESULT_MAX_CHARS = 50
SHEET_ELEMENT_NAME_MAX_CHARS = 100

SESSION_COOKIE = "rc_session"
CSRF_COOKIE = "rc_csrf"  # only for forms without a session (login, set-password)
SESSION_DAYS = 30
INVITE_DAYS = 7
LOGIN_MAX_ATTEMPTS = 5
LOGIN_WINDOW_MINUTES = 15
MIN_PASSWORD_LENGTH = 10

# Self-service password reset (README, "Accounts"). Every limit is counted in the database.
PASSWORD_RESET_MINUTES = 60  # validity of an e-mailed link; admin-made links keep INVITE_DAYS
RESET_EMAIL_COOLDOWN_MINUTES = 5  # at most one mail per address in this window...
RESET_EMAIL_MAX_PER_HOUR = 3  # ...and this many per hour
RESET_IP_MAX_REQUESTS = 5  # requests per RESET_IP_WINDOW_MINUTES from one address, then 429
RESET_IP_WINDOW_MINUTES = 15
RESET_GLOBAL_MAX_PER_HOUR = 50  # reset mails across the whole app: keeps a flood inside the mail quota
RESET_KEEP_HOURS = 24  # older request rows are deleted
TOKEN_MISS_MAX = 20  # unknown/used/expired /set-password links per IP per window, then 429
TOKEN_MISS_WINDOW_MINUTES = 15

# Invite links to a workspace (README, "Invite links"). Every limit is counted in the database, in the last 24 hours
# at most (RESET_KEEP_HOURS). A whole course may register from one address, hence the roomy limit per IP.
WORKSPACE_INVITE_DAYS = 7
REGISTRATION_HOURS = 24  # validity of the e-mailed confirmation link
JOIN_MAIL_COOLDOWN_MINUTES = 5  # at most one mail per address in this window...
JOIN_MAIL_PER_ADDRESS_HOUR = 3  # ...this many per hour...
JOIN_MAIL_PER_ADDRESS_DAY = 6  # ...and per day, as anybody holding a link can type anybody's address
JOIN_IP_WINDOW_MINUTES = 15
JOIN_IP_MAX_REQUESTS = 30  # each kind: registration mails, joins, account forms
JOIN_VIEW_IP_MAX = 150
JOIN_PER_ACCOUNT_HOUR = 5  # a rejected account asking again notifies the managers again
JOIN_MAIL_LINK_MAX_PER_HOUR = 40
JOIN_MAIL_LINK_MAX_PER_DAY = 100
JOIN_MAIL_GLOBAL_PER_HOUR = 60  # one leaked link cannot use up the mail quota of the app
JOIN_MAIL_GLOBAL_PER_DAY = 150


def _flag(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    return default if value is None else value.strip().lower() in ("1", "true", "yes", "on")


# Secure cookies need HTTPS; must be off for local http.
COOKIE_SECURE = _flag("REFCLIPS_COOKIE_SECURE")
PUBLIC_URL = os.environ.get("REFCLIPS_PUBLIC_URL", "").rstrip("/")
# Behind a reverse proxy (Caddy) the client address comes from X-Forwarded-For.
TRUST_PROXY = _flag("REFCLIPS_TRUST_PROXY")
# Hidden in the MVP: clip boundary editing and ZIP export.
ENABLE_V2_FEATURES = _flag("REFCLIPS_V2_FEATURES")
# A match also shows in the other workspaces of its crew (docs/workspaces.md, "Shared matches").
SHARED_MATCHES = _flag("REFCLIPS_SHARED_MATCHES")


# The built Vue interface (Docker image: app/frontend_dist). app/main.py refuses to start without it.
FRONTEND_DIST = Path(os.environ.get("REFCLIPS_FRONTEND_DIST") or BASE_DIR / "app" / "frontend_dist")

GB = 1024 ** 3


def _gb(name: str, default: float) -> int:
    try:
        return int(float(os.environ.get(name, default)) * GB)
    except ValueError:
        return int(default * GB)


UPLOAD_MAX_BYTES = _gb("REFCLIPS_UPLOAD_MAX_GB", 8)
DRAFT_RESERVE_BYTES = _gb("REFCLIPS_DRAFT_RESERVE_GB", 1.5)
DISK_SAFETY_BYTES = _gb("REFCLIPS_DISK_SAFETY_GB", 3)
UPLOAD_STALE_HOURS = 24
# An unfinished upload silent for longer than this stops reserving disk space (it can still be resumed until
# UPLOAD_STALE_HOURS pass); a stalled client must not block everybody else for a day.
UPLOAD_IDLE_MINUTES = 60
UPLOAD_CLEANUP_SECONDS = 3600
# tus chunk size in the browser. E2E only: a small chunk lets tests interrupt a short upload midway.
# Production keeps 50 MB.
UPLOAD_CHUNK_BYTES = 50 * 1024 * 1024
try:
    UPLOAD_CHUNK_BYTES = int(os.environ.get("REFCLIPS_TEST_UPLOAD_CHUNK_KB", "")) * 1024 or UPLOAD_CHUNK_BYTES
except ValueError:
    pass
TRANSCODE_MAX_FPS = 30
# A clip added without a match is an already trimmed file, so it is far smaller than a recording.
STANDALONE_MAX_BYTES = 500 * 1024 * 1024
STANDALONE_MAX_SECONDS = 300

WORKER_HEARTBEAT_SECONDS = 30
# Worker processes /health expects a heartbeat from: "all" (one worker doing everything, the default) or
# "transcode" and/or "cut" (`python -m app.worker --only ...`). compose.yaml sets "transcode,cut".
WORKER_ROLES = tuple(dict.fromkeys(
    role for part in os.environ.get("REFCLIPS_WORKER_ROLES", "all").split(",")
    if (role := part.strip().lower()) in ("all", "transcode", "cut"))) or ("all",)
try:
    HEALTH_WORKER_STALE_SECONDS = int(os.environ.get("REFCLIPS_HEALTH_WORKER_STALE_SECONDS", "180"))
except ValueError:
    HEALTH_WORKER_STALE_SECONDS = 180
# Below this much free space /health reports an error; defaults to DISK_SAFETY, under which every new
# upload is rejected anyway.
HEALTH_DISK_MIN_BYTES = _gb("REFCLIPS_HEALTH_DISK_MIN_GB", DISK_SAFETY_BYTES / GB)

# Match scoresheet ("Protokół") files: photos or PDFs, so small. The Caddy body limit for the upload
# route (deploy/ref-clips.caddy) must stay above SCORESHEET_MAX_FILES * SCORESHEET_MAX_BYTES.
SCORESHEET_MAX_BYTES = 20 * 1024 * 1024
SCORESHEET_MAX_FILES = 10

SHARE_DAYS = (1, 7, 30)  # allowed validity in days; permanent links do not exist
SHARE_DEFAULT_DAYS = 7
SHARE_MAX_CLIPS = 30
SHARE_ZIP_MAX_PARALLEL = 2  # concurrent ZIP builds; extra requests get 503

# E-mail digest (docs/email-digest.md). Without SMTP_HOST (and a From address and PUBLIC_URL) the digest
# is off. MAIL_MODE "file" writes .eml files to DATA_DIR/outbox instead of sending (development);
# "memory" keeps them in `mail.OUTBOX` (tests).
SMTP_HOST = os.environ.get("REFCLIPS_SMTP_HOST", "").strip()
SMTP_USER = os.environ.get("REFCLIPS_SMTP_USER", "").strip()
SMTP_PASSWORD = os.environ.get("REFCLIPS_SMTP_PASSWORD", "")
SMTP_SECURITY = os.environ.get("REFCLIPS_SMTP_SECURITY", "").strip().lower() or "starttls"  # starttls | ssl | none
try:
    SMTP_PORT = int(os.environ.get("REFCLIPS_SMTP_PORT", "").strip() or (465 if SMTP_SECURITY == "ssl" else 587))
except ValueError:
    SMTP_PORT = 465 if SMTP_SECURITY == "ssl" else 587
SMTP_TIMEOUT_SECONDS = 20
MAIL_FROM = os.environ.get("REFCLIPS_MAIL_FROM", "").strip() or (SMTP_USER if "@" in SMTP_USER else "")
MAIL_FROM_NAME = os.environ.get("REFCLIPS_MAIL_FROM_NAME", "").strip() or "ref-clips"
MAIL_MODE = os.environ.get("REFCLIPS_MAIL_MODE", "").strip().lower()
DIGEST_HOUR = 7  # local time (REFCLIPS_TIMEZONE, Europe/Warsaw by default)
DIGEST_FIRST_WINDOW_HOURS = 24
DIGEST_MAX_WINDOW_HOURS = 48
DIGEST_CHECK_SECONDS = 300
DIGEST_SNIPPET_WORDS = 12
DIGEST_ABORT_AFTER_FAILURES = 3  # consecutive failed sends; the rest waits for the next check

RETENTION_DAYS_MIN, RETENTION_DAYS_MAX = 1, 365
EXPIRY_WARN_DAYS = 7
RETENTION_INTERVAL_HOURS = 24
ORPHAN_MIN_AGE_SECONDS = 3600
REJECTION_WARN_DAYS = 7
REJECTION_KEEP_DAYS = 30
AUDIT_KEEP_DAYS = 90
AUDIT_PAGE_SIZE = 50
NOTIFICATION_READ_KEEP_DAYS = 30
NOTIFICATION_UNREAD_KEEP_DAYS = 90
MATCH_PAGE_SIZE = 25
CLIP_PAGE_SIZE = 50  # /clips and the clip tab of a match
NOTIFICATION_PAGE_SIZE = 50
SELF_ASSESSMENT_PAGE_SIZE = 25  # /self-assessments
REVIEW_PAGE_SIZE = 50
SET_PAGE_SIZE = 25  # /sets
VIDEO_PAGE_SIZE = 25  # recordings table in the admin panel
COMMENT_PAGE_SIZE = 50
# Conversion check: the result's duration may differ from the original by max(2 s, 1% of its length).
VERIFY_MIN_SECONDS = float(os.environ.get("REFCLIPS_VERIFY_MIN_SECONDS", "2"))
VERIFY_RELATIVE = float(os.environ.get("REFCLIPS_VERIFY_RELATIVE", "0.01"))
try:
    FFMPEG_NICE = int(os.environ.get("REFCLIPS_FFMPEG_NICE", "10"))  # 0 disables lowering the priority
except ValueError:
    FFMPEG_NICE = 10

# Encoder threads for a clip cut (0 = ffmpeg decides): leaves CPU for a conversion running at the same
# time in the other worker. Conversions are not limited.
try:
    CUT_THREADS = max(0, int(os.environ.get("REFCLIPS_CUT_THREADS", "2")))
except ValueError:
    CUT_THREADS = 2

# Conversion watchdog: if ffmpeg reports no progress for this many seconds (no data, or `out_time`
# stuck), the process is killed and the task fails. 0 disables it.
try:
    FFMPEG_STALL_SECONDS = float(os.environ.get("REFCLIPS_FFMPEG_STALL_SECONDS", "900"))
except ValueError:
    FFMPEG_STALL_SECONDS = 900.0
# Cutting reports no progress, so it gets a plain timeout: the larger of a fixed minimum and a multiple
# of the clip length.
CUT_TIMEOUT_MIN_SECONDS = 300
CUT_TIMEOUT_PER_CLIP_SECOND = 20

FFMPEG_MISSING_MESSAGE = "Brak ffmpeg — uruchom: sudo apt install ffmpeg"


def resolve_binary(configured: str) -> str | None:
    return shutil.which(configured)


def ensure_dirs() -> None:
    for sub in ("uploads", "proxies", "clips", "tmp"):
        (DATA_DIR / sub).mkdir(parents=True, exist_ok=True)
