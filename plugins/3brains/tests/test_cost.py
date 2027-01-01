import json
from test_b3 import Base, b3


class TestCost(Base):
    def setUp(self):
        super().setUp()
        self.task = self.log("task", "--class", "M")["task"]
        self.path = self.repo / ".3brains/runs/runs.jsonl"

    def log(self, *args):
        result = self.b3("runlog", *args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout or "{}")

    def test_measure(self):
        for task in ("bad", "t20000101T000000-abcdef"):
            for args in (("run", "codex", "--brief", str(self.tmp / "brief.md")), ("gates", "--only", "tests")):
                self.assertEqual(self.b3(*args, "--task", task).returncode, 12)
        self.assertFalse(self.calls())
        r = self.b3("run", "codex", "--brief", str(self.tmp / "brief.md"), "--task", self.task,
                    "--round", "2", mode="transient_then_ok")
        self.assertEqual(r.returncode, 0, r.stderr)
        row = json.loads(self.path.read_text().splitlines()[-1])
        self.assertEqual((row["class"], row["round"], row["attempts"], row["tokens_source"]), ("M", 2, 2, "estimated"))
        self.assertEqual(row["tokens"], 6 + 10)
        self.assertFalse(row["limit_hit"])
        self.b3("gates", "--task", self.task, "--only", "tests", "--test-cmd", "echo private-output && exit 1")
        self.assertEqual(json.loads(self.path.read_text().splitlines()[-1])["failed"], ["tests"])
        for secret in ("Implement the thing", "done after retry", "private-output", "x.txt", "brief.md"):
            self.assertNotIn(secret, self.path.read_text())

    def test_footer(self):
        for number in ("41,035", "41.035", "41 035", "41035"):
            self.assertEqual(b3.attempt_tokens("codex", 1, "", "code\ntokens used\n" + number + "\n"), (41035, "reported"))
        self.assertEqual(b3.attempt_tokens("codex", 1, "abc", "tokens used\n41,035\nmore code"), (1, "estimated"))

    def test_report(self):
        other = self.log("task", "--class", "M")["task"]
        for task, tokens, result in ((self.task, 10, "accepted"), (other, 30, "rejected")):
            self.log("usage", "--task", task, "--role", "planner", "--tokens", str(tokens), "--duration", "3")
            self.log("outcome", "--task", task, "--result", result)
        self.log("review", "--task", other, "--verdict", "CHANGES_REQUIRED", "--round", "2", "--blocking", "1")
        with self.path.open("a") as f:
            f.write('bad\n[]\n{"agent":[], "status":{}}\n{"agent":"agy","status":"OK"}\n')
            for row in [dict(event="gates", status="FAIL"), dict(agent="codex", tokens=8, tokens_source="estimated")]:
                f.write(json.dumps(dict(row, task=other)) + "\n")
        report = self.log("cost")
        self.assertEqual(report["per_accepted_change"]["M"]["claude"], dict(tokens_reported=40, tokens_estimated=None, duration_s=6))
        self.assertEqual(report["per_accepted_change"]["M"]["codex"]["tokens_estimated"], 8)
        bucket = report["by_class"]["M"]
        self.assertEqual((bucket["gate_failures"], bucket["rework_rounds"], bucket["tasks"]), (1, 2, 2))
        self.assertEqual(report["missing"]["unreadable_lines"], 2)
        self.assertEqual(report["missing"]["without_review"], [self.task])
        self.assertEqual(self.log("summary")["by_agent_status"], {"agy:OK": 1, "codex:?": 1})
        self.log("outcome", "--task", self.task, "--result", "reverted")
        self.assertIsNone(self.log("cost")["per_accepted_change"]["M"])

    def test_fixed(self):
        for args in (("usage", "--role", "planner", "--tokens", "-1"), ("review", "--round", "100", "--verdict", "APPROVED"),
                     ("outcome", "--result", "private"), ("usage", "--role", "planner", "--tokens", "1", "--kv", "x=private")):
            self.assertNotEqual(self.b3("runlog", *args, "--task", self.task).returncode, 0)
        self.assertEqual(len(self.path.read_text().splitlines()), 1)

    def test_reported_retry_and_unfinished(self):
        codex = self.tmp / "codex"
        codex.write_text("""#!/bin/sh
if test -f "$FAKE_COUNTER"; then
    echo final-answer
    echo 'tokens used'
    echo '41,035'
else
    touch "$FAKE_COUNTER"
    echo 'HTTP 429 Too Many Requests' >&2
    echo 'tokens used' >&2
    echo 15 >&2
    exit 1
fi
""")
        codex.chmod(0o700)
        result = self.b3("run", "codex", "--task", self.task, "--brief", str(self.tmp / "brief.md"),
                         extra={"PATH": str(self.tmp) + ":" + self.env["PATH"]})
        self.assertEqual(result.returncode, 0, result.stderr)
        row = json.loads(self.path.read_text().splitlines()[-1])
        self.assertEqual((row["tokens"], row["tokens_source"], row["attempts"]), (41050, "reported", 2))
        report = self.log("cost")
        for key in ("without_outcome", "without_review", "without_gates", "without_claude_usage"):
            self.assertEqual(report["missing"][key], [self.task])
        self.assertNotIn("final-answer", self.path.read_text())

    def test_unlinked_and_start_failure(self):
        args = ("run", "codex", "--brief", str(self.tmp / "brief.md"))
        self.assertEqual(self.b3(*args, mode="limit_weekly").returncode, 10)
        row = json.loads(self.path.read_text().splitlines()[-1])
        self.assertNotIn("task", row)
        self.assertTrue(row["limit_hit"])
        self.assertEqual(self.log("cost")["by_class"]["unknown"]["limit_hits"], 1)
        self.b3("limits", "clear", "codex")
        self.assertEqual(self.b3(*args, extra={"PATH": "/usr/bin:/bin", "B3_CODEX_BIN": "/missing/codex"}).returncode, 12)
        self.assertNotIn("tokens", json.loads(self.path.read_text().splitlines()[-1]))

    def test_limits(self):
        lite = self.log("task", "--class", "S", "--lite")
        self.assertEqual(lite["max_rounds"], 1)
        for task, limit in ((lite["task"], 1), (self.task, 3)):
            args = ("--task", task, "--round", str(limit + 1))
            for cmd in (("run", "codex", "--brief", "missing"), ("scope", "start"), ("gates",), ("review-diff",)):
                result = self.b3(*cmd, *args)
                self.assertEqual(result.returncode, 3, result.stderr)
                self.assertIn("REFUSED", result.stdout)
            self.assertEqual(self.log("review", "--verdict", "CHANGES_REQUIRED", *args)["round_limit"], limit)
            self.log("extend", "--task", task, "--rounds", "1")
            self.assertEqual(self.b3("scope", "start", "--read-only", *args).returncode, 0)
        self.assertFalse(self.calls())
        self.assertEqual(self.b3("review-diff", "--task", "", "--round", "0").returncode, 12)
        for cmd in (("run", "codex", "--brief", "missing"), ("scope", "start", "--read-only")):
            result = self.b3(*cmd, "--task", "t20000101T000000-abcdef")
            self.assertEqual((result.returncode, result.stdout.split("\n")[0]), (12, "STATUS: ERROR"))
        self.assertIn("is at the limit", self.log("review", "--verdict", "CHANGES_REQUIRED", "--task", lite["task"], "--round", "2")["note"])
        self.assertEqual(self.log("review", "--verdict", "APPROVED", "--task", lite["task"], "--round", "2"), {})
        self.path.write_text(json.dumps(dict(event="task", task=self.task, **{"class": "M"})) + "\n")
        self.assertEqual(self.b3("gates", "--task", self.task, "--round", "4").returncode, 3)

    def test_continued(self):
        for n, total in enumerate((10, 30, 5)):
            self.log("usage", "--task", self.task, "--role", "reviewer", "--tokens", str(total),
                     "--round", str(n), "--continued")
        other = self.log("task", "--class", "L")["task"]
        for name, total in (("a", 50), ("b", 80), ("a", 70)):
            self.log("usage", "--task", other, "--role", "implementer", "--name", name, "--tokens", str(total), "--continued")
        self.assertEqual(self.log("cost")["by_class"]["L"]["by_agent"]["claude"]["tokens_reported"], 150)
        report = self.log("cost")
        self.assertEqual(report["by_agent"]["claude"]["tokens_reported"], 35 + 150)
        self.assertEqual(report["reviews"]["claude"]["later"]["tokens_reported"], 25)
