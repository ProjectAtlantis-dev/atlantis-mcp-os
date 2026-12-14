"""Setting Media up on this machine: image descriptions from a local vision
model, and image search through TypeSafe. The checks these act on live in
Media/Robot/main.py, whose status runs every round, so none of these needs a
status call after."""

import asyncio
import json
import logging
import os
import shutil
import signal
import subprocess
import urllib.error
import urllib.request

import atlantis
from dotenv import set_key

from dynamic_functions.Chat.jev import JEV_ENV_PATH, typesafe_key
from dynamic_functions.Home.modal import ModalDismissed, modal_string
from dynamic_functions.Media.Robot.main import (
    CAPTION_SETTINGS,
    CHECKS_PATH,
    HTTP_TIMEOUT_SECONDS,
    LLAMA_CPP_PATH,
    LLAMA_CPP_REPO,
    LLAMA_SERVER_PATH,
    MEDIA_ENV_PATH,
    RUN_VISION_LOG_PATH,
    RUN_VISION_PATH,
    TYPESAFE_KEYS_URL,
    TYPESAFE_MODELS_URL,
    VISION_DOWNLOAD_LOG_PATH,
    VISION_MODEL_FILES,
    VISION_MODEL_PATH,
    VISION_MODEL_REPO,
    caption_configured,
    git,
    http_get,
    key_digest,
    now,
    open_tab,
    read_json,
    tail,
    vision_download_state,
    vision_server_pid,
    write_json,
)

logger = logging.getLogger("dynamic_function")

VISION_STARTUP_TIMEOUT_SECONDS = 60
VISION_SHUTDOWN_TIMEOUT_SECONDS = 10


@visible
async def configure_image_descriptions():
    """
    Point Media at the local vision model (runVision) that gives uploaded
    images their text descriptions. Writes Media/.env.
    """
    logger.info("Executing configure_image_descriptions...")

    MEDIA_ENV_PATH.touch()
    # set_key edits only these keys; anything else in Media/.env stays.
    for key, value in CAPTION_SETTINGS.items():
        set_key(MEDIA_ENV_PATH, key, value, quote_mode="never")
    return f"Image descriptions now use the local vision model: wrote {MEDIA_ENV_PATH}."


