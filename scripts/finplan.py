#!/usr/bin/env python3
# json.loads returns Any, so the parsed-document plumbing is inherently unknown to
# pyright; the rest of the module is checked strictly.
# pyright: reportUnknownVariableType=none, reportUnknownMemberType=none, reportUnknownArgumentType=none
"""FinPlan plugin client-side helper dispatcher.

Stdlib-only and fully type-annotated. It holds the deterministic client-side
algorithms the plugin previously encoded as English prose (and re-derived on every
run). ``save`` and ``hash`` are a generated copy of the fpt CLI's save module
(``packages/fpt/fpt/save.py``), so ``finplan.py save`` and ``fpt save`` behave the
same, and ``save`` runs through fpt itself when a supported version is installed;
``inject``, ``fmt`` and ``projection-input`` are the plugin's own.

* ``inject`` — embed raw data files into placeholder tokens in an HTML file.
* ``save``   — merge a ``manage_state`` response (an update, a removal, or a full
               document) into a local state file, verifying the rebuilt document
               against the server-returned ``state_hash`` before writing.
               ``--from-url`` installs a full document served as a download
               (``urls.data``) instead. ``apply-delta`` is an alias.
* ``hash``   — print a state file's content hash, for ``save --expect-hash``.
* ``check-saved`` — report whether a state file changed outside ``save`` since the
               last save (``save`` keeps a copy as ``<file>.last-saved.json``), and
               show what changed. Exits 3 on a change.
* ``fmt``    — format integer cents as a ``$X,XXX.XX`` dollar string, or add
               ``*_dollars`` siblings for every ``*_cents`` leaf in a JSON doc.
* ``workdir`` — create the private directory for plan data on its way to disk
               (responses, downloads) and print its path.
* ``projection-input`` — project a state document down to the slice a
               ``run_projection`` call needs, so the full document never enters
               model context.
"""

from __future__ import annotations

# >>> BEGIN fpt.save
# Generated from packages/fpt/fpt/save.py by scripts/sync_fpt_save.py. Do not edit
# between these markers: edit save.py, then run the script.
import argparse
import contextlib
import hashlib
import http.client
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Generator, Iterator
from typing import Any, Union

# Response keys that are transport/verification metadata, never persisted state.
_TRANSIENT_KEYS: tuple[str, ...] = (
    "success",
    "message",
    "state_hash",
    "action",
    "changed",
    "migrated",
    "warnings",
    # The handle manage_state stores the result under. A caller that sent a state_ref
    # gets one on an inline full document too, beside the document's own keys.
    "state_ref",
    # update_goal appends these three *after* _mutation_response has hashed the
    # document (state.py `for key in (...): response[key] = establishment[key]`), so
    # they are transport metadata that was never part of what the server hashed. The
    # auto-create case that adds `provisional_account` also sets force_full, so it
    # always arrives on the full-document path — leave them out and every auto-created
    # goal fails verification.
    "provisional_account",
    "eligible_accounts",
    "candidate_owner_ids",
)

# Every list section of a UserState document, keyed by the fields that identify an
# item in it. An excluded account's external id is scoped to its source system.
RECORD_KEYS: dict[str, tuple[str, ...]] = {
    "accounts": ("account_id",),
    "goals": ("id",),
    "income_streams": ("id",),
    "expenses": ("id",),
    "excluded_external_accounts": ("system", "external_id"),
}

# The sections manage_state edits item by item: those with a single id field.
_LIST_SECTIONS: dict[str, str] = {
    section: keys[0] for section, keys in RECORD_KEYS.items() if len(keys) == 1
}

# The removal action for each list section. Its response carries only the removed
# item's id (``{"account_id": …}`` or ``{"id": …}``) as ``changed.item``.
_REMOVE_ACTIONS: dict[str, str] = {
    "remove_account": "accounts",
    "remove_goal": "goals",
    "remove_income_stream": "income_streams",
    "remove_expense": "expenses",
}
# Exit codes, shared for good by finplan.py and the fpt CLI that takes its commands
# over: a caller branches on the code without parsing text. finplan.py uses all but
# 5, which is reserved so the commands that talk to the server add no codes of their
# own. 1 stays what Python itself exits with on an uncaught error.
EXIT_OK = 0
EXIT_INTERNAL = 1
EXIT_VALIDATION = 2
EXIT_HASH_MISMATCH = 3
EXIT_LOCAL_IO = 4
EXIT_AUTH = 5
EXIT_NETWORK = 6
EXIT_SERVER = 7

_EXIT_CODE_NAMES: dict[int, str] = {
    EXIT_INTERNAL: "internal",
    EXIT_VALIDATION: "validation",
    EXIT_HASH_MISMATCH: "hash_mismatch",
    EXIT_LOCAL_IO: "local_io",
    EXIT_AUTH: "auth",
    EXIT_NETWORK: "network",
    EXIT_SERVER: "server",
}

EXIT_CODES_HELP = """\
exit codes (shared with fpt; one table for every command):
  0  success
  1  internal error (an uncaught exception; a bug)
  2  validation: bad arguments, a malformed response or state file, a
     removal whose target is missing or ambiguous, a --from-url that is
     not one of FinPlan's own download URLs, or a full document that lacks
     keys the state file holds (error: dropped_keys)
  3  hash mismatch or stale write: the rebuilt document does not match the
     server's state_hash, or the file changed since --expect-hash was
     recorded; nothing was written. Also check-saved: the file changed outside
     save since the last save
  4  local I/O: a file could not be read or written
  5  authentication (reserved)
  6  network: a --from-url download could not reach the server
  7  server error: the server answered a --from-url download with an HTTP
     error (most often an expired link)
"""

# Where --from-url may download from. The hosted server serves downloads under
# `<base>/files/`; FINPLAN_FILE_SERVER_URL is the same override the server reads for
# its own base URL. Without it, finplan.py reads the host from the plugin's .mcp.json,
# so a fork pointed at another server accepts that server's links; finplan.py sets
# _mcp_config after its copy of this module. fpt has no such file and uses the default.
_FILE_SERVER_ENV = "FINPLAN_FILE_SERVER_URL"
_DEFAULT_FILE_SERVER = "https://mcp.finplan.tools"
_mcp_config: str | None = None
# A local (stdio) server writes downloads here and links them as file:// URLs. The
# default and the variable match the server's (finplan_core.io.finplan_temp_dir).
_DATA_DIR_ENV = "FINPLAN_DATA_DIR"
_DEFAULT_DATA_DIR = "/tmp/finplan"
# The server mints no plan download larger than this (MAX_STATE_DOWNLOAD_BYTES), so a
# bigger one is not a state document. Every download fetched here is one: from
# migrate_state, manage_state or the sync tools. Result bundles may be larger
# (MAX_BUNDLE_SIZE_BYTES), but they are never fetched here.
_MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
_DOWNLOAD_TIMEOUT_SECONDS = 60


def compute_state_hash(document: dict[str, Any]) -> str:
    """Content hash of a full state document, matching the MCP server.

    SHA-256 over the canonical (sorted-key, compact) JSON of the document, prefixed
    ``sha256:``. This mirrors ``compute_state_hash`` in the MCP server's
    ``tools/state.py`` byte-for-byte, so a client that reconstructs the full
    document from a delta can verify it against the server-returned hash.
    """
    payload = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _fs_step(step: str, path: str) -> None:
    """Called just before each filesystem step a concurrent writer could race.

    ``step`` is ``read``, ``flock``, ``link``, ``excl-create`` or ``replace``; ``path``
    is the file the step reads, locks or writes (never a temporary name). It does nothing
    here. The race test replaces it to land an edit, a deletion, a create or a crash at
    exactly that step, and enumerates the steps by recording a clean save, so a new
    step routed through this is tested with no new test.
    """


def _read_text(source: str) -> str:
    """Read text from a file path, or from stdin when ``source`` is ``-``."""
    if source == "-":
        return sys.stdin.read()
    _fs_step("read", source)
    with open(source, encoding="utf-8") as handle:
        return handle.read()


# The extra fields an error may carry beside the fixed ones. Each name has one
# meaning in every error that uses it, so a caller reads a field without first
# checking which error it is in. skills/finplan/packages/state.md lists the same.
_DETAIL_FIELDS = {
    "section": "the section the response's changed.section named",
    "allowed_sections": "the sections a delta may change",
    "expected_section": "the section the removal action must change",
    "id_key": "the id field of the section, e.g. account_id",
    "id": "the id the removal targets",
    "item": "the response's changed.item",
    "match_count": "how many state-file entries carry that id",
    "expected_hash": "the hash the save required (null when it required no file)",
    "found_hash": "the hash it found (null when there was no file)",
    "pending": "the path the response was kept at (null when it could not be kept)",
    "url": "the --from-url value",
    "http_status": "the HTTP status the download got",
    "server_message": "the response's message",
    "dropped_keys": "JSON Pointers to the state-file keys the server does not keep",
}


