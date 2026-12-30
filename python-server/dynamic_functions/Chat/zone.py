"""Entering and leaving a zone: an app whose Robot/ folder holds the @enter and
@exit hooks for the Chat game named after the app folder.

Each Robot's hooks call these. They read the app from the hook's own call
context, so they must be awaited from inside the hook, not run as tools.
"""

import json
import logging
import posixpath
from pathlib import Path
from typing import Any, Dict, List, Optional

import atlantis

from . import common as _common
from .bot import _BOT_SID_RE
from .common import silent_command, zone_robot_dir
from .roster import bind_caller_to_slot, roster_create, roster_leave

logger = logging.getLogger("dynamic_function")

ROBOT_CONFIG_FILENAME = "config.json"
ROBOT_ROLE_FILENAME = "role.md"
ROBOT_LOCATIONS_DIRNAME = "Locations"
ROBOT_SCENES_DIRNAME = "Scenes"
DEFAULT_OWNER_SLOT = "Owner"
DEFAULT_ZONE_MODE = "chat"
VALID_ZONE_MODES = ("chat", "terminal", "app")

# Function name embedded in the description banner (`who`); Chat/roster.py
# recognizes descriptions emitted here as scene notes rather than movement lines.
ZONE_DESCRIBE_FN = "zone_describe"


def _caller_terminal() -> str:
    """The terminal that called the hook. /chat commands name it: a command sent
    into the terminal itself would pass for the user's own input."""
    shell = atlantis.get_caller_shell_path()
    if not shell:
        raise RuntimeError("No caller shell; zone hooks must run from the user's terminal")
    return shell


def _app_folder() -> str:
    """The app folder the calling Robot sits in, as a /user/remote/... path"""
    script_folder = atlantis.get_script_folder()
    if not script_folder:
        raise RuntimeError("No script folder; zone hooks must run as a dynamic function")
    if posixpath.basename(script_folder) != "Robot":
        raise RuntimeError(f"Zone hooks must live in an app's Robot folder, not {script_folder}")
    return posixpath.dirname(script_folder)


async def ensure_shell_mode(shell: str, mode: str = DEFAULT_ZONE_MODE) -> None:
    """Switch the caller's shell into 'chat' (terminalMode=False), 'terminal'
    (terminalMode=True, appMode=False), or 'app' (terminalMode=True, appMode=True)
    when it is not already in that mode."""
    if mode not in VALID_ZONE_MODES:
        raise ValueError(f"mode must be one of {VALID_ZONE_MODES}, got {mode!r}")
    ui = await silent_command(f"/env peek {json.dumps(shell)} ui")
    if not isinstance(ui, dict):
        raise TypeError(f"/env peek of shell {shell!r} ui returned {ui!r}, expected a dict")

    terminal_on = ui.get("terminalMode") is True
    app_on = ui.get("appMode") is True

    if mode == "chat":
        if terminal_on or app_on:
            await atlantis.client_command("/terminal off")
    elif mode == "terminal":
        if not terminal_on:
            await atlantis.client_command("/terminal on")
        elif app_on:
            await atlantis.client_command("/app off")
    else:  # mode == "app"
        if not terminal_on:
            await atlantis.client_command("/terminal on")
        if not app_on:
            await atlantis.client_command("/app on")


async def zone_enter(background: Path, *, mode: Optional[str] = None) -> str:
    """Join the chat for the calling Robot's app: ensure the user's shell is in
    the mode declared by Robot/config.json ('chat' by default), show its
    background, join the game named after the app folder and bind the caller's
    terminal to the app folder's chat shell (upserted by Node, keyed by folder)."""
    app_folder = _app_folder()
    app_name = posixpath.basename(app_folder)
    shell = _caller_terminal()
    resolved_mode = mode if mode is not None else read_zone_app_config(app_name)["mode"]
    logger.info(f"Entering zone {app_name} (mode={resolved_mode})...")

    await ensure_shell_mode(shell, mode=resolved_mode)
    await atlantis.set_background(str(background), vertical_align="center")
    # Preflight and chat read the game name from the cursor
    await atlantis.client_command("/cursor join", {"game_name": app_name})
    await atlantis.client_command(f"/chat bind {json.dumps(app_folder)} {json.dumps(shell)}")
    return f"{app_name} entered"


