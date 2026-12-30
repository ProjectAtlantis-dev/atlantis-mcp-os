"""Base Setup tools Astrid runs before and during package installation."""

import asyncio
import logging
import sys
from pathlib import Path

from dynamic_functions.Home.modal import ModalDismissed, ModalGoBack, modal_confirm
from dynamic_functions.Setup.main import record_dialog_check
from dynamic_functions.Setup.Robot.main import (
    DYNAMIC_FUNCTIONS_PATH,
    package_checkout_status,
    run_git,
    setup_packages,
)

logger = logging.getLogger("dynamic_function")


@visible
async def test_dialog_ux():
    """
    Pop up a 'Can you see this?' Yes/No dialog to verify browser modal dialogs
    are working before later setup steps need input dialogs (such as API keys).
    """
    logger.info("Executing test_dialog_ux...")

    try:
        confirmed = await modal_confirm(
            "Can you see this?",
            title="Dialog Check",
            heading="Dialog Check",
            ok_label="Yes",
            cancel_label="No",
        )
    except ModalGoBack:
        return (
            "The user clicked No on the 'Can you see this?' dialog. "
            "Dialog UX is not verified yet; check what went wrong or offer to try again."
        )
    except ModalDismissed:
        return (
            "The user closed the 'Can you see this?' dialog without answering Yes or No. "
            "Dialog UX is not verified yet; ask if they saw it and offer to try again."
        )

    if not confirmed:
        return (
            "The user answered No on the 'Can you see this?' dialog. "
            "Dialog UX is not verified yet; check what went wrong or offer to try again."
        )

    record_dialog_check()
    return "The user clicked Yes — dialog UX is working."


@visible
async def install_package(folder: str):
    """
    Clone a configured external package repository into dynamic_functions/<folder>
    and install its requirements.txt into the server Python environment if present.
    """
    logger.info("Executing install_package(%r)...", folder)
    folder_name = str(folder or "").strip()
    pkg = next((p for p in setup_packages() if p["folder"] == folder_name), None)
    if pkg is None:
        raise ValueError(f"Package {folder!r} is not listed in Setup/Robot/config.json")
    repo = pkg["repo"]
    if not repo:
        raise ValueError(f"Package {folder_name!r} is a bundled package and has no git repo to clone")

    target: Path = DYNAMIC_FUNCTIONS_PATH / folder_name
    if target.exists():
        status = await package_checkout_status(folder_name, repo)
        if status["installed"]:
            rev = await run_git(target, "rev-parse", "--short", "HEAD")
            return f"Package {folder_name} ({rev}) is already installed at {target}."
        raise RuntimeError(status["problem"] or f"{target} already exists")

    await run_git(None, "clone", repo, str(target))
    rev = await run_git(target, "rev-parse", "--short", "HEAD")

    requirements = target / "requirements.txt"
    deps_note = ""
    if requirements.is_file():
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "pip", "install", "-r", str(requirements),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _out, err = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(
                f"pip install -r {requirements} failed (exit {proc.returncode}): {err.decode().strip()}"
            )
        deps_note = " and installed requirements.txt"

    return f"Installed {folder_name} ({rev}) from {repo} into {target}{deps_note}."
