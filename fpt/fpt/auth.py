"""``fpt auth login | status | logout``, and the one place fpt finds its credential.

Sign-in is the server's own OAuth flow: register a native client, then an
authorization-code grant with PKCE and a redirect to a listener on ``127.0.0.1``. The
server does not redirect to a loopback address by itself. It renders a hand-off page with
a Continue button (``routes/_loopback_callback_html.py``), so the listener hears back only
after the user clicks Continue, and never when the browser is on another machine.

A machine without a usable browser (over SSH, Linux with no display, or a browser that
will not open) signs in with the device authorization grant (RFC 8628) instead: fpt prints
a URL and a short code, and polls while the user approves in any browser.
``dev_docs/decisions/2026-11-15-device-grant-for-headless-sign-in.md`` says why both.

The token the server returns is an API key (``fp_live_…``) that lasts
``DEFAULT_OAUTH_TOKEN_DAYS``. There is no refresh grant and no revocation endpoint, so an
expired or refused key ends in exit code 5 and the hint to log in again.

Where the key lives, in the order :func:`resolve_credential` reads them:

1. ``FPT_API_KEY`` in the environment, for CI and scripts. It wins over a stored login.
2. The OS keychain, through ``keyring`` (macOS Keychain, Windows Credential Manager,
   Linux Secret Service).
3. A file, ``credentials.json`` in fpt's config directory, mode ``0600``, used when the
   keychain cannot take the key: no keyring backend (headless Linux), or one that refuses
   the write (a locked macOS login keychain over SSH). Login says why when it falls back.

When the last login went to the file, the file is read before the keychain, so a key an
earlier login left in a keychain that now refuses writes cannot shadow the newer one. If
that file has since been deleted by hand, the keychain's key is still used.

Each is keyed by the server's origin, so a staging login and a production login coexist.
Facts about a login that are not secret (who, the key's public ``key_prefix``, when it
expires, where it is stored) go in ``auth.json`` beside it.

No command prints a credential. ``auth status`` reports the key by its ``key_prefix``,
the label the server already lists and logs it under, and nothing else of it.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import os
import queue
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, TextIO, cast

from fpt.client import build_request
from fpt.exit_codes import EXIT_CODES_HELP, ExitCode
from fpt.output import FptError, emit, envelope

API_KEY_ENV = "FPT_API_KEY"
SERVER_ENV = "FPT_SERVER_URL"
CONFIG_DIR_ENV = "FPT_CONFIG_DIR"
DEFAULT_SERVER = "https://mcp.finplan.tools"
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

KEYRING_SERVICE = "finplantools-fpt"
CLIENT_NAME = "fpt"
CALLBACK_PATH = "/callback"
# How long login waits for the listener, or for a device approval, before giving up.
LOGIN_TIMEOUT_SECONDS = 300
DEVICE_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"
# RFC 8628 §3.5: the interval when the server names none, and what slow_down adds to it.
DEVICE_POLL_SECONDS = 5
SLOW_DOWN_STEP_SECONDS = 5
HTTP_TIMEOUT_SECONDS = 30
# The auth answers are a few hundred bytes; a cap keeps a misbehaving server from filling memory.
MAX_RESPONSE_BYTES = 64 * 1024

SOURCE_ENV = "environment"
SOURCE_KEYCHAIN = "keychain"
SOURCE_FILE = "file"

_RELOGIN_ERROR_HINT = (
    "Run `fpt auth login` to sign in. Keys from sign-in last 30 days and cannot be "
    "refreshed. Do not paste a key into the conversation."
)


# ---------------------------------------------------------------------------
# Where things live
# ---------------------------------------------------------------------------


def server_origin(env: Mapping[str, str] | None = None) -> str:
    """The FinPlan server fpt signs in to: ``FPT_SERVER_URL``, else production."""
    source = os.environ if env is None else env
    value = source.get(SERVER_ENV, "").strip() or DEFAULT_SERVER
    not_a_server_url = FptError(
        ExitCode.VALIDATION,
        f"{SERVER_ENV} is not an http(s) URL: {value!r}",
        f"Set {SERVER_ENV} to the server's origin, e.g. {DEFAULT_SERVER}, or unset it.",
        source="environment",
    )
    try:
        # urlsplit rejects some hosts outright: an unclosed IPv6 bracket ("http://["),
        # or one that changes under NFKC normalization. A bad port ("https://x:abc")
        # raises only when it is read.
        parsed = urllib.parse.urlsplit(value)
        _ = parsed.port
    except ValueError as e:
        raise not_a_server_url from e
    if parsed.scheme not in ("https", "http") or not parsed.netloc:
        raise not_a_server_url
    # The key is a 30-day credential: never send it in cleartext beyond this machine.
    if parsed.scheme == "http" and parsed.hostname not in _LOOPBACK_HOSTS:
        raise FptError(
            ExitCode.VALIDATION,
            f"{SERVER_ENV} uses http for a host that is not this machine: {value!r}",
            "Use an https URL; plain http is allowed only for localhost, 127.0.0.1 or ::1.",
            source="environment",
        )
    return f"{parsed.scheme}://{parsed.netloc}"


def config_dir(env: Mapping[str, str] | None = None) -> Path:
    """fpt's own config directory: ``FPT_CONFIG_DIR``, else the platform's user config dir."""
    source = os.environ if env is None else env
    explicit = source.get(CONFIG_DIR_ENV, "").strip()
    if explicit:
        return Path(explicit).expanduser()
    if sys.platform == "win32":
        base = source.get("APPDATA", "").strip()
        return (Path(base) if base else Path.home() / "AppData" / "Roaming") / "fpt"
    xdg = source.get("XDG_CONFIG_HOME", "").strip()
    return (Path(xdg).expanduser() if xdg else Path.home() / ".config") / "fpt"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as handle:
            loaded: Any = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise FptError(
            ExitCode.LOCAL_IO,
            f"cannot read {str(path)!r}: {exc}",
            f"Delete {str(path)!r} and run `fpt auth login` again.",
            source="config",
        ) from exc
    return cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else {}


def _write_private_json(path: Path, data: dict[str, Any]) -> None:
    """Write ``data`` to ``path`` with mode 0600, created that way rather than chmod'ed after."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        # A leftover .tmp would keep its own, possibly looser, mode: start from a new file.
        tmp.unlink(missing_ok=True)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError as exc:
        raise FptError(
            ExitCode.LOCAL_IO,
            f"cannot write {str(path)!r}: {exc}",
            f"Check that {str(path.parent)!r} is writable.",
            source="config",
        ) from exc