async def zone_describe(text: str, *, location: Optional[str] = None) -> None:
    """Emit a scene/location description into the bound chat shell (e.g. on @enter)."""
    message = str(text or "").strip()
    if not message:
        raise ValueError("zone_describe requires a non-empty description")
    await atlantis.client_description(message, location=location, shell="chat")


async def zone_exit() -> str:
    """Leave the calling Robot's chat: walk out of the room while the chat is
    still bound, clear the background and cursor, and detach the caller's
    terminal from the chat shell, which stays."""
    app_name = posixpath.basename(_app_folder())
    logger.info(f"Exiting zone {app_name}...")

    await roster_leave(app_name)
    await atlantis.clear_background()
    await atlantis.client_command("/cursor clear")
    await atlantis.client_command(f"/chat unbind {json.dumps(_caller_terminal())}")
    return f"{app_name} exited"


def _require_string_field(raw: Dict[str, Any], key: str, label: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} is missing required string field {key!r}")
    return value.strip()


def _optional_string_field(raw: Dict[str, Any], key: str, default: str, label: str) -> str:
    if key not in raw or raw[key] is None:
        return default
    value = raw[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} field {key!r} must be a non-empty string")
    return value.strip()


def _optional_bool_field(raw: Dict[str, Any], key: str, default: bool, label: str) -> bool:
    if key not in raw or raw[key] is None:
        return default
    value = raw[key]
    if not isinstance(value, bool):
        raise ValueError(f"{label} field {key!r} must be a boolean")
    return value


def _optional_string_list_field(raw: Dict[str, Any], key: str, label: str) -> List[str]:
    if key not in raw or raw[key] is None:
        return []
    values = raw[key]
    if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
        raise ValueError(f"{label} field {key!r} must be a list of non-empty strings")
    return [v.strip() for v in values]


def _optional_paths_field(raw: Dict[str, Any], label: str) -> List[str]:
    return _optional_string_list_field(raw, "paths", label)


def _optional_packages_field(raw: Dict[str, Any], label: str) -> List[Any]:
    if "packages" not in raw or raw["packages"] is None:
        return []
    values = raw["packages"]
    if not isinstance(values, list):
        raise ValueError(f"{label} field 'packages' must be a list")
    normalized: List[Any] = []
    for entry in values:
        if isinstance(entry, str) and entry.strip():
            normalized.append(entry.strip())
        elif isinstance(entry, dict):
            folder = entry.get("folder")
            repo = entry.get("repo")
            if not isinstance(folder, str) or not folder.strip():
                raise ValueError(f"{label} field 'packages' object entries must have a non-empty string 'folder'")
            if repo is not None and (not isinstance(repo, str) or not repo.strip()):
                raise ValueError(f"{label} field 'packages' entry 'repo' must be a non-empty string when set")
            item: Dict[str, str] = {"folder": folder.strip()}
            if isinstance(repo, str):
                item["repo"] = repo.strip()
            normalized.append(item)
        else:
            raise ValueError(
                f"{label} field 'packages' entries must be non-empty strings or {{'folder', 'repo'}} objects"
            )
    return normalized


