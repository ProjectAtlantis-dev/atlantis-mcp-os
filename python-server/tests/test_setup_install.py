import asyncio
import builtins
import json
import signal
import sys
import tempfile
import unittest
import urllib.error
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

import dynamic_functions.Media.Robot.main as media_robot
import dynamic_functions.Media.Robot.Tools.setup as media_setup
import dynamic_functions.Setup.main as setup_main
import dynamic_functions.Setup.Robot.main as setup_robot
import dynamic_functions.Setup.Robot.Tools.setup as setup_tools


class SetupOnboardingTests(unittest.TestCase):
    def test_base_steps_check_remote_and_dialog_ux(self):
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(setup_main, "SETUP_DATA_PATH", Path(tmpdir)),
            mock.patch.object(setup_main.atlantis, "get_game_uuid", return_value="setup-game-1"),
        ):
            steps = asyncio.run(setup_main.check_steps())
        names = [s["name"] for s in steps]
        self.assertEqual(names, ["connect the remote", "test dialog UX"])
        self.assertTrue(steps[0]["done"])
        self.assertFalse(steps[1]["done"])
        self.assertIn("test_dialog_ux", steps[1]["fix"])
        self.assertIn("Can you see this?", steps[1]["fix"])

    def test_status_in_progress_shows_dialog_step_before_packages(self):
        client_cmd = mock.AsyncMock()
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(setup_main, "SETUP_DATA_PATH", Path(tmpdir)),
            mock.patch.object(setup_main.atlantis, "get_game_uuid", return_value="setup-game-1"),
            mock.patch.object(setup_robot, "LOCAL_PACKAGES_PATH", Path(tmpdir) / "packages.local.json"),
            mock.patch.object(setup_robot.atlantis, "client_command", new=client_cmd),
        ):
            status = asyncio.run(setup_robot.get_status("", "/alice/myServer/Setup"))

        self.assertIn("[NEXT] test dialog UX", status)
        self.assertIn("Packages queued after housekeeping: Media.", status)
        self.assertIn("Finish housekeeping before starting package setup.", status)
        self.assertNotIn("start_subjob", status)
        self.assertNotIn("Terrain", status)
        self.assertNotIn("Greenland", status)
        self.assertFalse(hasattr(setup_robot, "tool_folders"))
        client_cmd.assert_not_awaited()

    def test_setup_packages_appends_optional_local_manifest(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            local_path = Path(tmpdir) / "packages.local.json"
            # Without local manifest, only base config packages (Media) are queued
            base_only = setup_robot.setup_packages(local_path=local_path)
            self.assertEqual([p["folder"] for p in base_only], ["Media"])

            # With installer-dropped packages.local.json, extra packages are appended in order
            local_path.write_text(
                json.dumps({
                    "packages": [
                        {"folder": "Terrain", "repo": "https://github.com/ProjectAtlantis-dev/mcp-pkg-terrain"},
                        {"folder": "Greenland", "repo": "https://github.com/ProjectAtlantis-dev/mcp-pkg-greenland"},
                    ]
                }),
                encoding="utf-8",
            )
            combined = setup_robot.setup_packages(local_path=local_path)
            self.assertEqual([p["folder"] for p in combined], ["Media", "Terrain", "Greenland"])
            self.assertEqual(combined[1]["repo"], "https://github.com/ProjectAtlantis-dev/mcp-pkg-terrain")
            self.assertEqual(combined[2]["repo"], "https://github.com/ProjectAtlantis-dev/mcp-pkg-greenland")

    def test_add_packages_merges_idempotently_and_rejects_conflicting_repo(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            local_path = Path(tmpdir) / "packages.local.json"
            pa_packages = [
                {"folder": "Terrain", "repo": "https://github.com/ProjectAtlantis-dev/mcp-pkg-terrain"},
                {"folder": "Greenland", "repo": "https://github.com/ProjectAtlantis-dev/mcp-pkg-greenland"},
            ]

            with mock.patch.object(setup_robot, "LOCAL_PACKAGES_PATH", local_path):
                first = asyncio.run(setup_robot.add_packages(pa_packages))
                self.assertEqual(first["added"], ["Terrain", "Greenland"])
                self.assertEqual(first["skipped"], [])
                self.assertEqual(first["packages"], ["Media", "Terrain", "Greenland"])
                self.assertTrue(local_path.is_file())

                # Re-running with same packages (including SSH vs HTTPS equivalent) is a clean no-op
                second = asyncio.run(setup_robot.add_packages([
                    "Media",
                    {"folder": "Terrain", "repo": "git@github.com:ProjectAtlantis-dev/mcp-pkg-terrain.git"},
                ]))
                self.assertEqual(second["added"], [])
                self.assertEqual(second["skipped"], ["Media", "Terrain"])
                self.assertEqual(second["packages"], ["Media", "Terrain", "Greenland"])

                # Adding another app's package preserves existing ones
                third = asyncio.run(setup_robot.add_packages([
                    {"folder": "Voice", "repo": "https://github.com/ProjectAtlantis-dev/mcp-pkg-voice"},
                ]))
                self.assertEqual(third["added"], ["Voice"])
                self.assertEqual(third["packages"], ["Media", "Terrain", "Greenland", "Voice"])

                # Conflicting repo for an existing folder raises instead of clobbering
                with self.assertRaises(ValueError):
                    asyncio.run(setup_robot.add_packages([
                        {"folder": "Terrain", "repo": "https://github.com/someone-else/other-terrain"},
                    ]))

    def test_status_in_progress_delegates_active_package_via_subjob_after_housekeeping(self):
        async def fake_cmd(command, data=None):
            if command == "@$Media/Robot/is_done":
                return False
            if command == "@$Terrain/Robot/is_done":
                return False
            raise AssertionError(f"Unexpected command: {command}")

        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(setup_main, "SETUP_DATA_PATH", Path(tmpdir)),
            mock.patch.object(setup_main.atlantis, "get_game_uuid", return_value="setup-game-1"),
            mock.patch.object(setup_robot, "setup_packages", return_value=[{"folder": "Media", "repo": None}]),
            mock.patch.object(setup_robot.atlantis, "client_command", side_effect=fake_cmd),
        ):
            setup_main.record_dialog_check()
            status = asyncio.run(setup_robot.get_status("", "/alice/myServer/Setup"))

        self.assertIn("Housekeeping steps are done.", status)
        self.assertIn("1. [NEXT] Media", status)
        self.assertIn("start_subjob(robot='$Media/Robot'", status)
        self.assertIn("Finish Media before moving on.", status)

    def test_status_walks_multiple_configured_packages_in_order(self):
        async def fake_cmd(command, data=None):
            if command == "@$Media/Robot/is_done":
                return True
            if command == "@$Voice/Robot/is_done":
                return False
            raise AssertionError(f"Unexpected command: {command}")

        with (
            tempfile.TemporaryDirectory() as tmpdir,
            tempfile.TemporaryDirectory() as dyn_dir,
            mock.patch.object(setup_main, "SETUP_DATA_PATH", Path(tmpdir)),
            mock.patch.object(setup_main.atlantis, "get_game_uuid", return_value="setup-game-1"),
            mock.patch.object(setup_robot, "DYNAMIC_FUNCTIONS_PATH", Path(dyn_dir)),
            mock.patch.object(
                setup_robot,
                "setup_packages",
                return_value=[{"folder": "Media", "repo": None}, {"folder": "Voice", "repo": None}],
            ),
            mock.patch.object(setup_robot.atlantis, "client_command", side_effect=fake_cmd),
        ):
            for name in ("Media", "Voice"):
                robot = Path(dyn_dir) / name / "Robot"
                robot.mkdir(parents=True)
                (robot / "main.py").write_text("# stub\n", encoding="utf-8")
            setup_main.record_dialog_check()
            status = asyncio.run(setup_robot.get_status("", "/alice/myServer/Setup"))

        self.assertIn("1. [done] Media", status)
        self.assertIn("2. [NEXT] Voice", status)
        self.assertIn("start_subjob(robot='$Voice/Robot'", status)
        self.assertNotIn("start_subjob(robot='$Media/Robot'", status)
        self.assertIn("Finish Voice before moving on.", status)

    def test_status_after_all_packages_done_finishes_cleanly(self):
        async def fake_cmd(command, data=None):
            if command == "@$Media/Robot/is_done":
                return True
            raise AssertionError(f"Unexpected command: {command}")

        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(setup_main, "SETUP_DATA_PATH", Path(tmpdir)),
            mock.patch.object(setup_main.atlantis, "get_game_uuid", return_value="setup-game-1"),
            mock.patch.object(setup_robot, "setup_packages", return_value=[{"folder": "Media", "repo": None}]),
            mock.patch.object(setup_robot.atlantis, "client_command", side_effect=fake_cmd),
        ):
            setup_main.record_dialog_check()
            status = asyncio.run(setup_robot.get_status("", "/alice/myServer/Setup"))

        self.assertIn("1. [done] Media", status)
        self.assertIn("All setup steps are done.", status)
        self.assertIn("package manager", status)
        self.assertIn("Demo", status)
        self.assertIn("Taffy", status)
        self.assertNotIn("start_subjob", status)
        self.assertNotIn("[NEXT]", status)

    def test_status_prompts_install_package_for_missing_external_repos(self):
        async def fake_cmd(command, data=None):
            if command == "@$Media/Robot/is_done":
                return True
            raise AssertionError(f"Unexpected command: {command}")

        pkgs = [
            {"folder": "Media", "repo": None},
            {"folder": "Terrain", "repo": "https://github.com/ProjectAtlantis-dev/mcp-pkg-terrain"},
            {"folder": "Greenland", "repo": "https://github.com/ProjectAtlantis-dev/mcp-pkg-greenland"},
        ]
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            tempfile.TemporaryDirectory() as dyn_dir,
            mock.patch.object(setup_main, "SETUP_DATA_PATH", Path(tmpdir)),
            mock.patch.object(setup_main.atlantis, "get_game_uuid", return_value="setup-game-1"),
            mock.patch.object(setup_robot, "DYNAMIC_FUNCTIONS_PATH", Path(dyn_dir)),
            mock.patch.object(setup_robot, "setup_packages", return_value=pkgs),
            mock.patch.object(setup_robot.atlantis, "client_command", side_effect=fake_cmd),
        ):
            media_robot_dir = Path(dyn_dir) / "Media" / "Robot"
            media_robot_dir.mkdir(parents=True)
            (media_robot_dir / "main.py").write_text("# stub\n", encoding="utf-8")
            setup_main.record_dialog_check()
            status = asyncio.run(setup_robot.get_status("", "/alice/myServer/Setup"))

        self.assertIn("1. [done] Media", status)
        self.assertIn("2. [NEXT] Terrain", status)
        self.assertIn("3. [queued] Greenland", status)
        self.assertIn("install_package(folder='Terrain')", status)

    def test_status_marks_cloned_package_without_robot_done(self):
        async def fake_cmd(command, data=None):
            if command == "@$Media/Robot/is_done":
                return True
            if command == "@$Terrain/Robot/is_done":
                return True
            raise AssertionError(f"Unexpected command: {command}")

        async def fake_checkout(folder, repo):
            return {"installed": True, "path": Path("/fake") / folder, "problem": None}

        pkgs = [
            {"folder": "Media", "repo": None},
            {"folder": "Terrain", "repo": "https://github.com/ProjectAtlantis-dev/mcp-pkg-terrain"},
            {"folder": "Greenland", "repo": "https://github.com/ProjectAtlantis-dev/mcp-pkg-greenland"},
        ]
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            tempfile.TemporaryDirectory() as dyn_dir,
            mock.patch.object(setup_main, "SETUP_DATA_PATH", Path(tmpdir)),
            mock.patch.object(setup_main.atlantis, "get_game_uuid", return_value="setup-game-1"),
            mock.patch.object(setup_robot, "DYNAMIC_FUNCTIONS_PATH", Path(dyn_dir)),
            mock.patch.object(setup_robot, "setup_packages", return_value=pkgs),
            mock.patch.object(setup_robot, "package_checkout_status", side_effect=fake_checkout),
            mock.patch.object(setup_robot.atlantis, "client_command", side_effect=fake_cmd),
        ):
            for name in ("Media", "Terrain"):
                rdir = Path(dyn_dir) / name / "Robot"
                rdir.mkdir(parents=True)
                (rdir / "main.py").write_text("# stub\n", encoding="utf-8")
            (Path(dyn_dir) / "Greenland").mkdir(parents=True)
            setup_main.record_dialog_check()
            status = asyncio.run(setup_robot.get_status("", "/alice/myServer/Setup"))

        self.assertIn("1. [done] Media", status)
        self.assertIn("2. [done] Terrain", status)
        self.assertIn("3. [done] Greenland", status)
        self.assertIn("All setup steps are done.", status)

    def test_install_package_clones_configured_repo_and_rejects_unknown(self):
        pkgs = [
            {"folder": "Media", "repo": None},
            {"folder": "Greenland", "repo": "https://github.com/ProjectAtlantis-dev/mcp-pkg-greenland"},
        ]

        async def fake_git(path, *args):
            if args and args[0] == "clone":
                target = Path(args[2])
                target.mkdir(parents=True)
                (target / ".git").mkdir()
                return ""
            if args == ("rev-parse", "--short", "HEAD"):
                return "bca4100"
            raise AssertionError(f"Unexpected git call: {path}, {args}")

        with (
            tempfile.TemporaryDirectory() as dyn_dir,
            mock.patch.object(setup_tools, "DYNAMIC_FUNCTIONS_PATH", Path(dyn_dir)),
            mock.patch.object(setup_tools, "setup_packages", return_value=pkgs),
            mock.patch.object(setup_tools, "run_git", side_effect=fake_git),
        ):
            with self.assertRaises(ValueError):
                asyncio.run(setup_tools.install_package("UnknownPkg"))
            with self.assertRaises(ValueError):
                asyncio.run(setup_tools.install_package("Media"))
            msg = asyncio.run(setup_tools.install_package("Greenland"))

        self.assertIn("Installed Greenland (bca4100)", msg)
        self.assertIn("mcp-pkg-greenland", msg)

    def test_list_packages_reports_status_and_remote_counts(self):
        pkgs = [
            {"folder": "Media", "repo": None},
            {"folder": "Terrain", "repo": "https://github.com/ProjectAtlantis-dev/mcp-pkg-terrain"},
            {"folder": "Greenland", "repo": "https://github.com/ProjectAtlantis-dev/mcp-pkg-greenland"},
        ]

        async def fake_checkout(folder, repo):
            if folder == "Greenland":
                return {"installed": False, "path": Path("/fake/Greenland"), "problem": None}
            return {"installed": True, "path": Path("/fake") / folder, "problem": None}

        async def fake_git(path, *args):
            if args == ("rev-parse", "--abbrev-ref", "HEAD"):
                return "main"
            if args == ("rev-parse", "--short", "HEAD"):
                return "365fb5b"
            if args == ("status", "--porcelain"):
                return ""
            if args == ("fetch", "origin"):
                return ""
            if args == ("rev-list", "--left-right", "--count", "HEAD...@{u}"):
                return "0\t2"
            raise AssertionError(f"Unexpected git call: {path}, {args}")

        with (
            mock.patch.object(setup_tools, "setup_packages", return_value=pkgs),
            mock.patch.object(setup_tools, "package_checkout_status", side_effect=fake_checkout),
            mock.patch.object(setup_tools, "has_setup_robot", side_effect=lambda f: f in ("Media", "Terrain")),
            mock.patch.object(setup_tools, "run_git", side_effect=fake_git),
        ):
            items = asyncio.run(setup_tools.list_packages(check_remote=True))

        self.assertEqual([i["folder"] for i in items], ["Media", "Terrain", "Greenland"])
        self.assertTrue(items[0]["bundled"])
        self.assertTrue(items[0]["installed"])
        self.assertEqual(items[1]["branch"], "main")
        self.assertEqual(items[1]["revision"], "365fb5b")
        self.assertFalse(items[1]["dirty"])
        self.assertEqual(items[1]["ahead"], 0)
        self.assertEqual(items[1]["behind"], 2)
        self.assertFalse(items[2]["installed"])

    def test_update_package_fast_forwards_and_refuses_dirty_or_bundled(self):
        pkgs = [
            {"folder": "Media", "repo": None},
            {"folder": "Terrain", "repo": "https://github.com/ProjectAtlantis-dev/mcp-pkg-terrain"},
        ]

        with tempfile.TemporaryDirectory() as dyn_dir:
            terrain_dir = Path(dyn_dir) / "Terrain"
            terrain_dir.mkdir(parents=True)
            req_path = terrain_dir / "requirements.txt"
            req_path.write_text("numpy==1.0\n", encoding="utf-8")

            revs = iter(["365fb5b", "aaaa111"])
            dirty_state = {"val": ""}

            async def fake_checkout(folder, repo):
                return {"installed": True, "path": terrain_dir, "problem": None}

            async def fake_git(path, *args):
                if args == ("status", "--porcelain"):
                    return dirty_state["val"]
                if args == ("rev-parse", "--short", "HEAD"):
                    return next(revs)
                if args == ("pull", "--ff-only"):
                    req_path.write_text("numpy==2.0\n", encoding="utf-8")
                    return "Updating 365fb5b..aaaa111"
                raise AssertionError(f"Unexpected git call: {path}, {args}")

            install_req_mock = mock.AsyncMock()
            with (
                mock.patch.object(setup_tools, "setup_packages", return_value=pkgs),
                mock.patch.object(setup_tools, "package_checkout_status", side_effect=fake_checkout),
                mock.patch.object(setup_tools, "run_git", side_effect=fake_git),
                mock.patch.object(setup_tools, "_install_requirements", new=install_req_mock),
            ):
                with self.assertRaises(ValueError):
                    asyncio.run(setup_tools.update_package("Media"))
                with self.assertRaises(ValueError):
                    asyncio.run(setup_tools.update_package("Unknown"))

                dirty_state["val"] = " M Robot/main.py"
                with self.assertRaises(RuntimeError) as ctx:
                    asyncio.run(setup_tools.update_package("Terrain"))
                self.assertIn("uncommitted changes", str(ctx.exception))

                dirty_state["val"] = ""
                msg = asyncio.run(setup_tools.update_package("Terrain"))

            self.assertIn("Updated Terrain (365fb5b -> aaaa111)", msg)
            self.assertIn("requirements.txt", msg)
            install_req_mock.assert_awaited_once_with(req_path)

    def test_dialog_ux_yes_records_check_per_game(self):
        modal_mock = mock.AsyncMock(return_value=True)
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(setup_main, "SETUP_DATA_PATH", Path(tmpdir)),
            mock.patch.object(setup_tools, "modal_confirm", new=modal_mock),
        ):
            with mock.patch.object(setup_main.atlantis, "get_game_uuid", return_value="game-a"):
                result = asyncio.run(setup_tools.test_dialog_ux())
                steps_a = asyncio.run(setup_main.check_steps())
            with mock.patch.object(setup_main.atlantis, "get_game_uuid", return_value="game-b"):
                steps_b = asyncio.run(setup_main.check_steps())

        modal_mock.assert_awaited_once_with(
            "Can you see this?",
            title="Dialog Check",
            heading="Dialog Check",
            ok_label="Yes",
            cancel_label="No",
        )
        self.assertIn("Yes", result)
        self.assertTrue(steps_a[1]["done"])
        self.assertFalse(steps_b[1]["done"])

    def test_dialog_ux_no_or_dismiss_keeps_step_incomplete(self):
        for exc in (setup_tools.ModalGoBack("No"), setup_tools.ModalDismissed("Closed")):
            with (
                tempfile.TemporaryDirectory() as tmpdir,
                mock.patch.object(setup_main, "SETUP_DATA_PATH", Path(tmpdir)),
                mock.patch.object(setup_main.atlantis, "get_game_uuid", return_value="game-a"),
                mock.patch.object(setup_tools, "modal_confirm", new=mock.AsyncMock(side_effect=exc)),
            ):
                result = asyncio.run(setup_tools.test_dialog_ux())
                steps = asyncio.run(setup_main.check_steps())

            self.assertIn("not verified", result)
            self.assertFalse(steps[1]["done"])

    def test_setup_tools_folder_has_no_terrain_installer(self):
        install_file = PYTHON_SERVER / "dynamic_functions" / "Setup" / "Robot" / "Tools" / "install.py"
        self.assertFalse(install_file.exists())


