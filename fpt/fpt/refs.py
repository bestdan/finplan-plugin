"""``fpt upload``, ``fpt ref`` and ``fpt forget``: hand the server a state file once, by ref.

Every FinPlan tool that reads a plan takes it as ``state_json`` (the whole document, which
then passes through the model's context) or as a ``state_ref``: a short handle to a copy
the server already holds. These commands give the model a ref without the model ever
holding the document. fpt does not call ``manage_state`` itself: the model calls it over
MCP with the ref, and fpt uploads and saves.

* ``upload FILE`` posts the file to ``POST /state`` with the signed-in key. When ingestion
  changed the document (a migration), the server's ``urls.data`` download of the stored
  version is installed through ``save``'s guarded write first, so the file holds what the
  ref holds before the ref is recorded.
* ``ref FILE`` prints a ref for the file's current content: a cached one while it is live,
  else a fresh upload. ``--rejected REF`` reports a ref a tool refused
  (``state_ref_expired``): it is dropped and the file is uploaded once more.
* ``forget FILE`` deletes the cached refs from the server (``DELETE /state/{ref}``) and
  clears them from the cache.

``save`` records the ``state_ref`` a ``manage_state`` response carries, so the next edit
takes the ref the last one returned without an upload (:func:`record_saved_ref`).

**The cache** is ``<file>.refs.json`` beside the state file, never inside it, mode 0600.
Each entry maps ``(server origin, identity, content hash)`` to a ref and the time it is
assumed to lapse. A ref is a document on one server, bound to one user, so a staging ref is
useless on production and another account's ref is refused: neither is ever reused. The
identity is a short hash of the API key rather than the user id, so finding it needs no
call to the server; a new key for the same user only costs one upload.

**Expiry.** The server keeps a ref for an hour after its last use and eight hours at most
(``plan_store.py``). fpt sees only the uses it makes itself, so it counts an hour from the
upload or save that gave it the ref, less a margin so a ref it prints is still live for
the call that follows. A tool call that uses the ref renews it on the server without fpt
knowing; that costs at most an upload that was not needed.

**No command prints the document.** Their envelopes carry the ref, hashes and the
server's warnings; the upload's ``derived`` rollups and its download link stay out.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, cast

from fpt import save
from fpt.auth import (
    HTTP_TIMEOUT_SECONDS,
    Credential,
    Stores,
    require_credential,
    resolve_credential,
    server_origin,
)
from fpt.client import build_request
from fpt.exit_codes import EXIT_CODES_HELP, ExitCode
from fpt.output import FptError, emit, envelope

CACHE_SUFFIX = ".refs.json"
CACHE_VERSION = 1
# The server's limits on a state ref (finplan_core.io.plan_store): an hour after its last
# use, eight hours after it was created.
REF_IDLE_SECONDS = 3600
REF_MAX_SECONDS = 8 * 3600
# How long a ref fpt prints must stay live: enough for the tool call that follows.
REF_MARGIN_SECONDS = 300
# A schema-invalid upload answers with every field error, which can be long.
MAX_UPLOAD_RESPONSE_BYTES = 1024 * 1024
_FILE_SERVER_ENV = "FINPLAN_FILE_SERVER_URL"


# ---------------------------------------------------------------------------
# The cache beside the state file
# ---------------------------------------------------------------------------


def cache_path(state_file: str) -> str:
    """Where the refs for ``state_file`` are kept."""
    return state_file + CACHE_SUFFIX


def identity_of(credential: Credential) -> str:
    """The signed-in identity a ref is bound to: a short, one-way hash of the key."""
    digest = hashlib.sha256(credential.token.encode()).hexdigest()
    return f"key-sha256:{digest[:16]}"


@dataclass(frozen=True)
class Scope:
    """Whose refs these are: one server, one signed-in key."""

    origin: str
    identity: str


def _load_entries(state_file: str) -> list[dict[str, Any]]:
    """The cached entries for ``state_file``; an unreadable cache reads as empty."""
    try:
        with open(cache_path(state_file), encoding="utf-8") as handle:
            loaded: Any = json.load(handle)
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        # The cache only saves uploads: a damaged one is rebuilt, never a failure.
        return []
    if not isinstance(loaded, dict):
        return []
    entries = cast("dict[str, Any]", loaded).get("entries")
    if not isinstance(entries, list):
        return []
    return [
        cast("dict[str, Any]", entry)
        for entry in cast("list[Any]", entries)
        if isinstance(entry, dict) and _well_formed(cast("dict[str, Any]", entry))
    ]


def _is_time(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _well_formed(entry: dict[str, Any]) -> bool:
    """An entry the cache code can use: a ref, and numeric times where it has them."""
    return (
        isinstance(entry.get("state_ref"), str)
        and _is_time(entry.get("expires_at"))
        and ("created_at" not in entry or _is_time(entry["created_at"]))
    )


def _write_entries(state_file: str, entries: list[dict[str, Any]], now: float) -> None:
    """Replace the cache with the live ``entries``; remove it when none are left."""
    live = [entry for entry in entries if float(entry.get("expires_at", 0)) > now]
    path = cache_path(state_file)
    try:
        if not live:
            if os.path.exists(path):
                os.remove(path)
            return
        # A temp name of its own (mkstemp: O_EXCL, mode 0600), so two fpt processes
        # writing this cache at once do not trip over one shared name.
        fd, tmp = tempfile.mkstemp(
            dir=os.path.dirname(path) or ".", prefix=os.path.basename(path) + ".", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(
                    {"version": CACHE_VERSION, "entries": live}, handle, indent=2, sort_keys=True
                )
                handle.write("\n")
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    except OSError as exc:
        raise FptError(
            ExitCode.LOCAL_IO,
            f"cannot write {path!r}: {exc}",
            f"Check that the directory holding {state_file!r} is writable.",
            source="cache",
        ) from exc


def _matches(entry: dict[str, Any], scope: Scope) -> bool:
    return entry.get("origin") == scope.origin and entry.get("identity") == scope.identity


def lookup(state_file: str, scope: Scope, content_hash: str, now: float) -> dict[str, Any] | None:
    """The cached entry for this content in ``scope`` while it is live, else None."""
    for entry in _load_entries(state_file):
        if (
            _matches(entry, scope)
            and entry.get("content_hash") == content_hash
            and float(entry.get("expires_at", 0)) > now
        ):
            return entry
    return None


def remember(
    state_file: str, scope: Scope, content_hash: str, state_ref: str, now: float
) -> dict[str, Any]:
    """Cache ``state_ref`` for this content in ``scope``, replacing any older entry for it.

    A ref already cached keeps its creation time, so the eight-hour limit still counts
    from when the server first stored it.
    """
    entries = _load_entries(state_file)
    created = now
    for entry in entries:
        if entry.get("state_ref") == state_ref and _matches(entry, scope):
            created = float(entry.get("created_at", now))
    expires = min(now + REF_IDLE_SECONDS, created + REF_MAX_SECONDS) - REF_MARGIN_SECONDS
    entry: dict[str, Any] = {
        "origin": scope.origin,
        "identity": scope.identity,
        "content_hash": content_hash,
        "state_ref": state_ref,
        "created_at": created,
        "expires_at": expires,
    }
    kept = [
        other
        for other in entries
        if not (_matches(other, scope) and other.get("content_hash") == content_hash)
    ]
    _write_entries(state_file, [*kept, entry], now)
    return entry


def drop(state_file: str, state_ref: str, now: float) -> bool:
    """Remove every entry for ``state_ref``; return whether there was one."""
    entries = _load_entries(state_file)
    kept = [entry for entry in entries if entry.get("state_ref") != state_ref]
    if len(kept) == len(entries):
        return False
    _write_entries(state_file, kept, now)
    return True


def _iso(timestamp: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(timestamp))


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


def _error_body(exc: urllib.error.HTTPError) -> dict[str, Any]:
    """The JSON object an error response carries, or ``{}``."""
    try:
        raw = exc.read(MAX_UPLOAD_RESPONSE_BYTES + 1)
        if len(raw) > MAX_UPLOAD_RESPONSE_BYTES:
            return {}
        body: Any = json.loads(raw)
    except (ValueError, OSError):
        return {}
    return cast("dict[str, Any]", body) if isinstance(body, dict) else {}


def _authorized(url: str, credential: Credential, **kwargs: Any) -> urllib.request.Request:
    request = build_request(url, **kwargs)
    # Unredirected: urllib copies ordinary headers onto a redirect, to any host or scheme.
    request.add_unredirected_header("Authorization", f"Bearer {credential.token}")
    return request


def _network_error(what: str, url: str, exc: BaseException) -> FptError:
    reason = getattr(exc, "reason", exc)
    return FptError(
        ExitCode.NETWORK,
        f"{what}: cannot reach {url} ({reason})",
        "Check the network, or that the server's host is allowed in the sandbox. Until "
        "it is, pass the state inline as state_json.",
        source="network",
    )


def _refused(what: str, status: int) -> FptError:
    return FptError(
        ExitCode.AUTH,
        f"{what}: the server refused the credential ({status})",
        "Ask the user to run `fpt auth login` in their own terminal, then retry; until "
        "then, pass the state inline as state_json. Do not paste a key into the "
        "conversation.",
        source="server",
    )


def _post_state(
    origin: str, credential: Credential, data: bytes, idempotency_key: str
) -> dict[str, Any]:
    """``POST /state`` with ``data``; return the server's handle, mapping failures to codes."""
    url = f"{origin}/state"
    what = "uploading the state file"
    request = _authorized(
        url,
        credential,
        method="POST",
        data=data,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Idempotency-Key": idempotency_key,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            raw = response.read(MAX_UPLOAD_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        body = _error_body(exc)
        error = body.get("error")
        if exc.code in (401, 403):
            raise _refused(what, exc.code) from exc
        if exc.code == 400 and error == "invalid_state":
            errors = body.get("errors")
            first: Any = (
                cast("list[Any]", errors)[0] if isinstance(errors, list) and errors else None
            )
            pointer = (
                cast("dict[str, Any]", first).get("pointer") if isinstance(first, dict) else None
            )
            raise FptError(
                ExitCode.VALIDATION,
                f"{what}: the server says the file is not a valid state document",
                "Run `fpt check FILE` to see which fields are wrong, and fix those. Do "
                "not pass the file as state_json instead: the server refuses it the same way.",
                source="server",
                pointer=pointer if isinstance(pointer, str) else None,
            ) from exc
        # 413 (too large to keep) and 503 (store full) are the server's limits, not bad input.
        code = ExitCode.SERVER if exc.code >= 500 or exc.code == 413 else ExitCode.VALIDATION
        message = body.get("message")
        detail = f": {message}" if isinstance(message, str) else ""
        raise FptError(
            code,
            f"{what}: HTTP {exc.code}{f' {error}' if isinstance(error, str) else ''}{detail}",
            "Pass the state inline as state_json for this call. If it persists, show the "
            "user this message.",
            source="server",
            details={"http_status": exc.code},
        ) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise _network_error(what, url, exc) from exc
    if len(raw) > MAX_UPLOAD_RESPONSE_BYTES:
        raise FptError(
            ExitCode.SERVER,
            f"{what}: the server's answer is larger than {MAX_UPLOAD_RESPONSE_BYTES} bytes",
            "Pass the state inline as state_json for this call.",
            source="server",
        )
    try:
        parsed: Any = json.loads(raw)
    except ValueError as exc:
        raise FptError(
            ExitCode.SERVER,
            f"{what}: the server's answer is not JSON",
            "Pass the state inline as state_json for this call.",
            source="server",
        ) from exc
    handle = cast("dict[str, Any]", parsed) if isinstance(parsed, dict) else {}
    if not handle.get("success") or not isinstance(handle.get("state_ref"), str):
        raise FptError(
            ExitCode.SERVER,
            f"{what}: the server's answer carries no state_ref",
            "Pass the state inline as state_json for this call.",
            source="server",
        )
    return handle


def _delete_state(origin: str, credential: Credential, state_ref: str) -> None:
    """``DELETE /state/{ref}``. The server answers 204 whether or not the ref existed."""
    url = f"{origin}/state/{urllib.parse.quote(state_ref, safe='')}"
    what = "deleting a cached ref"
    request = _authorized(url, credential, method="DELETE")
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS):
            pass
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise _refused(what, exc.code) from exc
        raise FptError(
            ExitCode.SERVER if exc.code >= 500 else ExitCode.VALIDATION,
            f"{what}: HTTP {exc.code}",
            "Try again; the ref also lapses by itself within an hour of its last use.",
            source="server",
            details={"http_status": exc.code},
        ) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise _network_error(what, url, exc) from exc


