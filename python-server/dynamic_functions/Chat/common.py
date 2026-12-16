"""Shared helpers — path resolution, JSON I/O, and image data URIs."""

import atlantis
import base64
import json
import logging
import os
import re
from typing import Any, Awaitable, Dict, Optional


logger = logging.getLogger("dynamic_function")


# ---------------------------------------------------------------------------
# Silent mode
# ---------------------------------------------------------------------------

# Silent output is hidden in Chat view and still shown in Full view. The flag is
# a single on/off per shell and does not nest; warnings and errors ignore it.

async def silently(*calls: Awaitable[Any]) -> None:
    """Await each call in order with its output hidden from Chat view."""
    await atlantis.client_command("/silent on")
    try:
        for call in calls:
            await call
    finally:
        await atlantis.client_command("/silent off")


async def silent_command(command: str, data: Any = None) -> Any:
    """Run a client command with its output hidden from Chat view."""
    await atlantis.client_command("/silent on")
    try:
        return await atlantis.client_command(command, data)
    finally:
        await atlantis.client_command("/silent off")


# ---------------------------------------------------------------------------
# Paths & JSON I/O
# ---------------------------------------------------------------------------

# Each game's static content lives in an app's Robot folder under
# dynamic_functions/ (top-level like Setup/Robot or nested like
# Greenland/Cafe/Robot), identified by Robot/config.json (zone app) or
# Robot/init.py (custom/multi-bot game).
# Per-game runtime state always lives under Chat/<game_name>/Data/.
CHAT_HOME = os.path.abspath(os.path.dirname(__file__))
DYNAMIC_FUNCTIONS_HOME = os.path.abspath(os.path.join(CHAT_HOME, os.pardir))

_GAME_NAME_RE = re.compile(r"[A-Za-z0-9_-]+")
_SKIP_SCAN_DIRS = {"Chat", "Bot", "Users", "__pycache__", "Data", "Tools", "Locations", "Scenes", "Roles"}


def home_path(*parts: str) -> str:
    """Resolve a path under the Chat app folder."""
    return os.path.join(CHAT_HOME, *parts)


def _is_robot_game_dir(robot_dir: str) -> bool:
    return (
        os.path.isfile(os.path.join(robot_dir, "config.json"))
        or os.path.isfile(os.path.join(robot_dir, "init.py"))
    )


def _find_robot_dir(game_name: str) -> Optional[str]:
    """Locate the unique <...>/<game_name>/Robot directory defining this game."""
    if not isinstance(game_name, str) or not _GAME_NAME_RE.fullmatch(game_name):
        raise ValueError(f"Invalid game name: {game_name!r}")

    matches: list[str] = []
    for root, dirs, _files in os.walk(DYNAMIC_FUNCTIONS_HOME):
        dirs[:] = [
            d for d in sorted(dirs)
            if not d.startswith(".") and d not in _SKIP_SCAN_DIRS
        ]
        if game_name in dirs:
            candidate = os.path.join(root, game_name, "Robot")
            if _is_robot_game_dir(candidate):
                matches.append(candidate)

    if len(matches) > 1:
        raise ValueError(
            f"Ambiguous game {game_name!r}: found multiple Robot folders: {', '.join(matches)}"
        )
    return matches[0] if matches else None


def zone_robot_dir(game_name: str) -> str:
    """Resolve a game's Robot folder under dynamic_functions/ (top-level or nested)."""
    found = _find_robot_dir(game_name)
    if found is not None:
        return found
    return os.path.join(DYNAMIC_FUNCTIONS_HOME, game_name, "Robot")


def is_zone_app(game_name: str) -> bool:
    """Whether <game_name> is a zone app defined by <...>/<game_name>/Robot/config.json."""
    if not isinstance(game_name, str) or not _GAME_NAME_RE.fullmatch(game_name):
        return False
    found = _find_robot_dir(game_name)
    return found is not None and os.path.isfile(os.path.join(found, "config.json"))


def has_robot_game(game_name: str) -> bool:
    """Whether <game_name> has a Robot folder defining a game (config.json or init.py)."""
    if not isinstance(game_name, str) or not _GAME_NAME_RE.fullmatch(game_name):
        return False
    return _find_robot_dir(game_name) is not None


def game_path(game_name: str, *parts: str) -> str:
    """Resolve a path under one game's runtime folder, Chat/<game_name>/."""
    if not isinstance(game_name, str) or not _GAME_NAME_RE.fullmatch(game_name):
        raise ValueError(f"Invalid game name: {game_name!r}")
    if not has_robot_game(game_name):
        raise ValueError(f"Unknown game: {game_name!r}")
    return os.path.join(home_path(game_name), *parts)


def _read_json(path: str, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = f.read()
            return json.loads(raw) if raw.strip() else default
    except FileNotFoundError:
        return default


def _write_json(path: str, data) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def _require_str(data: Dict[str, Any], key: str, label: str) -> str:
    """Pull a non-empty string field from a config dict, or raise.

    The strict-config boundary: where a loose config.json field is asserted
    present before it becomes part of a typed record. `label` names the owner
    for the error (e.g. "Bot 'chad' config.json").
    """
    value = str(data.get(key, "")).strip()
    if not value:
        raise ValueError(f"{label} is missing required field {key!r}")
    return value


# What every image getter hands out when the picture is missing: a broken-image
# icon, so the gap is visible instead of an empty cell. The viewBox margin keeps
# the icon whole under `object-fit: cover`.
_MISSING_IMAGE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="-6 -6 36 36">'
    '<path d="M4 4h16v9l-4-3-3 3-2-2-3 3 2 2H4z M20 15v5H9l3-3 2 2 3-3z" fill="none" '
    'stroke="#fffaf0" stroke-opacity="0.45" stroke-width="1.5" stroke-linejoin="round"/>'
    '<circle cx="8.5" cy="8.5" r="1.5" fill="#fffaf0" fill-opacity="0.45"/>'
    '</svg>'
)
MISSING_IMAGE_URI = "data:image/svg+xml;base64," + base64.b64encode(_MISSING_IMAGE_SVG.encode("ascii")).decode("ascii")


_IMAGE_MIMES = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png", "gif": "gif", "webp": "webp"}


def _image_data_uri(path: str) -> str:
    """Data URI for an image file, or MISSING_IMAGE_URI when there is none."""
    if not path or not os.path.isfile(path):
        return MISSING_IMAGE_URI
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    if ext not in _IMAGE_MIMES:
        raise ValueError(f"Unsupported image type: {path!r}")
    with open(path, "rb") as image_file:
        data = base64.b64encode(image_file.read()).decode("ascii")
    return f"data:image/{_IMAGE_MIMES[ext]};base64,{data}"
