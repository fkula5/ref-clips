"""app/frontend_shell.py answers every browser navigation with the Vue shell, except the paths the server owns
(`SERVER_OWNED`) and the legacy addresses it redirects (`ALIASES`). There is no route table to keep in step; this
test parses frontend/src/router/index.ts and checks the contract between the two sides:

* every Vue route path (sample values for its params) gets the shell, and an unknown path gets it too, so the
  router's catch-all can render the "not found" page;
* every server GET route is either owned by the server (files, API, redirects: answered by FastAPI even for
  `Accept: text/html`, which browsers send when they open a link) or a JSON twin of a Vue page. A new route that
  is neither fails here: decide whether it must be added to `SERVER_OWNED`;
* every alias target is a real Vue route.
"""
import ast
import itertools
import re
from pathlib import Path

import pytest

from fastapi.testclient import TestClient
from starlette.responses import JSONResponse

from app.frontend_shell import ALIASES, SERVER_OWNED, VueShell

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


SHELL = "<div id='app'></div>"


@pytest.fixture(scope="module")
def vue_paths() -> list[str]:
    return router_paths()


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    directory = tmp_path_factory.mktemp("dist")
    (directory / "index.html").write_text(SHELL, encoding="utf-8")

    async def downstream(scope, receive, send):
        await JSONResponse({"path": scope["path"]})(scope, receive, send)

    return TestClient(VueShell(downstream, directory=directory))


def served_by_shell(client, path: str) -> bool:
    response = client.get(path, headers={"Accept": "text/html"}, follow_redirects=False)
    return response.status_code == 200 and response.text == SHELL


def test_every_vue_route_gets_the_shell(client, vue_paths):
    missing = [s for path in vue_paths if not CATCH_ALL.search(path) for s in samples(path)
               if not served_by_shell(client, s)]
    assert not missing, f"Vue routes that do not get the shell: {missing}"


def test_the_router_has_a_catch_all_not_found_route(vue_paths):
    assert any(CATCH_ALL.search(path) for path in vue_paths)


@pytest.mark.parametrize("path", ["/", "/no-such-page", "/matches/abc", "/clips/12/unknown", "/a/b/c/d"])
def test_an_unknown_path_gets_the_shell(client, path):
    assert served_by_shell(client, path)


def test_alias_targets_are_vue_routes(vue_paths):
    regexes = [router_regex(p) for p in vue_paths if not CATCH_ALL.search(p)]
    broken = []
    for pattern, replacement in ALIASES:
        for sample in regex_samples(pattern.pattern):
            target = pattern.sub(replacement, sample).partition("#")[0]
            if not any(r.fullmatch(target) for r in regexes):
                broken.append((sample, target))
    assert not broken, f"ALIASES redirect to paths the Vue router does not know: {broken}"


# JSON endpoints of the Vue app that have no page at their address: a browser navigation there shows "not found".
DATA_ONLY = re.compile(r"/(?:clips|matches)/\{(?:clip|match)_id\}/comments|/notifications/bell")


def server_get_routes() -> list[str]:
    from app.main import app

    paths = []
    for included in app.routes:
        for route in (included.original_router.routes if hasattr(included, "original_router") else [included]):
            path = getattr(route, "path", None)
            if path and "GET" in (getattr(route, "methods", None) or ()):
                paths.append(path)
    assert len(paths) > 40
    return paths


def test_every_server_get_route_is_owned_by_the_server_or_is_a_json_twin_of_a_page(client, vue_paths):
    regexes = [router_regex(p) for p in vue_paths if not CATCH_ALL.search(p)]
    unclassified = []
    for path in server_get_routes():
        sample = re.sub(r"\{[^}]*\}", "12", path)
        if SERVER_OWNED.fullmatch(sample):
            assert client.get(sample, headers={"Accept": "text/html"}).json() == {"path": sample}, path
        elif not (any(r.fullmatch(sample) for r in regexes) or any(p.fullmatch(sample) for p, _ in ALIASES)
                  or DATA_ONLY.fullmatch(path)):
            unclassified.append(path)
    assert not unclassified, ("GET routes with no Vue page: if they serve a file or redirect, add them to "
                              f"frontend_shell.SERVER_OWNED, otherwise to DATA_ONLY here: {sorted(unclassified)}")


def test_server_owned_routes_never_shadow_a_vue_page(vue_paths):
    shadowed = [s for path in vue_paths if not CATCH_ALL.search(path) for s in samples(path)
                if SERVER_OWNED.fullmatch(s)]
    assert not shadowed, f"Vue pages matched by frontend_shell.SERVER_OWNED: {shadowed}"
