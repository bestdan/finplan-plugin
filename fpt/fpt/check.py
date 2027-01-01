"""``fpt check``: an offline shape check of a state file against the cached state schema.

The state file's own ``schema_fingerprint`` selects the JSON Schema. It is fetched from
``GET /v1/schema/state/{fingerprint}`` and cached under the user cache directory, keyed by
fingerprint. A fingerprint's schema never changes, but whether it is still *current* does:
the day a newer schema ships, the server's answer flips to ``current: false`` and names
``superseded_by``. So the cache keeps two kinds of entry apart:

- An entry that says ``current: false`` is final and is used with no request.
- An entry that says ``current: true`` is used with no request for a day after the server
  last confirmed it. After that, the next run revalidates it with a conditional GET
  (``If-None-Match`` with the stored ``ETag``, which the server derives from the
  response's other fields: everything but the state's schema, ``current`` and
  ``superseded_by`` included): a 304 confirms it, a 200 replaces it. When the revalidation gets no usable
  answer (offline, rate-limited, a server error, or another fingerprint's schema), the
  cached entry is kept, the file is still checked against it, and the output reports its
  currency as unknown (``current: null``) rather than failing.

The schema never reaches standard output. The state file is never sent anywhere; the
schema GET is the only network call.

This is a shape check, not validation: the server stays the final validator. Unknown keys
are accepted, as the server accepts them. Errors use the member shape of the server's
``POST /state`` 400 ``errors[]`` (``pointer``, ``detail``, ``type``, and where known
``expected``, ``found``, ``account_id``, ``account_name``), so a fix made from either is
the same fix. An error in a record that is not an account adds ``record_id`` and
``record_pointer``, which the server's shape lacks. ``found`` is only ever the offending
value, summarised when it is large.
"""

from __future__ import annotations

import argparse
import contextlib
import http
import http.client
import json
import os
import re
import shlex
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from fpt.auth import server_origin
from fpt.client import build_request
from fpt.exit_codes import EXIT_CODES_HELP, ExitCode
from fpt.output import FptError, emit, envelope
from fpt.save import content_hash

if TYPE_CHECKING:
    # jsonschema is slow to import, so `schema_errors` imports it: every fpt command loads
    # this module, and only those that check a shape should pay for it.
    from jsonschema.exceptions import ValidationError

CACHE_ENV = "FPT_CACHE_DIR"
DEFAULT_LIMIT = 20
_TIMEOUT_SECONDS = 20
# How long the server's word that a cached schema is current is trusted without asking again.
REVALIDATE_AFTER_SECONDS = 24 * 60 * 60
# Bookkeeping fpt adds to a cached response: the ETag and when the server last confirmed it.
_CACHE_META = "_fpt_cache"
_FINGERPRINT = re.compile(r"[0-9a-f]{16}")
_CONTEXT_LINES = 2
_LINE_CLIP = 120
_VALUE_CLIP = 120
_MIGRATE_HINT = (
    "Run the migrate_state tool on the file to bring it to the current schema, then run "
    "`fpt check` again. Do not edit schema_fingerprint by hand."
)


# --- schema cache -----------------------------------------------------------------------


def cache_dir(env: Mapping[str, str] | None = None) -> Path:
    """Where schemas are cached: ``FPT_CACHE_DIR``, else the user cache directory + ``fpt``."""
    source = os.environ if env is None else env
    override = source.get(CACHE_ENV, "").strip()
    if override:
        return Path(override).expanduser()
    xdg = source.get("XDG_CACHE_HOME", "").strip()
    if xdg:
        return Path(xdg) / "fpt"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "fpt"
    if sys.platform == "win32":
        base = source.get("LOCALAPPDATA", "").strip()
        return (Path(base) if base else Path.home() / "AppData" / "Local") / "fpt" / "Cache"
    return Path.home() / ".cache" / "fpt"


def _cache_path(fingerprint: str) -> Path:
    return cache_dir() / "schemas" / f"{fingerprint}.json"


def _usable(body: Any) -> bool:
    return isinstance(body, dict) and isinstance(body.get("json_schema"), dict)  # pyright: ignore[reportUnknownMemberType]


