"""Apply RFC 6902 operations to a private copy of a JSON document."""

from __future__ import annotations

import copy
import json
import re
from typing import Any, cast

from fpt.check import pointer_of
from fpt.exit_codes import ExitCode
from fpt.output import FptError

_ABSENT = object()


def _invalid(message: str, pointer: str = "") -> FptError:
    return FptError(
        ExitCode.VALIDATION,
        message,
        "Correct the operation in the patch file.",
        pointer=pointer,
        source="patch",
    )


def load_patch(raw: bytes, path: str) -> Any:
    """Reject ambiguous operations before a JSON decoder can discard duplicate members."""

    def unique_members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        members = dict(pairs)
        if len(members) != len(pairs):
            raise ValueError("duplicate object member")
        return members

    def invalid_constant(token: str) -> Any:
        raise ValueError(f"{token} is not a JSON value")

    try:
        return json.loads(
            raw.decode("utf-8-sig"),
            object_pairs_hook=unique_members,
            parse_constant=invalid_constant,
        )
    except ValueError as exc:
        raise _invalid(f"Invalid JSON Patch in {path!r}: {exc}.") from exc


def _tokens(operation: dict[str, Any], field: str) -> list[str]:
    pointer = operation.get(field)
    if not isinstance(pointer, str) or (pointer and not pointer.startswith("/")):
        raise _invalid(f"The patch member {field!r} must be a JSON Pointer.")
    if re.search(r"~(?![01])", pointer):
        raise _invalid(f"Invalid JSON Pointer escape in {field} {pointer!r}.")
    return [part.replace("~1", "/").replace("~0", "~") for part in pointer.split("/")[1:]]


def _key(parent: Any, path: list[str], *, adding: bool = False) -> str | int:
    token = path[-1]
    if isinstance(parent, dict) and (adding or token in parent):
        return token
    if isinstance(parent, list):
        size = len(cast("list[Any]", parent))
        if adding and token == "-":
            return size
        if re.fullmatch(r"0|[1-9][0-9]*", token) and len(token) <= len(str(size)):
            index = int(token)
            if index < size or (adding and index == size):
                return index
    pointer = pointer_of(path)
    raise _invalid(f"The patch cannot address {pointer!r} in this document.", pointer)


def _get(document: Any, path: list[str]) -> Any:
    value = document
    if value is _ABSENT:
        raise _invalid("The patch addresses a document that was removed.", pointer_of(path))
    for length in range(1, len(path) + 1):
        value = value[_key(value, path[:length])]
    return value


def _edit(document: Any, path: list[str], op: str, value: Any = None) -> Any:
    if not path:
        if op != "add":
            _get(document, [])
        return _ABSENT if op == "remove" else value
    parent = _get(document, path[:-1])
    key = _key(parent, path, adding=op == "add")
    if op == "remove":
        del parent[key]
    elif op == "add" and isinstance(key, int):
        parent.insert(key, value)
    else:
        parent[key] = value
    return document


def _equal(left: Any, right: Any) -> bool:
    """JSON numbers compare numerically, while true and false are distinct from 1 and 0."""
    if isinstance(left, dict) and isinstance(right, dict):
        items = cast("dict[str, Any]", left)
        return items.keys() == right.keys() and all(_equal(v, right[k]) for k, v in items.items())
    if isinstance(left, list) and isinstance(right, list):
        a, b = cast("list[Any]", left), cast("list[Any]", right)
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b, strict=True))
    return isinstance(left, bool) == isinstance(right, bool) and left == right


def apply_patch(document: Any, operations: Any) -> Any:
    """Return the patched copy. A failed operation discards all preceding changes."""
    if not isinstance(operations, list):
        raise _invalid("A JSON Patch must be an array of operations.")
    result = copy.deepcopy(document)
    for index, item in enumerate(cast("list[Any]", operations)):
        if not isinstance(item, dict):
            raise _invalid(f"Patch operation {index} must be an object.")
        operation = cast("dict[str, Any]", item)
        op = operation.get("op")
        path = _tokens(operation, "path")
        if op in ("add", "replace", "test"):
            if "value" not in operation:
                raise _invalid(f"Patch operation {index} ({op}) requires a value.")
            if op == "test":
                if not _equal(_get(result, path), operation["value"]):
                    raise _invalid(f"Patch test failed at {pointer_of(path)!r}.", pointer_of(path))
            else:
                result = _edit(result, path, op, copy.deepcopy(operation["value"]))
        elif op == "remove":
            result = _edit(result, path, op)
        elif op in ("move", "copy"):
            source = _tokens(operation, "from")
            value = _get(result, source)
            if op == "move":
                if len(source) < len(path) and path[: len(source)] == source:
                    raise _invalid("A move cannot place a value inside itself.", pointer_of(path))
                result = _edit(result, source, "remove")
            result = _edit(result, path, "add", copy.deepcopy(value))
        else:
            raise _invalid(f"Unknown op in patch operation {index}: {op!r}.")
    if result is _ABSENT:
        raise _invalid("The patch removed the entire state document.")
    return result
