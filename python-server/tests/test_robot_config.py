import asyncio
import builtins
import importlib
import json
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

import atlantis

chat_common = importlib.import_module("dynamic_functions.Chat.common")
chat_game = importlib.import_module("dynamic_functions.Chat.game")
chat_location = importlib.import_module("dynamic_functions.Chat.location")
chat_roster = importlib.import_module("dynamic_functions.Chat.roster")
chat_runner = importlib.import_module("dynamic_functions.Chat.runner")
chat_scene = importlib.import_module("dynamic_functions.Chat.scene")
chat_turn = importlib.import_module("dynamic_functions.Chat.turn")
chat_zone = importlib.import_module("dynamic_functions.Chat.zone")


def _fake_bot(sid: str, display_name: str) -> dict:
    return {
        "sid": sid,
        "displayName": display_name,
        "provider": "openrouter",
        "model": "test/model",
        "baseUrl": "https://openrouter.ai/api/v1",
        "apiKeyEnv": "OPENROUTER_API_KEY",
        "routing": {"quantizations": ["fp8"]},
        "prompt": f"You are {{{{{sid}}}}}.",
        "image": "",
    }


class RobotConfigFilesTests(unittest.TestCase):
    def test_games_have_no_chat_boilerplate_folders(self):
        for game_name in ("Setup", "Demo", "Greenland", "Cafe"):
            chat_dir = PYTHON_SERVER / "dynamic_functions" / "Chat" / game_name
            self.assertFalse((chat_dir / "init.py").exists())
            self.assertFalse((chat_dir / "main.py").exists())
            self.assertFalse((chat_dir / "Game").exists())
            self.assertTrue(chat_common.has_robot_game(game_name))

        for game_name in ("Setup", "Demo"):
            self.assertTrue(chat_common.is_zone_app(game_name))
            self.assertEqual(chat_turn._game_robot(game_name), f"${game_name}/Robot")
            self.assertTrue(chat_turn._game_knows_caller_name(game_name))
            self.assertTrue(chat_turn._game_sees_terminal_commands(game_name))

        # Cafe lives nested under Greenland/Cafe/Robot
        self.assertTrue(chat_common.is_zone_app("Cafe"))
        self.assertEqual(
            Path(chat_common.zone_robot_dir("Cafe")),
            PYTHON_SERVER / "dynamic_functions" / "Greenland" / "Cafe" / "Robot",
        )
        self.assertEqual(chat_turn._game_robot("Cafe"), "$Greenland/Cafe/Robot")
        self.assertFalse(chat_turn._game_knows_caller_name("Cafe"))
        self.assertFalse(chat_turn._game_sees_terminal_commands("Cafe"))

        # Greenland is a multi-bot game under Greenland/Robot (not a single-bot zone)
        self.assertFalse(chat_common.is_zone_app("Greenland"))
        self.assertEqual(
            Path(chat_common.zone_robot_dir("Greenland")),
            PYTHON_SERVER / "dynamic_functions" / "Greenland" / "Robot",
        )
        self.assertIsNone(chat_turn._game_robot("Greenland"))
        self.assertFalse(chat_turn._game_knows_caller_name("Greenland"))
        self.assertTrue(chat_turn._game_sees_terminal_commands("Greenland"))

    def test_setup_and_demo_configs_and_roles(self):
        setup_cfg = chat_zone.read_zone_app_config("Setup")
        self.assertEqual(setup_cfg["scene"], "setup")
        self.assertEqual(setup_cfg["bot"], "astrid")
        self.assertEqual(setup_cfg["paths"], [])
        self.assertIn("Setup & Installation", setup_cfg["role"])

        demo_cfg = chat_zone.read_zone_app_config("Demo")
        self.assertEqual(demo_cfg["scene"], "demo")
        self.assertEqual(demo_cfg["bot"], "taffy")
        self.assertEqual(demo_cfg["paths"], ["$Home"])
        self.assertIn("Demo Guide", demo_cfg["role"])

    def test_zone_scenes_live_in_robot_folder_and_do_not_hardcode_ai_bot_sid(self):
        zone_cases = (
            ("Setup", "setup", PYTHON_SERVER / "dynamic_functions" / "Setup" / "Robot" / "Scenes"),
            ("Demo", "demo", PYTHON_SERVER / "dynamic_functions" / "Demo" / "Robot" / "Scenes"),
            ("Cafe", "cafe", PYTHON_SERVER / "dynamic_functions" / "Greenland" / "Cafe" / "Robot" / "Scenes"),
        )
        for game_name, scene_name, robot_scenes in zone_cases:
            self.assertEqual(Path(chat_scene._scenes_dir(game_name)), robot_scenes)
            self.assertEqual(chat_scene._scene_names(game_name), [scene_name])
            scene_path = robot_scenes / f"{scene_name}.json"
            data = json.loads(scene_path.read_text(encoding="utf-8"))
            ai_slots = [slot for slot in data["slots"] if slot.get("state") == "ai"]
            self.assertEqual(len(ai_slots), 1)
            self.assertNotIn("bot_sid", ai_slots[0])

        self.assertEqual(
            Path(chat_scene._scenes_dir("Greenland")),
            PYTHON_SERVER / "dynamic_functions" / "Greenland" / "Robot" / "Scenes",
        )
        chat_scene.scene_check_roles("Greenland", "kitty_lobby")

    def test_zone_locations_live_in_robot_folder_not_chat(self):
        zone_cases = (
            ("Setup", "Setup", PYTHON_SERVER / "dynamic_functions" / "Setup" / "Robot" / "Locations"),
            ("Demo", "Demo", PYTHON_SERVER / "dynamic_functions" / "Demo" / "Robot" / "Locations"),
            ("Cafe", "Cafe", PYTHON_SERVER / "dynamic_functions" / "Greenland" / "Cafe" / "Robot" / "Locations"),
        )
        for game_name, loc_name, robot_locations in zone_cases:
            self.assertEqual(Path(chat_location._locations_dir(game_name)), robot_locations)
            self.assertEqual(chat_location._leaf_location_keys(game_name), [loc_name])
            loc = chat_location.load_location(game_name, loc_name)
            self.assertEqual(loc["displayName"], loc_name)

        setup_image = Path(chat_location.location_image_path("Setup", "Setup"))
        self.assertEqual(
            setup_image,
            PYTHON_SERVER / "dynamic_functions" / "Setup" / "Robot" / "Locations" / "Setup" / "image.png",
        )
        self.assertTrue(setup_image.is_file())
        self.assertEqual(
            Path(chat_location._locations_dir("Greenland")),
            PYTHON_SERVER / "dynamic_functions" / "Greenland" / "Robot" / "Locations",
        )
        lobby_image = Path(chat_location.location_image_path("Greenland", "Lobby"))
        self.assertEqual(
            lobby_image,
            PYTHON_SERVER / "dynamic_functions" / "Greenland" / "Robot" / "Locations" / "Lobby" / "image.png",
        )
        self.assertTrue(lobby_image.is_file())

    def test_zone_config_defaults_and_strict_validation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            robot_dir = Path(tmpdir) / "MyApp" / "Robot"
            robot_dir.mkdir(parents=True)

            # Missing config.json still errors
            with self.assertRaises(FileNotFoundError):
                chat_zone.zone_config(robot_dir)

            # Minimal config.json with only "bot" and no role.md succeeds cleanly
            (robot_dir / "config.json").write_text(json.dumps({"bot": "astrid"}), encoding="utf-8")
            minimal = chat_zone.zone_config(robot_dir)
            self.assertEqual(minimal["bot"], "astrid")
            self.assertEqual(minimal["scene"], "myapp")
            self.assertIsNone(minimal["role"])
            self.assertEqual(minimal["ownerSlot"], "Owner")
            self.assertEqual(minimal["paths"], [])
            self.assertTrue(minimal["knowsCallerName"])
            self.assertTrue(minimal["seesTerminalCommands"])

            # Empty role.md when present is rejected
            (robot_dir / "role.md").write_text("   \n", encoding="utf-8")
            with self.assertRaises(ValueError):
                chat_zone.zone_config(robot_dir)

            # Invalid bot sid / missing bot / null bot are rejected
            (robot_dir / "role.md").write_text("## Role\nHelp out.\n", encoding="utf-8")
            for bad_cfg in (
                {"bot": "bad bot!"},
                {"scene": "setup"},
                {"scene": "setup", "bot": None},
                {"bot": "astrid", "knowsCallerName": "yes"},
            ):
                (robot_dir / "config.json").write_text(json.dumps(bad_cfg), encoding="utf-8")
                with self.assertRaises(ValueError):
                    chat_zone.zone_config(robot_dir)


