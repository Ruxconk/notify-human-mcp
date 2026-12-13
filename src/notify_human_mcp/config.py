"""Configuration: where to post (webhook) and what instructions to hand the LLM.

Everything comes from the environment so each install configures itself in the
client's MCP config block. No config files, no legacy variable names.
"""

from __future__ import annotations

import os
import urllib.error
import urllib.parse
import urllib.request

from . import USER_AGENT
from . import template as template_mod

WEBHOOK_URL_ENV = "NOTIFY_HUMAN_WEBHOOK_URL"
INSTRUCTIONS_FILE_ENV = "NOTIFY_HUMAN_INSTRUCTIONS_FILE"
INSTRUCTIONS_URL_ENV = "NOTIFY_HUMAN_INSTRUCTIONS_URL"

#: Seconds to wait for a hosted instructions URL before giving up.
INSTRUCTIONS_URL_TIMEOUT = 10

#: Fallback instructions when neither the file nor the URL yields text.
DEFAULT_INSTRUCTIONS = (
    "You have the `notify-human` tool. Use it whenever the human's attention is "
    "needed: you are blocked, you need a decision or missing information, something "
    "important happened mid-task, you finished a task, or the user asked to be "
    "pinged. One message per event.\n\n"
    "Format the message as Discord markdown:\n"
    "1. A one-line status first (done / blocked / needs input / heads-up).\n"
    "2. Short bullets of what is relevant — no walls of text.\n"
    "3. What you need from the human, if anything.\n\n"
    "Keep it under 1000 characters. Do not paste raw logs or diffs."
)


def get_webhook_url(env=None):
    """Return the Discord webhook URL from the environment, or None if unset."""
    env = os.environ if env is None else env
    if not isinstance(env, dict) and not hasattr(env, "get"):
        return None
    url = (env.get(WEBHOOK_URL_ENV) or "").strip()
    return url or None


def _read_file(path):
    """Return the file's text, or None if it cannot be read or is blank."""
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError):
        return None
    return text.strip() or None


def _fetch(url):
    """Return `(text, content_type)` for `url`, or `(None, "")` on failure.

    Only I/O and decode failures fall through to the next source. Programming
    errors (and the test suite's socket guard) must propagate, not be mistaken
    for an unreachable URL. The response headers are read defensively: a mocked
    response may not carry any.
    """
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT}, method="GET"
        )
        with urllib.request.urlopen(req, timeout=INSTRUCTIONS_URL_TIMEOUT) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            headers = getattr(resp, "headers", None)
            content_type = (headers.get("Content-Type") or "") if headers else ""
    except (OSError, ValueError, UnicodeDecodeError):
        return None, ""
    return (body.strip() or None), content_type


def _looks_like_template(url, content_type):
    """True when a hosted response must be read as a JSON template.

    Either signal is enough: the URL path ends in `.json`, or the server says
    so (`Content-Type` contains `json`). Anything else is prose, so a hosted
    `.md` file keeps behaving exactly as it did before template mode existed.
    """
    if "json" in (content_type or "").lower():
        return True
    return urllib.parse.urlsplit(url).path.lower().endswith(".json")


def _fetch_instructions(url):
    """Return `(prose_text, template, error)` for the hosted instructions URL.

    A `.json` path or a JSON `Content-Type` is parsed and validated with the
    same rules a `.json` file gets; a valid one comes back as `template`. An
    invalid one comes back as an `error` and no text: the URL is unusable, so
    the caller falls through to the built-in default instead of handing the LLM
    half-parsed JSON.
    """
    if not url:
        return None, None, None
    text, content_type = _fetch(url)
    if not text:
        return None, None, None
    if not _looks_like_template(url, content_type):
        return text, None, None
    try:
        return None, template_mod.parse_template(text, url), None
    except template_mod.TemplateError as e:
        return None, None, f"ignored template {url}: {e}"


class Resolution:
    """Outcome of instruction resolution: which mode, and from where.

    `mode` is "prose" or "template". In template mode `template` holds the
    loaded template and `text` is generated guidance naming the statuses.
    `error` is a non-fatal problem found on the way (e.g. a broken template,
    file or URL, that forced prose mode) — the caller logs it loudly.
    """

    def __init__(self, mode, text, source, template=None, error=None):
        self.mode = mode
        self.text = text
        self.source = source
        self.template = template
        self.error = error


def _template_sibling(path):
    """The .json file beside a prose instructions file, or None."""
    sibling = os.path.splitext(path)[0] + ".json"
    return sibling if os.path.isfile(sibling) else None


def _error_text(errors):
    """Join the non-fatal problems found during resolution, or None."""
    return "; ".join(e for e in errors if e) or None


def resolve_instructions(env=None):
    """Resolve the instruction mode and text. See `Resolution`.

    The file named by NOTIFY_HUMAN_INSTRUCTIONS_FILE decides the mode by
    extension: `.json` is a template, anything else is prose. A `.json` file
    with the same stem beside a prose file takes precedence — if both exist,
    JSON wins. The hosted URL decides the mode the same way: a `.json` path or
    a JSON `Content-Type` is a template, anything else is prose. Either way the
    template is validated by the same rules, and one that fails to validate
    does NOT silently downgrade: its source is skipped and `error` says why, so
    the startup log is loud and the LLM is never handed broken JSON.
    """
    env = os.environ if env is None else env
    if not isinstance(env, dict) and not hasattr(env, "get"):
        return Resolution("prose", DEFAULT_INSTRUCTIONS, "default")

    errors = []
    path = (env.get(INSTRUCTIONS_FILE_ENV) or "").strip()

    json_path = None
    if path:
        if path.lower().endswith(".json"):
            json_path = path if os.path.isfile(path) else None
        else:
            json_path = _template_sibling(path)

    if json_path:
        try:
            tmpl = template_mod.load_template(json_path)
        except template_mod.TemplateError as e:
            errors.append(f"ignored template {json_path}: {e}")
        else:
            return Resolution(
                "template",
                template_mod.build_llm_text(tmpl),
                f"template:{json_path}",
                template=tmpl,
            )

    if path:
        text = _read_file(path)
        if text:
            return Resolution("prose", text, "file", error=_error_text(errors))

    url = (env.get(INSTRUCTIONS_URL_ENV) or "").strip()
    url_text, url_template, url_error = _fetch_instructions(url)
    if url_error:
        errors.append(url_error)
    if url_template is not None:
        return Resolution(
            "template",
            template_mod.build_llm_text(url_template),
            f"template:{url}",
            template=url_template,
            error=_error_text(errors),
        )
    if url_text:
        return Resolution("prose", url_text, "url", error=_error_text(errors))

    return Resolution(
        "prose", DEFAULT_INSTRUCTIONS, "default", error=_error_text(errors)
    )


def load_instructions(env=None):
    """Resolve the standing instructions for the LLM.

    Prose view of `resolve_instructions`: sources are tried in order — local
    file -> hosted URL -> built-in default — and a missing file or an
    unreachable URL falls through to the next source, so a bad path never stops
    the server at process start. Non-I/O errors (real bugs) propagate instead
    of being mistaken for a missing source.

    Returns (text, source). Source is "file", "url", "default" or
    "template:<origin>"; in template mode the text is the generated guidance.
    """
    res = resolve_instructions(env)
    return res.text, res.source
