import asyncio
import builtins
import sys
import unittest
from pathlib import Path
from unittest import mock

PYTHON_SERVER = Path(__file__).resolve().parents[1]
if str(PYTHON_SERVER) not in sys.path:
    sys.path.insert(0, str(PYTHON_SERVER))

builtins.visible = lambda fn: fn
builtins.index = lambda fn: fn
builtins.enter = lambda fn: fn
builtins.exit = lambda fn: fn

import dynamic_functions.Setup.main as setup_main
import dynamic_functions.Setup.Robot.main as setup_robot


class SetupOnboardingTests(unittest.TestCase):
    def test_base_steps_only_check_remote(self):
        steps = asyncio.run(setup_main.check_steps())
        names = [s["name"] for s in steps]
        self.assertEqual(names, ["connect the remote"])
        self.assertTrue(all(s["done"] for s in steps))

    def test_status_in_progress_shows_media_without_terrain(self):
        client_cmd = mock.AsyncMock(return_value="Media has 5 steps:\n1. [NEXT] set up image descriptions.")
        with (
            mock.patch.object(setup_robot, "media_done", new=mock.AsyncMock(return_value=False)),
            mock.patch.object(setup_robot.atlantis, "client_command", new=client_cmd),
        ):
            status = asyncio.run(setup_robot.get_status("", "/alice/myServer/Setup"))
            folders = asyncio.run(setup_robot.tool_folders())

        self.assertIn("## Media", status)
        self.assertNotIn("Terrain", status)
        self.assertNotIn("terrain", status)
        self.assertIn("Finish the base server and Media completely", status)
        self.assertEqual(folders, ["$Media/Robot/Tools"])
        client_cmd.assert_awaited_once_with(
            "@$Media/Robot/get_status",
            {"command_prefix": "", "current_folder": "/alice/myServer/Setup"},
        )

    def test_status_after_media_done_finishes_without_terrain(self):
        client_cmd = mock.AsyncMock(return_value="Media is set up.")
        with (
            mock.patch.object(setup_robot, "media_done", new=mock.AsyncMock(return_value=True)),
            mock.patch.object(setup_robot.atlantis, "client_command", new=client_cmd),
        ):
            status = asyncio.run(setup_robot.get_status("", "/alice/myServer/Setup"))
            folders = asyncio.run(setup_robot.tool_folders())

        self.assertIn("## Media", status)
        self.assertIn("All setup steps are done.", status)
        self.assertNotIn("Terrain", status)
        self.assertNotIn("terrain", status)
        self.assertNotIn("[NEXT]", status)
        self.assertEqual(folders, ["$Media/Robot/Tools"])

    def test_setup_tools_folder_has_no_terrain_installer(self):
        install_file = PYTHON_SERVER / "dynamic_functions" / "Setup" / "Robot" / "Tools" / "install.py"
        self.assertFalse(install_file.exists())


if __name__ == "__main__":
    unittest.main()
