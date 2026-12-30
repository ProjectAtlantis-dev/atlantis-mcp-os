"""Base Setup tools Astrid runs before and during package installation."""

import asyncio
import hashlib
import logging
import sys
from pathlib import Path

from dynamic_functions.Home.modal import ModalDismissed, ModalGoBack, modal_confirm
from dynamic_functions.Setup.main import record_dialog_check
from dynamic_functions.Setup.Robot.main import (
    DYNAMIC_FUNCTIONS_PATH,
    has_setup_robot,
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
        await _install_requirements(requirements)
        deps_note = " and installed requirements.txt"

    return f"Installed {folder_name} ({rev}) from {repo} into {target}{deps_note}."


def _file_sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def _install_requirements(requirements: Path) -> None:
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


@visible
async def list_packages(check_remote: bool = False):
    """
    Inspect all registered Setup packages (bundled and external): install state,
    git branch/revision, dirty status, and (when check_remote=True) ahead/behind
    counts against upstream.
    """
    logger.info("Executing list_packages(check_remote=%r)...", check_remote)
    results = []
    for pkg in setup_packages():
        folder = pkg["folder"]
        repo = pkg["repo"]
        checkout = await package_checkout_status(folder, repo)
        path: Path = checkout["path"]
        entry: dict = {
            "folder": folder,
            "repo": repo,
            "bundled": repo is None,
            "installed": checkout["installed"],
            "hasRobot": checkout["installed"] and has_setup_robot(folder),
            "problem": checkout["problem"],
        }
        if checkout["installed"] and repo is not None:
            entry["branch"] = await run_git(path, "rev-parse", "--abbrev-ref", "HEAD")
            entry["revision"] = await run_git(path, "rev-parse", "--short", "HEAD")
            entry["dirty"] = bool(await run_git(path, "status", "--porcelain"))
            if check_remote:
                await run_git(path, "fetch", "origin")
                counts = await run_git(path, "rev-list", "--left-right", "--count", "HEAD...@{u}")
                ahead_str, behind_str = counts.split()
                entry["ahead"] = int(ahead_str)
                entry["behind"] = int(behind_str)
        results.append(entry)
    return results


@visible
async def update_package(folder: str):
    """
    Fast-forward update an installed external package from its git remote.
    Refuses if the package has uncommitted local changes or has diverged, and
    re-installs requirements.txt if it changed.
    """
    logger.info("Executing update_package(%r)...", folder)
    folder_name = str(folder or "").strip()
    pkg = next((p for p in setup_packages() if p["folder"] == folder_name), None)
    if pkg is None:
        raise ValueError(f"Package {folder!r} is not listed in Setup")
    repo = pkg["repo"]
    if not repo:
        raise ValueError(f"Package {folder_name!r} is a bundled package; update the base repository instead")

    checkout = await package_checkout_status(folder_name, repo)
    if not checkout["installed"]:
        raise RuntimeError(checkout["problem"] or f"Package {folder_name!r} is not installed yet")

    target: Path = checkout["path"]
    dirty = await run_git(target, "status", "--porcelain")
    if dirty:
        raise RuntimeError(f"Package {folder_name!r} at {target} has uncommitted changes; refusing to update")

    before = await run_git(target, "rev-parse", "--short", "HEAD")
    requirements = target / "requirements.txt"
    before_req = _file_sha256(requirements)

    await run_git(target, "pull", "--ff-only")
    after = await run_git(target, "rev-parse", "--short", "HEAD")

    if before == after:
        return f"Package {folder_name} is already up to date ({after})."

    deps_note = ""
    after_req = _file_sha256(requirements)
    if after_req is not None and after_req != before_req:
        await _install_requirements(requirements)
        deps_note = " and updated requirements.txt"

    return f"Updated {folder_name} ({before} -> {after}){deps_note}."