class MediaVisionServerTests(unittest.TestCase):
    def test_check_caption_server_instructs_tool_call_when_stopped(self):
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(media_robot, "CHECKS_PATH", Path(tmpdir) / "checks.json"),
            mock.patch.object(media_robot, "dotenv_values", return_value={"CAPTION_BASE_URL": "http://127.0.0.1:8093/v1"}),
            mock.patch.object(media_robot, "http_get", new=mock.AsyncMock(side_effect=urllib.error.URLError("refused"))),
            mock.patch.object(media_robot, "vision_server_pid", return_value=None),
        ):
            result = asyncio.run(media_robot._check_caption_server())

        self.assertIn("start_vision_server", result["fix"])
        self.assertNotIn("open a new terminal", result["fix"])

    def test_check_caption_server_stays_done_after_handoff(self):
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(media_robot, "CHECKS_PATH", Path(tmpdir) / "checks.json"),
            mock.patch.object(media_robot, "dotenv_values", return_value={"CAPTION_BASE_URL": "http://127.0.0.1:8093/v1"}),
            mock.patch.object(media_robot, "http_get", new=mock.AsyncMock(side_effect=urllib.error.URLError("refused"))),
            mock.patch.object(media_robot, "vision_server_pid", return_value=None),
        ):
            media_robot.CHECKS_PATH.write_text(
                json.dumps({"visionServer": {"handedOffAt": "2026-12-14T18:00:00+00:00"}}),
                encoding="utf-8",
            )
            result = asyncio.run(media_robot._check_caption_server())

        self.assertIsNone(result["fix"])
        self.assertIn("shut down", result["state"])

    def test_check_caption_server_reports_starting_when_pid_exists(self):
        with (
            mock.patch.object(media_robot, "dotenv_values", return_value={"CAPTION_BASE_URL": "http://127.0.0.1:8093/v1"}),
            mock.patch.object(media_robot, "http_get", new=mock.AsyncMock(side_effect=urllib.error.URLError("refused"))),
            mock.patch.object(media_robot, "vision_server_pid", return_value=4242),
        ):
            result = asyncio.run(media_robot._check_caption_server())

        self.assertIn("starting up", result["state"])
        self.assertNotIn("start_vision_server", result["fix"])

    def test_media_status_offers_shutdown_when_setup_vision_server_running(self):
        done_steps = [{"name": f"step {i}", "done": True, "waitsOn": None, "state": "ok", "fix": None} for i in range(1, 6)]
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(media_robot, "CHECKS_PATH", Path(tmpdir) / "checks.json"),
            mock.patch.object(media_robot, "check_steps", new=mock.AsyncMock(return_value=done_steps)),
            mock.patch.object(media_robot, "vision_server_pid", return_value=7777),
        ):
            media_robot.CHECKS_PATH.write_text(
                json.dumps({"visionServer": {"pgid": 7777, "startedBySetup": True}}),
                encoding="utf-8",
            )
            status = asyncio.run(media_robot.get_status("", "/alice/myServer/Setup"))

        self.assertIn("Media is set up.", status)
        self.assertIn("stop_vision_server", status)
        self.assertIn(str(media_robot.RUN_VISION_PATH), status)

    def test_media_status_does_not_offer_shutdown_after_handoff(self):
        done_steps = [{"name": f"step {i}", "done": True, "waitsOn": None, "state": "ok", "fix": None} for i in range(1, 6)]
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(media_robot, "CHECKS_PATH", Path(tmpdir) / "checks.json"),
            mock.patch.object(media_robot, "check_steps", new=mock.AsyncMock(return_value=done_steps)),
            mock.patch.object(media_robot, "vision_server_pid", return_value=None),
        ):
            media_robot.CHECKS_PATH.write_text(
                json.dumps({"visionServer": {"handedOffAt": "2026-12-14T18:00:00+00:00"}}),
                encoding="utf-8",
            )
            status = asyncio.run(media_robot.get_status("", "/alice/myServer/Setup"))

        self.assertIn("Media is set up.", status)
        self.assertNotIn("stop_vision_server", status)

    def test_check_upload_and_vision_requests_upload_when_empty(self):
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(media_robot.atlantis, "get_caller", return_value="alice"),
            mock.patch.object(media_robot, "media_folder", return_value=Path(tmpdir) / "images"),
        ):
            result = asyncio.run(media_robot._check_upload_and_vision())

        self.assertIsNotNone(result["fix"])
        self.assertIn("@$Media/upload", result["fix"])

    def test_check_upload_and_vision_waits_for_caption_sidecar(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            images_dir = Path(tmpdir) / "images"
            images_dir.mkdir()
            (images_dir / "abc_asuka.jpg").write_bytes(b"fake-jpg")
            with (
                mock.patch.object(media_robot.atlantis, "get_caller", return_value="alice"),
                mock.patch.object(media_robot, "media_folder", return_value=images_dir),
            ):
                result = asyncio.run(media_robot._check_upload_and_vision())

        self.assertIsNotNone(result["fix"])
        self.assertIn("still being scanned", result["state"])

    def test_check_upload_and_vision_done_when_captioned(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            images_dir = Path(tmpdir) / "images"
            images_dir.mkdir()
            img = images_dir / "abc_asuka.jpg"
            img.write_bytes(b"fake-jpg")
            img.with_name(img.name + ".json").write_text(
                json.dumps({"description": "An anime figurine in a white dress.", "model": "qwen3-vl-8b"}),
                encoding="utf-8",
            )
            with (
                mock.patch.object(media_robot.atlantis, "get_caller", return_value="alice"),
                mock.patch.object(media_robot, "media_folder", return_value=images_dir),
            ):
                result = asyncio.run(media_robot._check_upload_and_vision())

        self.assertIsNone(result["fix"])
        self.assertIn("abc_asuka.jpg", result["state"])
        self.assertIn("qwen3-vl-8b", result["state"])

    def test_start_vision_server_spawns_run_vision_and_waits_for_health(self):
        fake_proc = mock.Mock()
        fake_proc.pid = 7777
        fake_proc.poll.return_value = None
        http_get = mock.AsyncMock(side_effect=[
            urllib.error.URLError("refused"),
            (503, b"loading"),
            (200, b'{"status":"ok"}'),
        ])
        with tempfile.TemporaryDirectory() as tmpdir:
            run_vision_path = Path(tmpdir) / "runVision"
            with (
                mock.patch.object(media_setup, "CHECKS_PATH", Path(tmpdir) / "checks.json"),
                mock.patch.object(media_setup, "caption_configured", return_value=True),
                mock.patch.object(media_setup, "LLAMA_SERVER_PATH", Path(tmpdir) / "llama-server"),
                mock.patch.object(media_setup, "RUN_VISION_PATH", run_vision_path),
                mock.patch.object(media_setup, "vision_download_state", return_value={"done": True, "pid": None, "state": "ok"}),
                mock.patch.object(media_setup, "vision_server_pid", return_value=None),
                mock.patch.object(media_setup, "http_get", new=http_get),
                mock.patch.object(media_setup.atlantis, "client_log", new=mock.AsyncMock()),
                mock.patch.object(media_setup.subprocess, "Popen", return_value=fake_proc) as popen_mock,
                mock.patch.object(media_setup.asyncio, "sleep", new=mock.AsyncMock()),
            ):
                media_setup.LLAMA_SERVER_PATH.write_text("", encoding="utf-8")
                run_vision_path.write_text("#!/bin/bash\n", encoding="utf-8")
                message = asyncio.run(media_setup.start_vision_server())
                saved = json.loads(media_setup.CHECKS_PATH.read_text(encoding="utf-8"))

        self.assertIn("Started the vision server", message)
        self.assertIn("listening at", message)
        self.assertTrue(saved["visionServer"]["startedBySetup"])
        self.assertEqual(saved["visionServer"]["pgid"], 7777)
        popen_mock.assert_called_once_with(
            ["bash", str(run_vision_path)],
            cwd=str(run_vision_path.parent),
            stdin=media_setup.subprocess.DEVNULL,
            stdout=media_setup.subprocess.DEVNULL,
            stderr=media_setup.subprocess.DEVNULL,
            start_new_session=True,
        )

    def test_stop_vision_server_kills_setup_session_and_records_handoff(self):
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(media_setup, "CHECKS_PATH", Path(tmpdir) / "checks.json"),
            mock.patch.object(media_setup, "http_get", new=mock.AsyncMock(return_value=(200, b"ok"))),
            mock.patch.object(media_setup, "vision_server_pid", side_effect=[7778, None]),
            mock.patch.object(media_setup.os, "getpgid", return_value=7777),
            mock.patch.object(media_setup.os, "killpg") as killpg_mock,
            mock.patch.object(media_setup.os, "kill") as kill_mock,
            mock.patch.object(media_setup.asyncio, "sleep", new=mock.AsyncMock()),
        ):
            media_setup.CHECKS_PATH.write_text(
                json.dumps({"visionServer": {"pgid": 7777, "startedBySetup": True}}),
                encoding="utf-8",
            )
            message = asyncio.run(media_setup.stop_vision_server())
            saved = json.loads(media_setup.CHECKS_PATH.read_text(encoding="utf-8"))

        killpg_mock.assert_called_once_with(7777, signal.SIGTERM)
        kill_mock.assert_not_called()
        self.assertIn("Stopped the vision server", message)
        self.assertIn(str(media_setup.RUN_VISION_PATH), message)
        self.assertIn("handedOffAt", saved["visionServer"])
        self.assertNotIn("startedBySetup", saved["visionServer"])

    def test_stop_vision_server_kills_only_pid_when_not_started_by_setup(self):
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(media_setup, "CHECKS_PATH", Path(tmpdir) / "checks.json"),
            mock.patch.object(media_setup, "http_get", new=mock.AsyncMock(return_value=(200, b"ok"))),
            mock.patch.object(media_setup, "vision_server_pid", side_effect=[9001, None]),
            mock.patch.object(media_setup.os, "getpgid", return_value=9000),
            mock.patch.object(media_setup.os, "killpg") as killpg_mock,
            mock.patch.object(media_setup.os, "kill") as kill_mock,
            mock.patch.object(media_setup.asyncio, "sleep", new=mock.AsyncMock()),
        ):
            message = asyncio.run(media_setup.stop_vision_server())

        killpg_mock.assert_not_called()
        kill_mock.assert_called_once_with(9001, signal.SIGTERM)
        self.assertIn("Stopped the vision server", message)

    def test_start_vision_server_noop_when_already_running(self):
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(media_setup, "caption_configured", return_value=True),
            mock.patch.object(media_setup, "LLAMA_SERVER_PATH", Path(tmpdir) / "llama-server"),
            mock.patch.object(media_setup, "RUN_VISION_PATH", Path(tmpdir) / "runVision"),
            mock.patch.object(media_setup, "vision_download_state", return_value={"done": True, "pid": None, "state": "ok"}),
            mock.patch.object(media_setup, "http_get", new=mock.AsyncMock(return_value=(200, b"ok"))),
            mock.patch.object(media_setup.subprocess, "Popen") as popen_mock,
        ):
            media_setup.LLAMA_SERVER_PATH.write_text("", encoding="utf-8")
            media_setup.RUN_VISION_PATH.write_text("#!/bin/bash\n", encoding="utf-8")
            message = asyncio.run(media_setup.start_vision_server())

        self.assertIn("already running", message)
        popen_mock.assert_not_called()

    def test_start_vision_server_raises_when_process_exits_early(self):
        fake_proc = mock.Mock()
        fake_proc.poll.return_value = 1
        fake_proc.returncode = 1
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(media_setup, "caption_configured", return_value=True),
            mock.patch.object(media_setup, "LLAMA_SERVER_PATH", Path(tmpdir) / "llama-server"),
            mock.patch.object(media_setup, "RUN_VISION_PATH", Path(tmpdir) / "runVision"),
            mock.patch.object(media_setup, "RUN_VISION_LOG_PATH", Path(tmpdir) / "runVision.log"),
            mock.patch.object(media_setup, "vision_download_state", return_value={"done": True, "pid": None, "state": "ok"}),
            mock.patch.object(media_setup, "vision_server_pid", return_value=None),
            mock.patch.object(media_setup, "http_get", new=mock.AsyncMock(side_effect=urllib.error.URLError("refused"))),
            mock.patch.object(media_setup.atlantis, "client_log", new=mock.AsyncMock()),
            mock.patch.object(media_setup.subprocess, "Popen", return_value=fake_proc),
        ):
            media_setup.LLAMA_SERVER_PATH.write_text("", encoding="utf-8")
            media_setup.RUN_VISION_PATH.write_text("#!/bin/bash\n", encoding="utf-8")
            media_setup.RUN_VISION_LOG_PATH.write_text("fatal: out of memory\n", encoding="utf-8")
            with self.assertRaises(RuntimeError) as ctx:
                asyncio.run(media_setup.start_vision_server())

        self.assertIn("exited before becoming ready", str(ctx.exception))
        self.assertIn("fatal: out of memory", str(ctx.exception))