# ---------------------------------------------------------------------------
# What the commands do
# ---------------------------------------------------------------------------


def _read(path: str) -> bytes:
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError as exc:
        raise FptError(
            ExitCode.LOCAL_IO,
            f"cannot read {path!r}: {exc}",
            f"Check that {path!r} exists and is readable.",
            source="arguments",
        ) from exc


def _scope(origin: str, credential: Credential) -> Scope:
    return Scope(origin, identity_of(credential))


def _install_download(
    state_file: str, url: str, content_hash: str, expect_hash: str, origin: str
) -> dict[str, Any]:
    """Install the server's stored version of the file through ``save``'s guarded write."""
    # save accepts downloads only from its file server: this upload's server, unless the
    # caller (the plugin) already named one.
    os.environ.setdefault(_FILE_SERVER_ENV, origin)
    args = argparse.Namespace(
        state=state_file,
        response=None,
        from_url=url,
        state_hash=content_hash,
        out=None,
        expect_hash=expect_hash,
        dry_run=False,
        allow_dropped_keys=False,
        state_ref=None,
        hash_command="fpt hash",
    )
    try:
        return save.run_save(args)
    except save.SaveError as exc:
        raise FptError(
            ExitCode(exc.exit_code),
            f"the server changed the document on upload (a migration), and installing "
            f"its version failed: {exc.message}",
            exc.hint,
            pointer=exc.pointer,
            source=exc.source,
            details=exc.details,
            error=exc.error,
        ) from exc


