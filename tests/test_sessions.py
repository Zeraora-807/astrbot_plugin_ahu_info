"""Run with python -m unittest discover -s tests. No AstrBot host or network."""
import asyncio
import importlib
import logging
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

root = Path(__file__).resolve().parents[1]
star = SimpleNamespace(Context=object, Star=type("Star", (), {"__init__": lambda *a: None}),
                       register=lambda *a: lambda cls: cls)
api = SimpleNamespace(logger=logging.getLogger("ahu-test"), message_components=Mock())
with patch.dict(sys.modules, {
    "astrbot": SimpleNamespace(api=api),
    "astrbot.api": api,
    "astrbot.api.star": star,
    "astrbot.api.event": SimpleNamespace(
        AstrMessageEvent=object, filter=SimpleNamespace(regex=lambda _: lambda method: method)),
    "astrbot.api.message_components": api.message_components,
}), patch.object(sys, "path", [str(root.parent), *sys.path]):
    plugin = importlib.import_module(root.name + ".main")


def event(platform="qq", group=None):
    return SimpleNamespace(
        message_str="绑定安大 sample dummy", message_obj=SimpleNamespace(group_id=group),
        get_sender_id=lambda: "42", get_platform_id=lambda: platform, plain_result=str,
    )


async def collect(stream):
    return [item async for item in stream]


class Sessions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.file = Path(temp.name) / "user_bindings.json"
        self.file.write_text('{"42":{"username":"old","password":"old"}}')
        self.enterContext(patch.object(plugin, "DATA_DIR", self.file.parent))
        self.bot = plugin.AhuInfoPlugin(None)
        self.bot._status_card = AsyncMock(return_value="ok")
        self.addAsyncCleanup(self.bot.terminate)
        self.client = Mock(password="dummy", logged_in=True)
        self.bot._new_client = Mock(return_value=self.client)

    async def test_no_legacy_read_or_password_write_and_unbind(self):
        before = self.file.read_bytes()
        self.assertIsNone(self.bot._client(event()))
        await collect(self.bot.bind_account(event()))
        self.assertEqual(self.client.password, "")
        self.assertIs(self.bot._client(event()), self.client)
        self.assertIsNone(self.bot._client(event("other")))
        await collect(self.bot.unbind_account(event()))
        self.assertIsNone(self.bot._client(event()))
        self.client.session.close.assert_called_once()
        self.assertEqual(self.file.read_bytes(), before)

    async def test_expiry_and_restart(self):
        with patch.object(plugin, "SESSION_SECONDS", 0):
            await collect(self.bot.bind_account(event()))
        self.assertIsNone(self.bot._client(event()))
        await collect(self.bot.bind_account(event()))
        await self.bot.terminate()
        self.assertIsNone(self.bot._client(event()))
        self.assertEqual(self.client.session.close.call_count, 2)

    async def test_group_and_failed_login_do_not_echo_credentials(self):
        await collect(self.bot.bind_account(event(group="room")))
        self.bot._new_client.assert_not_called()
        self.client.check_login.side_effect = ValueError("sample dummy")
        with self.assertLogs("ahu-test") as log:
            result = await collect(self.bot.bind_account(event()))
        self.assertNotIn("dummy", str(log.output) + str(result))
        self.assertEqual(self.client.password, "")
        self.client.session.close.assert_called_once()
        self.assertIsNone(self.bot._client(event()))

    async def test_unbind_supersedes_pending_login(self):
        future = asyncio.get_running_loop().create_future()
        with patch.object(plugin.asyncio, "to_thread", return_value=future, new_callable=Mock):
            task = asyncio.create_task(collect(self.bot.bind_account(event())))
            await asyncio.sleep(0)
            await collect(self.bot.unbind_account(event()))
            future.set_result(self.client)
            self.assertEqual(await task, [])
        self.client.session.close.assert_called_once()
        self.assertIsNone(self.bot._client(event()))
