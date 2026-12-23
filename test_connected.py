from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import Mock, patch
from engine import plan, Item, Rule
from connected import ConnectedERP, ConnectionLost
import api


class TestConnected(TestCase):
    def test_dates(self):
        now = datetime(2026, 12, 22, 12)
        prior = now - timedelta(days=2)
        items = [Item("a", "b", "单件", "双面格", "标准", 1, prior)]
        self.assertEqual(plan(items, [Rule(minimum=1)], now)[2], ["a"])
        self.assertEqual(
            len(plan(items, [Rule(minimum=1)], now, period=(prior, now))[0]), 1
        )
        self.assertEqual(
            plan(
                items,
                [Rule(minimum=1)],
                now,
                period=(prior + timedelta(seconds=1), now),
            )[2],
            ["a"],
        )
        with patch("api.httpx.Client") as c:
            client = c.return_value.__enter__.return_value
            client.post.return_value.json.return_value = {"code": 0, "data": []}
            api.fetch("demo", now, lambda: None, period=(prior, now))
            args = client.post.call_args.kwargs["json"]
            self.assertEqual(args["timeBegin"], prior.astimezone().isoformat())
            self.assertEqual(args["timeEnd"], now.astimezone().isoformat())

    def test_changed(self):
        e = object.__new__(ConnectedERP)
        e.scope = {
            "factory": "a",
            "dates": ["2026-12-20 12:00:00", "2026-12-22 12:00:00"],
        }
        e.display = Mock()
        e.call = Mock(return_value={**e.scope, "factory": "b"})
        with self.assertRaises(ConnectionLost):
            e.ensure_scope()
        e.call.assert_called_once_with("status")