@dataclass
class Uploaded:
    """What an upload left behind: the cached entry, and what it did to the file."""

    entry: dict[str, Any]
    input_hash: str
    installed: bool
    warnings: list[Any]


def upload_document(data: bytes, origin: str, credential: Credential) -> tuple[str, dict[str, Any]]:
    """Post a copy with the same content-based idempotency key for upload and repair."""
    input_hash = save.content_hash(data)
    return input_hash, _post_state(origin, credential, data, f"fpt-upload:{input_hash}")


def upload(state_file: str, origin: str, credential: Credential, now: float) -> Uploaded:
    """Upload ``state_file`` and cache its ref; install a migrated version first."""
    input_hash, handle = upload_document(_read(state_file), origin, credential)
    state_ref = cast("str", handle["state_ref"])
    stored_hash = handle.get("content_hash")
    warnings: list[Any] = list(cast("list[Any]", handle.get("warnings") or []))
    installed = False
    urls = handle.get("urls")
    if handle.get("changed") and isinstance(stored_hash, str) and stored_hash != input_hash:
        data_url = cast("dict[str, Any]", urls).get("data") if isinstance(urls, dict) else None
        if not isinstance(data_url, str):
            raise FptError(
                ExitCode.SERVER,
                "the server changed the document on upload (a migration) but sent no "
                "download of its version",
                "Run `fpt forget FILE`, then pass the state inline as state_json.",
                source="server",
            )
        saved = _install_download(state_file, data_url, stored_hash, input_hash, origin)
        installed = bool(saved["data"].get("written"))
        warnings.extend(cast("list[Any]", saved["metadata"].get("warnings") or []))
    content = stored_hash if isinstance(stored_hash, str) else input_hash
    entry = remember(state_file, _scope(origin, credential), content, state_ref, now)
    return Uploaded(entry, input_hash, installed, warnings)


