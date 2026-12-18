"""Explicit per-bot subjob stack for delegating into another app's Robot folder.

A bot working in a zone (e.g. Astrid in Setup) can explicitly push another
app's Robot folder (e.g. $Media/Robot) onto its subjob stack via
`start_subjob(robot, handoff)` and pop back via `finish_subjob(summary)`.

While a subjob is active:
- Chat runs the subjob's Robot (`role.md`, `get_status`, `Tools/`,
  `allowed_tools`, `record_turn`) with the bot's pure persona (without the
  parent zone's role bleeding in).
- The bot's transcript is compartmentalized to events after `sinceEventId`,
  prefixed with the handoff note.
- When `finish_subjob` pops back to the parent, the raw subjob turns are
  omitted from the parent's transcript and replaced with the compact `summary`.

No auto-push or auto-pop magic: transitions happen only on explicit tool calls
and are logged so testers can follow every step.
"""

import logging
import os
import posixpath
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import atlantis

from .bot import _BOT_SID_RE
from .common import DYNAMIC_FUNCTIONS_HOME, _read_json, _write_json, silently
from .game import require_membership

logger = logging.getLogger("dynamic_function")

_SUBJOBS_DIRNAME = "subjobs"
_ROBOT_DIRNAME = "Robot"
_ROBOT_ROLE_FILENAME = "role.md"
_ROBOT_CONFIG_FILENAME = "config.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _normalize_bot_sid(bot_sid: str) -> str:
    bot_sid = str(bot_sid or "").strip()
    if not bot_sid or not _BOT_SID_RE.fullmatch(bot_sid):
        raise ValueError(f"Invalid bot sid: {bot_sid!r}")
    return bot_sid


def validate_robot_term(robot: str) -> str:
    """Validate an anchored Robot folder term such as '$Media/Robot'."""
    value = str(robot or "").strip()
    if not value or value[:1] not in ("$", "%", "~"):
        raise ValueError(f"Subjob robot must be an anchored folder term (e.g. '$Media/Robot'), got {robot!r}")
    body = value[1:].strip("/")
    parts = [p for p in body.split("/") if p]
    if len(parts) < 2 or parts[-1] != _ROBOT_DIRNAME:
        raise ValueError(f"Subjob robot must point to an app's Robot folder (e.g. '$Media/Robot'), got {robot!r}")
    if any(p in (".", "..") for p in parts):
        raise ValueError(f"Subjob robot path must not contain relative segments: {robot!r}")
    return f"{value[:1]}{'/'.join(parts)}"


def local_robot_dir(robot: str) -> Optional[Path]:
    """Resolve a local '$<App>/Robot' term to its filesystem directory, or None for remote terms."""
    normalized = validate_robot_term(robot)
    if not normalized.startswith("$"):
        return None
    rel = normalized[1:]
    base = Path(DYNAMIC_FUNCTIONS_HOME).resolve()
    target = (base / rel).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise ValueError(f"Subjob robot escapes dynamic_functions: {robot!r}") from exc
    return target


def robot_role_text(robot: str) -> str:
    """Read optional role.md from a local Robot folder. Raises if the Robot dir does not exist."""
    robot_dir = local_robot_dir(robot)
    if robot_dir is None:
        return ""
    if not robot_dir.is_dir():
        raise FileNotFoundError(f"Subjob Robot directory not found: {robot_dir}")
    role_path = robot_dir / _ROBOT_ROLE_FILENAME
    if not role_path.is_file():
        return ""
    text = role_path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"Subjob Robot role file is empty: {role_path}")
    return text


def robot_allows_subjobs(robot: Optional[str]) -> bool:
    """Whether a Robot's config.json opts into launching subjobs ('packages' or 'allowSubjobs')."""
    if not robot:
        return False
    robot_dir = local_robot_dir(robot)
    if robot_dir is None:
        return False
    config_path = robot_dir / _ROBOT_CONFIG_FILENAME
    if not config_path.is_file():
        return False
    raw = _read_json(str(config_path), None)
    if not isinstance(raw, dict):
        raise ValueError(f"{config_path} must hold a JSON object")
    if raw.get("allowSubjobs") is True:
        return True
    packages = raw.get("packages")
    return isinstance(packages, list) and len(packages) > 0


def _subjob_state_path(game_name: str, game_key: str, bot_sid: str) -> str:
    bot_sid = _normalize_bot_sid(bot_sid)
    return os.path.join(
        require_membership(game_name, game_key),
        _SUBJOBS_DIRNAME,
        f"{bot_sid}.json",
    )


