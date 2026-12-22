"""Repair a local state file from a small fix, with shape, server and freshness checks."""

from __future__ import annotations

import argparse
import io
import json
import re
from typing import Any, cast

from fpt import check, refs, save
from fpt.auth import Stores, require_credential, server_origin
from fpt.exit_codes import EXIT_CODES_HELP, ExitCode
from fpt.json_patch import apply_patch, load_patch
from fpt.output import FptError, emit, envelope

_REPAIR_HINT = (
    "Re-run `fpt check FILE` and edit the fix file. Do not write the state file directly."
)


def _replace_lines(raw: bytes, span: str, replacement: bytes) -> tuple[bytes, dict[str, Any]]:
    # Match the JSON decoder's LF-based line numbering, including for CRLF input.
    lines = io.BytesIO(raw).readlines() or [b""]
    match = re.fullmatch(r"([1-9][0-9]*)-([1-9][0-9]*)", span)
    if match and all(len(n) <= len(str(len(lines))) for n in match.groups()):
        start, end = map(int, match.groups())
        if start <= end <= len(lines):
            old = b"".join(lines[start - 1 : end])
            if old.endswith(b"\n") and replacement and not replacement.endswith(b"\n"):
                replacement += b"\r\n" if old.endswith(b"\r\n") else b"\n"
            lines[start - 1 : end] = [replacement]
            return b"".join(lines), {
                "pointer": "",
                "lines": span,
                "before": old.decode("utf-8", "replace"),
                "after": replacement.decode("utf-8", "replace"),
            }
    raise FptError(
        ExitCode.VALIDATION,
        f"Invalid line range {span!r} for {len(lines)} lines.",
        "Pass a 1-based inclusive range, such as --lines 3-4.",
        source="arguments",
    )


def _repair(args: argparse.Namespace) -> dict[str, Any]:
    if (args.lines is None) != (args.from_file is None):
        raise FptError(
            ExitCode.VALIDATION,
            "--lines and --from must be used together.",
            "Use --patch FILE or --lines START-END --from FILE.",
            source="arguments",
        )
    path: str = args.file
    raw = check.read_bytes(path)
    expected = save.content_hash(raw)
    original_schema: str | None = None
    changes: list[dict[str, Any]] = []
    total_changes = 0
    if args.lines is not None:
        try:
            check.parse_json(raw, path)
        except FptError:
            pass
        else:
            raise FptError(
                ExitCode.VALIDATION,
                "The state file already parses as JSON.",
                "Use --patch to repair a field.",
                source=path,
            )
        candidate, change = _replace_lines(raw, args.lines, check.read_bytes(args.from_file))
        document = check.parse_json(candidate, path)
        changes.append(change)
        total_changes = 1
    else:
        original = check.parse_json(raw, path)
        original_schema = check.schema_fingerprint(original, path, expected)
        patch = load_patch(check.read_bytes(args.patch), args.patch)
        document = apply_patch(original, patch)
        # Serialize the way the guarded write does, so non-ASCII text stays readable.
        candidate = (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        if args.dry_run:
            # Bounded like `fpt check-saved`: a replaced subtree must not flood the output.
            changes, total_changes = save.bounded_changes(original, document)

    digest = save.content_hash(candidate)
    fingerprint = check.schema_fingerprint(document, path, digest)
    if original_schema is not None and original_schema != fingerprint:
        raise FptError(
            ExitCode.VALIDATION,
            "Repair cannot change the schema fingerprint.",
            "Use the migrate_state tool to migrate the plan.",
            source=path,
            pointer="/schema_fingerprint",
        )
    schema = check.load_schema(fingerprint, path).body
    errors = check.schema_errors(document, schema["json_schema"], fingerprint)
    if errors:
        first = errors[0]
        raise FptError(
            ExitCode.VALIDATION,
            first["detail"],
            "Revise the fix file at the reported pointer.",
            source=path,
            pointer=first["pointer"],
            error="invalid_state_shape",
            details={"errors": errors[: check.DEFAULT_LIMIT], "total": len(errors)},
        )
    if args.dry_run:
        return envelope(
            {"changes": changes, "more_changes": total_changes - len(changes)},
            input_hash=expected,
            result_hash=digest,
            schema_fingerprint=fingerprint,
        )

    origin = server_origin()
    credential = require_credential(origin, Stores.default())
    _, handle = refs.upload_document(candidate, origin, credential)
    # Ingestion may normalize its stored copy (for example, filling defaults). Keep
    # the checked candidate locally. A schema change must go through migrate_state.
    same_schema = handle.get("schema_hash") == fingerprint and handle.get("migrated") is False
    if handle.get("migrated") or (handle.get("content_hash") != digest and not same_schema):
        raise FptError(
            ExitCode.VALIDATION,
            "The server did not validate this copy under its original schema.",
            "Use the migrate_state tool if the server requires migration.",
            source="server",
        )
    warnings = list(cast("list[Any]", handle.get("warnings") or []))
    try:
        save.install_checked(candidate, path, expected, digest, None, warnings)
    except save.SaveError as exc:
        raise FptError(
            ExitCode(exc.exit_code),
            exc.message,
            "Prepare the fix against the latest file." if exc.error == "stale_write" else exc.hint,
            pointer=exc.pointer,
            source=path,
            details=exc.details,
            error=exc.error,
        ) from exc
    return envelope(
        {"path": path, "backup": path + ".bak"},
        input_hash=expected,
        result_hash=digest,
        schema_fingerprint=fingerprint,
        warnings=warnings,
    )


def _cmd_repair(args: argparse.Namespace) -> int:
    try:
        return emit(_repair(args))
    except FptError as exc:
        exc.hint = f"{exc.hint} {_REPAIR_HINT}"
        raise


def register_repair(subparsers: Any) -> None:
    """Add ``fpt repair``."""
    parser = subparsers.add_parser(
        "repair",
        help="repair a state file with a checked patch or replacement lines",
        description="Apply the fix to a copy, check its shape, upload it for validation, "
        "and install it with the original in FILE.bak. Use migrate_state for schema migrations.",
        epilog=EXIT_CODES_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("file", help="the state file to repair")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--patch", help="file containing an RFC 6902 JSON Patch")
    mode.add_argument("--lines", metavar="START-END", help="1-based inclusive lines of broken JSON")
    parser.add_argument(
        "--from", dest="from_file", metavar="FILE", help="replacement text for --lines"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="check and print changed items without uploading or installing the copy",
    )
    parser.set_defaults(func=_cmd_repair, argument_hint=_REPAIR_HINT)
