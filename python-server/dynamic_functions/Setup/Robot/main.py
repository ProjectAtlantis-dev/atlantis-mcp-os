import logging
from pathlib import Path

import atlantis

from dynamic_functions.Media.Robot.main import is_done as media_done
from dynamic_functions.Setup.main import check_steps

logger = logging.getLogger("dynamic_function")

# Robot/ holds the hooks and status that Chat drives for the app folder it sits
# in. That app folder's name is the Chat game name. Chat itself keeps who the
# bot has met in each game and tells it how the user types (see Chat/turn.py,
# _robot_status).
#
# Setup walks onboarding in order:
#   1. Base MCP server (Setup's own steps)
#   2. Media (bundled with this server, via Media/Robot)
# Placeholder background: builder.jpg in the project root
SETUP_BG_PATH = Path(__file__).absolute().parents[4] / "builder.jpg"


@visible
@index
async def index():
    """Robot info for Astrid"""
    return "Setup robot"


@visible
@enter
async def on_enter():
    """
    Runs when entering chat
    """
    from dynamic_functions.Chat.zone import zone_enter
    return await zone_enter(SETUP_BG_PATH)


@visible
@exit
async def on_exit():
    """
    Runs when leaving chat
    """
    from dynamic_functions.Chat.zone import zone_exit
    return await zone_exit()


@visible
async def get_status(command_prefix: str, current_folder: str):
    """
    Setup status for the current user: base server, then Media. Chat runs this
    before every bot round, passing the prefix a Multix command takes where they
    type and the folder they are in. It only reads; Chat tells the bot who the
    user is and how they type.
    """
    logger.info("Executing Setup get_status...")
    if command_prefix not in ("", "/"):
        raise ValueError(f"command_prefix must be '' or '/', got {command_prefix!r}")

    steps = await check_steps()
    current = next((number for number, step in enumerate(steps, 1) if not step["done"]), None)
    lines = [
        "Setup gets this machine ready in order: base server, then Media.",
        f"Base server has {len(steps)} step{'s' if len(steps) != 1 else ''}:",
    ]
    for number, step in enumerate(steps, 1):
        if step["done"]:
            label = "done"
        elif number == current:
            label = "NEXT"
        elif step["waitsOn"]:
            label = f"waiting on step {step['waitsOn']}"
        else:
            label = "to do"
        lines.append(f"{number}. [{label}] {step['name']}: {step['state']}")
    if current is None:
        lines.append("Base server steps are done.")
    else:
        lines.append(f"Next (base step {current}): {steps[current - 1]['fix']}")

    # Media ships with this server and follows the base server steps.
    media_status = await _robot_status("$Media/Robot", command_prefix, current_folder)
    lines += ["", "## Media", media_status]

    media_ready = current is None and await media_done()
    if media_ready:
        lines += [
            "",
            "All setup steps are done. Tell the user their server and Media are ready to use.",
        ]
    else:
        lines += [
            "",
            "Work on one Next at a time. Finish the base server and Media completely.",
        ]
    return "\n".join(lines)


@visible
async def tool_folders() -> list[str]:
    """
    The package tool folders Chat loads into each of Astrid's rounds next to
    Setup's own tools.
    """
    return ["$Media/Robot/Tools"]


async def _robot_status(robot: str, command_prefix: str, current_folder: str) -> str:
    status = await atlantis.client_command(
        f"@{robot}/get_status",
        {"command_prefix": command_prefix, "current_folder": current_folder},
    )
    if not isinstance(status, str):
        raise TypeError(f"@{robot}/get_status returned {type(status).__name__}, expected a string")
    return status
