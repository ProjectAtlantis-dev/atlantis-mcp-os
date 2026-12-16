from datetime import datetime, timezone
import json
import logging
from pathlib import Path

import atlantis

logger = logging.getLogger("dynamic_function")

# Per-game setup check state lives next to Chat's game record (gitignored).
SETUP_DATA_PATH = Path(__file__).resolve().parents[1] / "Chat" / "Setup" / "Data"
DIALOG_CHECK_FILE = "dialog_check.json"


@visible
@index
async def index():
    """
    Folder for Setup
    """
    logger.info("Executing placeholder function: index...")

    await atlantis.client_log("index running")

    # Replace this return statement with your function's result
    return "Placeholder function 'index' executed successfully."


# Setup drives onboarding in order:
#   1. Internal housekeeping (connect the remote, verify dialog UX)
#   2. Installed package folders discovered via <App>/Robot/setup.json


def dialog_check_path() -> Path:
    """Path to this Setup game's dialog UX verification record."""
    game_uuid = atlantis.get_game_uuid()
    if not game_uuid:
        raise RuntimeError("No game_uuid; Setup checks must run from a Setup chat")
    return SETUP_DATA_PATH / "games" / game_uuid / DIALOG_CHECK_FILE


def read_dialog_check() -> dict:
    path = dialog_check_path()
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} must hold a JSON object")
    return data


def record_dialog_check() -> dict:
    path = dialog_check_path()
    data = {"verifiedAt": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return data


async def _check_remote() -> dict:
    return {"state": "this remote is running.", "fix": None}


async def _check_dialog_ux() -> dict:
    info = read_dialog_check()
    verified_at = info.get("verifiedAt")
    if verified_at:
        return {"state": f"dialog UX worked on {verified_at}.", "fix": None}
    return {
        "state": "dialog UX has not been tested in this session yet.",
        "fix": (
            "call test_dialog_ux right away; it pops up a 'Can you see this?' "
            "Yes/No dialog so we know input dialogs will work for later setup prompts."
        ),
    }


SETUP_STEPS = [
    # (name, steps that must be done first, check)
    ("connect the remote", (), _check_remote),
    ("test dialog UX", (1,), _check_dialog_ux),
]


async def check_steps() -> list[dict]:
    """One {name, done, state, fix, waitsOn} per base SETUP_STEPS entry, in order."""
    steps: list[dict] = []
    for name, needs, check in SETUP_STEPS:
        waits_on = next((number for number in needs if not steps[number - 1]["done"]), None)
        if waits_on is not None:
            steps.append({"name": name, "done": False, "waitsOn": waits_on, "fix": None,
                          "state": f"needs step {waits_on} ({SETUP_STEPS[waits_on - 1][0]}) first."})
            continue
        result = await check()
        steps.append({"name": name, "done": result["fix"] is None, "waitsOn": None, **result})
    return steps