def _read_cache(fingerprint: str) -> dict[str, Any] | None:
    try:
        body = json.loads(_cache_path(fingerprint).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    # An older fpt cached a response without checking whose schema it was.
    return body if _usable(body) and body.get("fingerprint") == fingerprint else None


def _now() -> float:
    """The clock, in one place so tests can move it."""
    return time.time()


def _cache_meta(entry: dict[str, Any]) -> tuple[str | None, float]:
    """The stored ETag and confirmation time; an entry written before either was kept has neither."""
    meta = entry.get(_CACHE_META)
    if not isinstance(meta, dict):
        return None, 0.0
    etag = meta.get("etag")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    checked = meta.get("checked_at")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return (
        etag if isinstance(etag, str) else None,
        float(checked) if isinstance(checked, int | float) else 0.0,
    )


def _write_cache(
    fingerprint: str,
    body: dict[str, Any],
    etag: str | None = None,
    checked_at: float | None = None,
) -> None:
    """Write the cache entry atomically; a failure only costs the next run a fetch."""
    stamp = _now() if checked_at is None else checked_at
    body = {**body, _CACHE_META: {"etag": etag, "checked_at": stamp}}
    path = _cache_path(fingerprint)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temp_name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(body, handle)
            os.replace(temp_name, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(temp_name)
            raise
    except OSError:
        return


def _status_phrase(code: int) -> str:
    try:
        return http.HTTPStatus(code).phrase
    except ValueError:
        return ""


def _open(request: urllib.request.Request) -> Any:
    """The one place a request is sent, so tests can replace it."""
    return urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS)  # noqa: S310


def _unknown_fingerprint(source: str, message: str, hint: str) -> FptError:
    return FptError(
        ExitCode.VALIDATION,
        message,
        hint,
        pointer="/schema_fingerprint",
        source=source,
        error="unknown_schema_fingerprint",
    )


def _fetch_schema(
    fingerprint: str, source: str, etag: str | None = None
) -> tuple[dict[str, Any], str | None] | None:
    """GET the schema response for ``fingerprint`` and its ``ETag``.

    With ``etag``, the GET is conditional, and ``None`` means the server answered 304: the
    cached response is still exact. Raise :class:`FptError` on failure.
    """
    origin = server_origin()
    headers = {"Accept": "application/json"}
    if etag:
        headers["If-None-Match"] = etag
    request = build_request(f"{origin}/v1/schema/state/{fingerprint}", headers=headers)
    try:
        with _open(request) as response:
            raw = response.read()
            new_etag = response.headers.get("ETag") if response.headers else None
    except urllib.error.HTTPError as exc:
        if exc.code == 304 and etag:
            return None
        detail: dict[str, Any] = {}
        with contextlib.suppress(OSError, ValueError, http.client.HTTPException):
            parsed = json.loads(exc.read())
            if isinstance(parsed, dict):
                detail = parsed  # pyright: ignore[reportUnknownVariableType]
        if exc.code == 404:
            raise _unknown_fingerprint(
                source,
                str(detail.get("message") or f"No schema is known for fingerprint {fingerprint}."),
                str(detail.get("hint") or _MIGRATE_HINT),
            ) from exc
        if exc.code == 429:
            retry = exc.headers.get("Retry-After") if exc.headers else None
            wait = f"{retry} seconds" if retry else "a few seconds"
            raise FptError(
                ExitCode.SERVER,
                f"{origin} rate-limited the schema request (429).",
                f"Wait {wait} and run `fpt check` again; later runs use the cached schema.",
                source=origin,
                error="rate_limited",
            ) from exc
        why = detail.get("message") or exc.reason or _status_phrase(exc.code)
        raise FptError(
            ExitCode.SERVER,
            f"{origin} answered the schema request with HTTP {exc.code}"
            + (f": {why}" if why else "."),
            "Retry later. The state file was not checked.",
            source=origin,
        ) from exc
    except (urllib.error.URLError, http.client.HTTPException, UnicodeError, OSError) as exc:
        # Neither is an OSError. HTTPException: a body cut off mid-read (IncompleteRead) or
        # an FPT_SERVER_URL host with a space (InvalidURL). UnicodeError: a host IDNA cannot
        # encode, such as one with an empty label ("x..invalid").
        raise FptError(
            ExitCode.NETWORK,
            f"cannot reach {origin} for the state schema: {getattr(exc, 'reason', exc)}",
            "Check the network and FPT_SERVER_URL, then retry. Once a fingerprint's schema "
            "is cached, a run that cannot reach the server checks against the cache.",
            source=origin,
        ) from exc
    try:
        body = json.loads(raw)
    except ValueError as exc:
        raise FptError(
            ExitCode.SERVER,
            f"{origin} sent a schema response that is not JSON.",
            "Retry later.",
            source=origin,
        ) from exc
    if not _usable(body):
        raise FptError(
            ExitCode.SERVER,
            f"{origin} sent a schema response with no json_schema.",
            "Retry later.",
            source=origin,
        )
    served = body.get("fingerprint")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if served != fingerprint:
        raise FptError(
            ExitCode.SERVER,
            f"{origin} sent the schema for fingerprint {_clip(repr(served))} when asked for "  # pyright: ignore[reportUnknownArgumentType]
            f"{fingerprint}.",
            "Retry later.",
            source=origin,
        )
    return body, new_etag  # pyright: ignore[reportUnknownVariableType]


@dataclass(frozen=True)
class LoadedSchema:
    """A schema response and how far its ``current`` flag can be trusted.

    ``source`` is ``server`` (fetched this run) or ``cache``. ``confirmed_at`` is when the
    server last said a current schema was current; ``unconfirmed`` means it was due to be
    asked again and could not be, so its currency is unknown (``confirmed_at`` then dates
    the last confirmation, if there was one).
    """

    body: dict[str, Any]
    source: str
    confirmed_at: float | None = None
    unconfirmed: str | None = None


def load_schema(fingerprint: str, source: str) -> LoadedSchema:
    """The schema response for ``fingerprint``, from the cache or the server."""
    if not _FINGERPRINT.fullmatch(fingerprint):
        raise _unknown_fingerprint(
            source,
            f"schema_fingerprint {fingerprint[:40]!r} is not a schema fingerprint "
            "(16 lowercase hex characters).",
            _MIGRATE_HINT,
        )
    cached = _read_cache(fingerprint)
    if cached is None:
        fetched = _fetch_schema(fingerprint, source)
        assert fetched is not None  # an unconditional GET never answers 304
        body, etag = fetched
        return _from_server(fingerprint, body, etag)
    if cached.get("current") is not True:
        return LoadedSchema(cached, "cache")
    etag, checked_at = _cache_meta(cached)
    if 0 <= _now() - checked_at < REVALIDATE_AFTER_SECONDS:
        return LoadedSchema(cached, "cache", confirmed_at=checked_at)
    try:
        fetched = _fetch_schema(fingerprint, source, etag)
    except FptError as exc:
        if exc.exit_code is ExitCode.VALIDATION:
            # Not a missing answer: the server does not know this fingerprint (the
            # migrate error), or FPT_SERVER_URL is malformed. Both fail as on a cache miss.
            raise
        # Keep the last confirmation (if any) so the caller can see how old the answer is.
        last = checked_at if checked_at > 0 else None
        return LoadedSchema(cached, "cache", confirmed_at=last, unconfirmed=exc.message)
    if fetched is None:
        cached.pop(_CACHE_META, None)
        now = _now()
        _write_cache(fingerprint, cached, etag, checked_at=now)
        return LoadedSchema(cached, "cache", confirmed_at=now)
    body, new_etag = fetched
    return _from_server(fingerprint, body, new_etag)


def _from_server(fingerprint: str, body: dict[str, Any], etag: str | None) -> LoadedSchema:
    """Cache a schema the server just sent; a current one counts as confirmed now."""
    now = _now()
    _write_cache(fingerprint, body, etag, checked_at=now)
    confirmed = now if body.get("current") is True else None
    return LoadedSchema(body, "server", confirmed_at=confirmed)


# --- value summaries --------------------------------------------------------------------


def _clip(text: str, limit: int = _VALUE_CLIP) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def summarize(value: Any) -> Any:
    """``value`` as it may be printed: scalars (strings clipped) as-is, containers as a shape."""
    if isinstance(value, str):
        return _clip(value)
    if isinstance(value, dict):
        keys = [str(key) for key in value]  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        return {"type": "object", "keys": keys[:10], "key_count": len(keys)}
    if isinstance(value, list):
        return {"type": "array", "length": len(value)}  # pyright: ignore[reportUnknownArgumentType]
    return value


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


def pointer_of(path: list[Any]) -> str:
    """An RFC 6901 JSON Pointer for ``path``."""
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in path)


