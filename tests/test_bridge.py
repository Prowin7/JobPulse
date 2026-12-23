import os
import unittest
from unittest.mock import patch

import deploy_telegram
import poll
import telegram_bridge as bridge


@patch.dict(os.environ, TELEGRAM_BOT_TOKEN="test", TELEGRAM_CHAT_ID="123")
class BridgeTests(unittest.TestCase):
    @patch.object(poll, "telegram_call")
    @patch.object(poll, "process_actions")
    def test_poll_only_without_webhook(self, process, api):
        with patch.object(poll, "WORKER", None):
            api.return_value = {"url": ""}
            poll.receive_actions()
            process.assert_called_once_with([])
            host = "https://job-alert-telegram-0123456789.example.workers.dev"
            url = bridge.endpoint(host)
            self.assertEqual(bridge.trusted(url), host)
            api.return_value = {"url": url.replace("example", "other")}
            poll.receive_actions()
            self.assertIsNone(poll.WORKER)
            process.assert_called_once()

    @patch.object(deploy_telegram, "telegram")
    @patch.object(deploy_telegram, "cf")
    def test_preserve_foreign_webhook(self, cf, telegram):
        telegram.return_value = {"url": "https://other.example/bot"}
        with self.assertRaises(SystemExit):
            deploy_telegram.main()
        cf.assert_not_called()
        telegram.assert_called_once_with("getWebhookInfo")