def _ref_data(state_file: str, origin: str, entry: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "path": state_file,
        "server": origin,
        "state_ref": entry["state_ref"],
        "expires_at": _iso(float(entry["expires_at"])),
        **extra,
    }


def _uploaded_envelope(
    state_file: str, origin: str, done: Uploaded, cached: bool
) -> dict[str, Any]:
    return envelope(
        _ref_data(
            state_file, origin, done.entry, cached=cached, uploaded=True, installed=done.installed
        ),
        input_hash=done.input_hash,
        result_hash=done.entry["content_hash"],
        warnings=done.warnings,
    )


def record_saved_ref(args: argparse.Namespace, result: dict[str, Any]) -> None:
    """``save``'s hook: cache the ``state_ref`` a verified save's result is stored under.

    Only when the file now holds that result (written, or already there) and fpt is
    signed in to the server the ref came from. A ref that cannot be recorded is a warning:
    the save itself has succeeded.
    """
    state_ref = getattr(args, "result_state_ref", None)
    data = result.get("data", {})
    result_hash = result.get("metadata", {}).get("result_hash")
    if (
        not state_ref
        or args.dry_run
        or not isinstance(result_hash, str)
        or not (data.get("written") or data.get("duplicate"))
    ):
        return
    try:
        origin = server_origin()
        credential = resolve_credential(origin, Stores.default())
        if credential is None:
            return
        remember(
            data.get("path") or args.state,
            _scope(origin, credential),
            result_hash,
            state_ref,
            time.time(),
        )
    except FptError as exc:
        result["metadata"]["warnings"].append(
            f"the save succeeded, but its state_ref was not recorded for `fpt ref`: {exc.message}"
        )


# ---------------------------------------------------------------------------
# The commands
# ---------------------------------------------------------------------------


