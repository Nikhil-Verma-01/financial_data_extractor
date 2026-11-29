import hashlib
import json
from pathlib import Path
from re import fullmatch


def is_pseudonym(value: object) -> bool:
    return (
        isinstance(value, str) and fullmatch(r"[a-z][a-z0-9-]{0,39}", value) is not None
    )


def _unique_object(items: list[tuple]) -> dict:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Evidence JSON contains a duplicate key.")
    return result


def read_document(path: Path) -> tuple[dict, str]:
    content = path.read_bytes()
    document = json.loads(content, object_pairs_hook=_unique_object)
    if not isinstance(document, dict):
        raise ValueError("Evidence JSON must contain an object.")
    return document, hashlib.sha256(content).hexdigest()