# ---------------------------------------------------------------------------
# Credential stores
# ---------------------------------------------------------------------------


class Keychain:
    """The OS keychain through ``keyring``. ``available`` is False on a host with no backend."""

    def __init__(self) -> None:
        try:
            import keyring
            import keyring.errors
        except ImportError:  # pragma: no cover - keyring is a declared dependency
            self._keyring: Any = None
            return
        self._keyring = keyring
        self._errors: Any = keyring.errors

    @property
    def available(self) -> bool:
        """Whether a real keyring backend is configured (not the ``fail`` backend)."""
        if self._keyring is None:
            return False
        backend = self._keyring.get_keyring()
        return float(getattr(backend, "priority", 0)) > 0

    def get(self, origin: str) -> str | None:
        if not self.available:
            return None
        try:
            value: str | None = self._keyring.get_password(KEYRING_SERVICE, origin)
        except self._errors.KeyringError:
            return None
        return value

    def set(self, origin: str, token: str) -> str | None:
        """Store ``token``. Return None when stored, else why the keychain could not take it.

        The reason matters because the fixes differ: no backend at all (headless Linux)
        versus a keychain that exists but refused the write, as macOS does with -25308
        when the login keychain is locked in a session with no GUI (SSH, a remote shell).
        """
        if not self.available:
            return "no OS keychain is available"
        try:
            self._keyring.set_password(KEYRING_SERVICE, origin, token)
        except self._errors.KeyringError as exc:
            return f"the OS keychain refused it ({exc})"
        return None

    def delete(self, origin: str) -> bool:
        """Remove the stored token; True when there was one."""
        if not self.available:
            return False
        try:
            self._keyring.delete_password(KEYRING_SERVICE, origin)
        except self._errors.PasswordDeleteError:
            return False
        except self._errors.KeyringError:
            return False
        return True


