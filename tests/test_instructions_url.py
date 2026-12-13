"""Hosted instructions URL: prose stays prose, a JSON response becomes a template.

The fetches go to a local HTTP server on 127.0.0.1, which the autouse guard in
conftest allows, so the real urllib path (Content-Type header, redirects,
timeout) is exercised without touching the internet.
"""

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from notify_human_mcp import config

FILE_ENV = "NOTIFY_HUMAN_INSTRUCTIONS_FILE"
URL_ENV = "NOTIFY_HUMAN_INSTRUCTIONS_URL"

GOOD = {
    "header": "{time} | {repo} — {title} {status_emoji}",
    "lines": ["{ticket_line}", "model: {model} | Machine: {machine}"],
    "statuses": {"done": "✅", "blocked": "🛑"},
    "max_chars": 1000,
}
OTHER = {
    "header": "{status_emoji} {title}",
    "lines": [],
    "statuses": {"finished": "🎉"},
    "max_chars": 200,
}
PROSE = "Be terse. Status line first, then the ask."


class _Host:
    """Local stand-in for a server hosting instructions files.

    `routes` maps a path to `(body_bytes, content_type)`. Every request path is
    recorded, so a test can prove the URL was never fetched.
    """

    def __init__(self, routes):
        self.routes = routes
        self.requests = []
        host = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                host.requests.append(self.path)
                entry = host.routes.get(self.path)
                if entry is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                body, content_type = entry
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):  # silence the server
                pass

        self._handler = _Handler

    def __enter__(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        addr, port = self.server.server_address[:2]
        self.base = f"http://{addr}:{port}"
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def url(self, path):
        return f"{self.base}{path}"


def _dead_url():
    """A URL on a port that is guaranteed to refuse the connection."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}/instructions.json"


# --- a JSON response is a template ------------------------------------------


def test_json_path_over_url_resolves_to_template_mode():
    routes = {"/team.json": (json.dumps(GOOD).encode(), "application/json")}
    with _Host(routes) as host:
        r = config.resolve_instructions({URL_ENV: host.url("/team.json")})
    assert r.mode == "template"
    assert r.error is None
    assert r.template["statuses"] == {"done": "✅", "blocked": "🛑"}
    assert r.source == f"template:{host.base}/team.json"
    assert "done" in r.text and "blocked" in r.text  # generated guidance


def test_json_content_type_over_url_resolves_to_template_mode():
    # No `.json` in the path: the server's Content-Type decides.
    body = json.dumps(OTHER).encode()
    routes = {"/latest": (body, "application/json; charset=utf-8")}
    with _Host(routes) as host:
        r = config.resolve_instructions({URL_ENV: host.url("/latest")})
    assert r.mode == "template"
    assert r.template["statuses"] == {"finished": "🎉"}


def test_json_path_overrides_a_text_content_type():
    # Some hosts (raw gist, plain nginx) label JSON as text/plain; the path wins.
    routes = {"/team.json": (json.dumps(GOOD).encode(), "text/plain")}
    with _Host(routes) as host:
        r = config.resolve_instructions({URL_ENV: host.url("/team.json")})
    assert r.mode == "template"


def test_url_template_validates_with_the_file_rules():
    # Same validator, same complaint: a header-only body is not a template.
    routes = {"/team.json": (json.dumps({"header": "{title}"}).encode(), "")}
    with _Host(routes) as host:
        r = config.resolve_instructions({URL_ENV: host.url("/team.json")})
    assert r.mode == "prose"
    assert r.template is None
    assert r.error and "statuses" in r.error


# --- a template that fails validation falls through to the default ----------


@pytest.mark.parametrize(
    ("path", "body", "content_type"),
    [
        ("/team.json", b"{oops", "text/plain"),
        ("/team.json", json.dumps({"header": "{title}"}).encode(), "application/json"),
        ("/instructions.md", b"be terse", "application/json"),
    ],
)
def test_bad_template_url_falls_through_to_default(path, body, content_type):
    # An unusable template never reaches the LLM as half-parsed JSON: the URL is
    # skipped and the built-in default is used, with the reason reported loudly.
    with _Host({path: (body, content_type)}) as host:
        env = {URL_ENV: host.url(path)}
        r = config.resolve_instructions(env)
        text, source = config.load_instructions(env)
    assert r.mode == "prose"
    assert r.source == "default"
    assert r.text == config.DEFAULT_INSTRUCTIONS
    assert (text, source) == (config.DEFAULT_INSTRUCTIONS, "default")
    assert r.error and host.url(path) in r.error


def test_unreachable_template_url_falls_through_to_default():
    r = config.resolve_instructions({URL_ENV: _dead_url()})
    assert r.mode == "prose"
    assert r.source == "default"
    assert r.text == config.DEFAULT_INSTRUCTIONS
    assert r.error is None  # nothing was claimed to be a template; nothing to warn


def test_404_falls_through_to_default():
    with _Host({}) as host:
        r = config.resolve_instructions({URL_ENV: host.url("/team.json")})
    assert r.mode == "prose"
    assert r.source == "default"
    assert r.text == config.DEFAULT_INSTRUCTIONS
    assert r.error is None


# --- prose URLs behave exactly as before ------------------------------------


def test_prose_url_is_unchanged():
    routes = {"/i.md": (PROSE.encode(), "text/markdown; charset=utf-8")}
    with _Host(routes) as host:
        env = {URL_ENV: host.url("/i.md")}
        r = config.resolve_instructions(env)
        text, source = config.load_instructions(env)
    assert r.mode == "prose"
    assert r.template is None
    assert r.error is None
    assert r.source == "url"
    assert r.text == PROSE
    assert (text, source) == (PROSE, "url")


def test_plain_text_url_without_json_is_prose():
    routes = {"/latest": (PROSE.encode(), "text/plain")}
    with _Host(routes) as host:
        r = config.resolve_instructions({URL_ENV: host.url("/latest")})
    assert (r.mode, r.source, r.text) == ("prose", "url", PROSE)


# --- the file still outranks the URL ----------------------------------------


def test_json_file_wins_over_url_template(tmp_path):
    local = tmp_path / "local.json"
    local.write_text(json.dumps(GOOD), encoding="utf-8")
    routes = {"/team.json": (json.dumps(OTHER).encode(), "application/json")}
    with _Host(routes) as host:
        r = config.resolve_instructions(
            {FILE_ENV: str(local), URL_ENV: host.url("/team.json")}
        )
    assert r.mode == "template"
    assert r.template["statuses"] == {"done": "✅", "blocked": "🛑"}  # the file's
    assert r.source == f"template:{local}"


def test_prose_file_wins_over_url_and_the_url_is_not_fetched(tmp_path):
    md = tmp_path / "x.md"
    md.write_text(PROSE, encoding="utf-8")
    with _Host({"/team.json": (json.dumps(GOOD).encode(), "application/json")}) as host:
        r = config.resolve_instructions(
            {FILE_ENV: str(md), URL_ENV: host.url("/team.json")}
        )
    assert (r.mode, r.source, r.text) == ("prose", "file", PROSE)
    assert host.requests == []
