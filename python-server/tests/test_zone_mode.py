"""Tests for automatic shell mode switching on zone_enter (Chat/zone.py)."""

import asyncio
import builtins
from pathlib import Path
import sys
import unittest
from unittest import mock

PYTHON_SERVER_DIR = Path(__file__).resolve().parents[1]
if str(PYTHON_SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(PYTHON_SERVER_DIR))

builtins.visible = lambda fn: fn
builtins.public = lambda fn: fn
builtins.index = lambda fn: fn
builtins.enter = lambda fn: fn
builtins.exit = lambda fn: fn

from dynamic_functions.Chat import zone


class ZoneShellModeTests(unittest.TestCase):
    def test_chat_mode_noop_when_already_in_chat_mode(self):
        client_cmd = mock.AsyncMock()
        with (
            mock.patch.object(
                zone,
                "silent_command",
                new=mock.AsyncMock(return_value={"terminalMode": False, "appMode": False}),
            ),
            mock.patch.object(zone.atlantis, "client_command", new=client_cmd),
        ):
            asyncio.run(zone.ensure_shell_mode("2", mode="chat"))

        client_cmd.assert_not_awaited()

    def test_chat_mode_from_terminal_or_app_mode_runs_terminal_off(self):
        client_cmd = mock.AsyncMock()
        with (
            mock.patch.object(
                zone,
                "silent_command",
                new=mock.AsyncMock(return_value={"terminalMode": True, "appMode": True}),
            ),
            mock.patch.object(zone.atlantis, "client_command", new=client_cmd),
        ):
            asyncio.run(zone.ensure_shell_mode("2", mode="chat"))

        self.assertEqual([c.args[0] for c in client_cmd.await_args_list], ["/terminal off"])

    def test_terminal_mode_from_chat_mode_runs_terminal_on(self):
        client_cmd = mock.AsyncMock()
        with (
            mock.patch.object(zone, "silent_command", new=mock.AsyncMock(return_value={})),
            mock.patch.object(zone.atlantis, "client_command", new=client_cmd),
        ):
            asyncio.run(zone.ensure_shell_mode("2", mode="terminal"))

        self.assertEqual([c.args[0] for c in client_cmd.await_args_list], ["/terminal on"])

    def test_terminal_mode_from_app_mode_runs_app_off(self):
        client_cmd = mock.AsyncMock()
        with (
            mock.patch.object(
                zone,
                "silent_command",
                new=mock.AsyncMock(return_value={"terminalMode": True, "appMode": True}),
            ),
            mock.patch.object(zone.atlantis, "client_command", new=client_cmd),
        ):
            asyncio.run(zone.ensure_shell_mode("2", mode="terminal"))

        self.assertEqual([c.args[0] for c in client_cmd.await_args_list], ["/app off"])

    def test_app_mode_from_chat_mode_runs_terminal_on_then_app_on(self):
        client_cmd = mock.AsyncMock()
        with (
            mock.patch.object(zone, "silent_command", new=mock.AsyncMock(return_value={})),
            mock.patch.object(zone.atlantis, "client_command", new=client_cmd),
        ):
            asyncio.run(zone.ensure_shell_mode("2", mode="app"))

        self.assertEqual(
            [c.args[0] for c in client_cmd.await_args_list],
            ["/terminal on", "/app on"],
        )

    def test_zone_enter_calls_ensure_shell_mode_before_binding(self):
        events: list[str] = []

        async def fake_ensure(shell: str, mode: str = "chat") -> None:
            events.append(f"mode:{shell}:{mode}")

        async def fake_bg(*args, **kwargs) -> None:
            events.append("bg")

        async def fake_cmd(cmd: str, *args, **kwargs) -> None:
            events.append(f"cmd:{cmd}")

        with (
            mock.patch.object(zone, "_app_folder", return_value="/alice/myServer/Demo"),
            mock.patch.object(zone, "_caller_terminal", return_value="2"),
            mock.patch.object(zone, "read_zone_app_config", return_value={"mode": "terminal"}),
            mock.patch.object(zone, "ensure_shell_mode", side_effect=fake_ensure),
            mock.patch.object(zone.atlantis, "set_background", side_effect=fake_bg),
            mock.patch.object(zone.atlantis, "client_command", side_effect=fake_cmd),
        ):
            res = asyncio.run(zone.zone_enter(Path("/tmp/lobby.jpeg")))

        self.assertEqual(res, "Demo entered")
        self.assertEqual(
            events,
            ["mode:2:terminal", "bg", "cmd:/cursor join", 'cmd:/chat bind "/alice/myServer/Demo" "2"'],
        )

    def test_validate_zone_config_mode_default_and_validation(self):
        cfg_default = zone._validate_zone_config({"scene": "demo", "bot": "taffy"}, "test")
        self.assertEqual(cfg_default["mode"], "chat")

        for valid in ("chat", "terminal", "app"):
            cfg = zone._validate_zone_config(
                {"scene": "demo", "bot": "taffy", "mode": valid}, "test"
            )
            self.assertEqual(cfg["mode"], valid)

        with self.assertRaises(ValueError):
            zone._validate_zone_config({"scene": "demo", "bot": "taffy", "mode": "bogus"}, "test")


if __name__ == "__main__":
    unittest.main()