# --- schema errors ----------------------------------------------------------------------

_MISSING: Any = object()


@dataclass
class Problem:
    """One shape problem, before it is shaped for output."""

    path: list[Any]
    validator: str
    expected: Any = None
    found: Any = _MISSING
    allowed: list[Any] | None = None


def _rule(error: ValidationError) -> Any:
    """The keyword's value in the schema (jsonschema types it ``Any | Unset``)."""
    return cast("Any", error.validator_value)


def _consts(error: ValidationError) -> list[Any]:
    if error.validator == "const":
        return [_rule(error)]
    return list(_rule(error))


def _union_types(branches: list[list[ValidationError]]) -> list[str]:
    types: list[str] = []
    for errors in branches:
        value = _rule(errors[0])
        names: list[Any] = list(cast("list[Any]", value)) if isinstance(value, list) else [value]
        for name in names:
            if str(name) not in types:
                types.append(str(name))
    return types


def _expand_choice(error: ValidationError) -> list[Problem]:
    """Reduce an ``anyOf``/``oneOf`` failure to the branch error an author can act on."""
    base = len(error.absolute_path)
    by_branch: dict[Any, list[ValidationError]] = {}
    for sub in error.context or []:
        by_branch.setdefault(sub.relative_schema_path[0], []).append(sub)
    branches = list(by_branch.values())

    def depth(sub: ValidationError) -> int:
        return len(sub.absolute_path) - base

    # Optional[int] given a string: every branch is one type error on the value itself.
    if all(len(b) == 1 and b[0].validator == "type" and depth(b[0]) == 0 for b in branches):
        return [
            Problem(
                list(error.absolute_path),
                "type",
                expected=_union_types(branches),
                found=error.instance,
            )
        ]

    def disc(sub: ValidationError) -> bool:
        return sub.validator in ("const", "enum") and depth(sub) >= 1

    # A discriminated union with an unknown tag: every branch rejects the tag.
    tag_paths: list[set[tuple[Any, ...]]] = [
        {tuple(s.absolute_path) for s in b if disc(s)} for b in branches
    ]
    shared: set[tuple[Any, ...]] = set(tag_paths[0]) if tag_paths else set()
    for paths in tag_paths[1:]:
        shared &= paths
    if len(branches) > 1 and shared:
        tag: tuple[Any, ...] = sorted(shared, key=len)[0]
        allowed: list[Any] = []
        for b in branches:
            for sub in b:
                if disc(sub) and tuple(sub.absolute_path) == tag:
                    allowed.extend(v for v in _consts(sub) if v not in allowed)
        found = next(s.instance for b in branches for s in b if tuple(s.absolute_path) == tag)
        return [Problem(list(tag), "enum", allowed=allowed, found=found)]

    # Otherwise drop the branches that visibly do not apply: wrong tag, wrong top-level type.
    def inapplicable(b: list[ValidationError]) -> bool:
        return any(disc(s) for s in b) or all(s.validator == "type" and depth(s) == 0 for s in b)

    candidates = [b for b in branches if not inapplicable(b)] or branches
    best = min(candidates, key=len)
    problems: list[Problem] = []
    for sub in best:
        problems.extend(_expand(sub))
    return problems