class CredentialFile:
    """``credentials.json``, mode 0600, for when the keychain cannot take the key."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / "credentials.json"

    def get(self, origin: str) -> str | None:
        value = _read_json(self.path).get(origin)
        return value if isinstance(value, str) and value else None

    def set(self, origin: str, token: str) -> None:
        data = _read_json(self.path)
        data[origin] = token
        _write_private_json(self.path, data)

    def delete(self, origin: str) -> bool:
        data = _read_json(self.path)
        if origin not in data:
            return False
        del data[origin]
        if data:
            _write_private_json(self.path, data)
        else:
            self.path.unlink(missing_ok=True)
        return True


class LoginRecord:
    """``auth.json``: what fpt knows about each server's login. Holds no secret."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / "auth.json"

    def get(self, origin: str) -> dict[str, Any]:
        entry = _read_json(self.path).get(origin)
        return cast("dict[str, Any]", entry) if isinstance(entry, dict) else {}

    def set(self, origin: str, entry: dict[str, Any]) -> None:
        data = _read_json(self.path)
        data[origin] = entry
        _write_private_json(self.path, data)

    def delete(self, origin: str) -> None:
        data = _read_json(self.path)
        if data.pop(origin, None) is None:
            return
        if data:
            _write_private_json(self.path, data)
        else:
            self.path.unlink(missing_ok=True)


@dataclass
class Credential:
    """A key and where it came from. ``repr`` never shows the key."""

    token: str
    source: str
    origin: str

    def __repr__(self) -> str:
        return f"Credential(source={self.source!r}, origin={self.origin!r})"


@dataclass
class Stores:
    """Everything that reads or writes a credential, so tests can replace any of it."""

    keychain: Keychain
    file: CredentialFile
    record: LoginRecord

    @classmethod
    def default(cls, env: Mapping[str, str] | None = None) -> Stores:
        directory = config_dir(env)
        return cls(Keychain(), CredentialFile(directory), LoginRecord(directory))


def resolve_credential(
    origin: str, stores: Stores, env: Mapping[str, str] | None = None
) -> Credential | None:
    """The key fpt sends to ``origin``: the environment's, else the keychain's, else the file's."""
    source = os.environ if env is None else env
    from_env = source.get(API_KEY_ENV, "").strip()
    if from_env:
        return Credential(from_env, SOURCE_ENV, origin)
    readers: list[tuple[str, Callable[[str], str | None]]] = [
        (SOURCE_KEYCHAIN, stores.keychain.get),
        (SOURCE_FILE, stores.file.get),
    ]
    # A login the keychain refused went to the file, but a locked keychain still answers
    # reads, so the key it holds may be an older login's. Read the store the record names.
    if stores.record.get(origin).get("store") == SOURCE_FILE:
        readers.reverse()
    for name, read in readers:
        token = read(origin)
        if token:
            return Credential(token, name, origin)
    return None


def require_credential(
    origin: str, stores: Stores, env: Mapping[str, str] | None = None
) -> Credential:
    """:func:`resolve_credential`, or exit 5 when there is none."""
    credential = resolve_credential(origin, stores, env)
    if credential is None:
        raise FptError(
            ExitCode.AUTH,
            f"not signed in to {origin}",
            f"Run `fpt auth login`, or set {API_KEY_ENV} for a script. "
            "Do not paste a key into the conversation.",
            source="credentials",
        )
    return credential


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


def _send(
    request: urllib.request.Request, *, what: str, oauth_errors: bool = False
) -> dict[str, Any]:
    """Send ``request`` and return its JSON body, mapping failures to fpt's exit codes.

    A 401 or 403 is exit 5 with the hint to log in again: the server issues no refresh
    token, so a new login is the only recovery. With ``oauth_errors``, a 400 that carries an
    OAuth ``error`` code returns ``{"error": code}`` instead, for a device poll to act on.
    """
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        error = _error_code(exc)
        if oauth_errors and exc.code == 400 and error:
            return {"error": error}
        detail = f", {error}" if error else ""
        if exc.code in (401, 403):
            raise FptError(
                ExitCode.AUTH,
                f"{what}: the server refused the credential ({exc.code}{detail})",
                _RELOGIN_ERROR_HINT,
                source="server",
            ) from exc
        code = ExitCode.SERVER if exc.code >= 500 else ExitCode.VALIDATION
        raise FptError(
            code,
            f"{what}: HTTP {exc.code}{detail}",
            "Try again; if it persists, run `fpt auth login` again from the start.",
            source="server",
        ) from exc
    except (urllib.error.URLError, http.client.HTTPException, UnicodeError, OSError) as exc:
        # Neither is an OSError. HTTPException: a host with a space (InvalidURL) or a body
        # cut off mid-read (IncompleteRead). UnicodeError: a host IDNA cannot encode, such
        # as one with an empty label ("x..invalid").
        reason = getattr(exc, "reason", exc)
        raise FptError(
            ExitCode.NETWORK,
            f"{what}: cannot reach {request.full_url.split('?')[0]} ({reason})",
            f"Check the network and {SERVER_ENV}, or that the server's host is allowed in "
            "the sandbox.",
            source="network",
        ) from exc
    if len(body) > MAX_RESPONSE_BYTES:
        raise FptError(
            ExitCode.SERVER,
            f"{what}: the server's answer is larger than {MAX_RESPONSE_BYTES} bytes",
            "Try again; if it persists, the server is misbehaving.",
            source="server",
        )
    try:
        parsed: Any = json.loads(body)
    except ValueError as exc:
        raise FptError(
            ExitCode.SERVER,
            f"{what}: the server's answer is not JSON",
            "Try again; if it persists, the server is misbehaving.",
            source="server",
        ) from exc
    if not isinstance(parsed, dict):
        raise FptError(
            ExitCode.SERVER,
            f"{what}: the server's answer is not a JSON object",
            "Try again; if it persists, the server is misbehaving.",
            source="server",
        )
    return cast("dict[str, Any]", parsed)


