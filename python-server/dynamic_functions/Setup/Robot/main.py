import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any, Optional, TypedDict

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
#   2. Each package entry listed in Setup/Robot/config.json "packages":
#      - string (e.g. "Media") for bundled packages
#      - {"folder": "MyPackage", "repo": "https://..."} for external git packages
#      External packages are cloned first via install_package(folder), then any
#      package with a <Folder>/Robot/main.py is checked via @$<Folder>/Robot/is_done
#      and delegated as an explicit subjob via start_subjob(robot="$<Folder>/Robot", ...).
# Placeholder background: builder.jpg in the project root
SETUP_BG_PATH = Path(__file__).absolute().parents[4] / "builder.jpg"
SETUP_CONFIG_PATH = Path(__file__).resolve().parent / "config.json"
LOCAL_PACKAGES_PATH = Path(__file__).resolve().parent / "packages.local.json"
DYNAMIC_FUNCTIONS_PATH = Path(__file__).absolute().parents[2]
_FOLDER_NAME_RE = re.compile(r"[A-Za-z0-9_-]+")


class PackageEntry(TypedDict):
    folder: str
    repo: Optional[str]


def _parse_package_entry(entry: object, config_path: Path) -> PackageEntry:
    if isinstance(entry, str):
        folder = entry.strip()
        repo: Optional[str] = None
    elif isinstance(entry, dict):
        raw_folder = entry.get("folder")
        raw_repo = entry.get("repo")
        if not isinstance(raw_folder, str) or not raw_folder.strip():
            raise ValueError(f"{config_path} package entry must have a non-empty string 'folder'")
        if raw_repo is not None and (not isinstance(raw_repo, str) or not raw_repo.strip()):
            raise ValueError(f"{config_path} package entry 'repo' must be a non-empty string when set")
        folder = raw_folder.strip()
        repo = raw_repo.strip() if isinstance(raw_repo, str) else None
    else:
        raise ValueError(
            f"{config_path} field 'packages' entries must be folder strings or "
            f"{{'folder', 'repo'}} objects, got {type(entry).__name__}"
        )

    if not _FOLDER_NAME_RE.fullmatch(folder):
        raise ValueError(f"{config_path} invalid package folder name: {folder!r}")
    return {"folder": folder, "repo": repo}


def _read_packages_file(path: Path) -> list[PackageEntry]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must hold a JSON object")
    packages = raw.get("packages", [])
    if not isinstance(packages, list):
        raise ValueError(f"{path} field 'packages' must be a list")
    return [_parse_package_entry(entry, path) for entry in packages]


def setup_packages(
    config_path: Optional[Path] = None,
    local_path: Optional[Path] = None,
) -> list[PackageEntry]:
    """Read the ordered list of packages from Setup/Robot/config.json plus optional packages.local.json."""
    resolved_config = SETUP_CONFIG_PATH if config_path is None else config_path
    resolved_local = LOCAL_PACKAGES_PATH if local_path is None else local_path
    if not resolved_config.is_file():
        raise FileNotFoundError(f"Setup config not found: {resolved_config}")
    entries = _read_packages_file(resolved_config)
    if resolved_local.is_file():
        seen = {pkg["folder"] for pkg in entries}
        for pkg in _read_packages_file(resolved_local):
            if pkg["folder"] in seen:
                raise ValueError(f"{resolved_local} duplicates package folder {pkg['folder']!r}")
            seen.add(pkg["folder"])
            entries.append(pkg)
    return entries


def _repo_slug(url: str) -> str:
    """Normalize https://github.com/Owner/repo(.git) and git@github.com:Owner/repo(.git)."""
    slug = url.strip().removesuffix("/").removesuffix(".git")
    slug = slug.split("github.com", 1)[-1].lstrip(":/")
    return slug.lower()