def _expand(error: ValidationError) -> list[Problem]:
    """The actionable problems behind one jsonschema error."""
    path = list(error.absolute_path)
    validator = str(error.validator)
    if validator in ("anyOf", "oneOf") and error.context:
        return _expand_choice(error)
    if validator == "required":
        instance: Any = error.instance
        names: list[str] = list(_rule(error))
        return [
            Problem([*path, name], "required", expected=name)
            for name in names
            if isinstance(instance, dict) and name not in instance
        ]
    if validator == "enum":
        return [Problem(path, "enum", allowed=list(_rule(error)), found=error.instance)]
    if validator == "const":
        return [Problem(path, "const", allowed=[_rule(error)], found=error.instance)]
    return [Problem(path, validator, expected=_rule(error), found=error.instance)]


def _record(document: Any, path: list[Any]) -> dict[str, Any]:
    """Identity of the record the error sits in: its account, and the nearest record with an id."""
    out: dict[str, Any] = {}
    node = document
    nodes: list[tuple[int, Any]] = [(0, node)]
    for depth, key in enumerate(path, start=1):
        try:
            node = node[key]
        except (KeyError, IndexError, TypeError):
            break
        nodes.append((depth, node))
    nearest: tuple[int, dict[str, Any]] | None = None
    for depth, node in nodes:
        if not isinstance(node, dict) or depth < 1:
            continue
        record = cast("dict[str, Any]", node)
        if depth == 2 and path[0] == "accounts":
            # Accounts identify themselves by account_id; older shapes used id.
            identity = record.get("account_id", record.get("id"))
            if isinstance(identity, (str, int)):
                out["account_id"] = identity
            if isinstance(record.get("name"), str):
                out["account_name"] = record["name"]
        elif isinstance(record.get("id"), (str, int)):
            nearest = (depth, record)
    if nearest is not None:
        depth, record = nearest
        out["record_id"] = record["id"]
        out["record_pointer"] = pointer_of(path[:depth])
    return out