class _SaveError(Exception):
    """A ``save`` failure, reported to stderr as one JSON object.

    ``pointer`` is a JSON Pointer (RFC 6901) into the document named by
    ``source`` — the response or the state file — following RFC 9457's
    ``errors[].pointer``. ``hint`` says what to change, and where an obvious wrong
    move exists, what not to do instead. ``details`` keys must be names in
    :data:`_DETAIL_FIELDS`.
    """

    def __init__(
        self,
        exit_code: int,
        message: str,
        hint: str,
        pointer: str | None = None,
        source: str | None = None,
        details: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> None:
        super().__init__(message)
        unknown = set(details or {}) - set(_DETAIL_FIELDS)
        if unknown:
            raise ValueError(f"undocumented error fields: {sorted(unknown)}")
        self.exit_code = exit_code
        # Code 3 covers two failures a caller recovers from differently, so the
        # name, not the code, tells a stale write from a hash mismatch.
        self.error = error or _EXIT_CODE_NAMES[exit_code]
        self.message = message
        self.hint = hint
        self.pointer = pointer
        self.source = source
        self.details = details or {}

    def to_json(self) -> dict[str, Any]:
        """The stderr payload: what failed, where, and what to change."""
        payload: dict[str, Any] = {
            "error": self.error,
            "exit_code": self.exit_code,
            "message": self.message,
            "source": self.source,
            "pointer": self.pointer,
            "hint": self.hint,
        }
        payload.update(self.details)
        return payload


_DO_NOT_HAND_WRITE = (
    "Do not write the state file by hand or with a shell redirect to get around this."
)


def _load_json_object(path: str, label: str) -> dict[str, Any]:
    """Read ``path`` (``-`` for stdin) as a JSON object, or raise :class:`_SaveError`."""
    try:
        text = _read_text(path)
    except OSError as exc:
        raise _SaveError(
            EXIT_LOCAL_IO,
            f"cannot read {label} {path!r}: {exc}",
            f"Check that {path!r} exists and is readable.",
            source=label,
        ) from exc
    return _parse_json_object(text, path, label)


def _parse_json_object(text: str, path: str, label: str) -> dict[str, Any]:
    """Parse ``text``, read from ``path``, as a JSON object, or raise :class:`_SaveError`."""
    try:
        parsed: Any = json.loads(text)
    except json.JSONDecodeError as exc:
        raise _SaveError(
            EXIT_VALIDATION,
            f"{label} {path!r} is not valid JSON: {exc}",
            f"Pass the {label} exactly as produced, unedited.",
            pointer="",
            source=label,
        ) from exc
    if not isinstance(parsed, dict):
        raise _SaveError(
            EXIT_VALIDATION,
            f"{label} {path!r} is not a JSON object",
            f"The {label} must be a JSON object.",
            pointer="",
            source=label,
        )
    return parsed


def _matching_indexes(items: list[Any], id_key: str, item_id: Any) -> list[int]:
    """Indexes of every entry in ``items`` whose ``id_key`` equals ``item_id``."""
    return [
        index
        for index, current in enumerate(items)
        if isinstance(current, dict) and current.get(id_key) == item_id
    ]


def _apply_delta_to_document(
    state: dict[str, Any], changed: dict[str, Any], action: Any = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``state`` with ``changed`` applied, and a summary of the change.

    A ``person`` change (``update_person``, ``set_spouse``, ``clear_spouse``)
    replaces ``state['person']`` wholesale with the server's merged person. A
    list-section change replaces the item with a matching id or appends it when
    none matches. A ``remove_*`` action deletes the one item with that id, and
    refuses when no item or more than one carries it: the server removes the first
    match only, so a duplicate here means the local file is not the document the
    server edited.

    The summary is ``{"change", "section", "item_id", "item"}``: ``item`` is the
    entry that changes — the new one for an update, the removed one for a removal.

    Raises:
        _SaveError: an unknown section, a removal for the wrong section, or a
            removal whose target is missing or ambiguous (all validation errors).
    """
    document = dict(state)
    section = changed.get("section")
    item = changed.get("item")
    if section == "person":
        document["person"] = item
        return document, {"change": "replaced", "section": section, "item_id": None, "item": item}
    if section not in _LIST_SECTIONS:
        raise _SaveError(
            EXIT_VALIDATION,
            f"unknown delta section {section!r}",
            "Pass the manage_state response unedited; 'changed.section' must be one of "
            + ", ".join(["person"] + sorted(_LIST_SECTIONS)),
            pointer="/changed/section",
            source="response",
            details={"allowed_sections": ["person"] + sorted(_LIST_SECTIONS), "section": section},
        )
    id_key = _LIST_SECTIONS[section]
    existing = document.get(section)
    items: list[Any] = list(existing) if isinstance(existing, list) else []
    item_id = item.get(id_key) if isinstance(item, dict) else None
    matches = _matching_indexes(items, id_key, item_id)

    if action in _REMOVE_ACTIONS:
        expected_section = _REMOVE_ACTIONS[action]
        if section != expected_section:
            raise _SaveError(
                EXIT_VALIDATION,
                f"{action} must change section {expected_section!r}, not {section!r}",
                "Pass the manage_state response unedited.",
                pointer="/changed/section",
                source="response",
                details={"expected_section": expected_section, "section": section},
            )
        # Checked before matching: a None id would otherwise match any entry that
        # also lacks the key, and the error would surface as a hash mismatch.
        if item_id is None:
            raise _SaveError(
                EXIT_VALIDATION,
                f"{action}: response changed.item carries no {id_key}",
                "Pass the manage_state response unedited.",
                pointer=f"/changed/item/{id_key}",
                source="response",
                details={"id_key": id_key, "item": item},
            )
        if len(matches) != 1:
            problem = "no" if not matches else f"{len(matches)}"
            raise _SaveError(
                EXIT_VALIDATION,
                f"{action}: the state file has {problem} {section} entries with "
                f"{id_key}={item_id!r}, so the removal has no single target",
                "The state file is not the document the server edited. Re-read the state "
                "file and run the removal against it again. " + _DO_NOT_HAND_WRITE,
                pointer=f"/changed/item/{id_key}",
                source="response",
                details={"id_key": id_key, "id": item_id, "match_count": len(matches)},
            )
        removed = items.pop(matches[0])
        document[section] = items
        return document, {
            "change": "removed",
            "section": section,
            "item_id": item_id,
            "item": removed,
        }

    if matches:
        items[matches[0]] = item
        change = "updated"
    else:
        items.append(item)
        change = "added"
    document[section] = items
    return document, {"change": change, "section": section, "item_id": item_id, "item": item}


def _verify_hash(
    document: dict[str, Any], expected_hash: str, changed: dict[str, Any] | None = None
) -> None:
    """Raise :class:`_SaveError` unless ``document`` hashes to ``expected_hash``.

    ``changed`` is a delta response's ``changed`` block. Given one, a mismatch that
    keys of the file's own explain is reported with those keys named: no redone edit
    can save that file, so the generic "redo the edit" hint would send the caller
    round in a loop.
    """
    actual_hash = compute_state_hash(document)
    if actual_hash == expected_hash:
        return
    details: dict[str, Any] = {"expected_hash": expected_hash, "found_hash": actual_hash}
    ignored = _keys_explaining_mismatch(document, changed, expected_hash) if changed else []
    if ignored:
        details["dropped_keys"] = [_pointer(path) for path in ignored]
        raise _SaveError(
            EXIT_HASH_MISMATCH,
            "state_hash mismatch — the state file holds keys FinPlan's schema does not "
            f"have, which the server ignores: {_describe_paths(ignored)}. Without them "
            "the document matches the server hash. Refusing to write.",
            "Nothing was written; the state file is unchanged. Redoing the edit will not "
            "help: no edit of this file can be saved while it holds those keys. Stop and "
            "tell the user which keys they are, so they can decide where that "
            "information should live. " + _DO_NOT_HAND_WRITE,
            pointer=_pointer(ignored[0]),
            source="state file",
            details=details,
        )
    raise _SaveError(
        EXIT_HASH_MISMATCH,
        "state_hash mismatch — the document does not match the server hash "
        f"(expected {expected_hash}, got {actual_hash}). Refusing to write.",
        "Nothing was written; the state file is unchanged. Re-read it, redo the edit "
        "against it, and save the new response. If the same edit has already failed "
        "this way, the state file may hold keys of its own that the server ignores; "
        "stop and tell the user rather than retrying. " + _DO_NOT_HAND_WRITE,
        pointer="/state_hash",
        source="response",
        details=details,
    )


# A key path inside a state document: object keys and list indexes, outermost first.
# Union, not |: an alias is evaluated at import, and the plugin's copy runs on 3.9.
_KeyPath = tuple[Union[str, int], ...]  # noqa: UP007


def _pointer(path: _KeyPath) -> str:
    """The RFC 6901 JSON Pointer for ``path``."""
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in path)


def _describe_paths(paths: list[_KeyPath], limit: int = 8) -> str:
    """A short list of key paths for a message: list indexes folded, repeats counted.

    ``/accounts/3/balance_note`` and ``/accounts/7/balance_note`` read as
    ``/accounts/*/balance_note (2)``. Only list indexes fold, so an object key that
    happens to be all digits stays as it is. The error's ``dropped_keys`` holds them all.
    """
    counts: dict[str, int] = {}
    for path in paths:
        folded = _pointer(tuple("*" if isinstance(part, int) else part for part in path))
        counts[folded] = counts.get(folded, 0) + 1
    names = [name if n == 1 else f"{name} ({n})" for name, n in counts.items()]
    if len(names) > limit:
        names = names[:limit] + [f"and {len(names) - limit} more"]
    return ", ".join(names)


def _dropped_keys(local: Any, kept: Any, path: _KeyPath = ()) -> list[_KeyPath]:
    """Paths to the keys ``local`` holds and ``kept`` lacks, where both still hold the parent.

    Objects compare key by key. A top-level list section compares item by item,
    matched by the section's id key, so a removed item is a removal, not a loss.
    A list with no id (``amount_steps``, ``deposit_schedule``, match tiers) is not
    paired at all: each local item reports its keys that no returned item has.
    That relies on those items being flat and fully serialized, so a key the
    schema lacks is missing from every returned item, and it does not depend on
    the server keeping their order. It refuses falsely in one case: deleting the
    only sub-item that held a key of the file's own, which ``--allow-dropped-keys``
    covers. Lists of scalars are not compared.
    A key whose value is null holds nothing and is not reported, and neither are
    the transient response keys, which no state file should hold.
    """
    found: list[_KeyPath] = []
    if isinstance(local, dict) and isinstance(kept, dict):
        for key, value in local.items():
            if not path and key in _TRANSIENT_KEYS:
                continue
            if key not in kept:
                if value is not None:
                    found.append((*path, key))
            else:
                found.extend(_dropped_keys(value, kept[key], (*path, key)))
    elif (
        isinstance(local, list)
        and isinstance(kept, list)
        and len(path) == 1
        and path[0] in _LIST_SECTIONS
    ):
        id_key = _LIST_SECTIONS[str(path[0])]
        by_id: dict[str | int, Any] = {}
        for item in kept:
            if isinstance(item, dict) and isinstance(item.get(id_key), (str, int)):
                by_id.setdefault(item[id_key], item)
        for index, item in enumerate(local):
            item_id = item.get(id_key) if isinstance(item, dict) else None
            if isinstance(item_id, (str, int)) and item_id in by_id:
                found.extend(_dropped_keys(item, by_id[item_id], (*path, index)))
    elif isinstance(local, list) and isinstance(kept, list):
        known = {key for item in kept if isinstance(item, dict) for key in item}
        # An empty returned list (every sub-item deleted) gives nothing to compare.
        for index, item in enumerate(local if known else []):
            if isinstance(item, dict):
                found.extend(
                    (*path, index, key)
                    for key, value in item.items()
                    if value is not None and key not in known
                )
    return found


def _without(document: dict[str, Any], paths: list[_KeyPath]) -> dict[str, Any]:
    """A copy of ``document`` with the key at each of ``paths`` removed."""
    copy: dict[str, Any] = json.loads(json.dumps(document))
    for path in paths:
        parent: Any = copy
        for part in path[:-1]:
            parent = parent[part]
        parent.pop(path[-1], None)
    return copy


def _keys_explaining_mismatch(
    document: dict[str, Any], changed: dict[str, Any], expected_hash: str
) -> list[_KeyPath]:
    """Paths to keys of the file's own whose removal makes ``document`` match.

    The server drops keys its schema lacks before it hashes, so a file carrying such
    keys can never reproduce a delta's hash. A delta does not carry the whole
    document, so the candidates are guessed: keys missing from the server's own
    ``changed.item`` on the other items of its section; keys only some items of a
    section carry (the server writes every field on every item); and top-level keys
    starting with ``_``. They are reported only when removing them all reproduces the
    hash, so a guess is never presented as the cause. In a section other than
    ``changed.section``, an extra key on the only item, or on every item, cannot be
    told from a schema field, so that mismatch falls back to the generic hint.
    """
    candidates: list[_KeyPath] = []
    section = changed.get("section")
    reference = changed.get("item")
    for name, items in document.items():
        if name.startswith("_") and items is not None:
            candidates.append((name,))
            continue
        if name not in _LIST_SECTIONS or not isinstance(items, list):
            continue
        rows = [(index, item) for index, item in enumerate(items) if isinstance(item, dict)]
        if name == section and isinstance(reference, dict):
            known = set(reference)
        elif rows:
            known = set.intersection(*(set(item) for _, item in rows))
        else:
            continue
        candidates.extend(
            (name, index, key)
            for index, item in rows
            for key, value in item.items()
            if key not in known and value is not None
        )
    if not candidates or compute_state_hash(_without(document, candidates)) != expected_hash:
        return []
    return candidates


class _Destination:
    """What the file a save would replace held when it was read.

    ``data`` is the raw bytes (None when the file is absent); ``content_hash`` is
    :func:`content_hash` of them; ``state_hash`` is the server-comparable hash, or
    None when the bytes are not a JSON object.
    """

    def __init__(self, data: bytes | None) -> None:
        self.data = data
        self.exists = data is not None
        self.state_hash: str | None = None
        self.content_hash: str | None = None
        if data is not None:
            self.state_hash = _state_hash_of_bytes(data)
            self.content_hash = self.state_hash or _bytes_hash(data)


def _state_hash_of_bytes(data: bytes) -> str | None:
    """:func:`compute_state_hash` of ``data`` parsed, or None if it is no JSON object."""
    try:
        parsed: Any = json.loads(data.decode("utf-8"))
    except ValueError:  # JSONDecodeError and UnicodeDecodeError both subclass it
        return None
    return compute_state_hash(parsed) if isinstance(parsed, dict) else None


def _bytes_hash(data: bytes) -> str:
    """Hash of raw bytes, for a file that does not parse as a state document.

    A distinct prefix, so it can never equal a server ``state_hash``: a corrupt
    file still has a hash to pass to ``--expect-hash`` before it is replaced, but
    no response can ever be taken as a duplicate of it.
    """
    return "sha256-bytes:" + hashlib.sha256(data).hexdigest()


def content_hash(data: bytes) -> str:
    """The hash ``--expect-hash`` compares: the state hash, else the bytes hash.

    For a state file this is the server's own hash of it, so the ``result_hash``
    one save prints is the ``--expect-hash`` the next one passes.
    """
    return _state_hash_of_bytes(data) or _bytes_hash(data)


def _read_destination(path: str) -> _Destination:
    """Read the file a save would replace, or raise :class:`_SaveError`."""
    _fs_step("read", path)
    try:
        with open(path, "rb") as handle:
            return _Destination(handle.read())
    except FileNotFoundError:
        return _Destination(None)
    except OSError as exc:
        raise _SaveError(
            EXIT_LOCAL_IO,
            f"cannot read state file {path!r}: {exc}",
            f"Check that {path!r} is readable.",
            source="state file",
        ) from exc


def _write_temp(target: str, data: bytes) -> str:
    """Write ``data`` to a new uniquely named file beside ``target``; return its path.

    Unique, so two saves of one file never write through the same temporary path,
    and in the same directory, so the ``os.replace`` that installs it stays on one
    filesystem and is atomic. The file is removed again if the write fails.
    """
    directory = os.path.dirname(os.path.abspath(target))
    fd, tmp_path = tempfile.mkstemp(
        dir=directory, prefix="." + os.path.basename(target) + ".", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        _remove_quietly(tmp_path)
        raise
    return tmp_path


def _remove_quietly(path: str) -> None:
    """Delete ``path`` if it exists; a cleanup failure must not mask the real error."""
    with contextlib.suppress(OSError):
        os.unlink(path)


def _replace_with(target: str, data: bytes) -> None:
    """Atomically make ``target`` hold ``data``, through a unique temporary file."""
    tmp_path = _write_temp(target, data)
    try:
        _fs_step("replace", target)
        os.replace(tmp_path, target)
    finally:
        _remove_quietly(tmp_path)


def _acquire_lock(fd: int) -> bool:
    """Take an exclusive lock on ``fd``, blocking; False if the platform has none."""
    if sys.platform == "win32":  # pragma: no cover - exercised only on Windows
        import msvcrt

        # LK_LOCK retries for about ten seconds, then raises OSError.
        msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        return True
    try:
        import fcntl
    except ImportError:
        return False
    fcntl.flock(fd, fcntl.LOCK_EX)
    return True


def _release_lock(fd: int) -> None:
    """Release :func:`_acquire_lock`'s lock. Closing the fd releases ``flock``."""
    if sys.platform == "win32":  # pragma: no cover - exercised only on Windows
        import msvcrt

        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


@contextlib.contextmanager
def _file_lock(path: str, warnings: list[Any]) -> Generator[None, None, None]:
    """Hold an exclusive lock on ``path`` for the duration of the block.

    The lock is taken on a ``<path>.lock`` sidecar, not on ``path`` itself:
    ``os.replace`` swaps in a new inode, so a lock held on the old one would guard
    nothing for the next writer. The sidecar is left in place — deleting it would
    let a waiter lock an unlinked inode while a newcomer locks a fresh one. Where
    the platform offers no lock, the save goes ahead and says so in ``warnings``.
    """
    fd = os.open(path + ".lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        _fs_step("flock", path)
        locked = _acquire_lock(fd)
        if not locked:
            warnings.append(
                f"no file locking on this platform; {path} was saved without a lock, "
                "so a concurrent save could go undetected"
            )
        try:
            yield
        finally:
            if locked:
                _release_lock(fd)
    finally:
        os.close(fd)


def _pending_path(path: str) -> str:
    return path + ".pending.json"


def _stale_write(
    path: str,
    expected: str | None,
    found: _Destination,
    response: dict[str, Any],
    keep_pending: bool,
) -> _SaveError:
    """Build the stale-write error, first saving ``response`` beside the file.

    ``expected`` is the ``--expect-hash`` (None for a create, which expected no
    file). The pending copy is what lets the user see what the lost edit was; it is
    never applied automatically, because it was computed against an older file.
    """
    pending: str | None = None
    if keep_pending:
        pending = _pending_path(path)
        try:
            _replace_with(
                pending, (json.dumps(response, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
            )
        except OSError:
            pending = None
    if expected is None:
        what = f"{path!r} was created by someone else after this save began"
    elif not found.exists:
        what = f"{path!r} was deleted after its hash was recorded"
    else:
        what = f"{path!r} changed after its hash was recorded"
    kept = f"The server's response was kept in {pending!r}. " if pending else ""
    return _SaveError(
        EXIT_HASH_MISMATCH,
        f"stale write: {what} (expected {expected}, found {found.content_hash}). "
        "The file was left untouched.",
        f"{kept}This edit was made against an older version of the file and must be "
        "reapplied: re-read the state file, record its hash, redo the manage_state "
        "call against it, and save that new response. Do not write the state file "
        "directly, and do not copy the pending response over it.",
        pointer="",
        source="state file",
        details={"expected_hash": expected, "found_hash": found.content_hash, "pending": pending},
        error="stale_write",
    )


def _check_fresh(
    path: str,
    expected: str | None,
    current: _Destination,
    response: dict[str, Any],
    keep_pending: bool,
) -> None:
    """Raise a stale write unless ``current`` is the file the edit was made against.

    With ``--expect-hash`` the file must still exist and still have that hash; with
    none (a create) it must still be absent.
    """
    if expected is None:
        if current.exists:
            raise _stale_write(path, expected, current, response, keep_pending)
        return
    if current.content_hash != expected:
        raise _stale_write(path, expected, current, response, keep_pending)


def _install_new(tmp_path: str, out_path: str) -> bool:
    """Put ``tmp_path`` at ``out_path`` only if nothing is there; False if something is.

    ``os.link`` is the exclusive create: it fails if the name exists, and the file
    it creates is already complete. Where a filesystem has no hard links, an
    ``O_EXCL`` create claims the name and a replace fills it.
    """
    try:
        _fs_step("link", out_path)
        os.link(tmp_path, out_path)
        return True
    except FileExistsError:
        return False
    except OSError:
        pass
    try:
        _fs_step("excl-create", out_path)
        os.close(os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644))
    except FileExistsError:
        return False
    try:
        _fs_step("replace", out_path)
        os.replace(tmp_path, out_path)
    except BaseException:
        # The rename did not happen, so out_path is still this call's empty
        # placeholder (other saves are held off by the lock). Left in place, the
        # next save would take it for an existing, corrupt state file. A hard kill
        # between the create and the replace still leaves it: the stdlib has no
        # rename-without-replace to close that window.
        _remove_quietly(out_path)
        raise
    return True


def _record_path(path: str) -> str:
    """Where ``save`` keeps a copy of what it last wrote to ``path``."""
    return path + ".last-saved.json"


def _write_record(path: str, data: bytes, warnings: list[Any]) -> None:
    """Keep ``data``, the bytes just installed at ``path``, as ``<path>.last-saved.json``.

    A copy and not a bare hash, so that a later :func:`check_saved` can name the field
    that changed, not just say that something did. It is the bytes as written, unknown
    keys included, so a file carrying keys FinPlan does not define (``_notes``) matches
    its record after every save. Called under the file lock, after the replace. The
    state file is already installed, so a record that cannot be written is a warning,
    and the old record is removed: left behind, it would report this save as an outside
    change.
    """
    try:
        _replace_with(_record_path(path), data)
    except OSError as exc:
        _remove_quietly(_record_path(path))
        warnings.append(
            f"could not record this save beside {path} ({exc}), so a later edit made "
            "outside `save` will not be detected"
        )


def _record_duplicate(path: str, data: bytes, warnings: list[Any]) -> None:
    """Make ``data``, a file that already holds a save's result, the record. Under the lock.

    A duplicate delivery writes no state file, but it is still a save of that result,
    and a record left over from an earlier save would report it as an outside change.
    That is the usual way to accept an outside edit: send the edited file through
    ``manage_state`` and save the response, which on the same day reproduces the file
    exactly (the server stamps ``last_updated`` with the date alone). The record is
    rewritten only when it differs, so a retried save does not touch it.
    """
    try:
        with open(_record_path(path), "rb") as handle:
            if content_hash(handle.read()) == content_hash(data):
                return
    except OSError:
        pass
    _write_record(path, data, warnings)


def _accept_duplicate(path: str, result_hash: str | None, warnings: list[Any]) -> None:
    """Record the file at ``path`` after a duplicate delivery found before the lock.

    Takes the lock and re-reads the file, so only a file that still holds the result
    is recorded. The save already succeeded, so a failure here is a warning.
    """
    try:
        with _file_lock(path, warnings):
            current = _read_destination(path)
            if current.data is not None and current.state_hash == result_hash:
                _record_duplicate(path, current.data, warnings)
    except (OSError, _SaveError) as exc:
        warnings.append(
            f"could not record this save beside {path} ({exc}), so `check-saved` may "
            "report it as an outside change"
        )


def refresh_record(path: str) -> bool:
    """Record the file now at ``path`` as the last save; True if the record was written.

    For a caller whose save ran in another program that does not write the record (an
    older ``fpt``): that save succeeded, so the file on disk is what it saved.
    """
    warnings: list[Any] = []
    try:
        with _file_lock(path, warnings):
            current = _read_destination(path)
            if current.data is None:
                return False
            _write_record(path, current.data, warnings)
    except (OSError, _SaveError):
        return False
    return not any("could not record" in str(w) for w in warnings)


def _install(
    document: dict[str, Any],
    out_path: str,
    expected: str | None,
    result_hash: str,
    response: dict[str, Any],
    warnings: list[Any],
) -> tuple[bool, _Destination]:
    """Write ``document`` to ``out_path`` if the file is still the one edited.

    Under the per-file lock: re-read the file; if it already holds the result
    (a duplicate delivery), write nothing but the record; otherwise check it is the file the edit
    was made against, keep it as ``<file>.bak``, and replace it through a unique
    temporary file. Returns whether anything was written, and the file as found.

    Raises:
        _SaveError: a stale write, or a local I/O failure; either way the file is
            unchanged.
    """
    data = (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    return install_checked(data, out_path, expected, result_hash, response, warnings)


def install_checked(
    data: bytes,
    out_path: str,
    expected: str | None,
    result_hash: str,
    response: dict[str, Any] | None,
    warnings: list[Any],
) -> tuple[bool, _Destination]:
    """Install verified bytes under the lock, keeping the replaced bytes as a backup.

    Only a server response can be a duplicate delivery or be saved as pending.
    A local repair (no response) must always match the file it was prepared against.
    """
    try:
        with _file_lock(out_path, warnings):
            current = _read_destination(out_path)
            if (
                response is not None
                and current.state_hash == result_hash
                and current.data is not None
            ):
                _record_duplicate(out_path, current.data, warnings)
                return False, current
            _check_fresh(
                out_path, expected, current, response or {}, keep_pending=response is not None
            )
            tmp_path = _write_temp(out_path, data)
            try:
                if current.data is None:
                    if not _install_new(tmp_path, out_path):
                        raise _stale_write(
                            out_path,
                            expected,
                            _read_destination(out_path),
                            response or {},
                            response is not None,
                        )
                else:
                    _replace_with(out_path + ".bak", current.data)
                    _fs_step("replace", out_path)
                    os.replace(tmp_path, out_path)
            finally:
                _remove_quietly(tmp_path)
            _write_record(out_path, data, warnings)
    except OSError as exc:
        raise _SaveError(
            EXIT_LOCAL_IO,
            f"cannot write state file {out_path!r}: {exc}",
            "Check that the directory exists and is writable; the previous file is "
            "unchanged. " + _DO_NOT_HAND_WRITE,
            source="state file",
        ) from exc
    return True, current


def _file_server_prefix() -> str:
    """The URL every accepted https download must start with: ``<base>/files/``."""
    base = os.environ.get(_FILE_SERVER_ENV, "")
    if not base and _mcp_config is None:
        base = _DEFAULT_FILE_SERVER
    if not base:
        try:
            with open(str(_mcp_config), encoding="utf-8") as handle:
                configured: Any = json.load(handle)
            url = configured["mcpServers"]["finplan"]["url"]
            parsed = urllib.parse.urlsplit(url)
            base = f"{parsed.scheme}://{parsed.netloc}"
        except (OSError, ValueError, KeyError, TypeError):
            base = _DEFAULT_FILE_SERVER
    return base.rstrip("/") + "/files/"


def _rejected_url(url: str, why: str) -> _SaveError:
    return _SaveError(
        EXIT_VALIDATION,
        f"--from-url {url!r} is not a FinPlan download: {why}",
        "Pass the urls.data value from the FinPlan tool response, unedited. Do not "
        "download the document some other way and save that instead. " + _DO_NOT_HAND_WRITE,
        pointer="/urls/data",
        source="response",
        details={"url": url},
    )


def _download_source(url: str) -> tuple[str, str]:
    """Check ``url`` is one of FinPlan's own downloads; return ``(kind, target)``.

    ``kind`` is ``"https"`` (``target`` is the URL) or ``"file"`` (``target`` is the
    resolved local path). The hash proves the bytes arrived intact, not where they
    came from, and both the URL and the hash come from the model, so the source is
    pinned instead: an https URL under the FinPlan server's ``/files/``, or a
    ``file://`` path that resolves, symlinks followed, inside the local server's
    download directory. Anything else would let a model install a file it wrote and
    hashed itself, which is the hand-write the plugin's hook exists to stop.
    """
    try:
        # urlsplit rejects some hosts outright: an unclosed IPv6 bracket ("http://["),
        # or one that changes under NFKC normalization.
        parsed = urllib.parse.urlsplit(url)
    except ValueError as exc:
        raise _rejected_url(url, "it is not a valid URL") from exc
    if parsed.scheme == "https":
        prefix = _file_server_prefix()
        if not url.startswith(prefix) or parsed.query or parsed.fragment:
            raise _rejected_url(url, f"downloads come from {prefix}")
        # A dot-segment would climb out of /files/ on the server: refuse it here,
        # percent-encoded or not, rather than trust the server to normalise it.
        path = urllib.parse.unquote(parsed.path).replace("\\", "/")
        if "/../" in path or path.endswith("/.."):
            raise _rejected_url(url, "the path climbs out of /files/")
        return "https", url
    if parsed.scheme == "file":
        if parsed.netloc not in ("", "localhost"):
            raise _rejected_url(url, "a file:// URL must name a local path")
        data_dir = os.path.realpath(os.environ.get(_DATA_DIR_ENV) or _DEFAULT_DATA_DIR)
        raw_path = urllib.request.url2pathname(parsed.path)
        # A percent-encoded NUL decodes to a real one, which realpath and open reject
        # with ValueError rather than OSError.
        if "\x00" in raw_path:
            raise _rejected_url(url, "the path is not a valid local path")
        path = os.path.realpath(raw_path)
        if os.path.commonpath([path, data_dir]) != data_dir:
            raise _rejected_url(url, f"local downloads live under {data_dir}")
        return "file", path
    raise _rejected_url(url, "only https and file:// downloads are accepted")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: a redirect could lead off the host that was checked."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _fetch(url: str) -> bytes:
    """Download ``url`` (already checked by :func:`_download_source`), size-capped."""
    opener = urllib.request.build_opener(_NoRedirect)
    hint_retry = (
        "Nothing was written. The link has probably expired or been used: a download "
        "link lasts 15 minutes and serves its document once. Redo the tool call and "
        "save its new response. " + _DO_NOT_HAND_WRITE
    )
    try:
        with opener.open(url, timeout=_DOWNLOAD_TIMEOUT_SECONDS) as reply:
            data: bytes = reply.read(_MAX_DOWNLOAD_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise _SaveError(
            EXIT_SERVER,
            f"the server answered the download with HTTP {exc.code} ({exc.reason})",
            hint_retry,
            source="response",
            details={"http_status": exc.code},
        ) from exc
    # http.client.HTTPException is not an OSError: a chunked body cut off mid-chunk
    # (IncompleteRead) or a malformed status line (BadStatusLine) raises it.
    except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        hint = (
            "Nothing was written. A download link serves its document once, so a "
            "retried save cannot fetch it again: check the network connection, then "
            "redo the tool call and save its new response. "
        )
        # A sandbox's filtering proxy refuses the CONNECT for a host it does not allow.
        if "Tunnel connection failed" in str(reason):
            hint = (
                "Nothing was written. A sandbox or proxy refused the connection to the "
                "FinPlan server, so retrying will not help. For manage_state, redo the "
                "call with full_document='inline' and save that response instead; "
                "migrate_state and the sync tools have no inline form. Either way, tell "
                "the user that allowing mcp.finplan.tools in the sandbox's network "
                "settings is the only way to save migrate_state and sync-tool results, "
                "and makes manage_state saves cheaper. "
            )
        raise _SaveError(
            EXIT_NETWORK,
            f"cannot download {url!r}: {reason}",
            hint + _DO_NOT_HAND_WRITE,
            source="response",
        ) from exc
    return data


def _download_document(url: str, kind: str, target: str, state_hash: str) -> dict[str, Any]:
    """Fetch the document at ``url`` as a full-document response carrying ``state_hash``.

    ``kind`` and ``target`` are :func:`_download_source`'s verdict on ``url``. The
    result has the shape of an inline full-document response, so the rest of
    ``save`` treats both alike: the hash check, the stale-write guard and the
    duplicate check do not know where the document came from.
    """
    if kind == "https":
        data = _fetch(target)
    else:
        try:
            with open(target, "rb") as handle:
                data = handle.read(_MAX_DOWNLOAD_BYTES + 1)
        except (OSError, ValueError) as exc:
            raise _SaveError(
                EXIT_LOCAL_IO,
                f"cannot read download {target!r}: {exc}",
                "Nothing was written. A local download is removed after about an hour: "
                "redo the tool call and save its new response.",
                source="response",
            ) from exc
    if len(data) > _MAX_DOWNLOAD_BYTES:
        raise _SaveError(
            EXIT_VALIDATION,
            f"the download is larger than {_MAX_DOWNLOAD_BYTES} bytes, so it is not a "
            "FinPlan state document",
            "Pass the urls.data value from the FinPlan tool response, unedited.",
            pointer="/urls/data",
            source="response",
        )
    try:
        parsed: Any = json.loads(data.decode("utf-8"))
    except ValueError as exc:
        raise _SaveError(
            EXIT_VALIDATION,
            f"the download at {url!r} is not valid JSON: {exc}",
            "Nothing was written. Redo the tool call and save its new response.",
            pointer="",
            source="response",
        ) from exc
    if not isinstance(parsed, dict):
        raise _SaveError(
            EXIT_VALIDATION,
            f"the download at {url!r} is not a JSON object",
            "Nothing was written. Pass the urls.data of a state document.",
            pointer="",
            source="response",
        )
    response = dict(parsed)
    # A state document has no top-level `changed`; forcing the key out keeps a
    # download on the full-document path, never the delta path.
    response.pop("changed", None)
    response["state_hash"] = state_hash
    return response


def _load_response(args: argparse.Namespace, current: _Destination) -> dict[str, Any] | None:
    """The response to save, or None when ``--from-url`` names a result already on disk.

    ``--from-url`` requires ``--state-hash`` (the response's ``state_hash``, which a
    download response also carries as ``content_hash``), and ``--state-hash`` means
    nothing without it. The URL is checked first, always. A download whose result
    the file already holds is then not fetched: the retry of a save that succeeded
    must succeed even once the link has expired.
    """
    if args.from_url is None:
        if args.state_hash is not None:
            raise _SaveError(
                EXIT_VALIDATION,
                "--state-hash goes with --from-url; a --response carries its own state_hash",
                "Drop --state-hash, or pass the download's URL as --from-url.",
                source="response",
            )
        return _load_json_object(args.response, "response")
    if not args.state_hash:
        raise _SaveError(
            EXIT_VALIDATION,
            "--from-url needs --state-hash",
            "Pass the response's state_hash (equal to its content_hash) as --state-hash.",
            pointer="/state_hash",
            source="response",
        )
    kind, target = _download_source(args.from_url)
    if current.state_hash == args.state_hash:
        return None
    return _download_document(args.from_url, kind, target, args.state_hash)


def _refuse_dropped_keys(
    args: argparse.Namespace,
    out_path: str,
    current: _Destination,
    document: dict[str, Any],
    warnings: list[Any],
) -> None:
    """Refuse a full document that lacks keys the state file holds.

    The server keeps only the keys its schema has, so a full document it returns
    silently lacks any others the file held: notes, say. Writing it would delete
    them. The file compared is ``--state``, the one the edit was made against; with
    ``--allow-dropped-keys`` the save goes ahead and the keys are listed in a warning.
    """
    source = current if args.state == out_path else _read_destination(args.state)
    if source.data is None:
        return
    try:
        local = json.loads(source.data)
    except ValueError:
        return  # a file that does not parse holds no keys to lose
    paths = _dropped_keys(local, document)
    dropped = [_pointer(path) for path in paths]
    if not dropped:
        return
    if getattr(args, "allow_dropped_keys", False):
        warnings.append(
            f"--allow-dropped-keys: the saved document lacks {len(dropped)} keys the "
            f"state file held: {_describe_paths(paths)}"
        )
        return
    raise _SaveError(
        EXIT_VALIDATION,
        f"the response lacks {len(dropped)} keys the state file holds, so saving it "
        f"would delete them: {_describe_paths(paths)}. FinPlan's schema has no "
        "such fields, and the server keeps only the fields it has. Refusing to write.",
        "Nothing was written; the state file is unchanged. Stop and tell the user "
        "which keys these are and that saving would delete them. Pass "
        "--allow-dropped-keys only once the user has said those keys may go. " + _DO_NOT_HAND_WRITE,
        pointer=dropped[0],
        source="state file",
        details={"dropped_keys": dropped},
        error="dropped_keys",
    )


def _prior_state(args: argparse.Namespace, out_path: str, current: _Destination) -> dict[str, Any]:
    """The state a delta is applied to: ``--state``, parsed.

    When the save writes back to ``--state``, it is the bytes already read and
    checked fresh, not a second read: a concurrent save landing between two reads
    would have the delta replayed against the newer file and fail as a hash mismatch,
    losing the response, instead of reaching the locked re-check in :func:`_install`
    that reports the stale write and keeps it. A missing file is still read, for its
    error.
    """
    if args.state != out_path or current.data is None:
        return _load_json_object(args.state, "state file")
    return _parse_json_object(current.data.decode("utf-8"), args.state, "state file")


def _save(args: argparse.Namespace) -> dict[str, Any]:
    """Run ``save`` and return its envelope, or raise :class:`_SaveError`.

    Sets ``args.result_state_ref`` to the ``state_ref`` the server stored the result
    under, when the response or ``--state-ref`` names one, for a caller's ``on_saved``.
    """
    out_path = args.out if args.out else args.state
    current = _read_destination(out_path)
    loaded = _load_response(args, current)
    warnings: list[Any] = []
    given_ref = getattr(args, "state_ref", None)
    response_ref = loaded.get("state_ref") if loaded is not None else None
    ref = given_ref or response_ref
    args.result_state_ref = ref if isinstance(ref, str) and ref else None
    if loaded is None:
        if not args.dry_run:
            _accept_duplicate(out_path, args.state_hash, warnings)
        return _duplicate_envelope({"state_hash": args.state_hash}, out_path, current, warnings)
    response = loaded
    response_warnings = response.get("warnings")
    if isinstance(response_warnings, list):
        warnings.extend(response_warnings)

    # An empty value is no hash at all: `--expect-hash "$(finplan.py hash F)"` on a
    # file that does not exist yet passes "", and that is a create, not a deletion.
    expected: str | None = args.expect_hash or None

    # A response whose result the file already holds was delivered before: that
    # is success, and only the record is written. Checked before the delta is applied,
    # because applying a delta twice is what it must never do, and before the
    # --expect-hash requirement, because a retried create arrives without one.
    response_hash = response.get("state_hash")
    if isinstance(response_hash, str) and current.state_hash == response_hash:
        if not args.dry_run:
            _accept_duplicate(out_path, response_hash, warnings)
        return _duplicate_envelope(response, out_path, current, warnings)

    if current.exists and expected is None and not args.dry_run:
        raise _SaveError(
            EXIT_VALIDATION,
            f"{out_path!r} exists, so save needs --expect-hash",
            f"Before the manage_state call, record the file's hash with "
            f"`{args.hash_command} {out_path}` (or take the result_hash the last save "
            "printed), and pass it as --expect-hash. " + _DO_NOT_HAND_WRITE,
            pointer="",
            source="state file",
        )

    # Checked before the delta is read, so an edit made against an older file is
    # reported as the stale write it is, not as whatever its replay against the
    # newer file happens to break.
    # A dry run may leave --expect-hash off: it writes nothing, so there is no
    # write to guard, but given one it reports a stale response as a real run would.
    if not (args.dry_run and expected is None):
        _check_fresh(out_path, expected, current, response, keep_pending=not args.dry_run)

    if "changed" not in response:
        # Full / migrated document (create, return_full_state, migrated): the
        # response *is* the new state, once its transient metadata is stripped below.
        document: dict[str, Any] = dict(response)
        input_hash = current.state_hash
        summary: dict[str, Any] = {
            "change": "replaced",
            "section": None,
            "item_id": None,
            "item": None,
        }
    else:
        changed = response["changed"]
        if not isinstance(changed, dict):
            raise _SaveError(
                EXIT_VALIDATION,
                "response 'changed' block is not an object",
                "Pass the manage_state response unedited.",
                pointer="/changed",
                source="response",
            )
        # Only the delta path needs the prior state, and reading it any earlier makes
        # `action=create` impossible: create is precisely the case with no state file
        # yet, and it returns a full document.
        state = _prior_state(args, out_path, current)
        input_hash = compute_state_hash(state)
        document, summary = _apply_delta_to_document(state, changed, response.get("action"))
        # The server stamps last_updated during the mutation and hashes the result,
        # so the rebuilt document must carry the server's value to reproduce the hash.
        if "last_updated" in response:
            document["last_updated"] = response["last_updated"]

    # Transient metadata is never part of what the server hashed, so strip it before
    # verifying rather than after.
    for key in _TRANSIENT_KEYS:
        document.pop(key, None)

    # One invariant, checked once for both branches: nothing is written that does not
    # reproduce the server's hash. Every response that carries state carries a
    # state_hash, so one that doesn't is not a state document — most often an error
    # response, which has no `changed` key and would otherwise strip down to an empty
    # document and overwrite the local state.
    expected_hash = response.get("state_hash")
    if not isinstance(expected_hash, str):
        raise _SaveError(
            EXIT_VALIDATION,
            "response carries no state_hash, so it is not a state document "
            "(an error response?). Refusing to write.",
            "Save only a successful manage_state response. If the call failed, fix the "
            "call rather than the state file.",
            pointer="/state_hash",
            source="response",
            details={"server_message": response.get("message")},
        )
    _verify_hash(document, expected_hash, response.get("changed"))
    # Only a full document can lose keys. A delta is rebuilt from the state file, so it
    # keeps the file's keys, and a file holding keys the server dropped cannot verify:
    # _verify_hash has already refused it, naming them where it can.
    if "changed" not in response:
        _refuse_dropped_keys(args, out_path, current, document, warnings)

    data: dict[str, Any] = {
        "action": response.get("action"),
        "change": summary["change"],
        "section": summary["section"],
        "item_id": summary["item_id"],
        "path": out_path,
        "written": False,
    }
    if args.dry_run:
        data["item"] = summary["item"]
    else:
        # Nothing is defaulted in after verification: `last_updated` and
        # `schema_fingerprint` are both declared UserState fields, so every document
        # the server hashes already carries them. Filling them in here would be the
        # one path by which the bytes on disk could differ from the bytes verified.
        written, found = _install(document, out_path, expected, expected_hash, response, warnings)
        if not written:
            # Another save delivered this same result while this one was running.
            return _duplicate_envelope(response, out_path, found, warnings)
        data["written"] = True
    return _envelope(data, input_hash, expected_hash, warnings)


def _envelope(
    data: dict[str, Any], input_hash: str | None, result_hash: Any, warnings: list[Any]
) -> dict[str, Any]:
    """The success envelope, in the shape every fpt command prints (``fpt.output``).

    Every ``metadata`` key is present, ``null`` where it does not apply to a save, so
    ``fpt save`` and ``finplan.py save`` print the same bytes.
    """
    return {
        "data": data,
        "metadata": {
            "input_hash": input_hash,
            "result_hash": result_hash,
            "schema_fingerprint": None,
            "out": None,
            "truncated": False,
            "next_cursor": None,
            "next_action": None,
            "warnings": warnings,
        },
    }


def _duplicate_envelope(
    response: dict[str, Any], out_path: str, current: _Destination, warnings: list[Any]
) -> dict[str, Any]:
    """The success envelope for a response whose result the file already holds."""
    data: dict[str, Any] = {
        "action": response.get("action"),
        "change": "unchanged",
        "section": None,
        "item_id": None,
        "path": out_path,
        "written": False,
        "duplicate": True,
    }
    return _envelope(data, current.state_hash, response.get("state_hash"), warnings)


def _cmd_save(args: argparse.Namespace) -> int:
    """Merge a ``manage_state`` response into the local state file.

    Nothing is written until the resulting document reproduces the response's
    ``state_hash``, computed over the same canonical JSON the server hashed — the
    check is unconditional, so a response carrying no hash is rejected rather than
    persisted. A full document (``action=create``, ``return_full_state=true``, or
    ``migrated: true`` — anything without a ``changed`` block) becomes the new state
    directly, and needs no existing ``--state`` file, so ``create`` can bootstrap a
    fresh workspace; otherwise the delta's ``changed`` block is applied to the local
    state — an update, a ``remove_*``, or a person change — and the rebuilt
    document is verified. Transient metadata is stripped before verifying, and
    nothing is added afterwards, so the bytes written are the bytes that were
    verified.

    A verified response can still be stale: computed against a file that has
    changed since. So when the destination exists, ``--expect-hash`` must give its
    hash as recorded before the server call, and the file is replaced only if it
    still has that hash; when it does not exist, it must still be absent when the
    new file is installed. Both checks run under a per-file lock. A stale response
    leaves the file untouched and is kept beside it as ``<file>.pending.json``; a
    response whose result the file already holds is a duplicate delivery and
    succeeds without writing. A successful write keeps the replaced file as
    ``<file>.bak``.

    ``--from-url`` takes the place of ``--response`` when a tool served the full
    document as a ``urls.data`` download: the document is fetched only from
    FinPlan's own download locations (:func:`_download_source`), checked against
    ``--state-hash``, and saved exactly as an inline full document would be.

    Standard output carries one JSON envelope and nothing else: ``data`` says what
    changed, ``metadata`` carries the input and result content hashes and the
    server's ``warnings``. A failure prints one JSON object to standard error and
    exits with a code from :data:`EXIT_CODES_HELP`. ``--dry-run`` does all of the
    above, adds the changing item to ``data``, and writes nothing.
    """
    try:
        envelope = _save(args)
    except _SaveError as exc:
        sys.stderr.write(json.dumps(exc.to_json(), ensure_ascii=False) + "\n")
        return exc.exit_code
    # fpt records the result's state_ref here, for `fpt ref`; finplan.py sets no hook.
    on_saved = getattr(args, "on_saved", None)
    if on_saved is not None:
        on_saved(args, envelope)
    # A caller's own notices, after the server's: finplan.py adds one when it saved
    # here because the installed fpt is outside the range the plugin supports.
    envelope["metadata"]["warnings"].extend(getattr(args, "caller_warnings", []))
    sys.stdout.write(json.dumps(envelope, ensure_ascii=False) + "\n")
    return EXIT_OK


def _cmd_hash(args: argparse.Namespace) -> int:
    """Print a file's content hash: the value ``save --expect-hash`` compares.

    For a state document this is the server's ``state_hash`` of it; for a file that
    is not a JSON object, a hash of its bytes (``sha256-bytes:…``), so even a
    corrupt file can be replaced deliberately.
    """
    try:
        with open(args.file, "rb") as handle:
            data = handle.read()
    except OSError as exc:
        print(f"error: cannot read {args.file!r}: {exc}", file=sys.stderr)
        return EXIT_LOCAL_IO
    print(content_hash(data))
    return EXIT_OK


_MAX_CHANGES = 20
_MAX_VALUE_CHARS = 80


def _show(value: Any) -> str:
    """``value`` as compact JSON, cut to :data:`_MAX_VALUE_CHARS`."""
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return text if len(text) <= _MAX_VALUE_CHARS else text[: _MAX_VALUE_CHARS - 1] + "…"


def diff_fields(before: Any, after: Any, path: _KeyPath = ()) -> Iterator[dict[str, Any]]:
    """Yield raw changes to JSON values. Objects compare by key and arrays by index."""
    if isinstance(before, dict) and isinstance(after, dict):
        for key in before:
            if key in after:
                yield from diff_fields(before[key], after[key], path + (key,))
            else:
                yield {
                    "pointer": _pointer(path + (key,)),
                    "change": "removed",
                    "before": before[key],
                }
        for key in after:
            if key not in before:
                yield {"pointer": _pointer(path + (key,)), "change": "added", "after": after[key]}
    elif isinstance(before, list) and isinstance(after, list):
        for index in range(max(len(before), len(after))):
            if index >= len(after):
                yield {
                    "pointer": _pointer(path + (index,)),
                    "change": "removed",
                    "before": before[index],
                }
            elif index >= len(before):
                yield {
                    "pointer": _pointer(path + (index,)),
                    "change": "added",
                    "after": after[index],
                }
            else:
                yield from diff_fields(before[index], after[index], path + (index,))
    elif type(before) is not type(after) or before != after:
        yield {"pointer": _pointer(path), "change": "changed", "before": before, "after": after}


def write_json_atomic(path: str, document: Any) -> None:
    """Write a complete JSON file beside its destination, then replace it."""
    _replace_with(path, (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def bounded_changes(before: Any, after: Any) -> tuple[list[dict[str, Any]], int]:
    """The first :data:`_MAX_CHANGES` differences, each side cut by :func:`_show`, and how many in all.

    Bounded so a replaced subtree reports where it changed without its whole content.
    """
    shown: list[dict[str, Any]] = []
    total = 0
    for change in diff_fields(before, after):
        total += 1
        if len(shown) < _MAX_CHANGES:
            for side in ("before", "after"):
                if side in change:
                    change[side] = _show(change[side])
            shown.append(change)
    return shown, total


def check_saved(
    path: str, restore: bool = False, warnings: list[Any] | None = None
) -> dict[str, Any]:
    """Compare the state file with the record of what ``save`` last wrote to it.

    Returns ``{"path", "status", ...}`` with ``status`` one of:

    * ``no_record``: nothing to compare with (a file that predates the record, one
      never saved here, or an unreadable record). Not a change.
    * ``match``: the file holds what was last saved. Compared by :func:`content_hash`,
      so a reformatted file with the same content still matches.
    * ``changed``: the file differs, or is gone. ``changes`` lists up to
      :data:`_MAX_CHANGES` differences as JSON Pointer, ``before`` and ``after``;
      ``more_changes`` says how many were left out; ``record`` names the copy.
    * ``restored``: with ``restore``, a ``changed`` file was put back (:func:`_restore`).

    Runs under the lock ``save`` holds, so it never reads a save half done (the state
    file replaced, the record not yet), which would read as a change, and a restore
    puts back the record it compared, not one a save wrote since. Where the lock
    cannot be taken (a directory this user cannot write), a check without ``restore``
    goes ahead unlocked and says so in ``warnings``.

    Raises:
        _SaveError: the state file cannot be read and there is no record to say it was
            deleted, or a restore cannot write.
    """
    if warnings is None:
        warnings = []
    if not os.path.lexists(path) and not os.path.lexists(_record_path(path)):
        raise _missing_state_file(path)
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(_file_lock(path, warnings))
        except OSError as exc:
            if restore:
                raise _SaveError(
                    EXIT_LOCAL_IO,
                    f"cannot lock state file {path!r} to restore it: {exc}",
                    "Check that the directory is writable; the file is unchanged.",
                    source="state file",
                ) from exc
            warnings.append(
                f"could not lock {path} ({exc}), so a save running at the same time "
                "could read as a change"
            )
        result, recorded = _compare_with_record(path)
        if restore and recorded is not None and result["status"] == "changed":
            _restore(path, recorded, result)
    return result


def _missing_state_file(path: str) -> _SaveError:
    return _SaveError(
        EXIT_LOCAL_IO,
        f"state file {path!r} does not exist",
        'Check the path, or create the file with manage_state(action="create").',
        source="state file",
    )


def _compare_with_record(path: str) -> tuple[dict[str, Any], bytes | None]:
    """:func:`check_saved`'s comparison, and the record's bytes when there is one."""
    record_path = _record_path(path)
    result: dict[str, Any] = {"path": path, "record": record_path}
    current = _read_destination(path)
    try:
        with open(record_path, "rb") as handle:
            recorded = _Destination(handle.read())
    except OSError:
        recorded = _Destination(None)
    if recorded.data is None or _state_hash_of_bytes(recorded.data) is None:
        if not current.exists:
            raise _missing_state_file(path)
        result["status"] = "no_record"
        return result, None
    if current.content_hash == recorded.content_hash:
        result["status"] = "match"
        return result, recorded.data
    result["status"] = "changed"
    changes: list[dict[str, Any]] = []
    total = 0
    if current.data is None:
        result["deleted"] = True
    else:
        try:
            now: Any = json.loads(current.data.decode("utf-8"))
        except ValueError:
            result["unparseable"] = True
        else:
            changes, total = bounded_changes(json.loads(recorded.data.decode("utf-8")), now)
    result["changes"] = changes
    result["more_changes"] = total - len(changes)
    return result, recorded.data


def _restore(path: str, recorded: bytes, result: dict[str, Any]) -> None:
    """Put ``recorded`` back at ``path``, keeping the edited file as ``.bak``.

    Called under the file lock, right after the comparison that found the change, so
    the file it keeps and the record it restores are the ones that were compared.
    """
    kept = False
    try:
        current = _read_destination(path)
        if current.data is not None:
            _replace_with(path + ".bak", current.data)
            kept = True
        _replace_with(path, recorded)
    except OSError as exc:
        raise _SaveError(
            EXIT_LOCAL_IO,
            f"cannot restore state file {path!r}: {exc}",
            "Check that the directory is writable; the file is unchanged.",
            source="state file",
        ) from exc
    result["status"] = "restored"
    # A deleted file had nothing to keep, and the `.bak` left by an earlier save is
    # not the edited file, so it is not named.
    if kept:
        result["backup"] = path + ".bak"


def _cmd_check_saved(args: argparse.Namespace) -> int:
    """Report whether the state file changed outside ``save`` since the last save.

    Prints one envelope whose ``data.status`` is ``match``, ``no_record`` or
    ``changed``. Only ``changed`` exits non-zero (:data:`EXIT_HASH_MISMATCH`, 3, as a
    stale write does: the file is not the one that was recorded), so a caller can
    branch on the code. ``--restore`` puts the recorded document back on a change,
    keeping the edited file as ``<file>.bak``: the status is then ``restored``, with
    ``backup`` naming that file (absent when the file had been deleted), and it exits 0.
    """
    warnings: list[Any] = []
    try:
        result = check_saved(args.file, args.restore, warnings)
    except _SaveError as exc:
        sys.stderr.write(json.dumps(exc.to_json(), ensure_ascii=False) + "\n")
        return exc.exit_code
    envelope = _envelope(result, None, None, warnings)
    sys.stdout.write(json.dumps(envelope, ensure_ascii=False) + "\n")
    return EXIT_HASH_MISMATCH if result["status"] == "changed" else EXIT_OK


def save_description(prog: str) -> str:
    """The ``save`` subcommand's help text, naming the command it runs under."""
    return (
        "Merge a manage_state response (an update, a remove_*, a person change,\n"
        "or a full document) into the local state file, and write it only if the\n"
        "result reproduces the response's state_hash. Prints one JSON envelope on\n"
        "stdout ({data, metadata}); errors go to stderr as JSON.\n\n"
        "If the file exists, pass --expect-hash with its hash from before the\n"
        f"manage_state call (`{prog} hash FILE`, or the last save's result_hash).\n"
        "If it changed since, nothing is written: the response is kept in\n"
        "FILE.pending.json and the edit must be reapplied. A successful write keeps\n"
        "the previous file as FILE.bak.\n\n"
        "When the response carries urls.data instead of the document, pass\n"
        "--from-url URL --state-hash HASH in place of --response: the document is\n"
        "downloaded (only from the FinPlan server, or from the local server's\n"
        "download directory), checked against HASH, and saved the same way."
    )


def add_save_arguments(parser: argparse.ArgumentParser, prog: str) -> None:
    """Add ``save``'s arguments to ``parser``, so both commands take the same ones.

    ``prog`` is the command ``save`` runs under (``fpt`` or ``finplan.py``): the hint
    for a missing ``--expect-hash`` names that command's ``hash``.
    """
    parser.add_argument("--state", required=True, help="path to the local state.json")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--response", help="manage_state response file, or - for stdin")
    source.add_argument(
        "--from-url",
        default=None,
        help="the response's urls.data: download the full document from it instead",
    )
    parser.add_argument(
        "--state-hash",
        default=None,
        help="with --from-url: the response's state_hash (its content_hash)",
    )
    parser.add_argument("--out", default=None, help="write here instead of --state")
    parser.add_argument(
        "--expect-hash",
        default=None,
        help="the destination's hash before the server call; required when it exists",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="verify and print the item that would change; write nothing",
    )
    parser.add_argument(
        "--allow-dropped-keys",
        action="store_true",
        help="save a full document even though it lacks keys the state file holds "
        "(they are deleted); only with the user's go-ahead",
    )
    parser.add_argument(
        "--state-ref",
        default=None,
        help="the response's state_ref, when it is not in --response (a --from-url "
        "save); fpt keeps it for `fpt ref`, finplan.py ignores it",
    )
    parser.set_defaults(func=_cmd_save, hash_command=f"{prog} hash")


# For fpt's own commands, which save through this module without printing its envelope.
SaveError = _SaveError


def run_save(args: argparse.Namespace) -> dict[str, Any]:
    """Run ``save`` with parsed ``args`` and return its envelope; raise :class:`SaveError`."""
    return _save(args)


def add_hash_arguments(parser: argparse.ArgumentParser) -> None:
    """Add ``hash``'s arguments to ``parser``."""
    parser.add_argument("file", help="the state file")
    parser.set_defaults(func=_cmd_hash)


def add_check_saved_arguments(parser: argparse.ArgumentParser) -> None:
    """Add ``check-saved``'s arguments to ``parser``."""
    parser.add_argument("file", help="the state file")
    parser.add_argument(
        "--restore",
        action="store_true",
        help="on a change, put the last-saved document back (the edited file is kept "
        "as FILE.bak); only with the user's go-ahead",
    )
    parser.set_defaults(func=_cmd_check_saved)


CHECK_SAVED_DESCRIPTION = (
    "Report whether FILE changed outside `save` since the last save, which keeps a copy\n"
    "of what it wrote as FILE.last-saved.json. data.status is match, no_record (no copy\n"
    "to compare with: not a change) or changed, with data.changes naming up to 20 JSON\n"
    "Pointers that differ, with before and after values, and data.more_changes counting\n"
    "the rest. Exits 3 on changed. With --restore, a change is put back instead:\n"
    "data.status is restored, data.backup names the kept edited file, and it exits 0."
)


# <<< END fpt.save

# After the generated block, so scripts/sync_fpt_save.py never rewrites it.
import calendar  # noqa: E402
from datetime import date, datetime  # noqa: E402

# Account types a whole-plan projection does not project: a liability is a debt and
# real estate is not an investable balance (`project_plan` reports both under
# `skipped_accounts`). The same seven types live in four places; keep them in sync:
#   - finplan_core's AccountCategory.REAL_ESTATE and AccountCategory.LIABILITY
#     (packages/finplan_core/finplan_core/accounts/categories.py);
#   - this set;
#   - the `net-worth` rollup in packages/plugin/commands/read-state.md;
#   - the `projected` def in that file's projection-input jq reference.
# A new liability AccountType added to core must be added to the other three, or its
# balance is handed to `run_projection` as if it were an asset that compounds.
# tests/test_plugin_non_projected_accounts.py checks the copies against core.
_NON_PROJECTED_ACCOUNT_TYPES: frozenset[str] = frozenset(
    {
        "real_estate",
        "mortgage",
        "credit_card",
        "student_loan",
        "auto_loan",
        "personal_loan",
        "other_loan",
    }
)

# `run_projection`'s own default horizon, used when nothing dates the projection —
# neither a linked goal's target_date nor --horizon-months. Matches the default
# documented for `project_plan` in skills/finplan/packages/projection.md.
_DEFAULT_HORIZON_MONTHS = 360
# The standalone script cannot import finplan_core. A test checks this against
# the server's MAX_PLAN_HORIZON_MONTHS.
_MAX_PROJECTION_HORIZON_MONTHS = 1200

# The plugin's own MCP config names the server whose downloads --from-url accepts.
_mcp_config = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, ".mcp.json")

_FILE_URI_PREFIX = "file://"

# fpt, the standalone CLI, runs `save` from the same source as the copy above. When it
# is installed at a version this plugin supports, `finplan.py save` hands the call to
# it, so an fpt release reaches the plugin without a plugin release, and the plugin's
# commands and allowlist stay as they are. Otherwise the copy above saves. Only `save`
# goes to fpt: `hash` here prints the bare hash /finplan:save-state reads, and fpt has
# no `inject` or `fmt`. FINPLAN_FPT=off keeps every save in this file (the tests use it).
_FPT_ENV = "FINPLAN_FPT"
_FPT_OFF = ("0", "off", "false", "no")
# 0.1.0 was the bare skeleton, and 0.2.x saves a full document that deletes the
# file's own keys (notes) without a word.
_FPT_MIN = (0, 3, 0)  # the first fpt that refuses to drop them (dropped_keys)
_FPT_BELOW = (0, 5, 0)  # the first fpt this plugin has not been checked against
_FPT_REF_MIN = (0, 4, 0)  # the first fpt with `ref`
# The release the install hint names. It must be a tagged release, since a dev-channel
# sync tags nothing, and it must stay inside the range above. So it can lag fpt's own
# version until a plugin release widens the range.
_FPT_RECOMMENDED = (0, 4, 0)
# fpt ships in the public plugin repo's fpt/ directory, one fpt-v<version> tag per release.
_FPT_SOURCE = "git+https://github.com/bestdan/finplan-plugin@fpt-v{version}#subdirectory=fpt"


def fpt_install_command() -> str:
    """The command that installs the recommended fpt release, replacing any other.

    ``--force`` because ``uv tool upgrade`` keeps an install's source, so it cannot move
    a local-path or older-tag install onto this release.
    """
    version = ".".join(str(part) for part in _FPT_RECOMMENDED)
    return f'uv tool install --force "{_FPT_SOURCE.format(version=version)}"'


def _fpt_version(stdout: str) -> tuple[int, int, int] | None:
    """The version in ``fpt --version``'s output (``fpt 0.1.0``), or None."""
    words = stdout.split()
    if len(words) != 2 or words[0] != "fpt":
        return None
    parts = words[1].split(".")
    if len(parts) != 3 or not all(part.isdigit() for part in parts):
        return None
    return int(parts[0]), int(parts[1]), int(parts[2])


def _range_text(minimum: tuple[int, int, int]) -> str:
    """The supported range from ``minimum`` up to :data:`_FPT_BELOW`, e.g. ``>= 0.3.0, < 0.5.0``."""
    low = ".".join(str(part) for part in minimum)
    high = ".".join(str(part) for part in _FPT_BELOW)
    return f">= {low}, < {high}"


def _supported_fpt(
    minimum: tuple[int, int, int] = _FPT_MIN, fallback: str = "so finplan.py saved instead"
) -> tuple[str | None, str | None]:
    """The fpt to run, or None; and a warning for the envelope, or None.

    No fpt on PATH is the ordinary case for a plugin user and gets no warning. An fpt
    that will not report a version, or reports one outside ``minimum`` up to
    :data:`_FPT_BELOW`, is not used, and the warning says how to bring the two back
    into step. ``fallback`` says what the plugin did instead.
    """
    import shutil
    import subprocess

    if os.environ.get(_FPT_ENV, "").strip().lower() in _FPT_OFF:
        return None, None
    executable = shutil.which("fpt")
    if executable is None:
        return None, None
    try:
        completed = subprocess.run(
            [executable, "--version"], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"fpt at {executable} did not run ({exc}), {fallback}."
    version = _fpt_version(completed.stdout)
    shown = completed.stdout.strip() or "fpt (no version)"
    if version is not None and minimum <= version < _FPT_BELOW:
        return executable, None
    if version is not None and version >= _FPT_BELOW:
        fix = "Update the FinPlan plugin to a release that supports it."
    else:
        fix = f"Reinstall it: `{fpt_install_command()}`."
    return None, (
        f"{shown} at {executable} is outside the range this plugin supports "
        f"({_range_text(minimum)}), {fallback}. {fix}"
    )


def _without_option(argv: list[str], option: str) -> list[str]:
    """``argv`` without ``option`` and its value, given as ``OPT VALUE`` or ``OPT=VALUE``."""
    kept: list[str] = []
    skip = False
    for arg in argv:
        if skip:
            skip = False
        elif arg == option:
            skip = True
        elif not arg.startswith(option + "="):
            kept.append(arg)
    return kept


def _save_with_fpt_or_here(args: argparse.Namespace, argv: list[str]) -> int:
    """Run ``save`` through a supported fpt when one is installed; otherwise here.

    ``argv`` is the command line as given, which fpt takes unchanged (``apply-delta``,
    the old name, becomes ``save``). fpt has no plugin ``.mcp.json`` to read the
    download server from, so it is passed the one this plugin uses.
    """
    import subprocess

    executable, warning = _supported_fpt()
    if executable is not None:
        env = dict(os.environ)
        server = _file_server_prefix()[: -len("/files/")]
        if not env.get(_FILE_SERVER_ENV):
            env[_FILE_SERVER_ENV] = server
        # The state_ref a save records came from this plugin's server, so fpt files it
        # under that server, as `finplan.py ref` will look it up.
        env["FPT_SERVER_URL"] = server
        forwarded = ["save", *argv[1:]] if argv and argv[0] == "apply-delta" else argv
        # `--state-ref` is new in fpt 0.4.0; an older fpt would refuse the whole save
        # over it. Only fpt keeps the ref, so an older one is given the save without it.
        if getattr(args, "state_ref", None) and _supported_fpt(_FPT_REF_MIN)[0] is None:
            forwarded = _without_option(forwarded, "--state-ref")
        try:
            code = subprocess.run([executable, *forwarded], env=env, check=False).returncode
            # An fpt older than the one that writes `<file>.last-saved.json` leaves the
            # previous record behind, and `check-saved` would then report this very save
            # as an outside change. The save succeeded, so the file on disk is what it
            # saved: record that. A newer fpt has written the same bytes already. A dry
            # run wrote nothing, and a failed save left the file as it was. If the
            # record cannot be refreshed, the old one is removed, so `check-saved`
            # says no_record rather than reporting this save as an outside change.
            if code == 0 and not args.dry_run:
                saved = args.out or args.state
                if not refresh_record(saved):
                    _remove_quietly(_record_path(saved))
                    sys.stderr.write(
                        f"warning: could not record this save beside {saved}, so a "
                        "later edit made outside `save` will not be detected\n"
                    )
            return code
        except OSError as exc:
            warning = f"fpt at {executable} did not run ({exc}), so finplan.py saved instead."
    args.caller_warnings = [warning] if warning else []
    return _cmd_save(args)


def _cmd_ref(args: argparse.Namespace) -> int:
    """Print a ``state_ref`` for the state file through ``fpt ref``, when fpt can give one.

    The ref must be on the server this plugin's MCP connection talks to, so fpt is pointed
    at that server whatever ``FPT_SERVER_URL`` says; its sign-in for that server is used.
    Without a supported fpt this fails with ``fpt_unavailable`` (exit 2), and the caller
    passes the state inline as ``state_json``, as it would without fpt.
    """
    import subprocess

    executable, warning = _supported_fpt(_FPT_REF_MIN, "so it gave no ref")
    if executable is not None:
        env = dict(os.environ)
        server = _file_server_prefix()[: -len("/files/")]
        env["FPT_SERVER_URL"] = server
        env.setdefault(_FILE_SERVER_ENV, server)
        command = [executable, "ref", args.file]
        if args.rejected:
            command += ["--rejected", args.rejected]
        try:
            return subprocess.run(command, env=env, check=False).returncode
        except OSError as exc:
            warning = f"fpt at {executable} did not run ({exc}), so it gave no ref."
    error = _SaveError(
        EXIT_VALIDATION,
        warning
        or f"fpt is not installed, or FINPLAN_FPT is off; `ref` needs fpt {_range_text(_FPT_REF_MIN)}",
        "Pass the state inline as state_json, loaded with `jq -c . <state file>`, exactly "
        "as it is on disk. Do not retry this command for the same file in this session.",
        source="fpt",
        error="fpt_unavailable",
    )
    sys.stderr.write(json.dumps(error.to_json(), ensure_ascii=False) + "\n")
    return EXIT_VALIDATION


def format_cents(cents: int) -> str:
    """Format integer cents as ``$X,XXX.XX`` (thousands-separated, two decimals)."""
    sign = "-" if cents < 0 else ""
    whole, frac = divmod(abs(cents), 100)
    return f"{sign}${whole:,}.{frac:02d}"


def augment_cents(value: Any) -> Any:
    """Recursively copy ``value``, adding a ``*_dollars`` sibling for each ``*_cents``.

    For every mapping key ending in ``_cents`` whose value is an ``int`` (but not a
    ``bool``), a sibling key with ``_cents`` replaced by ``_dollars`` is added,
    carrying the :func:`format_cents` rendering. Lists and scalars pass through.
    """
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, child in value.items():
            result[key] = augment_cents(child)
            if key.endswith("_cents") and isinstance(child, int) and not isinstance(child, bool):
                result[key[: -len("_cents")] + "_dollars"] = format_cents(child)
        return result
    if isinstance(value, list):
        return [augment_cents(item) for item in value]
    return value


def _cmd_inject(args: argparse.Namespace) -> int:
    """Replace placeholder tokens in an HTML file with raw data-file contents.

    ``pairs`` is a flat ``TOKEN data_path [TOKEN data_path ...]`` list. Each data
    path may carry a leading ``file://`` (stripped). A token absent from the HTML —
    which also means its data file goes unused — is a stderr warning, not an error.
    The only non-zero exits are for unreadable files.
    """
    pairs: list[str] = list(args.pairs)
    if len(pairs) == 0 or len(pairs) % 2 != 0:
        print(
            "error: inject expects an HTML file followed by TOKEN/data-path pairs",
            file=sys.stderr,
        )
        return EXIT_VALIDATION

    try:
        html = _read_text(args.html)
    except OSError as exc:
        print(f"error: cannot read HTML file {args.html!r}: {exc}", file=sys.stderr)
        return EXIT_LOCAL_IO

    tokens = pairs[0::2]
    data_paths = pairs[1::2]
    # Plain zip, no strict=: the even-length check above already guarantees the two
    # slices are the same length, and the keyword is 3.10+ — this module has to run
    # on whatever python3 the plugin's user has, which on stock macOS is 3.9.
    for token, data_path in zip(tokens, data_paths):
        if token not in html:
            print(
                f"warning: token {token!r} not found in {args.html}; "
                f"data file {data_path!r} is unused",
                file=sys.stderr,
            )
            continue
        if data_path.startswith(_FILE_URI_PREFIX):
            path = data_path[len(_FILE_URI_PREFIX) :]
        else:
            path = data_path
        try:
            data = _read_text(path)
        except OSError as exc:
            print(f"error: cannot read data file {path!r}: {exc}", file=sys.stderr)
            return EXIT_LOCAL_IO
        html = html.replace(token, data)

    try:
        with open(args.html, "w", encoding="utf-8") as handle:
            handle.write(html)
    except OSError as exc:
        print(f"error: cannot write HTML file {args.html!r}: {exc}", file=sys.stderr)
        return EXIT_LOCAL_IO
    return EXIT_OK


def _cmd_fmt(args: argparse.Namespace) -> int:
    """Print a formatted dollar string, or a cents-augmented JSON document."""
    if args.as_json:
        source = args.value if args.value else "-"
        try:
            raw = _read_text(source)
        except OSError as exc:
            print(f"error: cannot read JSON {source!r}: {exc}", file=sys.stderr)
            return EXIT_LOCAL_IO
        try:
            document: Any = json.loads(raw)
        except json.JSONDecodeError as exc:
            print(f"error: input is not valid JSON: {exc}", file=sys.stderr)
            return EXIT_VALIDATION
        json.dump(augment_cents(document), sys.stdout, indent=2, ensure_ascii=False)
        sys.stdout.write("\n")
        return EXIT_OK

    if args.value is None:
        print("error: fmt requires an integer cents value (or --json)", file=sys.stderr)
        return EXIT_VALIDATION
    try:
        cents = int(args.value)
    except ValueError:
        print(f"error: {args.value!r} is not an integer number of cents", file=sys.stderr)
        return EXIT_VALIDATION
    print(format_cents(cents))
    return EXIT_OK


def work_dir() -> str:
    """Where plan data waits on its way to disk: ``~/.cache/finplan``.

    A fixed path, not ``$XDG_CACHE_HOME``, because the permission rule that lets the
    agent write there (``Edit(~/.cache/finplan/**)``) names it literally.
    """
    return os.path.join(os.path.expanduser("~"), ".cache", "finplan")


def _cmd_workdir(args: argparse.Namespace) -> int:
    """Create the work directory, readable by this account only, and print its path.

    The files in it are written by the agent's own file tool, at the umask's mode, so
    the directory's 0700 is what keeps a household's plan from other accounts. An
    existing directory is tightened to 0700, and one that is a symlink or belongs to
    another account is refused, since its owner could read everything put in it.
    """
    del args
    path = work_dir()
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
        if os.path.islink(path):
            print(f"error: {path!r} is a symlink; remove it and retry", file=sys.stderr)
            return EXIT_LOCAL_IO
        getuid = getattr(os, "getuid", None)
        if getuid is not None and os.stat(path).st_uid != getuid():
            print(f"error: {path!r} belongs to another account; remove it", file=sys.stderr)
            return EXIT_LOCAL_IO
        os.chmod(path, 0o700)
    except OSError as exc:
        print(f"error: cannot create {path!r}: {exc}", file=sys.stderr)
        return EXIT_LOCAL_IO
    print(path)
    return EXIT_OK


def _parse_iso_day(value: Any) -> date | None:
    """Parse an ISO ``YYYY-MM-DD`` day (or the date half of a timestamp), else None.

    ``strptime``, not ``date.fromisoformat``: 3.11 widened what that accepts
    (``20261021``, ``2026-W43-1``), so one state file would read differently on the
    3.9 this script also runs on.
    """
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _parse_cli_day(value: str) -> date | None:
    """Parse a command-line day that must be exactly ``YYYY-MM-DD``, else None.

    Stricter than ``_parse_iso_day``, which reads the date half of a stored timestamp:
    a typed ``--as-of 2026-10-21-bad`` is an error, not 2026-10-21. ``strptime`` with
    a length check, not ``date.fromisoformat``, because 3.11 widened what that accepts
    (``20261021``, ``2026-W43-1``) and the script also runs on 3.9.
    """
    if len(value) != 10:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def whole_months_between(start: date, end: date) -> int:
    """Whole calendar months from ``start`` to ``end``; negative when ``end`` is earlier.

    A partial final month does not count, so the result is the number of complete
    months a projection can still run.

    ``end`` on the last day of its month completes the month even when that day
    number is lower than ``start``'s, because the day ``start`` names does not exist
    there: the 31st of January reaches a whole month on the 28th of February, and
    three whole months on the 30th of April. Comparing the day numbers alone would
    call both of those a month short — and the 31st of March to the 30th of April
    zero months, a whole month read as none.
    """
    months = (end.year - start.year) * 12 + (end.month - start.month)
    last_day_of_end_month = calendar.monthrange(end.year, end.month)[1]
    if end.day < start.day and end.day != last_day_of_end_month:
        months -= 1
    return months


def _is_cents(value: Any) -> bool:
    """True for an integer number of cents. ``bool`` is an ``int`` and is not one."""
    return isinstance(value, int) and not isinstance(value, bool)


def contribution_pin_cents(account: dict[str, Any], as_of: date) -> tuple[int | None, str | None]:
    """The account's constant monthly contribution pin, and a caveat when flattened.

    Reads both pin forms: the scalar ``monthly_contribution_cents``, else a
    ``contribution_schedule``'s amount in force, so a scheduled pin is not silently read
    as zero. As in ``ContributionSchedule.amounts_from``, that amount is the latest
    ``amount_steps`` entry effective by ``as_of`` (or by a later ``start_date``), else the
    base ``monthly_amount_cents``.

    An absent pin is ``0``: the account contributes nothing. A pin that is *present*
    but not an integer number of cents (``5000.0``) returns ``None`` for the caller
    to refuse, rather than the ``0`` that would quietly project no contribution at
    all — the same shape ``balance_cents`` already refuses.

    A schedule whose ``end_date`` has passed contributes ``0``, not its base amount:
    the pin stopped, and reporting the base would hand ``run_projection`` a monthly
    contribution the household is no longer making for every month of the horizon.

    The caveat is for a schedule a constant figure cannot say — one with a window, an
    ``annual_growth_rate``, a ``real_terms`` frame, or a later ``amount_steps`` entry. A
    bare schedule is numerically identical to the scalar pin of the same amount
    (``ContributionSchedule``'s own docstring says so), so it earns no caveat: warning on
    every pinned account would leave the genuinely lossy ones indistinguishable.
    """
    scalar = account.get("monthly_contribution_cents")
    if scalar is not None:
        return (scalar, None) if _is_cents(scalar) else (None, None)
    schedule = account.get("contribution_schedule")
    if schedule is None:
        return 0, None
    if not isinstance(schedule, dict):
        return None, None

    base = schedule.get("monthly_amount_cents")
    if base is not None and not _is_cents(base):
        return None, None
    if not _is_cents(base):
        return 0, None

    end_date = _parse_iso_day(schedule.get("end_date"))
    start_date = _parse_iso_day(schedule.get("start_date"))
    # `ContributionSchedule` requires end_date after start_date, so a window the other
    # way round cannot have come from the engine. It also cannot pay anything, and
    # which bound was mistyped is unknowable — projecting the base for the whole
    # horizon would be the one reading that is certainly wrong.
    if start_date is not None and end_date is not None and end_date <= start_date:
        return None, (
            f"contribution_schedule starts {start_date.isoformat()} and ends "
            f"{end_date.isoformat()}, so its window is empty and it can never pay"
        )
    # A readable end_date that has passed settles it, whatever the start_date says.
    if end_date is not None and end_date < as_of:
        return 0, (
            f"contribution_schedule ended {end_date.isoformat()}, before the projection "
            "starts, so it contributes nothing; its base monthly_amount_cents is not "
            "the amount to project"
        )
    # Each step is (date, amount); one that is not both is refused, as a bad base is.
    steps = []
    raw_steps = schedule.get("amount_steps")
    if raw_steps is None:
        raw_steps = []
    for raw_step in raw_steps if isinstance(raw_steps, list) else [None]:
        step = raw_step if isinstance(raw_step, dict) else {}
        effective, amount = _parse_iso_day(step.get("effective_date")), step.get("amount_cents")
        if effective is None or not _is_cents(amount):
            return None, (
                "a contribution_schedule amount_steps entry without both an ISO "
                "effective_date (YYYY-MM-DD) and an integer amount_cents"
            )
        steps.append((effective, amount))
    first_day = as_of if start_date is None else max(as_of, start_date)
    in_force = [step for step in steps if step[0] <= first_day]
    source = "its base monthly_amount_cents"
    if len(in_force) > 0:
        effective, base = max(in_force)
        source = f"its amount_steps amount from {effective.isoformat()}"
    # A date that is set but unreadable is a data problem, as an unreadable goal
    # target_date is: say so, while projecting the base for the whole horizon.
    unreadable = [
        f"{name} {schedule.get(name)!r}"
        for name, parsed in (("start_date", start_date), ("end_date", end_date))
        if schedule.get(name) is not None and parsed is None
    ]
    if len(unreadable) > 0:
        return base, (
            f"contribution_schedule {' and '.join(unreadable)} is not an ISO date "
            f"(YYYY-MM-DD), so that bound was ignored and {source} "
            "is projected for the whole horizon"
        )

    growth = schedule.get("annual_growth_rate") or 0
    window = [
        f"{name} {value.isoformat()}"
        for name, value in (("starts", start_date), ("ends", end_date))
        if value is not None
    ]
    later_steps = [step for step in steps if step[0] > first_day]
    lossy = window or growth or schedule.get("real_terms") or later_steps
    if not lossy:
        return base, None
    detail = f" (it {' and '.join(window)})" if window else ""
    return base, (
        f"contribution_schedule flattened to {source}{detail}; its window, "
        "annual_growth_rate, real_terms frame and later amount_steps cannot be expressed as a "
        "constant monthly_contribution_cents — use project_plan, or build a "
        "contribution_timeline, for the time-varying pin"
    )


def _horizon_for(
    account: dict[str, Any],
    goals_by_id: dict[str, dict[str, Any]],
    as_of: date,
    option_months: int | None,
) -> tuple[int, str, str | None]:
    """Resolve one account's ``time_horizon_months``, its basis, and any warning.

    A linked goal's ``target_date`` dates the projection; ``--horizon-months`` is
    next, then ``run_projection``'s own default. A target date on or before ``as_of``
    cannot date anything, so it falls back with a warning rather than handing
    ``run_projection`` a zero or negative horizon. A target still ahead but less
    than one whole month away projects one month, with a warning saying so: the
    goal is real and imminent, and the long fallback horizon would misdate it.
    """
    goal_id = account.get("goal_id")
    fallback = option_months if option_months is not None else _DEFAULT_HORIZON_MONTHS
    fallback_basis = "option" if option_months is not None else "default"
    if not isinstance(goal_id, str):
        return fallback, fallback_basis, None
    # Indexed, not `.get`-ed: the caller refuses a slice with a dangling goal_id before
    # reaching here, so a miss is a bug and should raise rather than quietly default.
    raw_target = goals_by_id[goal_id].get("target_date")
    target = _parse_iso_day(raw_target)
    if target is None:
        # An absent target_date is an undated goal, which the fallback is for. A target
        # that is *set* and unreadable is a data problem, and every other degenerate
        # horizon here says so rather than leaving the fallback looking deliberate.
        if raw_target is None:
            return fallback, fallback_basis, None
        return (
            fallback,
            fallback_basis,
            f"goal {goal_id} target_date {raw_target!r} is not an ISO date (YYYY-MM-DD), "
            f"so it cannot date the projection; used the {fallback_basis} horizon of "
            f"{fallback} months instead",
        )
    months = whole_months_between(as_of, target)
    if months < 1 and target > as_of:
        return (
            1,
            "goal_target_date",
            f"goal {goal_id} target_date {target.isoformat()} is under a month away, "
            "so the projection runs one month",
        )
    if months < 1:
        return (
            fallback,
            fallback_basis,
            f"goal {goal_id} target_date {target.isoformat()} is not in the future, so it "
            f"cannot date the projection; used the {fallback_basis} horizon of "
            f"{fallback} months instead",
        )
    return months, "goal_target_date", None


def _cmd_projection_input(args: argparse.Namespace) -> int:
    """Project a state document down to the slice a ``run_projection`` call needs.

    Emits one entry per projectable account, each carrying a ``run_projection`` object
    whose keys are exactly that tool's state-derived parameters —
    ``initial_balance_cents``, ``monthly_contribution_cents`` and
    ``time_horizon_months`` — plus the identifying and allocation fields an agent needs
    to pick the return assumptions the state does not hold. Real-estate and liability
    accounts are reported under ``skipped_accounts``, as ``project_plan`` reports them.

    A dangling ``goal_id`` — an account earmarked to a goal the document does not
    contain — is refused rather than emitted, so a partial extract never passes for a
    whole one. Nothing is written to stdout in that case.
    """
    try:
        raw = _read_text(args.state)
    except OSError as exc:
        print(f"error: cannot read state file {args.state!r}: {exc}", file=sys.stderr)
        return EXIT_LOCAL_IO
    try:
        parsed: Any = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"error: state file {args.state!r} is not valid JSON: {exc}", file=sys.stderr)
        return EXIT_VALIDATION
    if not isinstance(parsed, dict):
        print(f"error: state file {args.state!r} is not a JSON object", file=sys.stderr)
        return EXIT_VALIDATION
    document: dict[str, Any] = parsed

    if args.goal is not None and len(args.account) > 0:
        print("error: pass either --goal or --account, not both", file=sys.stderr)
        return EXIT_VALIDATION

    as_of = date.today() if args.as_of is None else _parse_cli_day(args.as_of)
    if as_of is None:
        print(f"error: --as-of {args.as_of!r} is not an ISO date (YYYY-MM-DD)", file=sys.stderr)
        return EXIT_VALIDATION

    if args.horizon_months is not None and args.horizon_months < 1:
        print(
            f"error: --horizon-months {args.horizon_months} is not a projectable horizon; "
            "run_projection needs at least one month",
            file=sys.stderr,
        )
        return EXIT_VALIDATION

    if args.horizon_months is not None and args.horizon_months > _MAX_PROJECTION_HORIZON_MONTHS:
        print(
            f"error: --horizon-months {args.horizon_months} exceeds the run_projection limit "
            f"of {_MAX_PROJECTION_HORIZON_MONTHS} months",
            file=sys.stderr,
        )
        return EXIT_VALIDATION

    raw_accounts = document.get("accounts")
    raw_goals = document.get("goals")
    # An absent section is an empty one — a document with no goals is ordinary. A
    # section that is present but not a list is unreadable, and treating it as empty
    # would hand back "nothing to project" for a document nothing could be read from.
    for name, raw in (("accounts", raw_accounts), ("goals", raw_goals)):
        if raw is not None and not isinstance(raw, list):
            print(
                f"error: state file {args.state!r} has a {name!r} section that is not a "
                "list, so it cannot be read",
                file=sys.stderr,
            )
            return EXIT_VALIDATION
    accounts: list[dict[str, Any]] = [
        item
        for item in (raw_accounts if isinstance(raw_accounts, list) else [])
        if isinstance(item, dict)
    ]
    goals_by_id: dict[str, dict[str, Any]] = {
        item["id"]: item
        for item in (raw_goals if isinstance(raw_goals, list) else [])
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }

    if args.goal is not None:
        if args.goal not in goals_by_id:
            print(
                f"error: no goal {args.goal!r} in {args.state} — "
                "the extract would reference a goal the document does not contain",
                file=sys.stderr,
            )
            return EXIT_VALIDATION
        selected = [item for item in accounts if item.get("goal_id") == args.goal]
        if len(selected) == 0:
            print(
                f"error: goal {args.goal!r} has no accounts earmarked to it, so there is "
                "nothing to project; link one with manage_state(action='update_account')",
                file=sys.stderr,
            )
            return EXIT_VALIDATION
    elif len(args.account) > 0:
        by_account_id = {
            item["account_id"]: item for item in accounts if isinstance(item.get("account_id"), str)
        }
        missing = [wanted for wanted in args.account if wanted not in by_account_id]
        if len(missing) > 0:
            print(
                f"error: no account {', '.join(repr(name) for name in missing)} in {args.state}",
                file=sys.stderr,
            )
            return EXIT_VALIDATION
        # dict.fromkeys, not a set: the same id passed twice must select the account
        # once, and the order asked for is the order returned. Several entries'
        # run_projection objects, each with its return assumptions added, go into
        # `run_projections` as its `projections` array, so a
        # duplicate here would project one balance twice and overstate the fan-out.
        selected = [by_account_id[wanted] for wanted in dict.fromkeys(args.account)]
    else:
        selected = accounts

    skipped: list[dict[str, Any]] = []
    projectable: list[dict[str, Any]] = []
    for item in selected:
        account_type = item.get("account_type")
        if isinstance(account_type, str) and account_type in _NON_PROJECTED_ACCOUNT_TYPES:
            skipped.append({"account_id": item.get("account_id"), "account_type": account_type})
        else:
            projectable.append(item)

    # Over the accounts that will actually be projected, not the whole selected slice:
    # a goal_id is a funding earmark, and nothing projects a mortgage or a house, so a
    # stale earmark on one says nothing about the extract. Checking them too let one
    # such link refuse every projection in the document. Narrower than the document for
    # the same reason — a dangling link in an account nobody asked for is not this
    # extract's problem. What remains is exactly what `_horizon_for` resolves below,
    # which is why it can index `goals_by_id` rather than defaulting a miss away.
    dangling = [
        f"{item.get('account_id')!r} -> goal {item['goal_id']!r}"
        for item in projectable
        if isinstance(item.get("goal_id"), str) and item["goal_id"] not in goals_by_id
    ]
    if len(dangling) > 0:
        print(
            "error: dangling goal reference(s) on projected account(s): "
            f"{'; '.join(dangling)}. Refusing to emit a partial extract — repair the "
            "link, or drop the earmark, with manage_state.",
            file=sys.stderr,
        )
        return EXIT_VALIDATION

    warnings: list[str] = []
    entries: list[dict[str, Any]] = []
    for item in projectable:
        account_id = item.get("account_id")
        account_type = item.get("account_type")
        balance = item.get("balance_cents")
        if not _is_cents(balance):
            print(
                f"error: account {account_id!r} has no integer balance_cents, so it has no "
                "initial_balance_cents to project",
                file=sys.stderr,
            )
            return EXIT_VALIDATION
        # finplan_core's Account refuses a document carrying both pin forms, so one
        # that gets here was hand-edited. Reading the scalar and dropping the schedule
        # would project whichever the editor did not mean, without saying which.
        if (
            item.get("monthly_contribution_cents") is not None
            and item.get("contribution_schedule") is not None
        ):
            print(
                f"error: account {account_id!r} carries both monthly_contribution_cents and "
                "contribution_schedule; an account takes at most one, so which pin to "
                "project is ambiguous",
                file=sys.stderr,
            )
            return EXIT_VALIDATION
        contribution, caveat = contribution_pin_cents(item, as_of)
        if contribution is None:
            # The reader names the fault when it can tell which one it is; otherwise the
            # pin is an amount that is not an integer number of cents, or a
            # contribution_schedule that is not an object. Reading the reason from it
            # rather than listing the cases here keeps the two from drifting apart.
            reason = caveat or (
                "a malformed contribution pin (an amount that is not an integer number of "
                "cents, or a contribution_schedule that is not an object)"
            )
            print(
                f"error: account {account_id!r} has {reason}, so it has no "
                "monthly_contribution_cents to project",
                file=sys.stderr,
            )
            return EXIT_VALIDATION
        if caveat is not None:
            warnings.append(f"{account_id}: {caveat}")
        months, basis, horizon_warning = _horizon_for(item, goals_by_id, as_of, args.horizon_months)
        if months > _MAX_PROJECTION_HORIZON_MONTHS:
            goal_id = item["goal_id"]
            goal = goals_by_id[goal_id]
            name = goal.get("name") or goal_id
            print(
                f"error: goal {name!r} ({goal_id}) target_date {goal['target_date']} is "
                f"{months} months away, exceeding the run_projection limit of "
                f"{_MAX_PROJECTION_HORIZON_MONTHS} months",
                file=sys.stderr,
            )
            return EXIT_VALIDATION
        if horizon_warning is not None:
            warnings.append(f"{account_id}: {horizon_warning}")
        entries.append(
            {
                "account_id": account_id,
                "name": item.get("name"),
                "account_type": account_type,
                "goal_id": item.get("goal_id"),
                "allocation": item.get("allocation"),
                "horizon_basis": basis,
                "run_projection": {
                    "initial_balance_cents": balance,
                    "monthly_contribution_cents": contribution,
                    "time_horizon_months": months,
                },
            }
        )

    # A pin that projects nothing is the same dead end as a goal with no accounts
    # earmarked, and the same answer: say so rather than hand back an extract with an
    # empty `accounts` list for the caller to discover. An *unpinned* run reports
    # whatever the document holds, empty included — there the emptiness is the answer.
    if len(entries) == 0 and (args.goal is not None or len(args.account) > 0):
        pin = f"--goal {args.goal!r}" if args.goal is not None else "--account"
        kinds = ", ".join(sorted({str(item["account_type"]) for item in skipped}))
        print(
            f"error: {pin} selects only accounts nothing projects ({kinds}), so there is "
            "nothing to hand run_projection",
            file=sys.stderr,
        )
        return EXIT_VALIDATION

    extract = {
        "as_of": as_of.isoformat(),
        "accounts": entries,
        "skipped_accounts": skipped,
        "warnings": warnings,
    }
    json.dump(extract, sys.stdout, indent=2, ensure_ascii=False)
    sys.stdout.write("\n")
    return EXIT_OK


def _build_parser() -> argparse.ArgumentParser:
    """Construct the argument parser and its subcommands."""
    parser = argparse.ArgumentParser(
        prog="finplan.py",
        description=__doc__,
        epilog=EXIT_CODES_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_inject = subparsers.add_parser(
        "inject", help="embed data files into placeholder tokens in an HTML file"
    )
    p_inject.add_argument("html", help="the HTML file to rewrite in place")
    p_inject.add_argument(
        "pairs",
        nargs=argparse.REMAINDER,
        help="TOKEN data-path pairs (data path may start with file://)",
    )
    p_inject.set_defaults(func=_cmd_inject)

    # `apply-delta` is the old name, kept so existing callers and tests still work.
    p_save = subparsers.add_parser(
        "save",
        aliases=["apply-delta"],
        help="merge a manage_state response into a local state file",
        description=save_description("finplan.py"),
        epilog=EXIT_CODES_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add_save_arguments(p_save, "finplan.py")

    p_hash = subparsers.add_parser(
        "hash", help="print a state file's content hash, for save --expect-hash"
    )
    add_hash_arguments(p_hash)

    p_check = subparsers.add_parser(
        "check-saved",
        help="report whether a state file changed outside save since the last save",
        description=CHECK_SAVED_DESCRIPTION,
        epilog=EXIT_CODES_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add_check_saved_arguments(p_check)

    p_ref = subparsers.add_parser(
        "ref",
        help="print a state_ref for a state file through fpt, so the plan stays out of context",
        description="Run `fpt ref FILE` against this plugin's server and print its "
        "envelope: data.state_ref is a live ref for FILE's current content, to pass in "
        "place of state_json. --rejected REF reports a ref a tool refused. Needs fpt "
        f"{_range_text(_FPT_REF_MIN)}, signed in with `fpt auth login`; without it, exits 2 "
        "with error fpt_unavailable.",
        epilog=EXIT_CODES_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_ref.add_argument("file", help="the state file")
    p_ref.add_argument("--rejected", default=None, metavar="REF", help="a ref a tool refused")
    p_ref.set_defaults(func=_cmd_ref)

    p_fmt = subparsers.add_parser("fmt", help="format cents as dollars")
    p_fmt.add_argument(
        "value", nargs="?", default=None, help="integer cents, or a JSON file / - with --json"
    )
    p_fmt.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="add *_dollars siblings for every *_cents leaf in a JSON document",
    )
    p_fmt.set_defaults(func=_cmd_fmt)

    p_workdir = subparsers.add_parser(
        "workdir",
        help="create the private directory for plan data (mode 0700) and print its path",
    )
    p_workdir.set_defaults(func=_cmd_workdir)

    p_projection = subparsers.add_parser(
        "projection-input",
        help="extract the run_projection input slice from a state document",
    )
    p_projection.add_argument(
        "--state", required=True, help="path to the local state.json, or - for stdin"
    )
    p_projection.add_argument(
        "--goal", default=None, help="only the accounts earmarked to this goal id"
    )
    p_projection.add_argument(
        "--account",
        action="append",
        default=[],
        help="only this account id (repeatable); mutually exclusive with --goal",
    )
    p_projection.add_argument(
        "--horizon-months",
        type=int,
        default=None,
        help=f"horizon for accounts no goal dates (default {_DEFAULT_HORIZON_MONTHS})",
    )
    p_projection.add_argument(
        "--as-of", default=None, help="ISO date the horizon counts from (default today)"
    )
    p_projection.set_defaults(func=_cmd_projection_input)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse ``argv`` and dispatch to the selected subcommand."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    func: Any = args.func
    if func is _cmd_save:
        return _save_with_fpt_or_here(args, list(sys.argv[1:] if argv is None else argv))
    result: int = func(args)
    return result


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
