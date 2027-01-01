"""Server (uvicorn) and worker (python -m app.worker) run as separate processes on a random free port
with a temporary REFCLIPS_DATA_DIR. Test data (matches, recordings) is created directly in the DB
through the app's models.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import date
from pathlib import Path

from sqlalchemy import create_engine, delete, event, select
from sqlalchemy.orm import sessionmaker

from app import accounts
from app.models import DEFAULT_WORKSPACE_ID, Job, League, Match, MatchOfficial, User, Video, Workspace

ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "E2e-haslo-12345"
CHUNK_KB = 256

USERS = {
    "admin": ("admin@example.com", "Adam Admin", ["admin"]),
    "coach": ("trener@example.com", "Cezary Trener", ["coach"]),
    "coach2": ("daria@example.com", "Daria Trenerka", ["coach"]),
    "referee": ("roman@example.com", "Roman Sędzia", ["referee"]),
    "outsider": ("olek@example.com", "Olek Obcy", ["referee"]),
    "second": ("ula@example.com", "Ula Druga", ["referee"]),
}


PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
PDF_TINY = b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def make_sample_video(path: Path, seconds: int = 50) -> Path:
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error",
         "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=25:duration={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={seconds}",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "30", "-pix_fmt", "yuv420p", "-g", "25",
         "-c:a", "aac", "-b:a", "48k", "-movflags", "+faststart", str(path)],
        check=True)
    return path


class Server:
    """The app (the Vue interface built into `dist` with `npm run build` in frontend/) with its worker."""

    def __init__(self, workdir: Path, sample: Path, dist: Path):
        self.workdir = workdir
        self.dist = dist
        self.data_dir = workdir / "data"
        self.logs = workdir / "logs"
        self.sample = sample
        self.port = free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.procs: dict[str, subprocess.Popen] = {}
        self.engine = None
        self.session_factory = None
        self.users: dict[str, int] = {}
        self._duration: float | None = None

    def env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("REFCLIPS_") and k != "DATABASE_URL"}
        env.update(REFCLIPS_DATA_DIR=str(self.data_dir), REFCLIPS_FFMPEG_NICE="0", REFCLIPS_FRONTEND_DIST=str(self.dist),
                   REFCLIPS_TEST_UPLOAD_CHUNK_KB=str(CHUNK_KB), PYTHONUNBUFFERED="1",
                   # e-mail goes to DATA_DIR/outbox as .eml files instead of an SMTP server
                   REFCLIPS_MAIL_MODE="file", REFCLIPS_PUBLIC_URL=self.base_url)
        return env

    def start(self) -> None:
        self.logs.mkdir(parents=True, exist_ok=True)
        subprocess.run([sys.executable, "-m", "app.initdb"], cwd=ROOT, env=self.env(), check=True,
                       stdout=(self.logs / "initdb.log").open("w"), stderr=subprocess.STDOUT)
        self.engine = create_engine(f"sqlite:///{self.data_dir / 'ref-clips.db'}",
                                    connect_args={"check_same_thread": False, "timeout": 30})

        @event.listens_for(self.engine, "connect")
        def _pragmas(conn, _rec):  # like app/db.py
            cur = conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA busy_timeout=30000")
            cur.close()

        self.session_factory = sessionmaker(self.engine, expire_on_commit=False)
        self._create_users()
        self.procs["server"] = self._spawn(
            "server", [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                       "--port", str(self.port), "--log-level", "info"])
        self.procs["worker"] = self._spawn("worker", [sys.executable, "-m", "app.worker"])
        self._wait_until_up()

    def _spawn(self, name: str, cmd: list[str]) -> subprocess.Popen:
        log = (self.logs / f"{name}.log").open("w")
        return subprocess.Popen(cmd, cwd=ROOT, env=self.env(), stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True)

    def _wait_until_up(self, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for name, proc in self.procs.items():
                if proc.poll() is not None:
                    raise RuntimeError(f"Proces {name} zakończył się kodem {proc.returncode}:\n{self.log_tail(name)}")
            try:
                with urllib.request.urlopen(self.base_url + "/health", timeout=2) as res:
                    if res.status == 200:
                        return
            except (urllib.error.URLError, OSError):
                time.sleep(0.2)
        raise RuntimeError(f"Serwer nie wystartował w {timeout:.0f} s:\n{self.log_tail('server')}")

    def stop(self) -> None:
        for proc in self.procs.values():
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGTERM)
        for proc in self.procs.values():
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
        if self.engine is not None:
            self.engine.dispose()

    def log_tail(self, name: str, lines: int = 60) -> str:
        path = self.logs / f"{name}.log"
        return "\n".join(path.read_text(errors="replace").splitlines()[-lines:]) if path.exists() else ""

    def copy_logs(self, target: Path) -> None:
        for log in self.logs.glob("*.log"):
            shutil.copy(log, target / f"serwer-{log.name}")

    @contextmanager
    def db(self):
        with self.session_factory() as session:
            yield session

    def _create_users(self) -> None:
        with self.db() as db:
            for key, (email, name, roles) in USERS.items():
                if key == "admin":
                    user, _ = accounts.ensure_admin(db, email=email, name=name, password=PASSWORD)
                else:
                    user = accounts.create_user(db, email=email, name=name, roles=roles, password=PASSWORD,
                                                workspace_id=DEFAULT_WORKSPACE_ID)
                self.users[key] = user.id
            db.get(Workspace, DEFAULT_WORKSPACE_ID).self_assessment_form = True
            db.commit()

    def user_name(self, key: str) -> str:
        return USERS[key][1]

    def make_match(self, *, officials=(("CC", "referee"), ("U1", "Kasia Żółć")), level="II liga",
                   team_a="Legia", team_b="Wisła", day: date | None = None, created_by: str | None = "admin") -> int:
        with self.db() as db:
            match = Match(date=day or date(2026, 10, 28), level=level, team_a_name=team_a, team_a_color="białe",
                          team_b_name=team_b, team_b_color="ciemne",
                          created_by=self.users[created_by] if created_by else None)
            for function, who in officials:
                if who in self.users:
                    match.officials.append(MatchOfficial(function=function, user_id=self.users[who]))
                else:
                    match.officials.append(MatchOfficial(function=function, name=who))
            db.add(match)
            db.commit()
            return match.id

    def add_league(self, name: str, *, active: bool = True) -> int:
        with self.db() as db:
            league = League(name=name, is_active=active, position=(db.query(League).count() + 1) * 10)
            db.add(league)
            db.commit()
            return league.id

    def match_level(self, match_id: int) -> str:
        with self.db() as db:
            return db.get(Match, match_id).level

    def sample_duration(self) -> float:
        if self._duration is None:
            out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                                  "json", str(self.sample)], check=True, capture_output=True, text=True).stdout
            self._duration = float(json.loads(out)["format"]["duration"])
        return self._duration

    def make_ready_video(self, match_id: int, *, content: str = "full", label: str = "Całość") -> int:
        with self.db() as db:
            video = Video(match_id=match_id, label=label, original_filename="mecz.mp4", status="ready",
                          duration=self.sample_duration(), fps=25.0, content=content,
                          size_bytes=self.sample.stat().st_size)
            db.add(video)
            db.commit()
            key = f"proxies/{video.id}.mp4"
            target = self.data_dir / key
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(self.sample, target)
            video.proxy_path = key
            db.commit()
            return video.id

    def add_scoresheet(self, match_id: int, name: str, content: bytes, content_type: str, uploader: str = "admin") -> int:
        from app.models import MatchScoresheet
        with self.db() as db:
            row = MatchScoresheet(match_id=match_id, path="", original_filename=name, content_type=content_type,
                                  size_bytes=len(content), uploaded_by=self.users[uploader])
            db.add(row)
            db.commit()
            row.path = f"scoresheets/{row.id:032x}.bin"
            (self.data_dir / row.path).parent.mkdir(parents=True, exist_ok=True)
            (self.data_dir / row.path).write_bytes(content)
            db.commit()
            return row.id

    def scoresheets_of(self, match_id: int):
        from app.models import MatchScoresheet
        with self.db() as db:
            return list(db.scalars(select(MatchScoresheet).where(MatchScoresheet.match_id == match_id)
                                   .order_by(MatchScoresheet.id)))

    def set_mark(self, video_id: int, period: str, time_sec: float) -> None:
        from app.models import PeriodMark
        with self.db() as db:
            db.add(PeriodMark(video_id=video_id, period=period, time_sec=time_sec))
            db.commit()

    def create_clip(self, video_id: int, time_sec: float, author: str = "admin") -> int:
        """A clip the worker really cuts from the sample recording."""
        from app import services
        with self.db() as db:
            video = db.get(Video, video_id)
            clip = services.create_clip(db, video, db.get(User, self.users[author]), time_sec=time_sec)
            db.commit()
            return clip.id

    def insert_clip(self, video_id: int, time_sec: float, *, author: str = "admin", official: str | None = None,
                    category: str | None = None, custom: str | None = None, whole_team: bool = False,
                    description: str = "", described: bool = False, status: str = "cut",
                    error: str | None = None, margin: float = 15.0, file: bool = False) -> int:
        from datetime import datetime
        from app.models import Category, Clip
        with self.db() as db:
            video = db.get(Video, video_id)
            official_row = next((o for o in video.match.officials if o.function == official), None) if official else None
            cat = db.scalar(select(Category).where(Category.name == category)) if category else None
            clip = Clip(match_id=video.match_id, video_id=video_id, author_id=self.users[author], time_sec=time_sec,
                        official_id=official_row.id if official_row else None, whole_team=whole_team,
                        category_id=cat.id if cat else None, custom_category=custom, description=description,
                        described_at=datetime(2026, 10, 29, 12, 0) if described else None, status=status,
                        error=error, margin_before=margin, margin_after=margin)
            db.add(clip)
            db.commit()
            if file:  # a placeholder is enough for lists and sharing, which only check that the file exists
                clip.clip_path, clip.clip_version = f"clips/{clip.id}_v1.mp4", 1
                (self.data_dir / clip.clip_path).parent.mkdir(parents=True, exist_ok=True)
                (self.data_dir / clip.clip_path).write_bytes(b"x" * 64)
                db.commit()
            return clip.id

    def add_standalone_clip(self, *, league: str = "II liga", author: str = "referee", referee: str = "second",
                            category: str = "kroki", description: str = "Klip do szkolenia", file: bool = True) -> int:
        """A clip without a match as it is after conversion (the sample file stands in for the clip)."""
        from app import standalone
        with self.db() as db:
            details = standalone.Details(
                league=league, function="CC", user_id=self.users[referee], name=None,
                category_id=self.category_id(category), custom_category=None, description=description)

            def video_for(match):
                video = Video(match_id=match.id, status="ready", duration=self.sample_duration(), fps=25.0,
                              original_filename="klip.mp4", created_by=self.users[author])
                db.add(video)
                db.flush()
                return video

            _match, _video, clip = standalone.create_clip(db, db.get(User, self.users[author]), details, video_for)
            db.flush()
            if file:  # the file is there already, so drop the cut job (the worker has no recording to cut from)
                db.execute(delete(Job).where(Job.clip_id == clip.id))
                clip.clip_path, clip.clip_version, clip.status = f"clips/{clip.id}_v1.mp4", 1, "cut"
                (self.data_dir / clip.clip_path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(self.sample, self.data_dir / clip.clip_path)
            db.commit()
            return clip.id

    def add_tag(self, code: str, name: str) -> int:
        from app import tags
        with self.db() as db:
            return tags.create(db, code, name).id

    def remove_tags(self) -> None:
        from app.models import Tag
        with self.db() as db:
            db.execute(Tag.__table__.delete())
            db.commit()

    def tag_codes(self, clip_id: int) -> list[str]:
        from app.models import Clip
        with self.db() as db:
            return [t.code for t in db.get(Clip, clip_id).tags]

    def tag_clip(self, clip_id: int, *tag_ids: int) -> None:
        from app.models import Clip, Tag
        with self.db() as db:
            db.get(Clip, clip_id).tags = [db.get(Tag, i) for i in tag_ids]
            db.commit()

    def category_id(self, name: str) -> int:
        from app.models import Category
        with self.db() as db:
            return db.scalar(select(Category.id).where(Category.name == name))

    def add_comment(self, clip_id: int, author: str, body: str = "Komentarz") -> None:
        from app import feedback
        from app.models import Clip
        with self.db() as db:
            feedback.create_comment(db, self.users[author], body, clip_id=clip_id,
                                    workspace_id=db.get(Clip, clip_id).match.workspace_id)
            db.commit()

    def clip(self, clip_id: int):
        from app.models import Clip
        with self.db() as db:
            clip = db.get(Clip, clip_id)
            if clip is not None:
                db.refresh(clip)
                db.expunge(clip)
            return clip

    def wait_marker_window_over(self, page, video_id: int, timeout: float = 10.0) -> None:
        """Waits until the double-Z protection window (`MARKER_DEBOUNCE_SECONDS`) has passed in both
        places, each by its OWN clock: on this machine (WSL2) the wall clock jumps against the
        monotonic one by about 1 s every few dozen seconds, so a fixed sleep or a clock comparison
        guarantees nothing.
        - page: the client window is measured with `performance.now()` (monotonic) from the key
        press; we wait on the page's `performance.now()` starting right after the marker was saved
        (later than the key press, hence with margin);
        - server: the window is measured with `utcnow()` from the clip's `created_at` (wall clock);
        we wait until that same clock shows more than `MARKER_DEBOUNCE_SECONDS` since `created_at` of
        the recording's last clip.
        """
        from app import config
        from app.models import Clip
        from app.timeutil import utcnow
        window_ms = int((config.MARKER_DEBOUNCE_SECONDS + 0.05) * 1000)
        started = page.evaluate("performance.now()")
        page.wait_for_function("started => performance.now() - started >= %d" % window_ms, arg=started,
                               timeout=timeout * 1000)
        deadline = time.monotonic() + timeout
        while True:
            with self.db() as db:
                created = db.scalar(select(Clip.created_at).where(Clip.video_id == video_id)
                                    .order_by(Clip.created_at.desc()).limit(1))
            left = 0.0 if created is None else config.MARKER_DEBOUNCE_SECONDS + 0.05 - (utcnow() - created).total_seconds()
            if left <= 0:
                return
            if time.monotonic() > deadline:
                raise TimeoutError("okno ochrony przed podwójnym Z nie minęło w oczekiwanym czasie")
            time.sleep(min(left, 0.25))

    def clips_of(self, video_id: int):
        from app.models import Clip
        with self.db() as db:
            return list(db.scalars(select(Clip).where(Clip.video_id == video_id).order_by(Clip.time_sec)))

    def marks_of(self, video_id: int) -> dict[str, float]:
        from app.models import PeriodMark
        with self.db() as db:
            return {m.period: m.time_sec for m in db.scalars(select(PeriodMark).where(PeriodMark.video_id == video_id))}

    def outbox(self) -> list[Path]:
        return sorted((self.data_dir / "outbox").glob("*.eml"))

    def email_preference(self, user_key: str):
        from app.models import EmailPreference
        with self.db() as db:
            pref = db.get(EmailPreference, self.users[user_key])
            if pref is not None:
                db.expunge(pref)
            return pref

    def user_by_email(self, email: str) -> User | None:
        with self.db() as db:
            return db.scalar(select(User).where(User.email == email))

    def add_upload(self, user: str, *, match_id: int | None = None, filename: str = "mecz.mp4", size: int = 10_000,
                   offset: int = 2500, silent_minutes: float = 0.0, upload_id: str | None = None) -> str:
        """An unfinished upload as the activity tab lists it (the part file is an empty placeholder)."""
        from datetime import timedelta
        from app import uploads
        from app.models import UploadSession
        from app.timeutil import utcnow
        key = upload_id or f"e2e{time.monotonic_ns()}-{'a' * 20}"
        with self.db() as db:
            now = utcnow()
            db.add(UploadSession(
                id=key, user_id=self.users[user], match_id=match_id, filename=filename, size_bytes=size,
                offset_bytes=offset, reserved_bytes=size, created_at=now - timedelta(minutes=silent_minutes + 5),
                updated_at=now - timedelta(minutes=silent_minutes)))
            db.commit()
        part = self.data_dir / uploads.part_key(key)
        part.parent.mkdir(parents=True, exist_ok=True)
        part.touch()
        return key

    def upload_exists(self, upload_id: str) -> bool:
        from app.models import UploadSession
        with self.db() as db:
            return db.get(UploadSession, upload_id) is not None

    def add_rejections(self, count: int = 3) -> None:
        from app.models import UploadRejection
        from app.timeutil import utcnow
        with self.db() as db:
            db.add_all(UploadRejection(created_at=utcnow(), filename=f"odrzucony{i}.mp4", size_bytes=3_000_000_000,
                                       free_bytes=1_000_000) for i in range(count))
            db.commit()

    def rejection_count(self) -> int:
        from app.models import UploadRejection
        with self.db() as db:
            return db.query(UploadRejection).count()

    def add_audit_events(self, label: str, count: int = 1, *, status: int = 200, action: str = "e2e.test") -> None:
        from datetime import timedelta
        from app.models import AuditEvent
        from app.timeutil import utcnow
        with self.db() as db:
            now = utcnow()
            db.add_all(AuditEvent(created_at=now - timedelta(seconds=i), user_label="", action=action, label=label,
                                  target="", status_code=status, ip="127.0.0.1") for i in range(count))
            db.commit()

    def share_views(self, video_id: int) -> list[int]:
        from app.models import ShareLink
        with self.db() as db:
            return [link.view_count for link in db.scalars(select(ShareLink).where(ShareLink.video_id == video_id)
                                                           .order_by(ShareLink.id))]


def press_together(page, key: str, times: int = 2) -> None:
    """Several key presses in one browser task (microseconds apart). Two separate `keyboard.press` calls
    are two round trips to the browser; on a loaded machine they can be over a second apart, more
    than the double-Z window, and the test no longer checks the double click.
    """
    page.evaluate("""([key, times]) => {
        for (let i = 0; i < times; i++) {
            document.body.dispatchEvent(new KeyboardEvent("keydown", {key, bubbles: true, cancelable: true}));
            document.body.dispatchEvent(new KeyboardEvent("keyup", {key, bubbles: true, cancelable: true}));
        }
    }""", [key, times])


def wait_until(page, condition, timeout: float = 20.0, message: str = "warunek nie został spełniony") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return
        page.wait_for_timeout(50)
    raise AssertionError(f"Po {timeout:.0f} s: {message}")


# `html, body { overflow-x: clip }` hides overflowing content instead of scrolling it, so scrollWidth alone
# proves nothing: the elements themselves are measured. Content inside a clipping/scrolling container that
# fits the viewport (an intentionally scrollable table, say) is fine, and so is anything parked off to the left.
OVERFLOW_JS = """() => {
  const vw = document.documentElement.clientWidth, bad = [];
  const clips = (el) => { const o = getComputedStyle(el).overflowX; return o !== "visible"; };
  for (const el of document.body.querySelectorAll("*")) {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height || r.right <= 0 || (r.right <= vw + 1 && r.left >= -1)) continue;
    let contained = false;
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
      const pr = p.getBoundingClientRect();
      if (clips(p) && pr.right <= vw + 1 && pr.left >= -1) { contained = true; break; }
    }
    if (!contained) bad.push(el.tagName.toLowerCase() + (el.id ? "#" + el.id : "") + "." + el.className
      + " [" + Math.round(r.left) + ".." + Math.round(r.right) + "]");
  }
  return {scroll: document.documentElement.scrollWidth, client: vw, bad: bad.slice(0, 8)};
}"""


def overflow(page):
    return page.evaluate(OVERFLOW_JS)