def load_subjob_state(game_name: str, game_key: str, bot_sid: str) -> Dict[str, Any]:
    """Load a bot's persisted subjob stack and completed subjob summaries."""
    path = _subjob_state_path(game_name, game_key, bot_sid)
    raw = _read_json(path, None)
    if raw is None:
        return {"stack": [], "rootCompleted": []}
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must hold a JSON object")
    stack = raw.get("stack", [])
    root_completed = raw.get("rootCompleted", [])
    if not isinstance(stack, list) or not isinstance(root_completed, list):
        raise ValueError(f"{path} must contain 'stack' and 'rootCompleted' lists")
    return {"stack": stack, "rootCompleted": root_completed}


def save_subjob_state(game_name: str, game_key: str, bot_sid: str, state: Dict[str, Any]) -> None:
    _write_json(_subjob_state_path(game_name, game_key, bot_sid), state)


def active_subjob(game_name: str, game_key: str, bot_sid: str) -> Optional[Dict[str, Any]]:
    """The top active subjob frame for this bot, or None when in the base zone."""
    stack = load_subjob_state(game_name, game_key, bot_sid)["stack"]
    return stack[-1] if stack else None


def active_completed_subjobs(game_name: str, game_key: str, bot_sid: str) -> List[Dict[str, Any]]:
    """Completed child subjobs belonging to the bot's currently active frame (or base zone)."""
    state = load_subjob_state(game_name, game_key, bot_sid)
    if state["stack"]:
        completed = state["stack"][-1].get("completed", [])
        if not isinstance(completed, list):
            raise ValueError("Subjob frame 'completed' must be a list")
        return completed
    return state["rootCompleted"]


def push_subjob(
    game_name: str,
    game_key: str,
    bot_sid: str,
    *,
    robot: str,
    handoff: str,
    since_event_id: Optional[str],
) -> Dict[str, Any]:
    """Push a new subjob frame onto this bot's stack."""
    normalized_robot = validate_robot_term(robot)
    robot_dir = local_robot_dir(normalized_robot)
    if robot_dir is not None and not robot_dir.is_dir():
        raise FileNotFoundError(f"Subjob Robot directory not found: {robot_dir}")
    handoff_text = str(handoff or "").strip()
    if not handoff_text:
        raise ValueError("start_subjob requires a non-empty 'handoff' summary")

    state = load_subjob_state(game_name, game_key, bot_sid)
    if state["stack"] and state["stack"][-1]["robot"] == normalized_robot:
        raise RuntimeError(f"Subjob {normalized_robot!r} is already active")

    frame: Dict[str, Any] = {
        "robot": normalized_robot,
        "sinceEventId": since_event_id,
        "handoff": handoff_text,
        "startedAt": _now_iso(),
        "completed": [],
    }
    state["stack"].append(frame)
    save_subjob_state(game_name, game_key, bot_sid, state)
    return frame


def pop_subjob(
    game_name: str,
    game_key: str,
    bot_sid: str,
    *,
    summary: str,
    until_event_id: Optional[str],
) -> Dict[str, Any]:
    """Pop the active subjob frame and record its completion summary on the parent."""
    summary_text = str(summary or "").strip()
    if not summary_text:
        raise ValueError("finish_subjob requires a non-empty 'summary'")

    state = load_subjob_state(game_name, game_key, bot_sid)
    if not state["stack"]:
        raise RuntimeError(f"Bot {bot_sid!r} has no active subjob to finish")

    frame = state["stack"].pop()
    completed_record: Dict[str, Any] = {
        "robot": frame["robot"],
        "sinceEventId": frame.get("sinceEventId"),
        "untilEventId": until_event_id,
        "summary": summary_text,
        "finishedAt": _now_iso(),
    }
    if state["stack"]:
        state["stack"][-1].setdefault("completed", []).append(completed_record)
    else:
        state["rootCompleted"].append(completed_record)
    save_subjob_state(game_name, game_key, bot_sid, state)
    return completed_record


