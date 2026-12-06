"""app/frontend_shell.py keeps a hand-written copy of the Vue route table (`ROUTES`, `ALIASES`). This test parses
frontend/src/router/index.ts and checks that the two stay in step:

* every Vue route path (sample values for its params) is answered by the shell (`ROUTES.fullmatch`);
* every concrete path `ROUTES` can produce (enumerated from the regex) is a real Vue route, not the catch-all;
* every alias target is served by the shell.

Allowlisted: the `:pathMatch(.*)*` catch-all, which renders the Vue "not found" page and must NOT be served
for arbitrary paths (the server-rendered pages own them).
"""
import ast
import itertools
import re
from pathlib import Path

import pytest

from app.frontend_shell import ALIASES, ROUTES

ROUTER = Path(__file__).resolve().parents[1] / "frontend" / "src" / "router" / "index.ts"
CATCH_ALL = re.compile(r"\(\.\*\)\*")
STRING = r"""'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*\""""


def _strip_comments(source: str) -> str:
    source = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    return re.sub(r"(?m)^\s*//.*$", "", source)


def _literal(token: str) -> str:
    return ast.literal_eval(token)


def _matching_bracket(source: str, start: int) -> int:
    depth = 0
    for index in range(start, len(source)):
        char = source[index]
        if char in "[(":
            depth += 1
        elif char in "])":
            depth -= 1
            if depth == 0:
                return index
    raise AssertionError("unbalanced brackets in router/index.ts")


def _join(parent: str, path: str) -> str:
    if path.startswith("/"):
        return path
    return (parent.rstrip("/") + "/" + path).rstrip("/") or "/"


def router_paths() -> list[str]:
    """Absolute path patterns of every route declared in the router (children joined to their parents)."""
    source = _strip_comments(ROUTER.read_text(encoding="utf-8"))
    assert not re.search(r"\bpath:\s*`", source), "template-literal paths are not supported by this parser"

    declared = [(m.start(), _literal(m.group(1))) for m in re.finditer(rf"\bpath:\s*({STRING})", source)]
    children_ranges = []
    for m in re.finditer(r"\bchildren:\s*\[", source):
        parent = [path for pos, path in declared if pos < m.start()][-1]
        children_ranges.append((m.end() - 1, _matching_bracket(source, m.end() - 1), parent))

    paths = []
    for position, path in declared:
        enclosing = [r for r in children_ranges if r[0] < position < r[1]]
        # Relative paths outside any `children` (the `formerRoutes` table spread into the root's children) hang off "/".
        parent = max(enclosing, key=lambda r: r[0])[2] if enclosing else "/"
        paths.append(_join(parent, path))

    block = re.search(r"const formerPaths = \[(.*?)\] as const", source, flags=re.S)
    assert block, "formerPaths table not found in router/index.ts"
    for m in re.finditer(rf"\[\s*({STRING})\s*,\s*(?:{STRING})\s*,?\s*\]", block.group(1)):
        paths.append(_join("/", _literal(m.group(1))))

    assert len(paths) > 20 and "/matches" in paths and "/mecze" in paths, f"router parsing looks broken: {paths}"
    return paths


PARAM = re.compile(r":(\w+)(?:\(((?:[^()\\]|\\.)*)\))?([?*+]?)")
TOKEN_SAMPLE = "aB3_-x"


def _param_values(pattern: str | None) -> list[str]:
    if pattern is None:
        return [TOKEN_SAMPLE]
    if pattern == r"\d+":
        return ["12"]
    if re.fullmatch(r"[\w-]+(?:\|[\w-]+)*", pattern):
        return pattern.split("|")
    raise AssertionError(f"unsupported route param pattern {pattern!r}: teach _param_values about it")


def samples(path: str) -> list[str]:
    """Concrete URLs for a vue-router path: every alternative of an enum param, with and without optional ones."""
    options = []
    for segment in path.strip("/").split("/") if path != "/" else []:
        m = PARAM.fullmatch(segment)
        if m:
            values = _param_values(m.group(2))
            options.append(([None] if m.group(3) == "?" else []) + values)
        else:
            assert ":" not in segment, f"unsupported route segment {segment!r}"
            options.append([segment])
    return ["/" + "/".join(part for part in combo if part is not None) for combo in itertools.product(*options)]


