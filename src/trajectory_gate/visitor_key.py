"""A visitor's own Anthropic key, in tg serve's public mode: checked, used for one check, never kept.

The key arrives in the X-Anthropic-Key header of the request that starts a check,
never in a URL. The server checks it with GET /v1/models (which costs nothing),
then hands it to one Anthropic client for that check only. The client sends it to
api.anthropic.com and nowhere else; when the check ends the client is closed and
dropped, and with it the key. Nothing writes the key: no file, log, report,
recording or response, and `redact` takes it (and anything shaped like an
Anthropic key) out of every message that is shown or logged.

Spending is metered on the visitor's behalf. Every model call goes through a
`Meter` that knows the cap the visitor set: before a call it makes sure the spend
so far, plus the worst case of every call already under way and of this one,
stays within the cap, and stops the check otherwise. After the call it adds the
call's priced usage. Anthropic's errors (an invalid key, no credit, rate limits,
overload) stop the check with a sentence that says which.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import threading
import traceback
from collections.abc import Callable
from typing import Any, Self
from urllib.parse import urlsplit

from .gate import Stopped

ANTHROPIC = "https://api.anthropic.com"
HEADER = "X-Anthropic-Key"
CONSOLE = "https://console.anthropic.com/"
# Set by whoever runs the server, never by a visitor: a loopback address only (a local fake API in tests,
# or a local spending gate in front of the real one). Anything else is refused at start.
BASE_URL_VAR = "TG_ANTHROPIC_BASE_URL"
KEY_SHAPE = re.compile(r"sk-ant-[A-Za-z0-9_\-]+")
PRINTABLE = re.compile(r"^[\x21-\x7e]{8,256}$")
MASK = "[key]"
# Keys of the checks running now, so a log line can never carry one, whatever its shape.
_in_use: set[str] = set()
_in_use_lock = threading.Lock()


class KeyProblem(Exception):
    """The key cannot be used; the message is a sentence for the visitor, with Anthropic's own words where it gave any."""


# ---- where the key may go ---------------------------------------------------

def loopback_only(url: str) -> str:
    """`url` if it names this machine (127.0.0.0/8, ::1 or localhost) over http(s); ValueError otherwise.

    Private, link-local (169.254.169.254, the cloud metadata service) and public
    addresses are all refused: the key may only ever go to Anthropic, or through
    a process on this same machine that the operator runs.
    """
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host or parts.username or parts.password:
        raise ValueError(f"{BASE_URL_VAR} must be an http(s) address on this machine")
    if host != "localhost":
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is None or not ip.is_loopback:
            raise ValueError(f"{BASE_URL_VAR} may only name this machine (127.0.0.1, ::1 or localhost), not {host}")
    return url.rstrip("/")


def base_url() -> str:
    """Where model calls and the key check go: api.anthropic.com, or the loopback address the operator set."""
    override = os.environ.get(BASE_URL_VAR, "").strip()
    return loopback_only(override) if override else ANTHROPIC


# ---- the key itself -----------------------------------------------------------

def clean(raw: str | None) -> str:
    """The key as typed, trimmed; KeyProblem when there is none or it cannot be one. Never says what was typed."""
    key = (raw or "").strip()
    if not key:
        raise KeyProblem("Paste your Anthropic API key, or choose the stand-in, which needs none.")
    if not PRINTABLE.match(key):
        raise KeyProblem("That does not look like an Anthropic API key: a key is one line of letters, digits and dashes, "
                         "starting sk-ant-. Copy it again from console.anthropic.com.")
    return key


def redact(text: str, *keys: str | None) -> str:
    """`text` with the given keys, every key in use and anything shaped like an Anthropic key replaced by [key]."""
    with _in_use_lock:
        known = [k for k in (*keys, *_in_use) if k and len(k) >= 8]
    for k in sorted(known, key=len, reverse=True):
        text = text.replace(k, MASK)
    return KEY_SHAPE.sub(MASK, text)


class Holding:
    """While a check runs, its key is known to `redact`, so nothing logged can carry it; then forgotten."""

    def __init__(self, key: str) -> None:
        self.key = key

    def __enter__(self) -> Self:
        with _in_use_lock:
            _in_use.add(self.key)
        return self

    def __exit__(self, *exc: object) -> None:
        with _in_use_lock:
            _in_use.discard(self.key)
        self.key = ""


class RedactFilter(logging.Filter):
    """On every handler of the public server: messages and tracebacks lose any key before they are written."""

    def filter(self, record: logging.LogRecord) -> bool:
        text = record.getMessage()
        if record.exc_info:
            text += "\n" + "".join(traceback.format_exception(*record.exc_info)).rstrip()
            record.exc_info = None
            record.exc_text = None
        if record.stack_info:
            text += "\n" + record.stack_info
            record.stack_info = None
        record.msg, record.args = redact(text), None
        return True


# ---- Anthropic's answers, in words ----------------------------------------------

def anthropic_message(body: Any) -> str:
    """The message from an Anthropic error body ({"type": "error", "error": {"type": ..., "message": ...}})."""
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if body.get("message"):
            return str(body["message"])
    return ""


def explain(status: int, message: str = "", key: str | None = None) -> str:
    """What an Anthropic error means for the visitor, with Anthropic's own words, minus any key."""
    said = redact(" ".join(message.split())[:240], key)
    quoted = f": “{said}”" if said else ""
    if status == 401:
        return f"Anthropic did not accept this key (401{quoted}). Check it, or make a new one, at console.anthropic.com."
    if status == 403:
        return f"Anthropic refused this key for this request (403{quoted})."
    if status == 404:
        return f"Anthropic does not offer that model to this key (404{quoted})."
    if status == 400 and "credit balance" in message.lower():
        return (f"Your Anthropic account has no credit left (400{quoted}). Add credit at console.anthropic.com "
                "(Plans & Billing), then run the check again.")
    if status == 429:
        return f"Anthropic is rate limiting this key (429{quoted}). Wait a minute, then try again."
    if status == 529:
        return f"Anthropic is overloaded right now (529{quoted}). Try again in a few minutes."
    if status >= 500:
        return f"Anthropic answered with an error ({status}{quoted}). Try again shortly."
    return f"Anthropic refused the request ({status}{quoted})."


