"""Cloud disconnect must fail pending awaitables and cancel running cloud tool tasks."""
import asyncio
import sys
import unittest
from pathlib import Path

from mcp.shared.exceptions import McpError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server


class CloudDisconnectCleanupTests(unittest.IsolatedAsyncioTestCase):
    def _make_bare_server(self) -> server.DynamicAdditionServer:
        srv = object.__new__(server.DynamicAdditionServer)
        srv.awaitable_requests = {}
        srv.awaitable_request_clients = {}
        srv.running_tool_tasks = {}
        srv.running_tool_clients = {}
        return srv

    async def test_cancel_pending_for_client_only_affects_dropped_client(self):
        srv = self._make_bare_server()
        loop = asyncio.get_running_loop()

        cloud_id = "cloud_123_456"
        other_id = "ws_127.0.0.1_999"

        cloud_future = loop.create_future()
        other_future = loop.create_future()
        srv.awaitable_requests["corr-cloud"] = cloud_future
        srv.awaitable_request_clients["corr-cloud"] = cloud_id
        srv.awaitable_requests["corr-other"] = other_future
        srv.awaitable_request_clients["corr-other"] = other_id

        cleanup_ran = False

        async def blocked_cloud_tool():
            nonlocal cleanup_ran
            try:
                await asyncio.sleep(60)
            finally:
                cleanup_ran = True

        async def blocked_other_tool():
            await asyncio.sleep(60)

        cloud_task = asyncio.create_task(blocked_cloud_tool())
        other_task = asyncio.create_task(blocked_other_tool())
        srv.running_tool_tasks["req-cloud"] = cloud_task
        srv.running_tool_clients["req-cloud"] = cloud_id
        srv.running_tool_tasks["req-other"] = other_task
        srv.running_tool_clients["req-other"] = other_id
        await asyncio.sleep(0)

        try:
            cancelled_awaitables, cancelled_tasks = srv.cancel_pending_for_client(
                cloud_id, reason="Cloud server disconnected"
            )
            self.assertEqual(cancelled_awaitables, 1)
            self.assertEqual(cancelled_tasks, 1)

            with self.assertRaises(McpError) as ctx:
                await cloud_future
            self.assertIn("Cloud server disconnected", str(ctx.exception))
            self.assertNotIn("corr-cloud", srv.awaitable_requests)
            self.assertNotIn("corr-cloud", srv.awaitable_request_clients)

            with self.assertRaises(asyncio.CancelledError):
                await cloud_task
            self.assertTrue(cleanup_ran)

            # Unrelated client's work stays untouched.
            self.assertFalse(other_future.done())
            self.assertFalse(other_task.done())
            self.assertIn("corr-other", srv.awaitable_requests)
            self.assertIn("req-other", srv.running_tool_tasks)
        finally:
            other_task.cancel()
            try:
                await other_task
            except asyncio.CancelledError:
                pass

    async def test_service_client_disconnect_uses_stable_client_id(self):
        srv = self._make_bare_server()
        sc = object.__new__(server.ServiceClient)
        sc.mcp_server = srv
        sc._creation_time = 1700000000

        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        srv.awaitable_requests["corr-1"] = fut
        srv.awaitable_request_clients["corr-1"] = sc.client_id

        cancelled_awaitables, cancelled_tasks = sc._cancel_pending_requests(
            "Cloud server disconnected"
        )
        self.assertEqual((cancelled_awaitables, cancelled_tasks), (1, 0))
        with self.assertRaises(McpError):
            await fut


if __name__ == "__main__":
    unittest.main()
