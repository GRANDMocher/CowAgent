"""Persistence shared by project bindings and per-session preferences."""

import json
import os
from typing import Dict, Optional

from common.atomic_write import write_json_atomic
from common.log import logger


def session_key(session_id: str, agent_id: Optional[str]) -> str:
    return f"{agent_id or 'default'}::{session_id}"


def load_store(path: str, *, for_update: bool, **fields) -> Dict:
    """Keep reads available but never overwrite an unreadable file on edit."""
    shapes = {"sessions": dict, **fields}
    try:
        with open(path, encoding="utf-8-sig") as stream:
            data = json.load(stream)
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as exc:
        logger.warning("[Workspace] Cannot read %s: %s", path, exc)
        if for_update:
            raise ValueError(f"Cannot update {os.path.basename(path)}: {exc}") from exc
        data = {}

    # Older versions omit fields. Keep valid siblings of a malformed field.
    for key, shape in shapes.items():
        if not isinstance(data.get(key), shape):
            if key in data and for_update:
                raise ValueError(f"Cannot update {os.path.basename(path)}: invalid {key}")
            data[key] = shape()
    return data


def save_store(path: str, data: Dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_json_atomic(path, data, indent=2)