def check(key: str, *, timeout: float = 10.0) -> None:
    """Check the key with GET /v1/models, which costs nothing. KeyProblem says why it cannot be used.

    It goes through the same SDK client as the check's model calls, so both carry the key the same way."""
    import anthropic

    with client(key, retries=0, timeout=timeout) as c:
        try:
            c.models.list(limit=1)
        except anthropic.APIStatusError as exc:
            body = exc.body if isinstance(exc.body, dict) else None
            raise KeyProblem(explain(exc.status_code, anthropic_message(body), key)) from None
        except anthropic.APIConnectionError:
            raise KeyProblem("Could not reach api.anthropic.com from the server to check the key. Try again shortly.") from None


def client(key: str, *, retries: int = 2, timeout: float = 60.0) -> Any:
    """An Anthropic client for one check: this key, Anthropic's address, two retries, a minute a call."""
    import anthropic

    return anthropic.Anthropic(api_key=key, base_url=base_url(), max_retries=retries, timeout=timeout)


# ---- spending -------------------------------------------------------------------

class Meter:
    """The spend of one check on the visitor's key, kept within their cap.

    `begin` is called before each model call and stops the check (raises Stopped)
    when the spend so far, plus the worst case of the calls under way and of this
    one, would pass the cap. The worst case of a call is twice the dearest call
    seen so far (a conversation's later calls carry more of it), or `guess` before
    the first; until the first call has been priced, the others wait for it.
    """

    def __init__(self, cap_usd: float, stop: threading.Event, *, guess_usd: float,
                 on_spend: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.cap, self.stop, self.guess, self.on_spend = cap_usd, stop, guess_usd, on_spend
        self.lock = threading.Condition()
        self.usd = 0.0
        self.tokens = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
        self.calls = 0
        self.in_flight = 0
        self.dearest = 0.0
        self.reason: str | None = None

    def begin(self) -> None:
        with self.lock:
            while self.calls == 0 and self.in_flight > 0 and self.reason is None and not self.stop.is_set():
                self.lock.wait(0.5)  # the first call sets the price of a call; the others wait for it
            if self.reason is not None or self.stop.is_set():
                raise Stopped
            worst = max(2 * self.dearest, self.guess)
            if self.usd + (self.in_flight + 1) * worst > self.cap:
                self.reason = (f"Stopped before the next model call could pass your cap of ${self.cap:.2f}: "
                               f"{dollars(self.usd)} spent on your key.")
                self.stop.set()
                raise Stopped
            self.in_flight += 1

    def end(self, usage: Any | None) -> None:
        with self.lock:
            self.in_flight -= 1
            self.lock.notify_all()
            if usage is None:
                return
            if usage.cost_usd is None:  # an unpriced call: the cap cannot be kept, so nothing more runs
                self.reason = "Stopped: this model's calls have no price in the table, so your cap could not be kept."
                self.stop.set()
                return
            self.usd += usage.cost_usd
            self.dearest = max(self.dearest, usage.cost_usd)
            self.calls += 1
            for name, value in (("input", usage.input_tokens), ("output", usage.output_tokens),
                                ("cache_read", usage.cache_read_tokens), ("cache_write", usage.cache_write_tokens)):
                self.tokens[name] += value or 0
            spent = self.summary()
        if self.on_spend:
            self.on_spend(spent)

    def fail(self, reason: str) -> None:
        with self.lock:
            if self.reason is None:
                self.reason = reason
            self.stop.set()
            self.lock.notify_all()

    def summary(self) -> dict[str, Any]:
        return {"usd": round(self.usd, 6), "calls": self.calls, "tokens": dict(self.tokens), "cap_usd": self.cap,
                "text": spend_text(self.usd, self.tokens, self.cap)}


def dollars(usd: float) -> str:
    return f"${usd:.4f}" if usd < 1 else f"${usd:.2f}"


def spend_text(usd: float, tokens: dict[str, int], cap: float) -> str:
    total_in = tokens["input"] + tokens["cache_read"] + tokens["cache_write"]
    return (f"{dollars(usd)} spent on your key, of your ${cap:.2f} cap: {total_in:,} tokens in "
            f"({tokens['cache_read']:,} of them cache reads), {tokens['output']:,} out.")


class MeteredLLM:
    """A model whose every call goes through the meter; Anthropic's errors stop the check with a plain sentence."""

    def __init__(self, inner: Any, meter: Meter) -> None:
        self.inner, self.meter = inner, meter
        self.provider, self.model = inner.provider, inner.model

    @property
    def spec(self) -> str:
        return f"{self.provider}:{self.model}"

    def complete(self, **kwargs: Any) -> Any:
        import anthropic

        self.meter.begin()
        usage = None
        try:
            response = self.inner.complete(**kwargs)
            usage = response.usage
            return response
        except anthropic.APIStatusError as exc:
            body = exc.body if isinstance(exc.body, dict) else None
            self.meter.fail(explain(exc.status_code, anthropic_message(body) or "", None))
            raise Stopped from None
        except anthropic.APIConnectionError:
            self.meter.fail("Lost the connection to Anthropic during the check. Try again shortly.")
            raise Stopped from None
        finally:
            self.meter.end(usage)