def _detail(problem: Problem) -> str:
    where = pointer_of(problem.path) or "the document"
    if problem.validator == "required":
        return f"Missing required property {problem.expected!r} at {where}."
    found = (
        f" Found {json.dumps(summarize(problem.found), ensure_ascii=False)}."
        if problem.found is not _MISSING
        else ""
    )
    if problem.allowed is not None:
        allowed = _clip(json.dumps(problem.allowed, ensure_ascii=False), 400)
        return f"{where} must be one of {allowed}.{found}"
    if problem.validator == "type":
        expected: Any = problem.expected
        wanted = (
            " or ".join(str(name) for name in cast("list[Any]", expected))
            if isinstance(expected, list)
            else expected
        )
        return f"{where} must be of type {wanted}.{found}"
    rule = _clip(json.dumps(problem.expected, ensure_ascii=False), 200)
    return f"{where} fails the schema's {problem.validator} rule ({rule}).{found}"


def _broken_schema(fingerprint: str, why: str) -> FptError:
    cached = str(_cache_path(fingerprint))
    return FptError(
        ExitCode.SERVER,
        f"The schema for fingerprint {fingerprint} is broken: {_clip(why)}",
        f"Delete the cached schema, {cached}, then run `fpt check` again. If the error comes "
        "back, the server is sending a broken schema: retry later. The state file was not "
        "checked; do not edit it for this error.",
        source=cached,
    )


def _violations(document: Any, schema: dict[str, Any], fingerprint: str) -> list[ValidationError]:
    """jsonschema's errors for ``document``; raise :class:`FptError` when ``schema`` is broken."""
    from jsonschema.exceptions import SchemaError, UnknownType
    from jsonschema.validators import Draft202012Validator, validator_for
    from referencing.exceptions import Unresolvable

    # Bound first, for check_schema below: a malformed `$schema` makes validator_for raise.
    validator_class: Any = Draft202012Validator
    failure: Exception | None = None
    errors: list[ValidationError] = []
    try:
        validator_class = validator_for(schema)
        errors = list(validator_class(schema).iter_errors(document))
    except UnknownType as exc:
        raise _broken_schema(fingerprint, f"unknown type {exc.type!r}") from exc
    except Unresolvable as exc:
        raise _broken_schema(fingerprint, str(exc)) from exc
    except Exception as exc:
        failure = exc
    if failure is None and not errors:
        return []
    # A malformed keyword surfaces as whatever its validator trips on (AttributeError,
    # TypeError, re.error), or as errors that blame the file (`required: "abc"`). Checking
    # the schema itself costs more than checking the file, so ask only now whether the
    # schema is to blame; if an exception is not its fault, it is a bug in fpt.
    try:
        validator_class.check_schema(schema)
    except SchemaError as exc:
        raise _broken_schema(fingerprint, exc.message) from exc
    if failure is not None:
        raise failure
    return errors


