import json
import logging
from pathlib import Path

import atlantis

from dynamic_functions.Setup.main import check_steps

logger = logging.getLogger("dynamic_function")

# Robot/ holds the hooks and status that Chat drives for the app folder it sits
# in. That app folder's name is the Chat game name. Chat itself keeps who the
# bot has met in each game and tells it how the user types (see Chat/turn.py,
# _robot_status).
#
# Setup is the server's Package Manager. It walks onboarding in order:
#   1. Internal housekeeping (Setup/main.py: remote connection, dialog UX)
#   2. Each app folder listed in Setup/Robot/config.json "packages" (e.g. ["Media"])
#      checked via @$<Folder>/Robot/is_done and delegated as an explicit subjob
#      via start_subjob(robot="$<Folder>/Robot", handoff=...).
# Placeholder background: builder.jpg in the project root
SETUP_BG_PATH = Path(__file__).absolute().parents[4] / "builder.jpg"
SETUP_CONFIG_PATH = Path(__file__).resolve().parent / "config.json"
DYNAMIC_FUNCTIONS_PATH = Path(__file__).absolute().parents[2]


def setup_packages(config_path: Path = SETUP_CONFIG_PATH) -> list[str]:
    """Read the ordered list of package folders from Setup/Robot/config.json."""
    if not config_path.is_file():
        raise FileNotFoundError(f"Setup config not found: {config_path}")
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{config_path} must hold a JSON object")
    packages = raw.get("packages", [])
    if not isinstance(packages, list) or not all(isinstance(p, str) and p.strip() for p in packages):
        raise ValueError(f"{config_path} field 'packages' must be a list of non-empty folder names")
    return [p.strip() for p in packages]


@visible
@index
async def index():
    """Robot info for Setup package manager"""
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
    Setup status for the current user: internal housekeeping first, then each
    package folder listed in Setup/Robot/config.json ("packages") in order.
    Chat runs this before every bot round; it only reads.
    """
    logger.info("Executing Setup get_status...")
    if command_prefix not in ("", "/"):
        raise ValueError(f"command_prefix must be '' or '/', got {command_prefix!r}")

    steps = await check_steps()
    current = next((number for number, step in enumerate(steps, 1) if not step["done"]), None)
    packages = setup_packages()

    lines = [
        "Setup manages this machine's onboarding in order: housekeeping first, then each package folder.",
        f"Housekeeping has {len(steps)} step{'s' if len(steps) != 1 else ''}:",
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

    if current is not None:
        lines.append(f"Next (housekeeping step {current}): {steps[current - 1]['fix']}")
        if packages:
            lines += ["", f"Packages queued after housekeeping: {', '.join(packages)}."]
        lines += [
            "",
            "Work on one Next at a time. Finish housekeeping before starting package setup.",
        ]
        return "\n".join(lines)

    lines.append("Housekeeping steps are done.")

    if not packages:
        lines += [
            "",
            "All setup steps are done. Tell the user their server is ready to use.",
        ]
        return "\n".join(lines)

    done_flags = [await _robot_is_done(f"${folder}/Robot") for folder in packages]
    active_index = next((idx for idx, done in enumerate(done_flags) if not done), None)

    lines += ["", f"Packages to set up ({len(packages)}):"]
    for idx, (folder, done) in enumerate(zip(packages, done_flags), 1):
        if done:
            label = "done"
        elif idx - 1 == active_index:
            label = "NEXT"
        else:
            label = "queued"
        lines.append(f"{idx}. [{label}] {folder}")

    if active_index is not None:
        active_folder = packages[active_index]
        active_robot = f"${active_folder}/Robot"
        lines += [
            "",
            (
                f"Next (package {active_folder}): call start_subjob("
                f"robot={active_robot!r}, "
                f"handoff='Setup housekeeping is complete; now setting up {active_folder}.') "
                f"to switch into {active_folder}'s Robot context and install it."
            ),
            f"Work on one Next at a time. Finish {active_folder} before moving on.",
        ]
        return "\n".join(lines)

    lines += [
        "",
        f"All setup steps are done. Tell the user their server and packages ({', '.join(packages)}) are ready to use.",
    ]
    return "\n".join(lines)


async def _robot_is_done(robot: str) -> bool:
    done = await atlantis.client_command(f"@{robot}/is_done")
    if not isinstance(done, bool):
        raise TypeError(f"@{robot}/is_done returned {type(done).__name__}, expected a bool")
    return done