@visible
async def install_llama_cpp():
    """
    Install llama.cpp for local image descriptions: clones it into ~/work/llama.cpp
    and builds llama-server. Takes about five minutes.
    """
    logger.info("Executing install_llama_cpp...")

    if LLAMA_SERVER_PATH.is_file():
        return f"llama.cpp is already built: {LLAMA_SERVER_PATH}."
    missing = [tool for tool in ("git", "cmake") if shutil.which(tool) is None]
    if missing:
        raise RuntimeError(f"Building llama.cpp needs {' and '.join(missing)}; on a Mac: brew install {' '.join(missing)}")
    if not LLAMA_CPP_PATH.exists():
        await atlantis.client_log(f"Cloning {LLAMA_CPP_REPO} into {LLAMA_CPP_PATH}...")
        LLAMA_CPP_PATH.parent.mkdir(parents=True, exist_ok=True)
        await git(LLAMA_CPP_PATH.parent, "clone", "--depth", "1", LLAMA_CPP_REPO, str(LLAMA_CPP_PATH))
    elif not (LLAMA_CPP_PATH / "CMakeLists.txt").is_file():
        raise RuntimeError(f"{LLAMA_CPP_PATH} exists but is not a llama.cpp checkout. Not touching it.")

    await atlantis.client_log(f"Building llama-server in {LLAMA_CPP_PATH}; this takes about five minutes...")
    for args in (["cmake", "-B", "build", "-DCMAKE_BUILD_TYPE=Release"],
                 ["cmake", "--build", "build", "--config", "Release", "-j", "--target", "llama-server"]):
        proc = await asyncio.create_subprocess_exec(
            *args, cwd=str(LLAMA_CPP_PATH), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await proc.communicate()
        output = out.decode(errors="replace").strip()
        logger.info(f"{' '.join(args)} exited {proc.returncode}:\n{tail(output)}")
        if proc.returncode != 0:
            raise RuntimeError(f"{' '.join(args)} failed (exit {proc.returncode}):\n{tail(output)}")
    if not LLAMA_SERVER_PATH.is_file():
        raise RuntimeError(f"The build finished but {LLAMA_SERVER_PATH} does not exist")
    return f"Built {LLAMA_SERVER_PATH}."


@visible
async def download_vision_model():
    """
    Start downloading the Qwen3-VL-8B vision model (about 10 GB) into
    ~/work/models in the background and return at once. The Media status
    shows its progress every round; do not wait on it.
    """
    logger.info("Executing download_vision_model...")

    state = vision_download_state()
    if state["done"]:
        return f"The vision model is already downloaded to {VISION_MODEL_PATH}."
    if state["pid"] is not None:
        return f"The download is already running: {state['state']}"
    VISION_MODEL_PATH.mkdir(parents=True, exist_ok=True)
    # Each file lands under .part and is renamed only when complete, so a file
    # with its final name is always whole. curl -C - resumes an interrupted .part.
    script = " && ".join(
        f"curl -fL --retry 5 -C - -o {name}.part {VISION_MODEL_REPO}/{name} && mv {name}.part {name}"
        for name in VISION_MODEL_FILES if not (VISION_MODEL_PATH / name).is_file()
    )
    log_file = VISION_DOWNLOAD_LOG_PATH.open("w", encoding="utf-8")
    try:
        # Its own session, so it outlives this call and a restart of this server
        subprocess.Popen(["sh", "-c", script], cwd=str(VISION_MODEL_PATH), stdout=log_file,
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    finally:
        log_file.close()
    return f"Started downloading the vision model into {VISION_MODEL_PATH}; the Media status shows progress."


@visible
async def start_vision_server():
    """
    Start the local llama.cpp vision server (runVision) in the background and
    wait until it is listening for image descriptions.
    """
    logger.info("Executing start_vision_server...")

    if not caption_configured():
        raise RuntimeError(f"{MEDIA_ENV_PATH} is not configured; call configure_image_descriptions first.")
    if not LLAMA_SERVER_PATH.is_file():
        raise RuntimeError(f"llama.cpp is not built ({LLAMA_SERVER_PATH} does not exist); call install_llama_cpp first.")
    model_state = vision_download_state()
    if not model_state["done"]:
        raise RuntimeError(f"The vision model is not downloaded yet: {model_state['state']}")
    if not RUN_VISION_PATH.is_file():
        raise RuntimeError(f"Vision server script not found: {RUN_VISION_PATH}")

    base_url = CAPTION_SETTINGS["CAPTION_BASE_URL"]
    health_url = base_url.removesuffix("/v1") + "/health"

    already_starting = False
    try:
        status, _ = await http_get(health_url)
    except urllib.error.URLError:
        already_starting = vision_server_pid() is not None
    else:
        if status == 200:
            return f"The vision server is already running at {base_url}."
        already_starting = True

    proc: subprocess.Popen | None = None
    if not already_starting:
        await atlantis.client_log(f"Starting vision server ({RUN_VISION_PATH})...")
        # Its own session, so it outlives this call and a restart of this server.
        # runVision pipes llama-server output through tee into runVision.log.
        proc = subprocess.Popen(
            ["bash", str(RUN_VISION_PATH)],
            cwd=str(RUN_VISION_PATH.parent),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    loop = asyncio.get_running_loop()
    deadline = loop.time() + VISION_STARTUP_TIMEOUT_SECONDS
    last_http_status: int | None = None
    while loop.time() < deadline:
        if proc is not None and proc.poll() is not None:
            log_tail = (
                tail(RUN_VISION_LOG_PATH.read_text(errors="replace"))
                if RUN_VISION_LOG_PATH.is_file()
                else "(no log output)"
            )
            raise RuntimeError(
                f"{RUN_VISION_PATH} exited before becoming ready (exit {proc.returncode}):\n{log_tail}"
            )
        try:
            status, _ = await http_get(health_url)
        except urllib.error.URLError:
            pass
        else:
            last_http_status = status
            if status == 200:
                if proc is not None:
                    checks = read_json(CHECKS_PATH)
                    checks["visionServer"] = {
                        "pgid": proc.pid,
                        "startedBySetup": True,
                        "verifiedAt": now(),
                    }
                    write_json(CHECKS_PATH, checks)
                if already_starting:
                    return f"The vision server is listening at {base_url}."
                return f"Started the vision server; it is listening at {base_url}."
        await asyncio.sleep(1)

    if last_http_status is not None:
        if proc is not None:
            checks = read_json(CHECKS_PATH)
            checks["visionServer"] = {
                "pgid": proc.pid,
                "startedBySetup": True,
                "startedAt": now(),
            }
            write_json(CHECKS_PATH, checks)
        return (
            f"The vision server is still loading its model at {base_url} "
            f"(HTTP {last_http_status})."
        )
    log_tail = (
        tail(RUN_VISION_LOG_PATH.read_text(errors="replace"))
        if RUN_VISION_LOG_PATH.is_file()
        else "(no log output)"
    )
    raise RuntimeError(
        f"Vision server did not respond at {health_url} within {VISION_STARTUP_TIMEOUT_SECONDS}s:\n{log_tail}"
    )


@visible
async def stop_vision_server():
    """
    Shut down the background llama.cpp vision server so the user can start
    python-server/runVision themselves in their own terminal.
    """
    logger.info("Executing stop_vision_server...")

    base_url = CAPTION_SETTINGS["CAPTION_BASE_URL"]
    health_url = base_url.removesuffix("/v1") + "/health"
    checks = read_json(CHECKS_PATH)
    saved = checks.get("visionServer") or {}

    http_answered = False
    was_healthy = False
    try:
        status, _ = await http_get(health_url)
    except urllib.error.URLError:
        pass
    else:
        http_answered = True
        was_healthy = status == 200

    pid = vision_server_pid()
    if pid is None:
        if http_answered:
            raise RuntimeError(
                f"Something is still answering at {health_url}, but no local {LLAMA_SERVER_PATH} "
                f"process on port 8093 was found."
            )
        if saved.get("startedBySetup"):
            checks.pop("visionServer", None)
            write_json(CHECKS_PATH, checks)
        return "The vision server is not running."

    pgid = os.getpgid(pid)
    try:
        if saved.get("startedBySetup") and saved.get("pgid") == pgid:
            os.killpg(pgid, signal.SIGTERM)
        else:
            os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass

    loop = asyncio.get_running_loop()
    deadline = loop.time() + VISION_SHUTDOWN_TIMEOUT_SECONDS
    while loop.time() < deadline:
        if vision_server_pid() is None:
            if was_healthy or saved.get("verifiedAt"):
                checks["visionServer"] = {"handedOffAt": now()}
            else:
                checks.pop("visionServer", None)
            write_json(CHECKS_PATH, checks)
            return (
                f"Stopped the vision server. The user can start it themselves in a terminal with: "
                f"{RUN_VISION_PATH}"
            )
        await asyncio.sleep(0.25)

    raise RuntimeError(
        f"Vision server (pid {pid}) did not exit within {VISION_SHUTDOWN_TIMEOUT_SECONDS}s after SIGTERM."
    )


@visible
async def open_typesafe_console():
    """
    Open the TypeSafe console in a new browser tab, where the user signs in
    and creates the API key gallery search needs.
    """
    logger.info("Executing open_typesafe_console...")

    await open_tab(TYPESAFE_KEYS_URL)
    return f"Opened {TYPESAFE_KEYS_URL} in a new tab of the user's default browser."


@visible
async def prompt_typesafe_key():
    """
    Pop up a password-masked input dialog so the user can paste their TypeSafe
    API key without typing it into chat. Verifies the key and saves
    TYPESAFE_API_KEY to Chat/.env.
    """
    logger.info("Executing prompt_typesafe_key...")

    try:
        raw_key = await modal_string(
            f"Create a key at {TYPESAFE_KEYS_URL}, then paste it here:",
            title="TypeSafe API Key",
            heading="Enter your TypeSafe API key",
            submit_label="Save key",
            submitting_label="Checking...",
            empty_error="Paste your TypeSafe API key to continue.",
            input_type="password",
            autocomplete="off",
        )
    except ModalDismissed:
        return "The user closed the TypeSafe API key dialog without entering a key."

    if raw_key is None:
        return "The user closed the TypeSafe API key dialog without entering a key."
    return await _save_and_verify_typesafe_key(raw_key)


def _normalize_typesafe_key(raw: str) -> str:
    value = raw.strip()
    if value.startswith("export "):
        value = value[len("export "):].strip()
    if value.startswith("TYPESAFE_API_KEY="):
        value = value.split("=", 1)[1].strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1].strip()
    if not value:
        raise ValueError("TypeSafe API key is empty.")
    return value


async def _verify_typesafe_key(key: str) -> list[str]:
    def get() -> tuple[int, bytes]:
        request = urllib.request.Request(TYPESAFE_MODELS_URL, headers={"Authorization": f"Bearer {key}"})
        try:
            with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    http_status, body = await asyncio.to_thread(get)
    if http_status == 401:
        raise RuntimeError(
            f"TypeSafe rejected the key (HTTP 401). Have the user check or replace TYPESAFE_API_KEY "
            f"in {JEV_ENV_PATH}.")
    if not 200 <= http_status < 300:
        raise RuntimeError(
            f"TypeSafe returned HTTP {http_status}: {body[:200]!r}. This is not proof the key is bad; "
            f"resolve this failure before continuing.")
    models = [model["name"] for model in json.loads(body)["models"]]

    checks = read_json(CHECKS_PATH)
    checks["typesafeKey"] = {"digest": key_digest(key), "checkedAt": now()}
    write_json(CHECKS_PATH, checks)
    return models


async def _save_and_verify_typesafe_key(raw_key: str) -> str:
    key = _normalize_typesafe_key(raw_key)
    models = await _verify_typesafe_key(key)

    JEV_ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    JEV_ENV_PATH.touch()
    set_key(JEV_ENV_PATH, "TYPESAFE_API_KEY", key, quote_mode="never")
    return (
        f"Saved TYPESAFE_API_KEY to {JEV_ENV_PATH} and verified it; "
        f"the account can use {', '.join(models)}."
    )


@visible
async def save_typesafe_key(api_key: str):
    """
    Save a TypeSafe API key (either the bare key or a TYPESAFE_API_KEY=... line)
    to Chat/.env and verify it against TypeSafe right away.
    """
    logger.info("Executing save_typesafe_key...")

    return await _save_and_verify_typesafe_key(api_key)


@visible
async def check_typesafe_key():
    """
    Prove the TypeSafe API key in Chat/.env works by listing the account's
    models.
    """
    logger.info("Executing check_typesafe_key...")

    key = typesafe_key()
    if key is None:
        raise RuntimeError(f"Cannot check the key: {JEV_ENV_PATH} has no TYPESAFE_API_KEY")

    models = await _verify_typesafe_key(key)
    return f"The TypeSafe key works; the account can use {', '.join(models)}."
