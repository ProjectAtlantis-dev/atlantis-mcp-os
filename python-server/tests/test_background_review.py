"""Tests for per-(game, bot, user) typed background transcript review."""

import asyncio
import builtins
import importlib
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from pydantic import ValidationError

PYTHON_SERVER = Path(__file__).resolve().parents[1]
if str(PYTHON_SERVER) not in sys.path:
    sys.path.insert(0, str(PYTHON_SERVER))

with mock.patch.object(builtins, "public", lambda f: f, create=True), \
     mock.patch.object(builtins, "visible", lambda f: f, create=True):
    bg = importlib.import_module("dynamic_functions.Chat.background_review")


def _sample_bot_cfg(sid: str = "astrid") -> dict:
    return {
        "sid": sid,
        "displayName": "Astrid",
        "provider": "openrouter",
        "model": "test/model",
        "baseUrl": "https://openrouter.ai/api/v1",
        "apiKeyEnv": "OPENROUTER_API_KEY",
        "routing": {"quantizations": ["fp8"]},
        "prompt": "You are Astrid.",
        "personaPrompt": "You are Astrid.",
        "image": "",
    }


class BackgroundReviewTests(unittest.TestCase):
    def test_memory_isolated_per_bot_and_user(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            bg.save_memory(
                "Setup", "game-1", "astrid", "alice",
                bg.BotUserMemory(facts=["Alice prefers short replies."]),
                game_dir=tmpdir,
            )

            alice = bg.load_memory("Setup", "game-1", "astrid", "alice", game_dir=tmpdir)
            bob = bg.load_memory("Setup", "game-1", "astrid", "bob", game_dir=tmpdir)
            taffy = bg.load_memory("Setup", "game-1", "taffy", "alice", game_dir=tmpdir)

            self.assertEqual(alice.facts, ["Alice prefers short replies."])
            self.assertEqual(bob.facts, [])
            self.assertEqual(taffy.facts, [])

    def test_strict_pydantic_validation_and_context_rendering(self):
        with self.assertRaises(ValidationError):
            bg.ReviewUpdate.model_validate({"unexpected": True})

        empty = bg.BotUserMemory()
        self.assertIsNone(bg.memory_context_system_message(empty))

        populated = bg.BotUserMemory(
            facts=["Server runs on port 8001."],
            workflows=["Check runServer port before connecting Lobster."],
        )
        msg = bg.memory_context_system_message(populated)
        self.assertIsNotNone(msg)
        assert msg is not None
        self.assertEqual(msg["role"], "system")
        self.assertIn("Server runs on port 8001.", msg["content"])
        self.assertIn("Check runServer port before connecting Lobster.", msg["content"])

    def test_cadence_spawns_review_and_persists_update(self):
        update_json = bg.ReviewUpdate(
            facts=["User edits configs in Neovim."],
            workflows=["Stop old server before running ./runServerTerrain."],
        ).model_dump_json()

        fake_response = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=update_json))]
        )

        class FakeAsyncOpenAI:
            def __init__(self, **_kwargs):
                self.chat = SimpleNamespace(
                    completions=SimpleNamespace(create=mock.AsyncMock(return_value=fake_response))
                )
                self.close = mock.AsyncMock()

        async def run_scenario():
            with tempfile.TemporaryDirectory() as tmpdir:
                cfg = _sample_bot_cfg()
                snapshot = [{"role": "user", "content": "hi"}]
                with mock.patch.object(bg, "AsyncOpenAI", FakeAsyncOpenAI):
                    self.assertIsNone(bg.maybe_spawn_background_review(
                        game_name="Setup", game_key="game-1", game_dir=tmpdir,
                        bot_sid="astrid", user_sid="alice", cfg=cfg, api_key="k",
                        api_messages_snapshot=snapshot, openai_tools_snapshot=[],
                        review_interval=3,
                    ))
                    self.assertIsNone(bg.maybe_spawn_background_review(
                        game_name="Setup", game_key="game-1", game_dir=tmpdir,
                        bot_sid="astrid", user_sid="alice", cfg=cfg, api_key="k",
                        api_messages_snapshot=snapshot, openai_tools_snapshot=[],
                        review_interval=3,
                    ))
                    task = bg.maybe_spawn_background_review(
                        game_name="Setup", game_key="game-1", game_dir=tmpdir,
                        bot_sid="astrid", user_sid="alice", cfg=cfg, api_key="k",
                        api_messages_snapshot=snapshot, openai_tools_snapshot=[],
                        review_interval=3,
                    )
                    self.assertIsNotNone(task)
                    assert task is not None
                    await task

                mem = bg.load_memory("Setup", "game-1", "astrid", "alice", game_dir=tmpdir)
                self.assertEqual(mem.turns_since_review, 0)
                self.assertIsNotNone(mem.last_reviewed_at)
                self.assertEqual(mem.facts, ["User edits configs in Neovim."])
                self.assertEqual(mem.workflows, ["Stop old server before running ./runServerTerrain."])

        asyncio.run(run_scenario())

    def test_cancel_preempts_inflight_review(self):
        started = asyncio.Event()
        cancelled = False

        class SlowFakeOpenAI:
            def __init__(self, **_kwargs):
                async def slow_create(**_kw):
                    nonlocal cancelled
                    started.set()
                    try:
                        await asyncio.sleep(30)
                    except asyncio.CancelledError:
                        cancelled = True
                        raise
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=slow_create))
                self.close = mock.AsyncMock()

        async def run_scenario():
            with tempfile.TemporaryDirectory() as tmpdir:
                with mock.patch.object(bg, "AsyncOpenAI", SlowFakeOpenAI):
                    task = bg.maybe_spawn_background_review(
                        game_name="Setup", game_key="game-1", game_dir=tmpdir,
                        bot_sid="astrid", user_sid="alice", cfg=_sample_bot_cfg(), api_key="k",
                        api_messages_snapshot=[{"role": "user", "content": "hi"}],
                        openai_tools_snapshot=[], review_interval=1,
                    )
                    self.assertIsNotNone(task)
                    await started.wait()
                    did_cancel = await bg.cancel_background_review("Setup", "game-1", "astrid", "alice")
                    self.assertTrue(did_cancel)
                    self.assertTrue(cancelled)
                    assert task is not None
                    self.assertTrue(task.done())

        asyncio.run(run_scenario())


if __name__ == "__main__":
    unittest.main()
