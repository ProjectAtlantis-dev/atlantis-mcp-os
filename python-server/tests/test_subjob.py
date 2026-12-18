import asyncio
import builtins
import importlib
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PYTHON_SERVER = Path(__file__).resolve().parents[1]
if str(PYTHON_SERVER) not in sys.path:
    sys.path.insert(0, str(PYTHON_SERVER))

builtins.visible = lambda fn: fn
builtins.public = lambda fn: fn
builtins.index = lambda fn: fn
builtins.enter = lambda fn: fn
builtins.exit = lambda fn: fn
builtins.location = lambda fn: fn
builtins.preflight = lambda fn: fn
builtins.chat = lambda fn: fn

chat_bot = importlib.import_module("dynamic_functions.Chat.bot")
chat_callback = importlib.import_module("dynamic_functions.Chat.chat_callback")
chat_subjob = importlib.import_module("dynamic_functions.Chat.subjob")


def _sample_bot(sid: str = "astrid", display_name: str = "Astrid") -> dict:
    return {
        "sid": sid,
        "displayName": display_name,
        "provider": "openrouter",
        "model": "test/model",
        "baseUrl": "https://openrouter.ai/api/v1",
        "apiKeyEnv": "OPENROUTER_API_KEY",
        "routing": {"quantizations": ["fp8"]},
        "prompt": f"You are {{{{{sid}}}}} — pure persona.\n\n## Setup Role\nOnly for Setup.",
        "personaPrompt": f"You are {{{{{sid}}}}} — pure persona.",
        "image": "",
    }


