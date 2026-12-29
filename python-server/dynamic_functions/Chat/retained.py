"""The tools a bot has found by search, kept across rounds and replies.

Each bot has one list per game for its base zone and one per active subjob, in
retained_tools/<bot_sid>.json. It holds raw /search rows, least recently used
first, so every round can bind them to the cursor and check them against the
zone's allowlist afresh. A tool is used when a search matches it or the bot
calls it. Inventory, zone and subjob tools are loaded separately, never here.
"""

import os
from typing import Any, Dict, List, Optional, TypedDict

from .common import _read_json, _write_json
from .game import require_membership
from .subjob import load_subjob_state
from .tool import DiscoveryRowT

MAX_RETAINED_TOOLS = 20

_RETAINED_DIRNAME = "retained_tools"
_BASE_KEY = "base"


class RetainedToolT(TypedDict):
    searchTerm: str
    row: DiscoveryRowT


def _frame_key(frame: Optional[Dict[str, Any]]) -> str:
    return _BASE_KEY if frame is None else f"{frame['robot']}@{frame['startedAt']}"


class RetainedTools:
    """One bot's found tools for one subjob frame (None is its base zone)."""

    def __init__(self, game_name: str, game_key: str, bot_sid: str, frame: Optional[Dict[str, Any]]):
        self._game_name = game_name
        self._game_key = game_key
        self._bot_sid = bot_sid
        self._key = _frame_key(frame)
        self._path = os.path.join(
            require_membership(game_name, game_key), _RETAINED_DIRNAME, f"{bot_sid}.json")
        self._entries: List[RetainedToolT] = self._read().get(self._key, [])

    def _read(self) -> Dict[str, List[RetainedToolT]]:
        lists = _read_json(self._path, {})
        if not isinstance(lists, dict):
            raise ValueError(f"{self._path} must hold a JSON object")
        return lists

    def _save(self) -> None:
        """Write this frame's list; lists of finished subjobs go away."""
        lists = self._read()
        lists[self._key] = self._entries
        stack = load_subjob_state(self._game_name, self._game_key, self._bot_sid)["stack"]
        live = {_BASE_KEY, *(_frame_key(frame) for frame in stack)}
        _write_json(self._path, {key: entries for key, entries in lists.items() if key in live})

    def holds(self, search_term: str) -> bool:
        return any(entry["searchTerm"] == search_term for entry in self._entries)

    def rows(self) -> List[DiscoveryRowT]:
        """Raw /search rows, most recently used first."""
        return [entry["row"] for entry in reversed(self._entries)]

    def remember(self, found: List[RetainedToolT]) -> None:
        """Add or refresh a search's matches, given best first, dropping the
        least recently used tools past the cap."""
        if not found:
            return
        terms = {entry["searchTerm"] for entry in found}
        others = [entry for entry in self._entries if entry["searchTerm"] not in terms]
        self._entries = (others + found[::-1])[-MAX_RETAINED_TOOLS:]
        self._save()

    def touch(self, search_term: str) -> None:
        """Mark a held tool as just used."""
        self.remember([entry for entry in self._entries if entry["searchTerm"] == search_term])

    def forget(self, search_term: str) -> None:
        self._entries = [entry for entry in self._entries if entry["searchTerm"] != search_term]
        self._save()
