"""Compare two saved state documents offline."""

from __future__ import annotations

import argparse
import errno
import json
import math
import os
import shlex
from pathlib import Path
from typing import Any, NoReturn, cast

from fpt import save
from fpt.exit_codes import EXIT_CODES_HELP, ExitCode
from fpt.output import FptError, emit, envelope

_INLINE_LIMIT = 20
_Record = dict[str, Any]
_Index = dict[str, tuple[_Record, _Record]]


def _invalid_constant(value: str) -> NoReturn:
    raise ValueError(f"{value} is not a JSON number")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{value} is too large for a JSON number")
    return number


def _read(path: str) -> tuple[_Record, str]:
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise FptError(
            ExitCode.LOCAL_IO,
            str(exc),
            "Check that the file exists and is readable.",
            source=path,
            pointer="",
        ) from exc
    try:
        document = json.loads(raw, parse_constant=_invalid_constant, parse_float=_finite_float)
    except ValueError as exc:
        raise FptError(
            ExitCode.VALIDATION,
            str(exc),
            "Fix the JSON syntax or re-export the state file.",
            source=path,
            pointer="",
        ) from exc
    if not isinstance(document, dict):
        raise FptError(
            ExitCode.VALIDATION,
            "Expected a state object.",
            "Supply a JSON object at the root.",
            source=path,
            pointer="",
        )
    return cast(_Record, document), save.content_hash(raw)


def _index(document: _Record, section: str, path: str) -> _Index:
    records = document.get(section, [])
    if not isinstance(records, list):
        raise FptError(
            ExitCode.VALIDATION,
            f"{section} must be a list.",
            "Supply an array of records.",
            source=path,
            pointer=f"/{section}",
        )
    index: _Index = {}
    for position, item in enumerate(cast("list[Any]", records)):
        pointer = f"/{section}/{position}"
        if not isinstance(item, dict):
            raise FptError(
                ExitCode.VALIDATION,
                "Expected a record.",
                "Supply an object at this index.",
                source=path,
                pointer=pointer,
            )
        record = cast(_Record, item)
        key: _Record = {}
        for field in save.RECORD_KEYS[section]:
            if field not in record:
                raise FptError(
                    ExitCode.VALIDATION,
                    f"Missing key field {field}.",
                    f"Add {field} to the record.",
                    source=path,
                    pointer=f"{pointer}/{field}",
                )
            key[field] = record[field]
        identity = json.dumps(key, sort_keys=True)
        if identity in index:
            raise FptError(
                ExitCode.VALIDATION,
                f"Duplicate key {identity}.",
                "Give each record in this section a unique key.",
                source=path,
                pointer=pointer,
            )
        index[identity] = (key, record)
    return index


def _section_changes(before: _Index, after: _Index) -> dict[str, list[_Record]]:
    added: list[_Record] = []
    changed: list[_Record] = []
    for identity, (key, record) in after.items():
        if identity not in before:
            added.append({"key": key, "record": record})
        else:
            fields = list(save.diff_fields(before[identity][1], record))
            if fields:
                changed.append({"key": key, "fields": fields})
    removed = [
        {"key": key, "record": record}
        for identity, (key, record) in before.items()
        if identity not in after
    ]
    return {"added": added, "removed": removed, "changed": changed}


def _resolve(path: str, hint: str) -> Path:
    try:
        try:
            os.stat(path)
        except OSError as exc:
            # resolve() reports a symlink loop only on some Pythons (RuntimeError on
            # 3.10-3.12; 3.13+ returns the path), so check for ELOOP directly.
            if exc.errno == errno.ELOOP:
                raise
        return Path(path).resolve()
    except (OSError, RuntimeError) as exc:
        raise FptError(
            ExitCode.LOCAL_IO, f"cannot resolve {path}: {exc}", hint, source=path
        ) from exc


def _is_input(out: str, inputs: tuple[str, ...]) -> bool:
    target = _resolve(out, "Check for a symlink loop, or choose a plain file path for --out.")
    for name in inputs:
        if target == _resolve(name, "Check the file for a symlink loop."):
            return True
        try:
            if target.exists() and target.samefile(name):
                return True
        except OSError:
            continue
    return False


def _cmd_diff(args: argparse.Namespace) -> int:
    if args.out is not None and _is_input(args.out, (args.a, args.b)):
        raise FptError(
            ExitCode.VALIDATION,
            "--out names one of the files being compared.",
            "Choose a different output file so the state file is not overwritten.",
            source=args.out,
        )
    a, input_hash = _read(args.a)
    b, result_hash = _read(args.b)
    sections: dict[str, dict[str, list[_Record]]] = {}
    summary: dict[str, Any] = {}
    entries = 0
    for section in save.RECORD_KEYS:
        changes = _section_changes(_index(a, section, args.a), _index(b, section, args.b))
        sections[section] = changes
        summary[section] = {kind: len(records) for kind, records in changes.items()}
        entries += len(changes["added"]) + len(changes["removed"])
        entries += sum(len(record["fields"]) for record in changes["changed"])

    document = list(
        save.diff_fields(
            {k: v for k, v in a.items() if k not in save.RECORD_KEYS},
            {k: v for k, v in b.items() if k not in save.RECORD_KEYS},
        )
    )
    entries += len(document)
    summary["document"] = len(document)
    detail = {"sections": sections, "document": document}
    data: _Record = {
        "a": args.a,
        "b": args.b,
        "identical": entries == 0,
        "summary": summary,
        "note": "This report compares document contents and does not compare projected outcomes.",
    }
    next_action = None
    if args.out is not None:
        try:
            save.write_json_atomic(args.out, detail)
        except OSError as exc:
            raise FptError(
                ExitCode.LOCAL_IO,
                str(exc),
                "Choose a writable file in an existing directory.",
                source=args.out,
            ) from exc
    elif entries > _INLINE_LIMIT:
        suggestion = args.b + ".diff.json"
        while Path(suggestion).exists():
            suggestion += ".diff.json"
        next_action = shlex.join(["fpt", "diff", args.a, args.b, "--out", suggestion])
    else:
        data["changes"] = detail
    return emit(
        envelope(
            data,
            input_hash=input_hash,
            result_hash=result_hash,
            out=args.out,
            truncated=next_action is not None,
            next_action=next_action,
        )
    )


def register_diff(subparsers: Any) -> None:
    """Add `fpt diff`."""
    parser = subparsers.add_parser(
        "diff",
        help="review changes to a state document after an import or migration",
        description="Review what an import or migration changed in a state document offline. "
        "Records match by id field (account_id or id). Excluded external accounts match by "
        "system and external_id together. A missing field differs from null.",
        epilog=EXIT_CODES_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("a", metavar="A.json", help="the state file before the change")
    parser.add_argument("b", metavar="B.json", help="the state file after the change")
    parser.add_argument("--out", metavar="FILE", help="write the full changes as JSON")
    parser.set_defaults(func=_cmd_diff)