class SubjobTests(unittest.TestCase):
    def test_validate_robot_term_and_opt_in(self):
        self.assertEqual(chat_subjob.validate_robot_term("$Media/Robot"), "$Media/Robot")
        self.assertEqual(chat_subjob.validate_robot_term("$Greenland/Cafe/Robot/"), "$Greenland/Cafe/Robot")

        for bad in ("", "Media/Robot", "$Media", "$../Media/Robot", "$Media/NotRobot"):
            with self.assertRaises(ValueError):
                chat_subjob.validate_robot_term(bad)

        self.assertTrue(chat_subjob.robot_allows_subjobs("$Setup/Robot"))
        self.assertFalse(chat_subjob.robot_allows_subjobs("$Demo/Robot"))
        self.assertFalse(chat_subjob.robot_allows_subjobs("$Greenland/Cafe/Robot"))
        self.assertFalse(chat_subjob.robot_allows_subjobs("$Media/Robot"))

        media_role = chat_subjob.robot_role_text("$Media/Robot")
        self.assertIn("Media Package Setup", media_role)
        self.assertIn("finish_subjob", media_role)

    def test_persona_and_role_override_render_without_parent_bleed(self):
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(chat_bot, "require_membership", return_value=tmpdir),
        ):
            bot = chat_bot.validate_bot_config(_sample_bot())
            chat_bot.cache_bot("Setup", "game-1", bot)

            base_prompt = chat_bot.render_bot_prompt("Setup", "game-1", "astrid", {"astrid": "Astrid"})
            self.assertIn("pure persona", base_prompt)
            self.assertIn("Only for Setup", base_prompt)

            media_role = chat_subjob.robot_role_text("$Media/Robot")
            subjob_prompt = chat_bot.render_bot_prompt(
                "Setup", "game-1", "astrid", {"astrid": "Astrid"}, role_override=media_role
            )
            self.assertIn("You are Astrid — pure persona.", subjob_prompt)
            self.assertIn("Media Package Setup", subjob_prompt)
            self.assertNotIn("Only for Setup", subjob_prompt)

    def test_subjob_push_pop_and_transcript_compartmentalization(self):
        raw_messages = [
            {"_event_id": "e1", "_speaker_sid": "alice", "role": "user", "content": "hi astrid"},
            {"_event_id": "e2", "_speaker_sid": "astrid", "role": "assistant", "content": "let us test dialog UX"},
            {"_event_id": "e3", "_speaker_sid": "alice", "role": "user", "content": "yes I saw it"},
            {"_event_id": "e4", "_speaker_sid": "astrid", "role": "assistant", "content": "starting Media setup"},
            {"_event_id": "e5", "_speaker_sid": "alice", "role": "user", "content": "cool, go ahead"},
            {"_event_id": "e6", "_speaker_sid": "alice", "role": "user", "content": "thanks, what next?"},
        ]

        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(chat_subjob, "require_membership", return_value=tmpdir),
        ):
            # Cannot finish when no subjob is active
            with self.assertRaises(RuntimeError):
                chat_subjob.pop_subjob("Setup", "game-1", "astrid", summary="done", until_event_id="e3")

            # Push $Media/Robot at e3
            frame = chat_subjob.push_subjob(
                "Setup",
                "game-1",
                "astrid",
                robot="$Media/Robot",
                handoff="Setup housekeeping is complete; now installing Media.",
                since_event_id="e3",
            )
            self.assertEqual(frame["robot"], "$Media/Robot")
            self.assertEqual(chat_subjob.active_subjob("Setup", "game-1", "astrid")["robot"], "$Media/Robot")

            # Duplicate push of active robot is rejected
            with self.assertRaises(RuntimeError):
                chat_subjob.push_subjob(
                    "Setup",
                    "game-1",
                    "astrid",
                    robot="$Media/Robot",
                    handoff="again",
                    since_event_id="e4",
                )

            # While inside $Media/Robot, only events after e3 are visible
            media_slice = chat_subjob.filter_transcript_for_subjob(
                raw_messages[:5],
                frame=chat_subjob.active_subjob("Setup", "game-1", "astrid"),
                completed=chat_subjob.active_completed_subjobs("Setup", "game-1", "astrid"),
            )
            self.assertEqual([m["_event_id"] for m in media_slice], ["e4", "e5"])

            # Pop $Media/Robot at e5
            done = chat_subjob.pop_subjob(
                "Setup",
                "game-1",
                "astrid",
                summary="Media vision model and TypeSafe key verified.",
                until_event_id="e5",
            )
            self.assertEqual(done["robot"], "$Media/Robot")
            self.assertIsNone(chat_subjob.active_subjob("Setup", "game-1", "astrid"))

            # Back in Setup, raw Media turns (e4, e5) are collapsed out and replaced by summary
            completed = chat_subjob.active_completed_subjobs("Setup", "game-1", "astrid")
            parent_slice = chat_subjob.filter_transcript_for_subjob(
                raw_messages,
                frame=None,
                completed=completed,
            )
            self.assertEqual([m["_event_id"] for m in parent_slice], ["e1", "e2", "e3", "e6"])

            summary_msg = chat_subjob.completed_subjobs_system_message(completed)
            self.assertIsNotNone(summary_msg)
            self.assertIn("$Media/Robot: Media vision model and TypeSafe key verified.", summary_msg["content"])

    def test_start_and_finish_subjob_tools_log_explicitly(self):
        client_log = mock.AsyncMock()
        client_cmd = mock.AsyncMock()
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(chat_subjob, "require_membership", return_value=tmpdir),
            mock.patch.object(chat_subjob.atlantis, "client_log", new=client_log),
            mock.patch.object(chat_subjob.atlantis, "client_command", new=client_cmd),
        ):
            start_out = asyncio.run(chat_subjob.start_subjob(
                robot="$Media/Robot",
                handoff="Housekeeping complete.",
                game_name="Setup",
                game_key="game-1",
                bot_sid="astrid",
                current_event_id="e3",
            ))
            self.assertIn("Entered subjob $Media/Robot", start_out)

            finish_out = asyncio.run(chat_subjob.finish_subjob(
                summary="Media ready.",
                game_name="Setup",
                game_key="game-1",
                bot_sid="astrid",
                current_event_id="e5",
            ))
            self.assertIn("Finished subjob $Media/Robot", finish_out)

        self.assertEqual(client_log.await_count, 2)

    def test_subjob_tool_specs_gate_start_and_finish(self):
        start_tools, start_lookup = chat_subjob.subjob_tool_specs(allow_start=True, allow_finish=False)
        self.assertEqual([t["function"]["name"] for t in start_tools], ["start_subjob"])
        self.assertEqual(start_lookup["start_subjob"]["searchTerm"], "$Chat/start_subjob")

        finish_tools, finish_lookup = chat_subjob.subjob_tool_specs(allow_start=False, allow_finish=True)
        self.assertEqual([t["function"]["name"] for t in finish_tools], ["finish_subjob"])
        self.assertEqual(finish_lookup["finish_subjob"]["searchTerm"], "$Chat/finish_subjob")


if __name__ == "__main__":
    unittest.main()