def _validate_zone_config(raw: Any, label: str, *, default_scene: Optional[str] = None) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise TypeError(f"{label} must be a JSON object, got {type(raw).__name__}")
    bot = _require_string_field(raw, "bot", label)
    if not _BOT_SID_RE.fullmatch(bot):
        raise ValueError(f"{label} has invalid bot sid: {bot!r}")
    if default_scene is not None:
        scene = _optional_string_field(raw, "scene", default_scene, label)
    else:
        scene = _require_string_field(raw, "scene", label)
    role_raw = raw.get("role")
    if role_raw is None:
        role: Optional[str] = None
    elif isinstance(role_raw, str):
        role = role_raw.strip()
        if not role:
            raise ValueError(f"{label} field 'role' must not be empty when present")
    else:
        raise ValueError(f"{label} field 'role' must be a string or null")
    mode = _optional_string_field(raw, "mode", DEFAULT_ZONE_MODE, label)
    if mode not in VALID_ZONE_MODES:
        raise ValueError(f"{label} field 'mode' must be one of {VALID_ZONE_MODES}, got {mode!r}")
    return {
        "scene": scene,
        "bot": bot,
        "role": role,
        "mode": mode,
        "ownerSlot": _optional_string_field(raw, "ownerSlot", DEFAULT_OWNER_SLOT, label),
        "paths": _optional_paths_field(raw, label),
        "packages": _optional_packages_field(raw, label),
        "allowSubjobs": _optional_bool_field(raw, "allowSubjobs", False, label),
        "knowsCallerName": _optional_bool_field(raw, "knowsCallerName", True, label),
        "seesTerminalCommands": _optional_bool_field(raw, "seesTerminalCommands", True, label),
    }


def zone_config(robot_dir: Path) -> Dict[str, Any]:
    """Read a zone Robot's config.json (bot + optional scene/flags) and optional role.md."""
    config_path = robot_dir / ROBOT_CONFIG_FILENAME
    if not config_path.is_file():
        raise FileNotFoundError(f"Zone Robot is missing {config_path}")
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{config_path} must hold a JSON object")

    role_path = robot_dir / ROBOT_ROLE_FILENAME
    role: Optional[str] = None
    if role_path.is_file():
        role = role_path.read_text(encoding="utf-8").strip()
        if not role:
            raise ValueError(f"Zone Robot role file is empty: {role_path}")

    merged = dict(raw)
    merged["role"] = role
    default_scene = robot_dir.parent.name.lower()
    return _validate_zone_config(merged, str(config_path), default_scene=default_scene)


def read_zone_app_config(game_name: str) -> Dict[str, Any]:
    """Read config.json + optional role.md directly for a local zone app."""
    return zone_config(Path(zone_robot_dir(game_name)))


async def fetch_zone_config(robot: str, *, default_scene: Optional[str] = None) -> Dict[str, Any]:
    """Fetch and validate a zone Robot's config via its get_config tool."""
    raw = await silent_command(f"{robot}/get_config")
    return _validate_zone_config(raw, f"{robot}/get_config", default_scene=default_scene)


def zone_robot_term(game_name: str) -> str:
    """The anchored Robot folder term for a zone app ($<AppPath>/Robot unless config overrides it)."""
    robot_dir = Path(zone_robot_dir(game_name))
    config_path = robot_dir / ROBOT_CONFIG_FILENAME
    if not config_path.is_file():
        raise FileNotFoundError(f"Zone Robot is missing {config_path}")
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{config_path} must hold a JSON object")
    rel = robot_dir.relative_to(Path(_common.DYNAMIC_FUNCTIONS_HOME)).as_posix()
    robot = _optional_string_field(raw, "robot", f"${rel}", str(config_path))
    if robot[:1] not in ("%", "$", "~"):
        raise ValueError(f"{config_path} 'robot' must be an anchored folder term, got {robot!r}")
    return robot


async def zone_game_init(game_name: str, game_key: str) -> None:
    """Default init flow for any zone app with <App>/Robot/config.json."""
    from .runner import roster_exists, start_owned_stopped_game
    from .scene import _scenes_dir, _uses_implicit_zone_scene

    config = read_zone_app_config(game_name)
    if _uses_implicit_zone_scene(game_name):
        await atlantis.client_warning(
            f"Zone {game_name!r} has no Scenes directory ({_scenes_dir(game_name)}); "
            f"using implicit scene {config['scene']!r}."
        )
    if not roster_exists(game_name, game_key):
        await roster_create(
            game_name,
            game_key,
            config["scene"],
            bot_sid=config["bot"],
            role=config["role"] or "",
        )

    caller = atlantis.get_caller()
    if not caller:
        raise RuntimeError("No caller identity in this call context")
    await bind_caller_to_slot(game_name, game_key, config["ownerSlot"], display_name=caller)

    for folder_term in config["paths"]:
        await atlantis.client_command(f"/path push {folder_term}")

    await start_owned_stopped_game(game_name, game_key)
