"""Background transcript review and per-(game, bot, user) typed memory.

Inspired by Hermes's background_review: every N completed bot turns, spawns an
asyncio task that reviews a snapshot of the conversation on the same model
(preserving prompt-cache prefix parity, with tool_choice='none') and persists
typed facts and workflows per (game, bot, user):

    Chat/<game_name>/Data/games/<game_key>/memory/<bot_sid>/<user_sid>.json

On subsequent turns, `memory_context_system_message()` injects that context into
`run_turn`. Starting a new live turn cancels any in-flight review for the same
(game, bot, user) so background work never blocks foreground chat.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, cast

from openai import AsyncOpenAI, omit
from openai.types.chat import ChatCompletionFunctionToolParam
from pydantic import BaseModel, ConfigDict, Field

from .bot import BotConfigT, _BOT_SID_RE
from .common import _read_json, _write_json
from .game import require_membership

logger = logging.getLogger("dynamic_function")

_MEMORY_DIRNAME = "memory"
_USER_SID_RE = re.compile(r"^[A-Za-z0-9_.@-]+$")

DEFAULT_REVIEW_INTERVAL = 3
_CANCEL_TIMEOUT_SECONDS = 2.0
_REVIEW_MAX_TOKENS = 2048

ReviewKey = Tuple[str, str, str, str]  # (game_name, game_key, bot_sid, user_sid)
_ACTIVE_REVIEWS: Dict[ReviewKey, asyncio.Task[None]] = {}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _validate_id(value: str, pattern: re.Pattern[str], label: str) -> str:
    clean = str(value or "").strip()
    if not clean or not pattern.fullmatch(clean):
        raise ValueError(f"Invalid {label}: {value!r}")
    return clean


# ---------------------------------------------------------------------------
# Typed models
# ---------------------------------------------------------------------------


class ReviewUpdate(BaseModel):
    """Structured output returned by the background reviewer."""

    model_config = ConfigDict(extra="forbid")

    facts: List[str] = Field(
        default_factory=list,
        description="Updated list of concise, grounded facts about the user, environment, or game.",
    )
    workflows: List[str] = Field(
        default_factory=list,
        description="Updated list of concise, reusable procedures/lessons learned.",
    )


class BotUserMemory(BaseModel):
    """Per-(game, bot, user) persistent memory."""

    model_config = ConfigDict(extra="forbid")

    turns_since_review: int = 0
    last_reviewed_at: Optional[str] = None
    facts: List[str] = Field(default_factory=list)
    workflows: List[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------


def _memory_path(game_dir: str, bot_sid: str, user_sid: str) -> str:
    clean_bot = _validate_id(bot_sid, _BOT_SID_RE, "bot_sid")
    clean_user = _validate_id(user_sid, _USER_SID_RE, "user_sid")
    return os.path.join(game_dir, _MEMORY_DIRNAME, clean_bot, f"{clean_user}.json")


def load_memory(
    game_name: str,
    game_key: str,
    bot_sid: str,
    user_sid: str,
    *,
    game_dir: Optional[str] = None,
) -> BotUserMemory:
    resolved_dir = game_dir if game_dir is not None else require_membership(game_name, game_key)
    raw = _read_json(_memory_path(resolved_dir, bot_sid, user_sid), None)
    if raw is None:
        return BotUserMemory()
    return BotUserMemory.model_validate(raw)


def save_memory(
    game_name: str,
    game_key: str,
    bot_sid: str,
    user_sid: str,
    memory: BotUserMemory,
    *,
    game_dir: Optional[str] = None,
) -> None:
    resolved_dir = game_dir if game_dir is not None else require_membership(game_name, game_key)
    _write_json(_memory_path(resolved_dir, bot_sid, user_sid), memory.model_dump(mode="json"))


# ---------------------------------------------------------------------------
# Context injection
# ---------------------------------------------------------------------------


def memory_context_system_message(memory: BotUserMemory) -> Optional[Dict[str, str]]:
    """Format stored facts and workflows as a system message, or None if empty."""
    if not memory.facts and not memory.workflows:
        return None

    lines: List[str] = ["Remembered context for this user in this game:"]
    if memory.facts:
        lines.append("\nFacts:")
        lines.extend(f"- {fact}" for fact in memory.facts)
    if memory.workflows:
        lines.append("\nWorkflows & lessons:")
        lines.extend(f"- {wf}" for wf in memory.workflows)
    return {"role": "system", "content": "\n".join(lines)}


# ---------------------------------------------------------------------------
# Background review runner
# ---------------------------------------------------------------------------


def _review_prompt(memory: BotUserMemory) -> str:
    current = {"facts": memory.facts, "workflows": memory.workflows}
    return (
        "Review the conversation above and return an updated JSON object with "
        "`facts` and `workflows` for this bot and user in this game.\n\n"
        "- `facts`: only concrete, grounded facts from the conversation (user preferences, "
        "environment/tool quirks, ongoing game state). Never guess traits or turn one-off "
        "requests into standing preferences.\n"
        "- `workflows`: repeatable procedures, tool sequences, or user corrections worth "
        "reusing. Skip one-off narratives and unresolved dead ends.\n"
        "- Keep existing entries that still hold, revise or drop stale ones, and avoid duplicates.\n\n"
        f"Current memory:\n```json\n{json.dumps(current, indent=2)}\n```"
    )


def _parse_review_update(raw_content: str) -> ReviewUpdate:
    text = raw_content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1]).strip()
    update = ReviewUpdate.model_validate_json(text)
    return ReviewUpdate(
        facts=[s.strip() for s in update.facts if s.strip()],
        workflows=[s.strip() for s in update.workflows if s.strip()],
    )


def _review_key(game_name: str, game_key: str, bot_sid: str, user_sid: str) -> ReviewKey:
    return (
        game_name,
        game_key,
        _validate_id(bot_sid, _BOT_SID_RE, "bot_sid"),
        _validate_id(user_sid, _USER_SID_RE, "user_sid"),
    )


async def cancel_background_review(
    game_name: str,
    game_key: str,
    bot_sid: str,
    user_sid: str,
) -> bool:
    """Cancel an in-flight review for this (game, bot, user) so live turns come first."""
    key = _review_key(game_name, game_key, bot_sid, user_sid)
    task = _ACTIVE_REVIEWS.get(key)
    if task is None or task.done():
        return False

    logger.info("Cancelling in-flight background review for %s", key)
    task.cancel()
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=_CANCEL_TIMEOUT_SECONDS)
    except asyncio.CancelledError:
        pass
    except asyncio.TimeoutError:
        logger.warning(
            "Background review for %s did not exit within %.1fs; proceeding with live turn",
            key,
            _CANCEL_TIMEOUT_SECONDS,
        )
    except Exception:
        logger.exception("Background review for %s raised while cancelling", key)
    return True


async def _run_background_review(
    *,
    key: ReviewKey,
    game_dir: str,
    cfg: BotConfigT,
    api_key: str,
    api_messages_snapshot: List[Dict[str, Any]],
    openai_tools_snapshot: List[Dict[str, Any]],
) -> None:
    game_name, game_key, bot_sid, user_sid = key
    client = AsyncOpenAI(api_key=api_key, base_url=cfg["baseUrl"] or None)
    try:
        memory = load_memory(game_name, game_key, bot_sid, user_sid, game_dir=game_dir)
        messages = list(api_messages_snapshot) + [
            {"role": "user", "content": _review_prompt(memory)}
        ]
        response = await client.chat.completions.create(
            model=cfg["model"],
            messages=cast(Any, messages),
            tools=(
                cast(List[ChatCompletionFunctionToolParam], openai_tools_snapshot)
                if openai_tools_snapshot
                else omit
            ),
            tool_choice="none" if openai_tools_snapshot else omit,
            response_format=cast(
                Any,
                {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "review_update",
                        "strict": True,
                        "schema": ReviewUpdate.model_json_schema(),
                    },
                },
            ),
            max_tokens=_REVIEW_MAX_TOKENS,
            extra_body={"reasoning": {"effort": "low"}, "provider": cfg["routing"]},
        )

        if not response.choices:
            raise RuntimeError(f"Background review for {key} returned no choices")
        raw_content = response.choices[0].message.content
        if not isinstance(raw_content, str) or not raw_content.strip():
            raise RuntimeError(f"Background review for {key} returned empty content")

        update = _parse_review_update(raw_content)
        save_memory(
            game_name,
            game_key,
            bot_sid,
            user_sid,
            BotUserMemory(
                turns_since_review=0,
                last_reviewed_at=_now_iso(),
                facts=update.facts,
                workflows=update.workflows,
            ),
            game_dir=game_dir,
        )
        logger.info(
            "Background review saved for %s: %d facts, %d workflows",
            key,
            len(update.facts),
            len(update.workflows),
        )
    except asyncio.CancelledError:
        logger.info("Background review cancelled for %s", key)
        raise
    except Exception:
        logger.exception("Background review failed for %s", key)
        raise
    finally:
        await client.close()
        if _ACTIVE_REVIEWS.get(key) is asyncio.current_task():
            del _ACTIVE_REVIEWS[key]


def maybe_spawn_background_review(
    *,
    game_name: str,
    game_key: str,
    game_dir: str,
    bot_sid: str,
    user_sid: str,
    cfg: BotConfigT,
    api_key: str,
    api_messages_snapshot: List[Dict[str, Any]],
    openai_tools_snapshot: List[Dict[str, Any]],
    review_interval: int = DEFAULT_REVIEW_INTERVAL,
) -> Optional[asyncio.Task[None]]:
    """Increment the turn counter and spawn a background review task every `review_interval` turns."""
    if review_interval <= 0:
        raise ValueError(f"review_interval must be positive, got {review_interval!r}")

    memory = load_memory(game_name, game_key, bot_sid, user_sid, game_dir=game_dir)
    memory.turns_since_review += 1
    save_memory(game_name, game_key, bot_sid, user_sid, memory, game_dir=game_dir)

    if memory.turns_since_review < review_interval:
        return None

    key = _review_key(game_name, game_key, bot_sid, user_sid)
    existing = _ACTIVE_REVIEWS.get(key)
    if existing is not None and not existing.done():
        return None

    task = asyncio.create_task(
        _run_background_review(
            key=key,
            game_dir=game_dir,
            cfg=cast(BotConfigT, copy.deepcopy(cfg)),
            api_key=api_key,
            api_messages_snapshot=copy.deepcopy(api_messages_snapshot),
            openai_tools_snapshot=copy.deepcopy(openai_tools_snapshot),
        ),
        name=f"bg-review:{game_name}:{bot_sid}:{user_sid}",
    )
    _ACTIVE_REVIEWS[key] = task

    def _on_done(done_task: asyncio.Task[None]) -> None:
        if not done_task.cancelled() and (exc := done_task.exception()) is not None:
            logger.error("Background review %s failed: %s", key, exc)

    task.add_done_callback(_on_done)
    return task