def _error_code(exc: urllib.error.HTTPError) -> str | None:
    """The OAuth ``error`` code from an error body, never anything that could hold a secret."""
    try:
        raw = exc.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            return None
        body: Any = json.loads(raw)
    except (ValueError, OSError, http.client.HTTPException):
        return None
    if isinstance(body, dict):
        error = cast("dict[str, Any]", body).get("error")
        if isinstance(error, str) and error:
            return error
    return None


def _post_json(url: str, payload: dict[str, Any], *, what: str) -> dict[str, Any]:
    request = build_request(
        url,
        method="POST",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    return _send(request, what=what)


def _post_form(
    url: str, payload: dict[str, str], *, what: str, oauth_errors: bool = False
) -> dict[str, Any]:
    request = build_request(
        url,
        method="POST",
        data=urllib.parse.urlencode(payload).encode(),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
    )
    return _send(request, what=what, oauth_errors=oauth_errors)


def verify_key(origin: str, credential: Credential) -> dict[str, Any]:
    """Ask the server who ``credential`` belongs to: ``user_id`` and ``key_prefix``."""
    request = build_request(f"{origin}/auth/verify-key", headers={"Accept": "application/json"})
    # Unredirected: urllib copies ordinary headers onto a redirect, to any host or scheme.
    request.add_unredirected_header("Authorization", f"Bearer {credential.token}")
    return _send(request, what="checking the key")


# ---------------------------------------------------------------------------
# Login: PKCE and the listener
# ---------------------------------------------------------------------------


def pkce_pair() -> tuple[str, str]:
    """A PKCE ``code_verifier`` and its S256 ``code_challenge`` (RFC 7636)."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


class _CallbackHandler(BaseHTTPRequestHandler):
    """Answers the browser's request to the loopback redirect and hands its URL over."""

    def do_GET(self) -> None:  # noqa: N802 - the http.server hook name
        try:
            # Any local program can send a target urlsplit rejects ("http://[").
            parsed = urllib.parse.urlsplit(self.path)
        except ValueError:
            self.send_response(404)
            self.end_headers()
            return
        owner = cast("_CallbackServer", self.server)
        if parsed.path == "/" and owner.authorize_url:
            # The short link printed for this machine: the authorize URL is long enough to
            # wrap in a terminal, and clicking a wrapped link opens only its first line.
            self.send_response(302)
            self.send_header("Location", owner.authorize_url)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if parsed.path != CALLBACK_PATH:
            self.send_response(404)
            self.end_headers()
            return
        owner.results.put(f"{owner.redirect_uri}?{parsed.query}")
        body = (
            b"<!doctype html><meta charset=utf-8><title>fpt</title>"
            b"<p>fpt received the sign-in. You can close this tab.</p>"
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        """Silence http.server's request log: it would print the code to stderr."""


class _CallbackServer(HTTPServer):
    def __init__(self, results: queue.Queue[str]) -> None:
        super().__init__(("127.0.0.1", 0), _CallbackHandler)
        self.results = results
        self.origin = f"http://127.0.0.1:{self.server_address[1]}"
        self.redirect_uri = f"{self.origin}{CALLBACK_PATH}"
        self.authorize_url = ""


@contextmanager
def _listener(results: queue.Queue[str]) -> Generator[_CallbackServer, None, None]:
    server = _CallbackServer(results)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


def parse_callback(url: str, *, redirect_uri: str, expected_state: str) -> str:
    """The authorization code from a callback URL, after checking ``state``.

    A wrong ``state`` is exit 2: it means the URL belongs to a different sign-in, and using
    its code would sign in to whatever that one was for.
    """
    not_this_callback = FptError(
        ExitCode.VALIDATION,
        "the URL is not this sign-in's callback",
        f"Run `fpt auth login` again; the callback starts with {redirect_uri}.",
        source="callback",
    )
    try:
        # urlsplit rejects some hosts outright: an unclosed IPv6 bracket ("http://["),
        # or one that changes under NFKC normalization.
        parsed = urllib.parse.urlsplit(url.strip())
    except ValueError as e:
        raise not_this_callback from e
    expected = urllib.parse.urlsplit(redirect_uri)
    if (parsed.scheme, parsed.netloc, parsed.path) != (
        expected.scheme,
        expected.netloc,
        expected.path,
    ):
        raise not_this_callback
    params = urllib.parse.parse_qs(parsed.query)
    if params.get("state", [""])[0] != expected_state:
        raise FptError(
            ExitCode.VALIDATION,
            "the callback's state does not match this sign-in",
            "That URL is from a different sign-in. Run `fpt auth login` again and use the "
            "URL from the page it opens.",
            source="callback",
            pointer="/state",
        )
    if "error" in params:
        raise FptError(
            ExitCode.AUTH,
            f"sign-in was not completed ({params['error'][0]})",
            "Run `fpt auth login` again.",
            source="callback",
        )
    code = params.get("code", [""])[0]
    if not code:
        raise FptError(
            ExitCode.VALIDATION,
            "the callback URL carries no code",
            "Run `fpt auth login` again.",
            source="callback",
            pointer="/code",
        )
    return code


def _await_code(results: queue.Queue[str], timeout: float, *, redirect_uri: str, state: str) -> str:
    """The authorization code from the first callback that belongs to this sign-in.

    Anything on this machine can reach the listener, and a web page can make the browser
    request it, so a callback with the wrong ``state`` is ignored rather than allowed to end
    the sign-in.
    """
    timed_out = FptError(
        ExitCode.AUTH,
        f"no sign-in arrived within {int(timeout)} seconds",
        "Run `fpt auth login` again and click Continue on the page that follows sign-in. "
        "If the browser is on another machine, run `fpt auth login --device`.",
        source="callback",
    )
    deadline = time.monotonic() + timeout
    while True:
        # Checked before each read: a queue kept full by forged callbacks never raises Empty.
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise timed_out
        try:
            callback_url = results.get(timeout=remaining)
        except queue.Empty as exc:
            raise timed_out from exc
        try:
            return parse_callback(callback_url, redirect_uri=redirect_uri, expected_state=state)
        except FptError as error:
            if error.pointer == "/state":
                continue
            raise


@dataclass
class LoginIO:
    """What login talks to besides the server, so tests can drive it."""

    open_browser: Callable[[str], bool]
    stderr: TextIO
    timeout: float = LOGIN_TIMEOUT_SECONDS
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.monotonic

    @classmethod
    def default(cls) -> LoginIO:
        return cls(webbrowser.open, sys.stderr)


def wants_device_grant(env: Mapping[str, str], platform: str) -> bool:
    """Whether this machine has no browser the loopback sign-in could use.

    Over SSH the browser that opens is on the wrong machine, if one opens at all, and Linux
    with no display has none. A browser that fails to open is caught later, in ``login``.
    """
    if env.get("SSH_CONNECTION") or env.get("SSH_TTY"):
        return True
    return platform.startswith("linux") and not (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY"))


def check_verification_uri(uri: str, origin: str) -> str:
    """``uri`` if it is a bare page on ``origin`` itself, else exit 7.

    The URL fpt prints is one the user will trust, so a server answer cannot point it
    elsewhere, and it cannot carry the code as a one-click link.
    """

    def where(parsed: urllib.parse.SplitResult) -> tuple[str, str, int | None]:
        default = {"https": 443, "http": 80}.get(parsed.scheme)
        return parsed.scheme, (parsed.hostname or "").lower(), parsed.port or default

    try:
        page, server = urllib.parse.urlsplit(uri), urllib.parse.urlsplit(origin)
        same = where(page) == where(server)
        # Plain http only when the server itself is a loopback http server.
        secure = page.scheme == "https" or server.hostname in _LOOPBACK_HOSTS
        # Printed to a terminal, so no control characters that could rewrite what it shows.
        bare = uri.isascii() and uri.isprintable()
        bare = bare and not (page.username or page.password or page.query or page.fragment)
    except ValueError:  # a malformed host or a port that is not a number
        same = secure = bare = False
    if not (same and secure and bare):
        raise FptError(
            ExitCode.SERVER,
            "the server's sign-in page is not on the server fpt signs in to",
            f"Run `fpt auth login` again, and check {SERVER_ENV}. Do not open that page.",
            source="server",
        )
    return uri


def _device_grant(origin: str, client_id: str, io: LoginIO) -> dict[str, Any]:
    """Sign in with the device grant (RFC 8628) and return the token endpoint's answer."""
    grant = _post_form(
        f"{origin}/oauth/device_authorization",
        {"client_id": client_id},
        what="requesting a sign-in code",
    )
    device_code, user_code = grant.get("device_code"), grant.get("user_code")
    # The code is printed for the user, so it may only be the short code it claims to be.
    if not (
        isinstance(device_code, str)
        and device_code
        and isinstance(user_code, str)
        and 0 < len(user_code) <= 16
        and user_code.isascii()
        and user_code.replace("-", "").isalnum()
    ):
        raise FptError(
            ExitCode.SERVER,
            "requesting a sign-in code: no device_code or user_code in the answer",
            "Try again; if it persists, the server is misbehaving.",
            source="server",
        )
    page = check_verification_uri(str(grant.get("verification_uri", "")), origin)
    interval = grant.get("interval")
    interval = interval if isinstance(interval, int) and interval > 0 else DEVICE_POLL_SECONDS
    expires_in = grant.get("expires_in")
    lifetime = expires_in if isinstance(expires_in, int) and expires_in > 0 else io.timeout
    # Never past fpt's own limit, however long the server says the code lives.
    deadline = io.clock() + min(lifetime, io.timeout)
    io.stderr.write(
        f"To sign in, open this page in a browser on any device:\n{page}\n\n"
        f"and enter the code: {user_code}\n\n"
        "Enter it only if you ran `fpt auth login` yourself just now.\n"
    )
    io.stderr.flush()
    stop_hint = "Run `fpt auth login` again to get a new code."
    while True:
        # The interval is the server's, so a long one (or many slow_downs) must not
        # carry the wait past the deadline.
        io.sleep(max(0.0, min(interval, deadline - io.clock())))
        if io.clock() >= deadline:
            raise FptError(
                ExitCode.AUTH,
                "the sign-in code was not approved in time",
                stop_hint,
                source="server",
            )
        try:
            answer = _post_form(
                f"{origin}/oauth/token",
                {
                    "grant_type": DEVICE_GRANT_TYPE,
                    "device_code": device_code,
                    "client_id": client_id,
                },
                what="waiting for the sign-in to be approved",
                oauth_errors=True,
            )
        except FptError as exc:
            # A 5xx or an unreachable server is transient: the server keeps an approval
            # for the next poll (RFC 8628 section 3.5), so back off and keep polling
            # until the deadline rather than make the user start over with a new code.
            if exc.exit_code not in (ExitCode.SERVER, ExitCode.NETWORK):
                raise
            interval += SLOW_DOWN_STEP_SECONDS
            continue
        error = answer.get("error")
        if error is None:
            return answer
        if error == "authorization_pending":
            continue
        if error == "slow_down":
            interval += SLOW_DOWN_STEP_SECONDS
            continue
        if error in ("access_denied", "expired_token"):
            raise FptError(
                ExitCode.AUTH, f"sign-in was not completed ({error})", stop_hint, source="server"
            )
        raise FptError(
            ExitCode.AUTH,
            f"waiting for the sign-in to be approved: {error}",
            stop_hint,
            source="server",
        )


def _register(origin: str, redirect_uris: list[str]) -> str:
    """Register fpt as a public client for both grants, and return its ``client_id``."""
    client = _post_json(
        f"{origin}/oauth/register",
        {
            "client_name": CLIENT_NAME,
            "redirect_uris": redirect_uris,
            "grant_types": ["authorization_code", DEVICE_GRANT_TYPE],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        },
        what="registering fpt with the server",
    )
    client_id = client.get("client_id")
    if not isinstance(client_id, str) or not client_id:
        raise FptError(
            ExitCode.SERVER,
            "registering fpt with the server: no client_id in the answer",
            "Try again; if it persists, the server is misbehaving.",
            source="server",
        )
    return client_id


def _loopback_grant(origin: str, io: LoginIO, *, open_browser: bool) -> dict[str, Any]:
    """Sign in through the browser and the listener; the device grant if no browser opens."""
    results: queue.Queue[str] = queue.Queue()
    with _listener(results) as server:
        redirect_uri = server.redirect_uri
        client_id = _register(origin, [redirect_uri])
        verifier, challenge = pkce_pair()
        state = secrets.token_urlsafe(32)
        authorize_url = f"{origin}/oauth/authorize?" + urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": state,
            }
        )
        server.authorize_url = authorize_url

        opened = False
        if open_browser:
            try:
                opened = bool(io.open_browser(authorize_url))
            except Exception:  # noqa: BLE001 - any failure to open means "no browser here"
                opened = False
        code = None
        if opened or not open_browser:
            # The short link: the authorize URL is long enough to wrap in a terminal, and
            # clicking a wrapped link opens only its first line.
            lead = (
                "Opened your browser to sign in."
                if opened
                else f"Open this link on this machine to sign in:\n{server.origin}/\n\n"
                "or the full sign-in link:"
            )
            io.stderr.write(
                f"{lead}\n{authorize_url}\n\n"
                "After signing in, click Continue on the page that follows. The link works "
                "only in a browser that can reach this machine: if yours is on another "
                "device, run `fpt auth login --device` instead.\n"
            )
            io.stderr.flush()
            code = _await_code(results, io.timeout, redirect_uri=redirect_uri, state=state)

    if code is None:
        io.stderr.write("No browser opened, so sign in with a code instead.\n\n")
        return _device_grant(origin, client_id, io)
    return _post_form(
        f"{origin}/oauth/token",
        {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
        },
        what="exchanging the sign-in code",
    )


def login(
    origin: str,
    stores: Stores,
    io: LoginIO,
    *,
    open_browser: bool = True,
    device: bool = False,
) -> dict[str, Any]:
    """Sign in to ``origin`` and store the key; return what ``auth login`` reports.

    ``device`` skips the browser and uses the device grant from the start.
    """
    if device:
        token_response = _device_grant(origin, _register(origin, []), io)
    else:
        token_response = _loopback_grant(origin, io, open_browser=open_browser)
    token = token_response.get("access_token")
    if not isinstance(token, str) or not token:
        raise FptError(
            ExitCode.SERVER,
            "exchanging the sign-in code: no access_token in the answer",
            "Run `fpt auth login` again.",
            source="server",
        )
    expires_at = None
    expires_in = token_response.get("expires_in")
    if isinstance(expires_in, int) and expires_in > 0:
        expires_at = _iso(time.time() + expires_in)

    identity = verify_key(origin, Credential(token, "login", origin))

    warnings: list[str] = []
    refused = stores.keychain.set(origin, token)
    if refused is None:
        store = SOURCE_KEYCHAIN
        stores.file.delete(origin)
    else:
        stores.file.set(origin, token)
        store = SOURCE_FILE
        warning = f"The key is stored in {stores.file.path} (mode 0600) because {refused}."
        if "-25308" in refused:
            warning += (
                " The macOS login keychain is locked in this session; run "
                "`security unlock-keychain` and `fpt auth login` again to move the key "
                "into it."
            )
        warnings.append(warning)
    stores.record.set(
        origin,
        {
            "user_id": identity.get("user_id"),
            "key_prefix": identity.get("key_prefix"),
            "expires_at": expires_at,
            "store": store,
        },
    )
    return {
        "data": {
            "server": origin,
            "signed_in": True,
            "source": store,
            "user_id": identity.get("user_id"),
            "key_prefix": identity.get("key_prefix"),
            "expires_at": expires_at,
        },
        "warnings": warnings,
    }


def _iso(timestamp: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(timestamp))


# ---------------------------------------------------------------------------
# Status and logout
# ---------------------------------------------------------------------------


def status(origin: str, stores: Stores, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Who ``origin`` knows fpt as. Exit 5 when not signed in or the key is refused."""
    credential = require_credential(origin, stores, env)
    identity = verify_key(origin, credential)
    record = stores.record.get(origin) if credential.source != SOURCE_ENV else {}
    return {
        "server": origin,
        "signed_in": True,
        "source": credential.source,
        "user_id": identity.get("user_id"),
        "key_prefix": identity.get("key_prefix"),
        "expires_at": record.get("expires_at"),
    }


def logout(origin: str, stores: Stores, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Delete the stored key for ``origin``; return what ``auth logout`` reports."""
    removed: list[str] = []
    if stores.keychain.delete(origin):
        removed.append(SOURCE_KEYCHAIN)
    if stores.file.delete(origin):
        removed.append(SOURCE_FILE)
    stores.record.delete(origin)
    source = os.environ if env is None else env
    warnings: list[str] = [
        "The key itself stays valid until it expires. To revoke it now, sign in at "
        f"{origin}/auth/api-keys in a browser."
    ]
    if source.get(API_KEY_ENV, "").strip():
        warnings.append(f"{API_KEY_ENV} is still set, so fpt keeps using that key.")
    return {"data": {"server": origin, "removed": removed}, "warnings": warnings}


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _cmd_login(args: argparse.Namespace) -> int:
    origin = server_origin()
    # An explicit --no-browser asks for the loopback flow, so it beats auto-detection
    # (someone forwarding the loopback port over SSH, say). --device still beats both.
    detected = not args.no_browser and wants_device_grant(os.environ, sys.platform)
    device = bool(args.device) or detected
    result = login(
        origin,
        Stores.default(),
        LoginIO.default(),
        open_browser=not args.no_browser,
        device=device,
    )
    return emit(envelope(result["data"], warnings=result["warnings"]))


def _cmd_status(_args: argparse.Namespace) -> int:
    origin = server_origin()
    return emit(envelope(status(origin, Stores.default())))


def _cmd_logout(_args: argparse.Namespace) -> int:
    origin = server_origin()
    result = logout(origin, Stores.default())
    return emit(envelope(result["data"], warnings=result["warnings"]))


_AUTH_DESCRIPTION = f"""\
Sign fpt in to FinPlan, and see or remove that sign-in.

The server is {DEFAULT_SERVER} unless {SERVER_ENV} names another. {API_KEY_ENV} in the
environment wins over a stored sign-in, for CI and scripts. No command prints a key.
"""


def register_auth(subparsers: Any) -> None:
    """Add ``fpt auth login | status | logout``."""
    parser = subparsers.add_parser(
        "auth",
        help="sign in to FinPlan, show who is signed in, or sign out",
        description=_AUTH_DESCRIPTION,
        epilog=EXIT_CODES_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    actions = parser.add_subparsers(
        dest="auth_command", metavar="<login|status|logout>", parser_class=type(parser)
    )
    actions.required = True

    login_parser = actions.add_parser(
        "login",
        help="sign in through the browser and store the key",
        description="Sign in through the browser (OAuth with PKCE) and store the key in the "
        "OS keychain, or in a mode-0600 file when the keychain cannot take it (none exists, "
        "or it is locked). Click Continue on the page that follows sign-in. Over SSH, on "
        "Linux with no display, when no browser opens, or with --device, fpt prints a URL "
        "and a code to enter in a browser on any device instead. The key lasts 30 days and "
        "cannot be refreshed: log in again when it expires.",
        epilog=EXIT_CODES_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    login_parser.add_argument(
        "--no-browser",
        action="store_true",
        help="print the sign-in URL to open on this machine instead of opening a browser; "
        "this also keeps fpt from choosing the code flow over SSH or with no display, "
        "where the browser must reach this machine through a forwarded port",
    )
    login_parser.add_argument(
        "--device",
        action="store_true",
        help="sign in with a code entered in a browser on any device (for when this machine "
        "has no browser)",
    )
    login_parser.set_defaults(func=_cmd_login)

    status_parser = actions.add_parser(
        "status",
        help="show who is signed in, from which source, and when the key expires",
        description="Show the server, the signed-in user, where the key comes from "
        f"({SOURCE_ENV}, {SOURCE_KEYCHAIN} or {SOURCE_FILE}), the key's public "
        "key_prefix and its expiry. Exits 5 when not signed in or the key is refused.",
        epilog=EXIT_CODES_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    status_parser.set_defaults(func=_cmd_status)

    logout_parser = actions.add_parser(
        "logout",
        help="delete the stored key",
        description="Delete the stored key. The key stays valid until it expires; revoke "
        "it at /auth/api-keys in a browser to end it now.",
        epilog=EXIT_CODES_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    logout_parser.set_defaults(func=_cmd_logout)


__all__ = [
    "API_KEY_ENV",
    "Credential",
    "CredentialFile",
    "Keychain",
    "LoginIO",
    "LoginRecord",
    "Stores",
    "check_verification_uri",
    "login",
    "logout",
    "parse_callback",
    "pkce_pair",
    "register_auth",
    "require_credential",
    "resolve_credential",
    "server_origin",
    "status",
    "verify_key",
    "wants_device_grant",
]