async def run_git(path: Optional[Path], *args: str) -> str:
    cmd = ["git", "-C", str(path), *args] if path is not None else ["git", *args]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate()
    if proc.returncode != 0:
        where = f" in {path}" if path is not None else ""
        raise RuntimeError(
            f"git {' '.join(args)} failed{where} (exit {proc.returncode}): {err.decode().strip()}"
        )
    return out.decode().strip()


async def package_checkout_status(folder: str, repo: Optional[str]) -> dict:
    """Check whether `dynamic_functions/<folder>` is present (and matches `repo` if external)."""
    path = DYNAMIC_FUNCTIONS_PATH / folder
    exists = path.is_dir()
    if not exists:
        if repo is None:
            return {
                "installed": False,
                "path": path,
                "problem": f"Bundled package folder {path} does not exist.",
            }
        return {"installed": False, "path": path, "problem": None}

    if repo is None:
        return {"installed": True, "path": path, "problem": None}

    if not (path / ".git").exists():
        return {
            "installed": False,
            "path": path,
            "problem": f"{path} exists but is not a git checkout of {repo}.",
        }

    remotes = await run_git(path, "remote", "-v")
    urls = sorted({line.split()[1] for line in remotes.splitlines() if len(line.split()) > 1})
    if not any(_repo_slug(url) == _repo_slug(repo) for url in urls):
        found = ", ".join(urls) or "no git remote"
        return {
            "installed": False,
            "path": path,
            "problem": f"{path} points to {found}, not {repo}.",
        }
    return {"installed": True, "path": path, "problem": None}


def has_setup_robot(folder: str) -> bool:
    """Whether `dynamic_functions/<folder>/Robot/main.py` exists to run package setup."""
    return (DYNAMIC_FUNCTIONS_PATH / folder / "Robot" / "main.py").is_file()


def _write_packages_file(path: Path, entries: list[PackageEntry]) -> None:
    serialized = [
        {"folder": pkg["folder"], "repo": pkg["repo"]} if pkg["repo"] is not None else pkg["folder"]
        for pkg in entries
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"packages": serialized}, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def merge_packages(
    packages: list[Any],
    *,
    config_path: Optional[Path] = None,
    local_path: Optional[Path] = None,
) -> dict[str, list[str]]:
    """Idempotently merge `packages` into `packages.local.json`.

    - Skips entries already registered in config.json or packages.local.json with the same repo.
    - Raises ValueError if a folder is already registered with a different repo.
    """
    if not isinstance(packages, list):
        raise ValueError(f"packages must be a list, got {type(packages).__name__}")
    resolved_config = SETUP_CONFIG_PATH if config_path is None else config_path
    resolved_local = LOCAL_PACKAGES_PATH if local_path is None else local_path
    if not resolved_config.is_file():
        raise FileNotFoundError(f"Setup config not found: {resolved_config}")

    base_entries = _read_packages_file(resolved_config)
    local_entries = _read_packages_file(resolved_local) if resolved_local.is_file() else []
    existing: dict[str, Optional[str]] = {}
    for pkg in base_entries + local_entries:
        existing[pkg["folder"]] = pkg["repo"]

    added: list[str] = []
    skipped: list[str] = []
    for raw_entry in packages:
        pkg = _parse_package_entry(raw_entry, resolved_local)
        folder = pkg["folder"]
        repo = pkg["repo"]
        if folder in existing:
            existing_repo = existing[folder]
            same_repo = (
                existing_repo == repo
                or (
                    existing_repo is not None
                    and repo is not None
                    and _repo_slug(existing_repo) == _repo_slug(repo)
                )
            )
            if not same_repo:
                raise ValueError(
                    f"Package {folder!r} is already registered with repo {existing_repo!r}, "
                    f"cannot replace with {repo!r}"
                )
            skipped.append(folder)
            continue
        existing[folder] = repo
        local_entries.append(pkg)
        added.append(folder)

    if added:
        _write_packages_file(resolved_local, local_entries)

    return {
        "added": added,
        "skipped": skipped,
        "packages": [pkg["folder"] for pkg in base_entries + local_entries],
    }


