"""Offline RC25 transport contract; no credentials or Telegram connections."""
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from edzbot.telegram_publish_transport_v2 import TelegramPublisherTransport

class TestUploadV25(unittest.IsolatedAsyncioTestCase):
    async def test_configured_parts_and_default(self):
        bot=SimpleNamespace(upload_file=AsyncMock(return_value="media"))
        transport=TelegramPublisherTransport(bot,None,None,-1,None)
        prepared=SimpleNamespace(path=Path("/offline/test.edz"))
        for value in ("128","256","512","auto"):
            with self.subTest(value=value), patch.dict(os.environ,{"EDZ_UPLOAD_PART_KIB_V25":value}):
                bot.upload_file.reset_mock()
                self.assertEqual(await transport._upload_ack_media_v25(prepared),"media")
                kwargs={} if value=="auto" else {"part_size_kb":int(value)}
                bot.upload_file.assert_awaited_once_with(str(prepared.path),**kwargs)

    async def test_invalid_parts_do_not_upload(self):
        bot=SimpleNamespace(upload_file=AsyncMock())
        transport=TelegramPublisherTransport(bot,None,None,-1,None)
        prepared=SimpleNamespace(path=Path("/offline/test.edz"))
        for value in ("0","513","1024","bad"):
            with self.subTest(value=value), patch.dict(os.environ,{"EDZ_UPLOAD_PART_KIB_V25":value}):
                with self.assertRaises(ValueError):
                    await transport._upload_ack_media_v25(prepared)
        bot.upload_file.assert_not_awaited()

    async def test_ack_path_preserves_metadata_and_admission(self):
        from unittest.mock import Mock
        prepared=SimpleNamespace(path=Path("/offline/test.edz"),size=40*1024**2,
            filename="test.edz",check=Mock(),check_identity=Mock(),caption=lambda token:"caption")
        msg=SimpleNamespace(chat_id=-1,id=123,document=SimpleNamespace(size=prepared.size),
                            file=SimpleNamespace(name=prepared.filename),raw_text="caption")
        bot=SimpleNamespace(upload_file=AsyncMock(return_value="media"),send_file=AsyncMock(return_value=msg))
        pacer=SimpleNamespace(check=Mock(),wait=AsyncMock())
        transport=TelegramPublisherTransport(bot,"peer",None,-1,pacer)
        transport._reuse_media=AsyncMock(return_value=None)
        with patch.dict(os.environ,{"EDZ_UPLOAD_PART_KIB_V25":"512","EDZ_UPLOAD_METRICS_V25":"true"}):
            with self.assertLogs("edzbot.telegram_publish_transport_v2",level="WARNING") as logs:
                ack=await transport.send_ack_prepared(-1,prepared,"token")
        bot.upload_file.assert_awaited_once_with(str(prepared.path),part_size_kb=512)
        pacer.check.assert_called_once()
        pacer.wait.assert_awaited_once_with(validate=prepared.check)
        bot.send_file.assert_awaited_once()
        self.assertEqual(ack.message_id,123)
        self.assertEqual(ack.size_bytes,prepared.size)
        self.assertIn("transfer_ms=",logs.output[0])
        self.assertNotIn("/offline/",logs.output[0])