def _cmd_upload(args: argparse.Namespace) -> int:
    origin = server_origin()
    credential = require_credential(origin, Stores.default())
    done = upload(args.file, origin, credential, time.time())
    return emit(_uploaded_envelope(args.file, origin, done, cached=False))


def _cmd_ref(args: argparse.Namespace) -> int:
    origin = server_origin()
    credential = require_credential(origin, Stores.default())
    now = time.time()
    dropped = drop(args.file, args.rejected, now) if args.rejected else False
    digest = save.content_hash(_read(args.file))
    entry = lookup(args.file, _scope(origin, credential), digest, now)
    if entry is not None and entry.get("state_ref") != args.rejected:
        return emit(
            envelope(
                _ref_data(args.file, origin, entry, cached=True, uploaded=False, installed=False),
                input_hash=digest,
                result_hash=digest,
            )
        )
    done = upload(args.file, origin, credential, now)
    if args.rejected and done.entry["state_ref"] == args.rejected:
        # The server replayed the ref it was told is dead: the idempotency record outlived
        # it. Drop the record with the ref and store afresh.
        _delete_state(origin, credential, args.rejected)
        drop(args.file, args.rejected, now)
        done = upload(args.file, origin, credential, now)
    warnings = list(done.warnings)
    if args.rejected and not dropped:
        warnings.append(f"{args.rejected} was not in the cache for {args.file}")
    done.warnings = warnings
    return emit(_uploaded_envelope(args.file, origin, done, cached=False))


def _cmd_forget(args: argparse.Namespace) -> int:
    origin = server_origin()
    credential = require_credential(origin, Stores.default())
    scope = _scope(origin, credential)
    now = time.time()
    entries = _load_entries(args.file)
    ours = [entry for entry in entries if _matches(entry, scope)]
    # Expired refs are pruned by the rewrite below, so they are not reported as kept.
    others = [
        entry
        for entry in entries
        if not _matches(entry, scope) and float(entry["expires_at"]) > now
    ]
    deleted: list[str] = []
    for entry in ours:
        _delete_state(origin, credential, entry["state_ref"])
        deleted.append(entry["state_ref"])
        # Rewritten after each delete, so an interrupted forget never lists a deleted ref.
        _write_entries(args.file, [e for e in entries if e["state_ref"] not in deleted], now)
    if not ours and entries:
        _write_entries(args.file, entries, now)
    warnings: list[str] = []
    if others:
        warnings.append(
            f"{len(others)} cached ref(s) belong to another server or key and were kept; "
            "they lapse by themselves within an hour of their last use"
        )
    return emit(
        envelope(
            {"path": args.file, "server": origin, "deleted": len(deleted), "kept": len(others)},
            warnings=warnings,
        )
    )


_REF_EPILOG = EXIT_CODES_HELP


def register_upload(subparsers: Any) -> None:
    """Add ``fpt upload``."""
    parser = subparsers.add_parser(
        "upload",
        help="upload a state file to the server and cache its state_ref",
        description="Upload FILE to the FinPlan server you are signed in to and print its "
        "state_ref as data.state_ref, cached in FILE.refs.json. When the server migrates "
        "the document on the way in, its version is installed in FILE first, through the "
        "same guarded write as save. Prints no part of the document.",
        epilog=_REF_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("file", help="the state file")
    parser.set_defaults(func=_cmd_upload)


def register_ref(subparsers: Any) -> None:
    """Add ``fpt ref``."""
    parser = subparsers.add_parser(
        "ref",
        help="print a live state_ref for a state file, uploading it only when needed",
        description="Print a state_ref for FILE's current content as data.state_ref: the "
        "cached one while it is live, else a fresh upload. Pass it to a FinPlan tool as "
        "state_ref in place of state_json. When a tool refuses a ref (state_ref_expired), "
        "run this again with --rejected REF: that ref is dropped and FILE uploaded once "
        "more. Prints no part of the document.",
        epilog=_REF_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("file", help="the state file")
    parser.add_argument(
        "--rejected",
        default=None,
        metavar="REF",
        help="a ref a tool refused: drop it and upload again",
    )
    parser.set_defaults(func=_cmd_ref)


def register_forget(subparsers: Any) -> None:
    """Add ``fpt forget``."""
    parser = subparsers.add_parser(
        "forget",
        help="delete a state file's cached refs from the server and the cache",
        description="Delete the refs cached for FILE on the server you are signed in to "
        "(DELETE /state/{ref}) and remove them from FILE.refs.json. Refs cached for "
        "another server or key are kept, and counted as data.kept.",
        epilog=_REF_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("file", help="the state file")
    parser.set_defaults(func=_cmd_forget)
