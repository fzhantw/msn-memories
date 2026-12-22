"""從 XML 到 dashboard 走一遍。資料全部來自 demo，模型用假的回應代替。"""
import contextlib
import http.client
import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

from msn_memories import analyzer, dashboard, demo, evaluate, importer, inventory


class PipelineTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        self.path = demo.build(self.folder)
        self.db = sqlite3.connect(self.path)
        self.db.execute("PRAGMA foreign_keys = ON")
        self.addCleanup(self.db.close)

    def one(self, sql, *args):
        return self.db.execute(sql, args).fetchone()[0]

    def expected_messages(self):
        return sum(len(turns) for _, turns in demo.build_talks())

    def test_group_messages_are_deduplicated(self):
        self.assertEqual(self.one("SELECT COUNT(*) FROM messages"), self.expected_messages())
        copies = self.one("SELECT COUNT(*) FROM message_sources")
        groups = sum(len(turns) for members, turns in demo.build_talks() if len(members) == 2)
        self.assertEqual(copies, self.expected_messages() + groups)

    def test_both_of_my_names_are_recognised(self):
        mine = {r[0] for r in self.db.execute("SELECT name FROM aliases WHERE owner = 'me'")}
        self.assertEqual(mine, {name for _, name in demo.MY_NAMES})
        self.assertEqual(self.one("SELECT COUNT(*) FROM messages WHERE direction = 'unknown'"), 0)
        said = sum(who is None for _, turns in demo.build_talks() for _, who, _ in turns)
        self.assertEqual(self.one("SELECT COUNT(*) FROM messages WHERE direction = 'me'"), said)

    def test_spam_is_kept_but_not_analyzed(self):
        self.assertEqual(self.one("SELECT COUNT(*) FROM messages WHERE spam = 1"), len(demo.SPAM))
        self.assertEqual(self.one("SELECT COUNT(*) FROM messages WHERE spam = 1 AND segment_id IS NOT NULL"), 0)
        self.assertEqual(self.one("SELECT COUNT(*) FROM segments"), len(demo.TALKS))

    def test_import_again_keeps_everything(self):
        self.db.execute("UPDATE contacts SET display_name = '改過的名字' WHERE id = 1")
        self.db.commit()
        demo.build(self.folder)
        self.assertEqual(self.one("SELECT COUNT(*) FROM messages"), self.expected_messages())
        self.assertEqual(self.one("SELECT COUNT(*) FROM events"), sum(len(t[3]) for t in demo.TALKS))
        self.assertEqual(self.one("SELECT display_name FROM contacts WHERE id = 1"), "改過的名字")

    def test_utc_offset(self):
        before = self.one("SELECT MIN(local) FROM messages")
        self.assertEqual(before[:16], "2010-09-13 21:10")
        importer.import_folder(os.path.join(self.folder, "xml"), self.db, utc_offset=9)
        self.assertEqual(self.one("SELECT MIN(local) FROM messages")[:16], "2010-09-13 22:10")

    def test_inventory_prints_no_content(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            inventory.main([os.path.join(self.folder, "xml")])
        text = out.getvalue()
        self.assertIn("扣掉重複後 %d" % self.expected_messages(), text)
        for stem, names in demo.FRIENDS.values():
            for secret in [stem] + [n for _, n in names]:
                self.assertNotIn(secret, text)

    def test_analysis_needs_evidence_and_resumes(self):
        good = {"title": "一件事", "summary": "摘要", "importance": "日常", "states": ["友誼"], "subject": "我",
                "people": [], "progress": "已發生", "certainty": "明講", "evidence": [1]}
        reply = json.dumps({"events": [good, dict(good, evidence=[999])]})
        calls = []

        def fake(path, body=None, timeout=0):
            calls.append(path)
            return {"message": {"content": reply}}

        with mock.patch.object(analyzer, "call", fake), contextlib.redirect_stdout(io.StringIO()):
            analyzer.analyze(self.db, "fake", limit=3)
            analyzer.analyze(self.db, "fake")
        self.assertEqual(calls.count("/api/chat"), len(demo.TALKS))   # 做過的不重做
        run = self.one("SELECT id FROM runs WHERE model = 'fake'")
        self.assertEqual(self.one("SELECT COUNT(*) FROM events WHERE run_id = ?", run), len(demo.TALKS))
        self.assertEqual(self.one("SELECT SUM(dropped) FROM segment_results WHERE run_id = ?", run), len(demo.TALKS))

    def test_cloud_models_are_refused(self):
        with self.assertRaises(SystemExit):
            analyzer.main([self.path, "--models", "something:cloud"])

    def test_eval_scores_a_perfect_model(self):
        answers = iter([dict(title="題", summary="", people=[], certainty="明講", **g) for g in gold]
                       for _, _, gold in evaluate.CASES)

        def fake(path, body=None, timeout=0):
            return {"message": {"content": json.dumps({"events": next(answers)})}} if path == "/api/chat" else {}

        out = io.StringIO()
        with mock.patch.object(analyzer, "call", fake), contextlib.redirect_stdout(out):
            evaluate.run("fake")
        self.assertIn("找到重要的事：14/14", out.getvalue())
        self.assertIn("找到日常的事：4/4", out.getvalue())

    def test_dashboard_serves_only_local_pages(self):
        with contextlib.closing(dashboard.open_db(self.path)) as db, db:
            db.executescript(dashboard.SCHEMA)
        server = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        server.db_path = self.path
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def get(path, headers=None):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port)
            with contextlib.closing(conn):
                conn.request("GET", path, headers=headers or {})
                response = conn.getresponse()
                return response.status, response.read().decode("utf-8")

        self.assertEqual(get("/")[0], 200)
        status, body = get("/api/data")
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(body)["events"]), sum(len(t[3]) for t in demo.TALKS))
        self.assertEqual(get("/api/data", {"Host": "evil.example"})[0], 403)
        self.assertEqual(get("/api/data", {"Origin": "http://evil.example"})[0], 403)


if __name__ == "__main__":
    unittest.main()
