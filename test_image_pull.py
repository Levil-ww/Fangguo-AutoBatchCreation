from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from engine import Store
from image_pull import completed, eligible, images, inspect_tool, remember_printed
from pull_queue import PullQueue


class PullTests(TestCase):
    def test_eligibility(self):
        rows = [dict(no=str(i), scheme="UV:生产", time=str(9-i), mapped=d, total=t, printed=0)
                for i,(d,t) in enumerate([(36,39),(72,72),(36,36),(0,0),(40,39)])]
        rows.extend([dict(rows[2],scheme="UV:货架成品"),dict(no="9",scheme="生产",qty=72),
                     dict(rows[2],printed=None),dict(rows[2],printed=1),dict(rows[2],printed=36)])
        self.assertEqual([r["no"] for r in eligible(rows)], ["2","1"])

    def test_scan_hidden_edit(self):
        import win32gui as w
        from image_pull import Tool, read
        h = w.CreateWindow("EDIT", "", 0, 0, 0, 120, 40, 0, 0, 0, None)
        self.addCleanup(w.DestroyWindow, h)
        tool = Tool.__new__(Tool)
        tool.scan = h
        tool.send("26122928")
        self.assertEqual(read(h), "26122928")
        for msg in (256, 257):
            self.assertEqual(w.PeekMessage(h, 256, 257, 1)[1][:3], (h, msg, 13))

    def test_completion_after_batch_start(self):
        start = "【拉图】，批次号:26122901属于菲林壳!\r\n批次号目录【创建成功】目录：E:\\图\\26122901(单件-吸水皮革)\r\n"
        end = "16:16:16 ==> 拉图完成：  当前预计拉取图片：【70】    空白图：【0】"
        self.assertTrue(completed(start + "条码状态为【已作废】\n" + end, "26122901", 70))
        self.assertFalse(completed(end, "26122901", 70))
        self.assertFalse(completed(start + end, "26122902", 70))
        self.assertFalse(completed(start + start.replace("901","902") + end, "26122901", 70))
        self.assertFalse(completed(start + end + "26122902", "26122901", 70))
        with self.assertRaises(ValueError):
            completed(start + end.replace("【0】","【1】"), "26122901", 70)

    def test_files(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)/"26122928(多件-双面格)"
            path.mkdir()
            (path/"1.JPG").write_bytes(b"1")
            (path/"2.jpg").touch()
            (path/"3.txt").write_bytes(b"3")
            self.assertEqual(images(temp,"26122928"),1)
            self.assertIsNone(images(temp,"2612292"))

    @patch("image_pull.Tool")
    def test_confirm(self, tool):
        t = tool.return_value
        with TemporaryDirectory() as temp:
            t.root = temp
            path = Path(temp)/"26122928(多件-双面格)"
            path.mkdir()
            for i in range(36):
                (path/f"{i}.jpg").write_bytes(b"file")
            log = "13:31:09 ==> 拉图完成： 当前预计拉取图片：【36】 空白图：【0】26122928"
            t.log = log
            active = dict(offset=len(log),no="26122928",total=36)
            self.assertEqual(inspect_tool(active),(36,False))
            self.assertFalse(completed(log,"26122929",36))
            t.log += "\n"+log
            self.assertEqual(inspect_tool(active),(36,True))
            (path/"1.jpg").unlink()
            with self.assertRaises(ValueError):
                inspect_tool(active)
            for bad in (log.replace("【0】","【1】"),log.replace("【36】","【39】")):
                with self.assertRaises(ValueError):
                    completed(bad,"26122928",36)

    def make_queue(self):
        q = PullQueue.__new__(PullQueue)
        q.window = Mock(batch_running=False)
        q.window.batch_last = datetime.now()
        q.sync_consumed = False
        q.window.webstate.text.return_value = "已登录"
        q.window.worker.factory_id = q.factory = "123"
        q.day = str(datetime.now().date())
        q.view = q.window.overview
        q.key = "test"
        q.store = Store(":memory:")
        self.addCleanup(q.store.db.close)
        q.ready = q.enabled = True
        q.active = q.future = None
        q.records = {}
        q.target = [1,"test","path"]
        q.timer = Mock()
        q.run = Mock()
        rows = [dict(no=no,scheme="UV:生产",mapped=36,total=36,time=no,printed=0) for no in ["1","2"]]
        q.store.put("latest_batch_list",dict(factory=q.factory,day=q.day,rows=rows))
        return q

    def test_printed_before_mapping_complete(self):
        q = self.make_queue()
        rows = [dict(no=no, scheme="UV:生产", mapped=n, total=n+1, printed=n, time=no)
                for no,n in [("26123118",48), ("26123120",68)]]
        data = dict(factory=q.factory, day=q.day, rows=rows)
        remember_printed(q.store, q.day, data)
        complete = dict(data, rows=[dict(r, mapped=r["total"], printed=0) for r in rows])
        other = dict(complete, factory="456", rows=[dict(r) for r in complete["rows"]])
        remember_printed(q.store, q.day, other)
        self.assertEqual(len(eligible(other["rows"])), 2)
        remember_printed(q.store, q.day, complete)
        for snapshot in (data, complete):
            q.store.put("latest_batch_list", snapshot)
            q.advance()
            q.run.assert_not_called()

    def test_printed_while_checking_directory(self):
        q = self.make_queue()
        q.advance()
        snapshot = q.store.get("latest_batch_list", {})
        snapshot["rows"][0]["printed"] = 1
        q.store.put("latest_batch_list", snapshot)
        q.prepare((None, 100))
        self.assertIsNone(q.active)
        q.sync_consumed = False
        q.advance()
        self.assertEqual(q.row["no"], "2")

    def test_recheck_after_void(self):
        for mapped, printed in [(47,47), (47,0), (48,0)]:
            q = self.make_queue()
            row = dict(no="26123118", time="10:31:06", scheme="生产", mapped=49, total=49, printed=0)
            snapshot = dict(factory=q.factory, day=q.day, rows=[row])
            q.store.put("latest_batch_list", snapshot)
            q.window.batch_last -= timedelta(seconds=11)
            q.advance()
            q.window.sync_batch_list.assert_called_once_with(True)
            q.run.assert_not_called()
            row.update(mapped=mapped, total=48, printed=printed)
            q.store.put("latest_batch_list", snapshot)
            q.window.batch_last = datetime.now()
            q.advance()
            if mapped == 48:
                q.prepare((None, 100))
                self.assertEqual(q.active["total"], 48)
            else:
                q.run.assert_not_called()

    def test_expired_during_directory_check(self):
        q = self.make_queue()
        q.advance()
        q.window.batch_last -= timedelta(seconds=11)
        q.prepare((None, 100))
        self.assertIsNone(q.active)
        q.advance()
        q.window.sync_batch_list.assert_called_once_with(True)

    def test_close_tracks_only_submitted_batch(self):
        from concurrent.futures import Future
        q = self.make_queue()
        q.row = dict(no="26122905", total=71)
        q.active = dict(q.row, start=datetime.now().timestamp())
        q.store.put("pull_active", q.active)
        q.record("26122905", "提交中 0/71")
        q.future = Future()
        q.callback = q.progress
        q.toggle()
        self.assertFalse(q.enabled)
        q.timer.stop.assert_not_called()
        q.future.set_result((52,False))
        q.tick()
        self.assertEqual(q.records["26122905"], "拉图中 52/71")
        q.tick()
        self.assertEqual(q.run.call_args.args[1], q.progress)
        q.progress((71,True))
        q.tick()
        self.assertEqual(q.records["26122905"], "已完成 71/71")
        self.assertIsNone(q.store.get("pull_active",None))
        q.timer.stop.assert_called_once()
        q.window.sync_batch_list.assert_not_called()
        q.run.assert_called_once()

    def test_close_before_submission(self):
        q = self.make_queue()
        q.tick()
        q.toggle()
        q.prepare((None, 100))
        self.assertIsNone(q.active)
        q.timer.stop.assert_called_once()

    def test_one_at_a_time(self):
        q = self.make_queue()
        q.tick()
        self.assertEqual(q.row["no"],"1")
        q.prepare((None,100))
        self.assertEqual(q.store.get("pull_active",{})["no"],"1")
        q.progress((35,False))
        q.tick()
        self.assertEqual(q.run.call_args.args[1],q.progress)
        q.window.webstate.text.return_value = "网页 · 网页待确认"
        q.window.batch_last = datetime.now() - timedelta(minutes=11)
        self.assertFalse(q.can_advance())
        q.window.batch_last = datetime.now()
        q.ready = False
        self.assertFalse(q.can_advance())
        q.ready = True
        q.window.webstate.text.return_value = "网页 · 待登录"
        self.assertFalse(q.can_advance())
        q.window.webstate.text.return_value = "网页 · 网页待确认"
        q.progress((36,True))
        q.tick()
        q.window.sync_batch_list.assert_called_with(True)
        self.assertEqual(q.row["no"],"1")
        q.sync_consumed = False
        q.tick()
        self.assertEqual(q.row["no"],"2")
        q.prepare((36,None))
        self.assertIsNone(q.active)
        self.assertEqual(q.records["2"],"已有图 36/36")
