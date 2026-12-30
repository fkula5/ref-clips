"""Open the Vue screens in a real browser on a throwaway database, take screenshots and list technical problems.

Usage: .venv/bin/python scripts/ui_check.py [ROUTE ...] [--roles r1,r2] [--widths desktop,phone]
       [--themes light,dark] [--out DIR]

Without ROUTE every screen in SCREENS is checked. A route may contain placeholders ({match}, {clip}, {video},
{group}, {set}, {sheet}, {assessment}, {referee}, {workspace}, {invite}) and click steps after `@`, separated by
`|`; each step is a Playwright selector (or `wait:300`) and gets its own screenshot and checks:

    scripts/ui_check.py '/matches/{match}@button:visible:has-text("Dodaj")|wait:300'

Roles: admin, coordinator, coach, referee, anonymous. The script starts its own server and worker on a free port
with a temporary data directory, so it never touches ./data. Needs frontend/dist, ffmpeg and Chromium.
Exit code: 0 no problems, 1 problems found, 2 it could not run.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from playwright.sync_api import Error as PlaywrightError  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app import security  # noqa: E402
from app.models import (DEFAULT_WORKSPACE_ID, Clip, GroupMember, SelfAssessment, Sheet, TrainingGroup,  # noqa: E402
                        TrainingSet, User, Video, Workspace, WorkspaceInvite)
from app.timeutil import utcnow  # noqa: E402
from tests.e2e.support import PASSWORD, USERS, Server, make_sample_video  # noqa: E402

VIEWPORTS = {
    "desktop": {"viewport": {"width": 1440, "height": 900}},
    "phone": {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True,
              "device_scale_factor": 2},
}
ACCOUNTS = {"admin": "admin", "coordinator": "coach", "coach": "coach2", "referee": "referee"}
STAFF = ("admin", "coordinator", "coach")
MEMBERS = (*STAFF, "referee")
INVITE_TOKEN = "ui-check-invite-token"

# route -> the roles that are meant to see it; asking for it in another role would only report the refusal
SCREENS: dict[str, tuple[str, ...]] = {
    "/auth/login": ("anonymous",),
    "/auth/reset": ("anonymous",),
    "/join/{invite}": ("anonymous", "referee"),
    "/matches": MEMBERS,
    "/matches/new": MEMBERS,
    "/matches/{match}": MEMBERS,
    "/matches/{match}/edit": ("admin", "referee"),
    "/matches/{match}/describe": MEMBERS,
    "/recordings/{video}": MEMBERS,
    "/clips": MEMBERS,
    "/clips/new": MEMBERS,
    "/clips/{clip}": MEMBERS,
    "/groups": MEMBERS,
    "/groups/{group}": ("admin", "coordinator"),
    "/groups/{group}/review": ("admin", "coordinator"),
    "/training-sets": MEMBERS,
    "/training-sets/{set}": MEMBERS,
    "/training-sets/{set}/clips/{clip}": MEMBERS,
    "/sheets/{sheet}": MEMBERS,
    "/self-assessments": MEMBERS,
    "/self-assessments/new": ("referee",),
    "/self-assessments/{assessment}": MEMBERS,
    "/referees/{referee}": MEMBERS,
    "/notifications": MEMBERS,
    "/notifications/settings": MEMBERS,
    "/workspaces/{workspace}": STAFF,
    "/admin/users": ("admin",),
    "/admin/workspaces": ("admin",),
    "/admin/categories": ("admin",),
    "/admin/sheet-elements": ("admin",),
    "/admin/leagues": ("admin",),
    "/admin/tags": ("admin",),
    "/admin/retention": ("admin",),
    "/admin/activity": ("admin",),
    "/admin/audit": ("admin",),
}

# Elements wider than the screen are fine inside something that scrolls or clips.
OVERFLOW_JS = """() => {
  const width = document.documentElement.clientWidth
  const clipped = el => {
    for (let p = el.parentElement; p && p !== document.body; p = p.parentElement)
      if (getComputedStyle(p).overflowX !== 'visible') return true
    return false
  }
  const found = []
  for (const el of document.body.querySelectorAll('*')) {
    const box = el.getBoundingClientRect()
    if (!box.width || !box.height || box.right <= width + 1 || box.left >= width) continue
    if (getComputedStyle(el).visibility === 'hidden' || clipped(el)) continue
    found.push(`${el.tagName.toLowerCase()}.${[...el.classList].slice(0, 3).join('.')} ${Math.round(box.right - width)}px`)
    if (found.length === 5) break
  }
  return { scroll: document.documentElement.scrollWidth - width, found }
}"""


def seed(server: Server) -> dict[str, int | str]:
    subprocess.run([sys.executable, "-m", "scripts.seed_demo", "--referee", USERS["referee"][0],
                    "--allow-non-empty-database"], cwd=ROOT, env=server.env(), check=True, stdout=subprocess.DEVNULL)
    with server.db() as db:
        coordinator = db.get(User, server.users["coach"])
        db.get(Workspace, DEFAULT_WORKSPACE_ID).coordinator_id = coordinator.id
        second = Workspace(name="RC DEMO 2026/27")
        db.add(second)
        db.flush()
        coordinator.set_member_roles(second.id, ["coach"])  # so the switcher is visible
        group = db.scalar(select(TrainingGroup))
        group.members.append(GroupMember(user_id=coordinator.id, role="coach"))
        db.add(WorkspaceInvite(workspace_id=DEFAULT_WORKSPACE_ID, token_hash=security.hash_token(INVITE_TOKEN),
                               created_by=coordinator.id, expires_at=utcnow() + timedelta(days=7)))
        db.commit()
        clip = db.scalar(select(Clip).where(Clip.clip_path.is_not(None)).order_by(Clip.id))
        return {
            "match": clip.video.match_id, "clip": clip.id, "video": db.scalar(select(Video.id)),
            "group": group.id, "set": db.scalar(select(TrainingSet.id)), "sheet": db.scalar(select(Sheet.id)),
            "assessment": db.scalar(select(SelfAssessment.id)), "referee": server.users["referee"],
            "workspace": DEFAULT_WORKSPACE_ID, "invite": INVITE_TOKEN,
        }


def log_in(browser, server: Server, role: str, folder: Path) -> str:
    context = browser.new_context(base_url=server.base_url, locale="pl-PL")
    page = context.new_page()
    page.goto("/auth/login")
    page.get_by_label("Adres e-mail").fill(USERS[ACCOUNTS[role]][0])
    page.get_by_label("Hasło", exact=True).fill(PASSWORD)
    page.get_by_role("button", name="Zaloguj się").click()
    page.wait_for_url("**/matches")
    state = str(folder / f"{role}.json")
    context.storage_state(path=state)
    context.close()
    return state


def settle(page) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except PlaywrightError:  # a screen with a player may keep the network busy
        pass
    page.wait_for_timeout(400)


def check(page, problems: list[str], shot: Path) -> list[str]:
    found = list(problems)
    problems.clear()
    overflow = page.evaluate(OVERFLOW_JS)
    if overflow["scroll"] > 1:
        found.append(f"horizontal scroll: {overflow['scroll']}px")
    found.extend(f"outside the screen: {item}" for item in overflow["found"])
    page.screenshot(path=str(shot), full_page=True, animations="disabled")
    return found


def visit(browser, server: Server, state: str | None, width: str, theme: str, url: str, steps: list[str],
          name: str, out: Path) -> list[tuple[str, list[str]]]:
    context = browser.new_context(base_url=server.base_url, locale="pl-PL", color_scheme=theme,
                                  storage_state=state, **VIEWPORTS[width])
    context.add_init_script(f"localStorage.setItem('ref-clips-theme', '{theme}')")
    context.set_default_timeout(10_000)
    page = context.new_page()
    problems: list[str] = []
    page.on("pageerror", lambda error: problems.append(f"page error: {error}"))

    # A signed-out visitor's screens ask who is signed in; that 401 is the expected answer.
    def expected(status: int, url: str) -> bool:
        return state is None and status == 401 and url.endswith("/api/frontend/session")

    page.on("console", lambda m: m.type == "error" and not (state is None and "401" in m.text)
            and problems.append(f"console: {m.text[:200]}"))
    page.on("response", lambda r: r.status >= 400 and not expected(r.status, r.url) and problems.append(
        f"HTTP {r.status}: {r.url.removeprefix(server.base_url)}"))
    results = []
    try:
        page.goto(url)
        settle(page)
        results.append((f"{name}.png", check(page, problems, out / f"{name}.png")))
        for number, step in enumerate(steps, 1):
            shot = f"{name}_{number}.png"
            try:
                if step.startswith("wait:"):
                    page.wait_for_timeout(int(step.removeprefix("wait:")))
                else:
                    page.locator(step).first.click()
                    settle(page)
                results.append((shot, check(page, problems, out / shot)))
            except PlaywrightError as exc:
                results.append((shot, [f"step failed: {step}: {str(exc).splitlines()[0]}"]))
                break
    except PlaywrightError as exc:
        results.append((f"{name}.png", [*problems, f"could not check: {str(exc).splitlines()[0]}"]))
    finally:
        context.close()
    return results


def choose(value: str, allowed) -> list[str]:
    chosen = [part for part in value.split(",") if part]
    if unknown := sorted(set(chosen) - set(allowed)):
        raise SystemExit(f"Unknown value: {', '.join(unknown)}; choose from {', '.join(allowed)}")
    return chosen


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("routes", nargs="*")
    parser.add_argument("--roles", default=",".join((*MEMBERS, "anonymous")))
    parser.add_argument("--widths", default=",".join(VIEWPORTS))
    parser.add_argument("--themes", default="light,dark")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    roles = choose(args.roles, (*ACCOUNTS, "anonymous"))
    widths, themes = choose(args.widths, VIEWPORTS), choose(args.themes, ("light", "dark"))
    dist = ROOT / "frontend" / "dist"
    if not (dist / "index.html").exists():
        print("Brak frontend/dist: cd frontend && npm run build", file=sys.stderr)
        return 2
    out = (args.out or Path(tempfile.gettempdir()) / "refclips-ui-check" / time.strftime("%Y%m%d-%H%M%S")).resolve()
    out.mkdir(parents=True, exist_ok=True)

    screens = []
    for route in args.routes or SCREENS:
        path, _, steps = route.partition("@")
        # A route that is not on the list is checked in every requested role.
        screens.append((path, [s for s in steps.split("|") if s], SCREENS.get(path, (*MEMBERS, "anonymous"))))

    workdir = Path(tempfile.mkdtemp(prefix="refclips-ui-"))
    server = Server(workdir, make_sample_video(workdir / "sample.mp4"), dist)
    report, views = [], 0
    try:
        server.start()
        ids = seed(server)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            states = {role: log_in(browser, server, role, workdir) for role in roles if role in ACCOUNTS}
            for index, (path, steps, screen_roles) in enumerate(screens, 1):
                url = path.format(**ids)
                slug = path.strip("/").replace("/", "-").replace("{", "").replace("}", "") or "root"
                for role in (r for r in roles if r in screen_roles):
                    for width in widths:
                        for theme in themes:
                            name = f"{index:02d}-{slug}__{role}-{width}-{theme}"
                            for shot, problems in visit(browser, server, states.get(role), width, theme, url,
                                                        steps, name, out):
                                views += 1
                                if problems:
                                    report.append({"view": shot, "route": path, "role": role,
                                                   "problems": sorted(set(problems))})
            browser.close()
    finally:
        server.stop()
        shutil.rmtree(workdir, ignore_errors=True)

    (out / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps({"checked": views, "with_problems": len(report), "screenshots": str(out), "report": report},
                     ensure_ascii=False, indent=2))
    return 1 if report else 0


if __name__ == "__main__":
    sys.exit(main())