def router_regex(path: str) -> re.Pattern:
    """Regex equivalent of a vue-router path, for checking that a URL is handled by a route."""
    if path == "/":
        return re.compile("/")
    parts = []
    for segment in path.strip("/").split("/"):
        m = PARAM.fullmatch(segment)
        if not m:
            parts.append("/" + re.escape(segment))
            continue
        inner = m.group(2) if m.group(2) is not None else "[^/]+"
        parts.append(f"(?:/(?:{inner}))?" if m.group(3) == "?" else f"/(?:{inner})")
    return re.compile("".join(parts))


def regex_samples(pattern: str) -> list[str]:
    """Every concrete string a regex of literals, classes, groups, branches and ?/+ repeats can match (one repeat)."""
    from re import _parser as sre

    def render(items) -> list[str]:
        results = [""]
        for op, arg in items:
            options = alternatives(op, arg)
            results = [a + b for a in results for b in options]
        return results

    def alternatives(op, arg) -> list[str]:
        name = str(op)
        if name == "LITERAL":
            return [chr(arg)]
        if name == "IN":
            first_op, first_arg = arg[0]
            if str(first_op) == "LITERAL":
                return [chr(first_arg)]
            if str(first_op) == "RANGE":
                return [chr(first_arg[0])]
            if str(first_op) == "CATEGORY":
                return ["7"]
        if name == "SUBPATTERN":
            return render(arg[3])
        if name == "BRANCH":
            return [s for branch in arg[1] for s in render(branch)]
        if name in ("MAX_REPEAT", "MIN_REPEAT"):
            low, _high, body = arg
            once = render(body)
            return ([""] if low == 0 else []) + once
        raise AssertionError(f"unsupported regex construct {name} in ROUTES: teach regex_samples about it")

    return sorted(set(render(sre.parse(pattern))))


@pytest.fixture(scope="module")
def vue_paths() -> list[str]:
    return router_paths()


def test_every_vue_route_is_served_by_the_shell(vue_paths):
    missing = []
    for path in vue_paths:
        if CATCH_ALL.search(path):
            continue
        missing += [s for s in samples(path) if not ROUTES.fullmatch(s)]
    assert not missing, f"Vue routes not matched by frontend_shell.ROUTES: {missing}"


def test_every_shell_route_exists_in_the_vue_router(vue_paths):
    regexes = [router_regex(p) for p in vue_paths if not CATCH_ALL.search(p)]
    produced = regex_samples(ROUTES.pattern)
    assert len(produced) > 50
    unknown = [s for s in produced if not any(r.fullmatch(s) for r in regexes)]
    assert not unknown, f"frontend_shell.ROUTES serves paths the Vue router does not know: {unknown}"


def test_alias_targets_are_served_by_the_shell():
    broken = []
    for pattern, replacement in ALIASES:
        for sample in regex_samples(pattern.pattern):
            target = pattern.sub(replacement, sample).partition("#")[0]
            if not ROUTES.fullmatch(target):
                broken.append((sample, target))
    assert not broken, f"ALIASES redirect to paths the shell does not serve: {broken}"


# GET routes that stay on the server on a Vue host: JSON endpoints, files and downloads, the watch room's page
# (its own redirect logic) and the HTMX partials of the classic pages (only fetched with `HX-Request`).
SERVER_ONLY = re.compile(
    r"/health|/api/.*|/watch/\{room_id\}|/admin/activity/panel|/notifications/bell|/matches/\{match_id\}/videos-panel"
    r"|/(?:clips|matches)/\{(?:clip|match)_id\}/comments(?:/\{comment_id\})?"
    r"|.*/(?:download|file|stream|pdf|zip|clip)|/clips/export\.zip|/s/\{code\}/.*|/uploads/.*"
)


def test_no_classic_page_is_left_reachable_on_a_vue_host():
    import os
    import tempfile
    os.environ.setdefault("REFCLIPS_DATA_DIR", tempfile.mkdtemp())
    from app.main import app

    leftovers = set()
    for included in app.routes:
        for route in (included.original_router.routes if hasattr(included, "original_router") else [included]):
            path = getattr(route, "path", None)
            if not path or "GET" not in (getattr(route, "methods", None) or ()) or SERVER_ONLY.fullmatch(path):
                continue
            sample = re.sub(r"\{[^}]*\}", "12", path)
            if not ROUTES.fullmatch(sample) and not any(p.fullmatch(sample) for p, _ in ALIASES):
                leftovers.add(path)
    assert not leftovers, f"classic pages with no Vue page or redirect on a Vue host: {sorted(leftovers)}"