@visible
async def add_packages(packages: list[Any]):
    """
    Register one or more packages with Setup (idempotent merge into packages.local.json).
    Each entry may be a folder name string or {"folder": "<Name>", "repo": "<git-url>"}.
    """
    logger.info("Executing Setup add_packages...")
    return merge_packages(packages)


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
    package listed in Setup/Robot/config.json ("packages") in order.
    Chat runs this before every bot round; it only reads.
    """
    logger.info("Executing Setup get_status...")
    if command_prefix not in ("", "/"):
        raise ValueError(f"command_prefix must be '' or '/', got {command_prefix!r}")

    steps = await check_steps()
    current = next((number for number, step in enumerate(steps, 1) if not step["done"]), None)
    packages = setup_packages()
    package_names = [pkg["folder"] for pkg in packages]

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
        if package_names:
            lines += ["", f"Packages queued after housekeeping: {', '.join(package_names)}."]
        lines += [
            "",
            "Work on one Next at a time. Finish housekeeping before starting package setup.",
        ]
        return "\n".join(lines)

    lines.append("Housekeeping steps are done.")

    if not packages:
        lines += [
            "",
            (
                "All setup steps are done. Tell the user their server is ready, explain that "
                "you are the installer and package manager so they can come back to Setup anytime "
                "to install, inspect, or update packages, and send them over to Demo to meet "
                "Taffy for a tour."
            ),
        ]
        return "\n".join(lines)

    statuses = []
    for pkg in packages:
        folder = pkg["folder"]
        repo = pkg["repo"]
        checkout = await package_checkout_status(folder, repo)
        if not checkout["installed"]:
            statuses.append({
                "folder": folder,
                "repo": repo,
                "done": False,
                "action": "problem" if checkout["problem"] else "install",
                "problem": checkout["problem"],
                "path": checkout["path"],
            })
        elif has_setup_robot(folder):
            done = await _robot_is_done(f"${folder}/Robot")
            statuses.append({
                "folder": folder,
                "repo": repo,
                "done": done,
                "action": None if done else "subjob",
                "problem": None,
                "path": checkout["path"],
            })
        else:
            statuses.append({
                "folder": folder,
                "repo": repo,
                "done": True,
                "action": None,
                "problem": None,
                "path": checkout["path"],
            })

    active_index = next((idx for idx, st in enumerate(statuses) if not st["done"]), None)

    lines += ["", f"Packages to set up ({len(packages)}):"]
    for idx, st in enumerate(statuses, 1):
        if st["done"]:
            label = "done"
        elif idx - 1 == active_index:
            label = "NEXT"
        else:
            label = "queued"
        lines.append(f"{idx}. [{label}] {st['folder']}")

    if active_index is not None:
        active = statuses[active_index]
        active_folder = active["folder"]
        if active["action"] == "problem":
            lines += [
                "",
                (
                    f"Next (package {active_folder}): {active['problem']} "
                    f"Do not overwrite that folder; tell the user what you found and escalate."
                ),
            ]
        elif active["action"] == "install":
            lines += [
                "",
                (
                    f"Next (package {active_folder}): {active['path']} is not installed yet. "
                    f"Call install_package(folder={active_folder!r}) to clone {active['repo']} into it."
                ),
                f"Work on one Next at a time. Finish {active_folder} before moving on.",
            ]
        else:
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
        (
            f"All setup steps are done. Tell the user their server and packages "
            f"({', '.join(package_names)}) are ready, explain that you are the installer and "
            f"package manager so they can come back to Setup anytime to install, inspect, or "
            f"update packages, and send them over to Demo to meet Taffy for a tour."
        ),
    ]
    return "\n".join(lines)


async def _robot_is_done(robot: str) -> bool:
    done = await atlantis.client_command(f"@{robot}/is_done")
    if not isinstance(done, bool):
        raise TypeError(f"@{robot}/is_done returned {type(done).__name__}, expected a bool")
    return done