class MediaTypeSafeKeyTests(unittest.TestCase):
    def test_check_typesafe_key_instructs_input_dialog_and_accepting_pasted_key(self):
        with mock.patch.object(media_robot, "typesafe_key", return_value=None):
            result = asyncio.run(media_robot._check_typesafe_key())

        self.assertIn("open_typesafe_console", result["fix"])
        self.assertIn("prompt_typesafe_key", result["fix"])
        self.assertIn("save_typesafe_key", result["fix"])
        self.assertNotIn("never to paste", result["fix"].lower())

    def test_prompt_typesafe_key_opens_password_modal_and_saves_verified_key(self):
        class FakeResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps({"models": [{"name": "jev-latest"}]}).encode("utf-8")

        raw_key = "apikey_modal_secret_456"
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            checks_path = Path(tmpdir) / "checks.json"
            env_path.write_text("OPENROUTER_API_KEY=sk-or-keep\n", encoding="utf-8")
            modal_mock = mock.AsyncMock(return_value=f"TYPESAFE_API_KEY={raw_key}")
            with (
                mock.patch.object(media_setup, "JEV_ENV_PATH", env_path),
                mock.patch.object(media_setup, "CHECKS_PATH", checks_path),
                mock.patch.object(media_setup, "modal_string", new=modal_mock),
                mock.patch.object(media_setup.urllib.request, "urlopen", return_value=FakeResponse()),
            ):
                message = asyncio.run(media_setup.prompt_typesafe_key())
            env_text = env_path.read_text(encoding="utf-8")
            saved_checks = json.loads(checks_path.read_text(encoding="utf-8"))

        self.assertEqual(modal_mock.await_args.kwargs["input_type"], "password")
        self.assertEqual(modal_mock.await_args.kwargs["autocomplete"], "off")
        self.assertIn("OPENROUTER_API_KEY=sk-or-keep", env_text)
        self.assertIn(f"TYPESAFE_API_KEY={raw_key}", env_text)
        self.assertEqual(saved_checks["typesafeKey"]["digest"], media_robot.key_digest(raw_key))
        self.assertIn("jev-latest", message)
        self.assertNotIn(raw_key, message)

    def test_prompt_typesafe_key_handles_modal_dismissed(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            with (
                mock.patch.object(media_setup, "JEV_ENV_PATH", env_path),
                mock.patch.object(
                    media_setup,
                    "modal_string",
                    new=mock.AsyncMock(side_effect=media_setup.ModalDismissed("closed")),
                ),
            ):
                message = asyncio.run(media_setup.prompt_typesafe_key())
            self.assertFalse(env_path.exists())

        self.assertIn("closed", message)

    def test_save_typesafe_key_normalizes_verifies_and_preserves_env(self):
        class FakeResponse:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps({"models": [{"name": "jev-latest"}]}).encode("utf-8")

        raw_key = "apikey_test_secret_123"
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(media_setup, "JEV_ENV_PATH", Path(tmpdir) / ".env"),
            mock.patch.object(media_setup, "CHECKS_PATH", Path(tmpdir) / "checks.json"),
            mock.patch.object(media_setup.urllib.request, "urlopen", return_value=FakeResponse()) as urlopen_mock,
        ):
            media_setup.JEV_ENV_PATH.write_text("OPENROUTER_API_KEY=sk-or-keep\n", encoding="utf-8")
            message = asyncio.run(media_setup.save_typesafe_key(f'  TYPESAFE_API_KEY="{raw_key}"  '))
            env_text = media_setup.JEV_ENV_PATH.read_text(encoding="utf-8")
            saved_checks = json.loads(media_setup.CHECKS_PATH.read_text(encoding="utf-8"))

        req = urlopen_mock.call_args.args[0]
        self.assertEqual(req.get_header("Authorization"), f"Bearer {raw_key}")
        self.assertIn("OPENROUTER_API_KEY=sk-or-keep", env_text)
        self.assertIn(f"TYPESAFE_API_KEY={raw_key}", env_text)
        self.assertEqual(saved_checks["typesafeKey"]["digest"], media_robot.key_digest(raw_key))
        self.assertIn("jev-latest", message)
        self.assertNotIn(raw_key, message)

    def test_save_typesafe_key_rejects_401_without_writing_env(self):
        err = urllib.error.HTTPError(
            media_setup.TYPESAFE_MODELS_URL, 401, "Unauthorized", hdrs=None, fp=None
        )
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            mock.patch.object(media_setup, "JEV_ENV_PATH", Path(tmpdir) / ".env"),
            mock.patch.object(media_setup, "CHECKS_PATH", Path(tmpdir) / "checks.json"),
            mock.patch.object(media_setup.urllib.request, "urlopen", side_effect=err),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                asyncio.run(media_setup.save_typesafe_key("apikey_bad"))
            self.assertFalse(media_setup.JEV_ENV_PATH.exists())
            self.assertFalse(media_setup.CHECKS_PATH.exists())

        self.assertIn("HTTP 401", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
