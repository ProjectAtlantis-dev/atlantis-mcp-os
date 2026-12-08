import logging

import atlantis

logger = logging.getLogger("dynamic_function")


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
#   1. Base MCP server (connect the remote)
#   2. Media (bundled with this server, via Media/Robot)


async def _check_remote() -> dict:
    return {"state": "this remote is running.", "fix": None}


SETUP_STEPS = [
    # (name, steps that must be done first, check)
    ("connect the remote", (), _check_remote),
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