def filter_transcript_for_subjob(
    transcript: List[Dict[str, Any]],
    *,
    frame: Optional[Dict[str, Any]],
    completed: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Slice raw transcript messages (with `_event_id`) for the active frame.

    - Inside a subjob (`frame` is set): keeps only messages strictly after
      `frame['sinceEventId']`.
    - In any frame with `completed` child subjobs: drops messages that occurred
      within each completed child's `(sinceEventId, untilEventId]` window so
      the parent sees the compact completion summary instead of raw chatter.
    """
    messages = list(transcript)
    if frame is not None:
        since_id = frame.get("sinceEventId")
        if since_id is not None:
            ids = [m.get("_event_id") for m in messages]
            if since_id in ids:
                messages = messages[ids.index(since_id) + 1:]

    if not completed or not messages:
        return messages

    ids = [m.get("_event_id") for m in messages]
    drop_indices: set[int] = set()
    for done in completed:
        until_id = done.get("untilEventId")
        if until_id is None or until_id not in ids:
            continue
        end_idx = ids.index(until_id)
        since_id = done.get("sinceEventId")
        if since_id is None:
            start_idx = 0
        elif since_id in ids:
            start_idx = ids.index(since_id) + 1
        else:
            start_idx = 0
        for idx in range(start_idx, end_idx + 1):
            drop_indices.add(idx)

    if not drop_indices:
        return messages
    return [m for idx, m in enumerate(messages) if idx not in drop_indices]


def subjob_handoff_user_message(frame: Dict[str, Any]) -> Dict[str, str]:
    """Leading user message carrying the handoff into a subjob's clean context."""
    return {
        "role": "user",
        "content": f"[Subjob started: {frame['robot']}] {frame['handoff']}",
    }


def completed_subjobs_system_message(completed: List[Dict[str, Any]]) -> Optional[Dict[str, str]]:
    """Compact system summary of child subjobs completed under the active frame."""
    if not completed:
        return None
    lines = ["Completed subjobs in this session:"]
    for item in completed:
        lines.append(f"- {item['robot']}: {item['summary']}")
    return {"role": "system", "content": "\n".join(lines)}


def subjob_tool_specs(*, allow_start: bool, allow_finish: bool) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """OpenAI tool schemas and lookup entries for start_subjob / finish_subjob."""
    tools: List[Dict[str, Any]] = []
    lookup: Dict[str, Dict[str, Any]] = {}

    if allow_start:
        tools.append({
            "type": "function",
            "function": {
                "name": "start_subjob",
                "description": (
                    "Clock into another app's Robot folder as a compartmentalized subjob "
                    "(e.g. robot='$Media/Robot'). Your context switches to that Robot's role, "
                    "status, and tools, starting fresh from the handoff summary."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "robot": {
                            "type": "string",
                            "description": "Anchored Robot folder term, e.g. '$Media/Robot'.",
                        },
                        "handoff": {
                            "type": "string",
                            "description": (
                                "Short summary of what was completed before starting this subjob "
                                "(e.g. 'Setup housekeeping is complete; now installing Media.')."
                            ),
                        },
                    },
                    "required": ["robot", "handoff"],
                },
            },
        })
        lookup["start_subjob"] = {
            "searchTerm": "$Chat/start_subjob",
            "functionName": "start_subjob",
        }

    if allow_finish:
        tools.append({
            "type": "function",
            "function": {
                "name": "finish_subjob",
                "description": (
                    "Finish the current subjob and return to the parent job with a concise "
                    "summary of what was accomplished."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "summary": {
                            "type": "string",
                            "description": "Concise summary of the completed subjob for the parent job.",
                        },
                    },
                    "required": ["summary"],
                },
            },
        })
        lookup["finish_subjob"] = {
            "searchTerm": "$Chat/finish_subjob",
            "functionName": "finish_subjob",
        }

    return tools, lookup


@visible
async def start_subjob(
    robot: str,
    handoff: str,
    game_name: str,
    game_key: str,
    bot_sid: str,
    current_event_id: Optional[str] = None,
) -> str:
    """Push another app's Robot folder onto this bot's active subjob stack."""
    frame = push_subjob(
        game_name,
        game_key,
        bot_sid,
        robot=robot,
        handoff=handoff,
        since_event_id=current_event_id,
    )
    msg = f"Started subjob {frame['robot']} for {bot_sid} (handoff: {frame['handoff']})"
    logger.info(msg)
    await silently(atlantis.client_log(msg))
    return (
        f"Entered subjob {frame['robot']}. Your next round runs with {frame['robot']}'s "
        f"role, status, and tools."
    )


@visible
async def finish_subjob(
    summary: str,
    game_name: str,
    game_key: str,
    bot_sid: str,
    current_event_id: Optional[str] = None,
) -> str:
    """Pop the active subjob frame and return to the parent job."""
    completed = pop_subjob(
        game_name,
        game_key,
        bot_sid,
        summary=summary,
        until_event_id=current_event_id,
    )
    msg = f"Finished subjob {completed['robot']} for {bot_sid} (summary: {completed['summary']})"
    logger.info(msg)
    await silently(atlantis.client_log(msg))
    return f"Finished subjob {completed['robot']}. Returning to parent job."


@public
async def subjob_status(game_name: str, game_key: str, bot_sid: str) -> Dict[str, Any]:
    """Inspect a bot's current subjob stack and completed subjobs."""
    state = load_subjob_state(game_name, game_key, bot_sid)
    await atlantis.client_data(f"{bot_sid} subjobs", state)
    return state