def schema_errors(document: Any, schema: dict[str, Any], fingerprint: str) -> list[dict[str, Any]]:
    """Every shape problem in ``document``, as ``errors[]`` items sorted by pointer.

    List indexes in a pointer sort in numeric order, so ``/accounts/2`` precedes ``/accounts/10``.
    ``fingerprint`` names the schema in the :class:`FptError` raised when it is broken.
    """
    keyed: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    seen: set[tuple[str, str, str]] = set()
    for error in _violations(document, schema, fingerprint):
        for problem in _expand(error):
            pointer = pointer_of(problem.path)
            item: dict[str, Any] = {
                "pointer": pointer,
                "detail": _detail(problem),
                "type": problem.validator,
            }
            expected = problem.allowed if problem.allowed is not None else problem.expected
            if expected is not None:
                item["expected"] = expected
            if problem.found is not _MISSING:
                item["found"] = summarize(problem.found)
            item.update(_record(document, problem.path))
            key = (pointer, problem.validator, item["detail"])
            if key not in seen:
                seen.add(key)
                keyed.append(((_path_key(problem.path), problem.validator, item["detail"]), item))
    keyed.sort(key=lambda pair: pair[0])
    return [item for _, item in keyed]


def _path_key(path: list[Any]) -> tuple[tuple[int, Any], ...]:
    """Sort key for a path: list indexes compare as numbers, so /accounts/2 precedes /accounts/10."""
    return tuple((0, part) if isinstance(part, int) else (1, str(part)) for part in path)


# --- JSON syntax ------------------------------------------------------------------------


