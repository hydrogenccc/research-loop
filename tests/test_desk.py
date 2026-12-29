import http.client
import json
import sys
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from research_loop.desk import handler
from research_loop.journal import Journal
from research_loop.study import load_plan, run

ROOT = Path(__file__).resolve().parents[1]


class DeskTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.journal = Journal(self.root / "db.sqlite3")
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), None)
        self.port = self.server.server_address[1]
        self.server.RequestHandlerClass = handler(self.journal, self.port, "secret")
        Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(connection.close)
        connection.request("POST" if body is not None else "GET", path,
                           json.dumps(body) if body is not None else None,
                           {"X-Desk-Token": "secret"} | headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    def test_other_pages_cannot_use_it(self):
        self.assertEqual(self.call("/api/studies", **{"X-Desk-Token": "wrong"})[0], 403)
        self.assertEqual(self.call("/api/check", {}, **{"X-Desk-Token": ""})[0], 403)
        self.assertEqual(self.call("/api/studies", Host="evil.example")[0], 403)

    def test_study_and_decision(self):
        code = "import json,random,sys; print(json.dumps({'m': random.random() + (9 if sys.argv[1] == 'a' else 0)}))"
        (self.root / "plan.json").write_text(json.dumps({
            "question": "a 更好吗", "claim": "a > b", "metric": "m",
            "command": [sys.executable, "-c", code, "{method}", "{seed}"]}))
        study = run(self.journal, load_plan(self.root / "plan.json"))
        self.assertEqual(self.call("/api/studies")[1],
                         [{"id": study, "title": "a 更好吗", "at": self.journal.list_campaigns()[0]["created_at"], "status": "等你确认", "verdict": "成立"}])
        path = f"/api/studies/{study}/decide"
        self.assertEqual(self.call(path, {"who": "", "reason": "x", "accept": True})[0], 400)
        self.assertEqual(self.call(path, {"who": "张三", "reason": "x"})[0], 400)
        status, view = self.call(path, {"who": "张三", "reason": "数据有问题", "accept": False})
        self.assertEqual((status, view["status"]), (200, "不采用"))
        self.assertEqual(self.call(path, {"who": "张三", "reason": "x", "accept": True})[0], 400)

    def test_exploration_is_listed_and_decided(self):
        import test_explore
        (self.root / "task.py").write_text(test_explore.TASK, encoding="utf-8")
        (self.root / "model.py").write_text(test_explore.model(0)["model.py"], encoding="utf-8")
        case = test_explore.ExploreTest()
        case.root, case.journal, case.asked = self.root.resolve(), self.journal, []
        study, _ = case.go(test_explore.model(1))
        self.assertEqual(self.call("/api/studies")[1],
                         [{"id": study, "title": "提高分数", "at": self.journal.list_campaigns()[0]["created_at"], "status": "等你确认", "verdict": "有改进"}])
        self.assertIn("+level = 1", self.call(f"/api/studies/{study}")[1]["ideas"][0]["diff"])
        view = self.call(f"/api/studies/{study}/decide", {"who": "张三", "reason": "可以", "accept": True})[1]
        self.assertEqual(view["status"], "采用")

    def test_claim_check(self):
        file = {"name": "../runs.csv", "text": (ROOT / "examples/check_demo/runs.csv").read_text("utf-8")}
        info = self.call("/api/columns", file)[1]
        self.assertEqual((info["methods"], info["metrics"]), (["base", "new"], ["accuracy"]))
        body = file | {"better": "new", "worse": "base", "metric": "accuracy", "looks": 3,
                       "reported": {"new": "0.885", "base": ""}}
        status, result = self.call("/api/check", body)
        self.assertEqual((status, result["verdict"], result["clean"]), (200, "证据不足", False))
        self.assertIn("98.33% 区间", result["html"])
        for change in ({"metric": "nope"}, {"looks": 0}):
            self.assertEqual(self.call("/api/check", body | change)[0], 400)


if __name__ == "__main__":
    unittest.main()