class RobotConfigRuntimeTests(unittest.TestCase):
    def _create_game(self, root: Path, game_name: str, game_key: str) -> Path:
        game_dir = root / game_name / "Data" / "games" / game_key
        game_dir.mkdir(parents=True, exist_ok=True)
        (game_dir / "game.json").write_text(
            json.dumps({
                "key": game_key,
                "owner": "alice",
                "members": {f"alice:{game_key}": {"sid": "alice"}},
                "state": "stopped",
                "roster_scene": None,
            }),
            encoding="utf-8",
        )
        return game_dir

    def test_swapping_bot_in_robot_config_joins_new_bot_with_robot_role(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_root = Path(tmpdir)
            game_key = "test-setup-uuid"
            game_dir = self._create_game(tmp_root, "Setup", game_key)

            real_game_path = chat_common.game_path

            def patched_game_path(game_name: str, *parts: str) -> str:
                if parts and parts[0] == "Data":
                    return str(tmp_root / game_name / Path(*parts))
                return real_game_path(game_name, *parts)

            async def fake_client_command(command: str, data=None):
                if command == "$Bot/bot_get":
                    sid = data["bot_sid"]
                    return _fake_bot(sid, sid.capitalize())
                return None

            swapped = {
                "scene": "setup",
                "bot": "kitty",
                "role": "## Role\nRun setup cleanly.",
                "ownerSlot": "Owner",
                "paths": [],
                "knowsCallerName": True,
                "seesTerminalCommands": True,
            }
            with (
                mock.patch.object(chat_common, "game_path", side_effect=patched_game_path),
                mock.patch.object(chat_game, "game_path", side_effect=patched_game_path),
                mock.patch.object(chat_zone, "read_zone_app_config", return_value=swapped),
                mock.patch.object(chat_roster, "_notify_roster_slot_moved", new=mock.AsyncMock()),
                mock.patch.object(chat_roster, "_show_first_sightings", new=mock.AsyncMock()),
                mock.patch.object(chat_game, "_spawn_unspawned_humans", new=mock.AsyncMock(return_value=["Owner"])),
                mock.patch.object(atlantis, "get_caller", return_value="alice"),
                mock.patch.object(atlantis, "get_session_key", return_value=f"alice:{game_key}"),
                mock.patch.object(atlantis, "get_user_game_id", return_value=1),
                mock.patch.object(atlantis, "client_command", side_effect=fake_client_command),
                mock.patch.object(atlantis, "client_log", new=mock.AsyncMock()),
                mock.patch.object(atlantis, "client_data", new=mock.AsyncMock()),
                mock.patch.object(atlantis, "client_description", new=mock.AsyncMock()),
            ):
                asyncio.run(chat_zone.zone_game_init("Setup", game_key))

            roster = json.loads((game_dir / "roster.json").read_text(encoding="utf-8"))
            ai_row = next(row for row in roster if row["ai"] is True)
            self.assertEqual(ai_row["key"], "Guide")
            self.assertEqual(ai_row["bot_sid"], "kitty")
            self.assertEqual(ai_row["location"], "Setup")

            cached_bot = json.loads((game_dir / "bots" / "kitty.json").read_text(encoding="utf-8"))
            self.assertIn("You are {{kitty}}.", cached_bot["prompt"])
            self.assertIn("Run setup cleanly.", cached_bot["prompt"])

            meta = json.loads((game_dir / "game.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["roster_scene"], "setup")
            self.assertEqual(meta["roster_role"], "## Role\nRun setup cleanly.")

    def test_zero_boilerplate_zone_works_without_role_locations_or_scenes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            df_root = Path(tmpdir) / "dynamic_functions"
            chat_root = df_root / "Chat"
            chat_root.mkdir(parents=True)
            robot_dir = df_root / "Sandbox" / "Robot"
            robot_dir.mkdir(parents=True)
            (robot_dir / "config.json").write_text(
                json.dumps({"bot": "kitty", "paths": ["$Home"]}),
                encoding="utf-8",
            )

            game_key = "sandbox-uuid"
            game_dir = self._create_game(chat_root, "Sandbox", game_key)

            commands: list[str] = []

            async def fake_client_command(command: str, data=None):
                commands.append(command)
                if command == "$Bot/bot_get":
                    sid = data["bot_sid"]
                    return _fake_bot(sid, sid.capitalize())
                return None

            with (
                mock.patch.object(chat_common, "CHAT_HOME", str(chat_root)),
                mock.patch.object(chat_common, "DYNAMIC_FUNCTIONS_HOME", str(df_root)),
                mock.patch.object(chat_roster, "_notify_roster_slot_moved", new=mock.AsyncMock()),
                mock.patch.object(chat_roster, "_show_first_sightings", new=mock.AsyncMock()),
                mock.patch.object(chat_game, "_spawn_unspawned_humans", new=mock.AsyncMock(return_value=["Owner"])),
                mock.patch.object(atlantis, "get_caller", return_value="alice"),
                mock.patch.object(atlantis, "get_session_key", return_value=f"alice:{game_key}"),
                mock.patch.object(atlantis, "get_user_game_id", return_value=1),
                mock.patch.object(atlantis, "client_command", side_effect=fake_client_command),
                mock.patch.object(atlantis, "client_log", new=mock.AsyncMock()),
                mock.patch.object(atlantis, "client_warning", new=mock.AsyncMock()) as warn_mock,
                mock.patch.object(atlantis, "client_data", new=mock.AsyncMock()),
                mock.patch.object(atlantis, "client_description", new=mock.AsyncMock()),
                self.assertLogs("dynamic_function", level="WARNING") as log_ctx,
            ):
                self.assertTrue(chat_common.is_zone_app("Sandbox"))
                self.assertEqual(chat_turn._game_robot("Sandbox"), "$Sandbox/Robot")
                self.assertEqual(chat_location._leaf_location_keys("Sandbox"), ["Sandbox"])
                self.assertEqual(chat_scene._scene_names("Sandbox"), ["sandbox"])
                asyncio.run(chat_zone.zone_game_init("Sandbox", game_key))

            warn_mock.assert_awaited_once()
            self.assertIn("no Scenes directory", warn_mock.await_args.args[0])
            self.assertTrue(any("no Scenes directory" in line for line in log_ctx.output))

            self.assertIn("/path push $Home", commands)
            roster = json.loads((game_dir / "roster.json").read_text(encoding="utf-8"))
            ai_row = next(row for row in roster if row["ai"] is True)
            self.assertEqual(ai_row["bot_sid"], "kitty")
            self.assertEqual(ai_row["location"], "Sandbox")

            cached_bot = json.loads((game_dir / "bots" / "kitty.json").read_text(encoding="utf-8"))
            self.assertEqual(cached_bot["prompt"], "You are {{kitty}}.")

            meta = json.loads((game_dir / "game.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["roster_scene"], "sandbox")
            self.assertEqual(meta["roster_role"], "")

    def test_scene_roster_rows_rejects_duplicate_hardcoded_bot_sid_when_robot_supplies_bot(self):
        fake_slots = [
            {"key": "Owner", "bot_sid": "chad", "state": "human", "defaultLocation": "Cafe"},
            {"key": "Audrey", "bot_sid": "audrey", "state": "ai", "defaultLocation": "Cafe"},
        ]
        with mock.patch.object(chat_roster, "_load_scene", return_value=fake_slots):
            with self.assertRaises(ValueError) as ctx:
                chat_roster._scene_roster_rows("Cafe", "cafe", bot_sid="kitty")
        self.assertIn("must not hardcode bot_sid", str(ctx.exception))

    def test_scene_roster_rows_still_requires_bot_sid_without_robot_override(self):
        with self.assertRaises(ValueError) as ctx:
            chat_roster._scene_roster_rows("Setup", "setup")
        self.assertIn("missing bot_sid", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