def _clip_line(line: str, column: int | None) -> str:
    if len(line) <= _LINE_CLIP:
        return line
    start = max(0, (column or 1) - 1 - _LINE_CLIP // 2)
    piece = line[start : start + _LINE_CLIP]
    return ("…" if start else "") + piece + ("…" if start + _LINE_CLIP < len(line) else "")


def _json_error(path: str, text: str, exc: json.JSONDecodeError) -> FptError:
    # Split on "\n" alone, as json counts lines: splitlines() also breaks on U+2028,
    # U+2029 and U+0085, which a state file written with ensure_ascii=False can hold
    # inside a string.
    lines = [line.rstrip("\r") for line in text.split("\n")]
    first = max(1, exc.lineno - _CONTEXT_LINES)
    last = min(len(lines), exc.lineno + _CONTEXT_LINES)
    context = [
        {
            "line": number,
            "text": _clip_line(lines[number - 1], exc.colno if number == exc.lineno else None),
            "error": number == exc.lineno,
        }
        for number in range(first, last + 1)
    ]
    return FptError(
        ExitCode.VALIDATION,
        f"{path} is not valid JSON: {exc.msg} at line {exc.lineno}, column {exc.colno}.",
        "Fix the JSON syntax at that line (the context shows the lines around it), then run "
        "`fpt check` again. Do not rewrite the whole file.",
        source=path,
        error="invalid_json",
        details={"line": exc.lineno, "column": exc.colno, "context": context},
    )


# --- the command ------------------------------------------------------------------------


def read_bytes(path: str) -> bytes:
    """Read a local input file, reporting I/O errors through the CLI."""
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


_CURSOR_TAG_LENGTH = 12
_CURSOR = re.compile(rf"([0-9]{{1,9}})\.([0-9a-f]{{{_CURSOR_TAG_LENGTH}}})")

# On Windows: a path every shell reads the same bare, and one no quoting makes safe in all.
_BARE_PATH = re.compile(r"[A-Za-z0-9_.:/][A-Za-z0-9_.:/-]*")
_UNQUOTABLE = re.compile(r"[$`%!\u201c\u201d\u201e]|\\\\")


def _command_path(path: str) -> str:
    """``path`` as it goes in a suggested command, or ``FILE`` when no spelling is safe.

    POSIX shells share ``shlex.quote``. On Windows the reader may be in cmd, PowerShell or
    Git Bash, and only double quotes group a path in all three (cmd does not know single
    quotes). A backslash needs them too: Git Bash drops a bare one. Inside double quotes
    some shell still expands ``$``, a backtick, ``%`` or ``!``, collapses ``\\\\``, or
    (PowerShell) closes on a curly quote, so such a path is left for the reader to fill in.
    """
    if sys.platform != "win32":
        return shlex.quote(path)
    if _BARE_PATH.fullmatch(path):
        return path
    return "FILE" if _UNQUOTABLE.search(path) else f'"{path}"'


def _cursor(offset: int, digest: str) -> str:
    """A next_cursor: the offset, tied to the file's hash so a changed file cannot reuse it."""
    return f"{offset}.{digest[-_CURSOR_TAG_LENGTH:]}"


def _offset(args: argparse.Namespace) -> tuple[int, str | None]:
    """The page offset and file tag a --cursor carries; (0, None) without one."""
    if args.limit < 1:
        raise FptError(
            ExitCode.VALIDATION,
            "--limit must be at least 1.",
            "Pass --limit 1 or more.",
            source="arguments",
        )
    if args.cursor is None:
        return 0, None
    match = _CURSOR.fullmatch(args.cursor)
    if match:
        return int(match[1]), match[2]
    raise FptError(
        ExitCode.VALIDATION,
        f"--cursor {args.cursor!r} is not a cursor.",
        "Pass the next_cursor value from the previous `fpt check` output unchanged.",
        source="arguments",
    )


def parse_json(raw: bytes, path: str) -> Any:
    """Parse a UTF-8 input, reporting the line and context of a syntax error."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise FptError(
            ExitCode.VALIDATION,
            f"{path} is not UTF-8 text: {exc.reason} at byte {exc.start}.",
            "A state file is UTF-8 JSON. Re-export it rather than editing the bytes.",
            source=path,
            error="invalid_json",
        ) from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise _json_error(path, text, exc) from exc


def schema_fingerprint(document: Any, path: str, digest: str) -> str:
    """Read the schema identifier or report why the document cannot be checked."""
    fingerprint: Any = (
        cast("dict[str, Any]", document).get("schema_fingerprint")
        if isinstance(document, dict)
        else None
    )
    if not isinstance(fingerprint, str) or not fingerprint:
        raise FptError(
            ExitCode.VALIDATION,
            f"{path} has no string schema_fingerprint, so there is no schema to check it against."
            if isinstance(document, dict)
            else f"{path} holds a JSON {_json_type(document)}, not a state document (an object).",
            _MIGRATE_HINT,
            pointer="/schema_fingerprint",
            source=path,
            error="missing_schema_fingerprint",
            details={"input_hash": digest},
        )

    return fingerprint


def _cmd_check(args: argparse.Namespace) -> int:
    path: str = args.file
    offset, tag = _offset(args)
    raw = read_bytes(path)
    digest = content_hash(raw)
    document = parse_json(raw, path)
    fingerprint = schema_fingerprint(document, path, digest)
    loaded = load_schema(fingerprint, path)
    body = loaded.body
    current = bool(body.get("current"))
    superseded_by = body.get("superseded_by")
    schema_info: dict[str, Any] = {
        "fingerprint": fingerprint,
        "current": current,
        "source": loaded.source,
    }
    warnings: list[str] = []
    next_action: str | None = None
    if loaded.confirmed_at is not None:
        schema_info["confirmed_at"] = datetime.fromtimestamp(
            loaded.confirmed_at, timezone.utc
        ).isoformat(timespec="seconds")
    if loaded.unconfirmed is not None:
        # A schema due to be rechecked that could not be: say so rather than claim current.
        schema_info["current"] = None
        warnings.append(
            f"Could not confirm that schema {fingerprint} is still current, so {path} was "
            f"checked against the cached copy ({loaded.unconfirmed}). The shape check holds "
            "either way; run `fpt check` again online to learn whether the file needs "
            "migrate_state."
        )
    elif not current:
        schema_info["superseded_by"] = superseded_by
        newer = f" to {superseded_by}" if superseded_by else ""
        warnings.append(
            f"{path} is on an outdated schema ({fingerprint}); it was checked against that "
            f"schema, not the current one. Refresh it{newer} with the migrate_state tool."
        )
        next_action = "Fix any errors, then refresh the file with the migrate_state tool."
    elif loaded.confirmed_at is not None and loaded.source == "cache":
        schema_info["note"] = "current as of confirmed_at; rechecked with the server daily"

    errors = schema_errors(document, body["json_schema"], fingerprint)
    if not errors:
        return emit(
            envelope(
                {"path": path, "valid": True, "errors": [], "schema": schema_info},
                input_hash=digest,
                schema_fingerprint=fingerprint,
                next_action=None if current else "Refresh the file with the migrate_state tool.",
                warnings=warnings,
            )
        )

    count = len(errors)
    recheck = f"fpt check {_command_path(path)}"
    if tag is not None and tag != digest[-_CURSOR_TAG_LENGTH:]:
        # The offset counts into the error list of the file the cursor came from. Once
        # the file changes, that list shifts, and the offset would silently skip errors.
        raise FptError(
            ExitCode.VALIDATION,
            f"{path} changed since that --cursor was issued.",
            f"Run `{recheck}` again without --cursor.",
            source="arguments",
            details={"input_hash": digest},
        )
    if offset >= count:
        raise FptError(
            ExitCode.VALIDATION,
            f"--cursor {args.cursor} is past the end: {path} has {count} "
            f"problem{'s' if count != 1 else ''}.",
            f"Run `{recheck}` again without --cursor.",
            source="arguments",
            details={"total": count, "input_hash": digest},
        )
    page = errors[offset : offset + args.limit]
    more = offset + args.limit < count
    next_cursor = _cursor(offset + args.limit, digest) if more else None
    continue_with = f"{recheck} --limit {args.limit} --cursor {next_cursor}" if more else None
    follow = f"Fix the errors, then run `{recheck}` again."
    raise FptError(
        ExitCode.VALIDATION,
        f"{path} does not match the state schema: {count} problem{'s' if count != 1 else ''}.",
        "Fix each error at its pointer: `expected` says what is allowed and `found` what the "
        "file holds. Where a required property is missing, add it. Change nothing else. The "
        "server still validates the file on upload."
        + (f" More errors remain; page with `{continue_with}`." if continue_with else ""),
        source=path,
        error="invalid_state_shape",
        details={
            "errors": page,
            "total": count,
            "truncated": more,
            "next_cursor": next_cursor,
            "next_action": continue_with or next_action or follow,
            "schema": schema_info,
            "schema_fingerprint": fingerprint,
            "input_hash": digest,
            "warnings": warnings,
        },
    )


def register_check(subparsers: Any) -> None:
    """Add ``fpt check``."""
    parser = subparsers.add_parser(
        "check",
        help="check a state file's shape offline against the cached state schema",
        description="Check FILE's shape against the state schema its schema_fingerprint "
        "names. The schema is fetched from the server and cached; a cached current schema "
        "is rechecked with the server once a day, so the outdated-schema warning fires "
        "after a newer schema ships. The file is never "
        "sent anywhere, and the server stays the final validator. A valid file prints "
        "data.valid; an invalid one exits 2 with errors[] (pointer, detail, type, "
        "expected, found, and where known account_id, account_name, record_id, "
        "record_pointer) on standard error, sorted by pointer with list indexes in numeric "
        "order, and paged by --limit and "
        "--cursor.",
        epilog=EXIT_CODES_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("file", help="the state file to check")
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help=f"most errors to print (default {DEFAULT_LIMIT})",
    )
    parser.add_argument("--cursor", help="the next_cursor of a previous run, to see more errors")
    parser.set_defaults(func=_cmd_check)
