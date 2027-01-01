import json
import os
from unittest import mock
from test_b3 import Base, ROOT, b3


class TestWorkStaysWithAgents(Base):
    def task(self, size):
        return json.loads(self.b3("runlog", "task", "--class", size).stdout)

    def gate(self, task, status="PASS", only="routing,secrets"):
        result = self.b3("gates", "--task", task, "--only", only)
        data = json.loads(result.stdout)
        self.assertEqual(data["status"], status, data)
        return data

    def run_agent(self, agent, task, mode="ok", **extra):
        return self.b3("run", agent, "--brief", str(self.tmp / "brief.md"), "--task", task,
                       "--mode", "plan" if agent == "agy" else "implement", "--files", "a/", mode=mode, extra=extra)

    def test_worktree(self):
        """#40 Headless agy needs a private workspace for the brief."""
        wt = self.tmp / "linked"
        self.git("worktree", "add", "-q", str(wt))
        fake = self.tmp / "agy"
        fake.write_text('''#!/usr/bin/env python3
import os, sys
from pathlib import Path
args = sys.argv
if "--help" in args:
    print(os.environ["FAKE_HELP"])
    sys.exit()
path = Path(args[args.index("-p")+1].split("instructions: ")[1])
assert path.name == "brief.md" and list(path.parent.iterdir()) == [path]
assert path.parent.stat().st_mode & 0o777 == 0o700
assert path.stat().st_mode & 0o777 == 0o600
assert path.read_text() == "Implement the thing.\\n"
assert "custom" in args
if Path.cwd() in path.parents or ("--add-dir" in args and Path(args[args.index("--add-dir")+1]) == path.parent):
    print("Plan: change the implementation and verify the result with tests.")
else:
    sys.stderr.write('a tool required the "read_file" permission that headless mode cannot prompt for, so it was auto-denied')
''')
        fake.chmod(0o755)
        self.env.update(PATH=str(self.tmp) + ":" + self.env["PATH"], B3_AGY_EXTRA_ARGS="--model custom")
        for help_text, code in [("--settings", 15), ("--settings --add-dir", 0)]:
            r = self.b3("run", "agy", "--mode", "plan", "--brief", str(self.tmp / "brief.md"),
                        cwd=wt, extra={"FAKE_HELP": help_text})
            self.assertEqual(r.returncode, code, r.stdout + r.stderr)
            self.assertIn("STATUS: OK" if not code else "STATUS: PERMISSION_DENIED", r.stdout)
            self.assertFalse(list((self.repo / ".3brains/runs").glob("*.brief")))

    def test_claude_only(self):
        """#41 Claude alone needs a reason for each delegated role."""
        for size in "SML":
            task = self.task(size)["task"]
            result = self.gate(task, "PASS" if size == "S" else "FAIL")
            if size != "S":
                self.assertIn("implementer expected codex", str(result))
                self.assertEqual("planner expected agy" in str(result), size == "L")
        self.gate(task, only="secrets")
        self.assertIn("--task", self.b3("gates", "--only", "routing").stderr)

    def test_limit(self):
        """#41 Limits excuse only tasks started or checked during the limit or tried there."""
        first = self.task("M")
        self.assertEqual(first["agents"]["codex"], {"state": "available"})
        self.assertEqual(self.run_agent("codex", first["task"], "limit_daily").returncode, 10)
        second = self.task("M")
        self.assertIn("until", second["agents"]["codex"])
        self.assertEqual(second["limited"], ["codex"])
        self.gate(second["task"])
        path = b3.limits_path(self.repo)
        data = json.loads(path.read_text())
        data["codex"]["until"] = "2000-01-01T00:00:00Z"
        path.write_text(json.dumps(data))
        self.gate(first["task"])
        self.gate(second["task"])
        self.gate(self.task("M")["task"], "FAIL")

    def test_stdin(self):
        """#42 Codex receives direct instructions before the unchanged brief."""
        capture = self.tmp / "stdin"
        self.run_agent("codex", self.task("M")["task"], FAKE_BRIEF=str(capture))
        prefix, brief = capture.read_text().split("\n\n", 1)
        for word in ("3brains-lite", "implement", "CLAUDE.md", "AGENTS.md", "run/guard/runlog/scope/split"):
            self.assertIn(word, prefix)
        self.assertEqual(brief, (self.tmp / "brief.md").read_text())

    def test_question(self):
        """#42 A question without edits leaves the implementer role open."""
        fake = self.tmp / "codex"
        fake.write_text("#!/bin/sh\necho 'Which file should I change?'\n")
        fake.chmod(0o755)
        task = self.task("M")["task"]
        r = self.run_agent("codex", task, PATH=str(self.tmp) + ":" + self.env["PATH"])
        self.assertEqual(r.returncode, 0)
        self.assertIn("NOTE: no files changed: read the reply, the agent may have stopped early", r.stdout)
        self.gate(task, "FAIL")

    def test_skill(self):
        """#41 The skill and routing policy agree on M implementation and L planning."""
        skill = (ROOT / "skills/3brains/SKILL.md").read_text()
        self.assertIn("M uses " + b3.POLICY["M"]["implementer"].capitalize(), skill)
        self.assertIn("L delegates to " + b3.POLICY["L"]["planner"], skill)

    def test_routes(self):
        """#41 Validate reasons and count each routed task once."""
        task = self.task("L")["task"]
        args = ("runlog", "route", "--task", task, "--role", "planner", "--reason")
        for reason, detail in [("other", []), ("unavailable", []), ("user", ["--detail", "a\nb"]), ("user", ["--detail", "a\n"]),
                               ("split", ["--detail", "a"*201]), ("other", ["--detail", "ghp_" + "x"*36])]:
            self.assertNotEqual(self.b3(*args, reason, *detail).returncode, 0)
        self.assertEqual(self.b3(*args, "user").returncode, 0)
        self.gate(task, "FAIL")
        self.assertEqual(self.b3(*args[:-2], "implementer", "--reason", "other", "--detail", "local edit").returncode, 0)
        self.gate(task)
        self.gate(task, "INCOMPLETE", "routing")
        self.assertEqual(json.loads(self.b3("runlog", "cost").stdout)["by_class"]["L"]["claude_routes"], 1)

    def test_work(self):
        """#41 L needs both a plan and an implementation."""
        task = self.task("L")["task"]
        self.run_agent("codex", task, "error")
        self.run_agent("agy", task)
        self.gate(task, "FAIL")
        self.run_agent("codex", task, FAKE_WRITE="a/new")
        self.gate(task)

    def test_fix(self):
        """#40 Complete rules point to workspace access."""
        for complete in (False, True):
            if complete:
                self.b3("agy-permissions", "apply")
            r = self.run_agent("agy", self.task("L")["task"], "perm_denied")
            self.assertEqual("agy-permissions apply" in r.stdout, not complete)
            self.assertEqual("run agy interactively" in r.stdout, complete)
            self.assertNotIn("--add-dir <folder>", r.stdout)  # a denied command, not a file
        bin_dir = self.tmp / "denied"
        bin_dir.mkdir()
        fake = bin_dir / "agy"
        fake.write_text("#!/bin/sh\necho 'a tool required the \"read_file\" permission that headless mode cannot "
                        "prompt for, so it was auto-denied' >&2\n")
        fake.chmod(0o755)
        r = self.run_agent("agy", self.task("L")["task"], PATH=str(bin_dir) + ":" + self.env["PATH"])
        self.assertIn("--add-dir <folder>", r.stdout)

    def test_cached_limit(self):
        """#41 A run refused by a recorded limit still excuses Claude after the limit ended."""
        task = self.task("M")["task"]
        b3.limits_record("codex", 3600, "daily", "limit", self.repo)
        self.assertEqual(self.run_agent("codex", task).returncode, 10)
        b3.limits_clear("codex", self.repo)
        self.gate(task)
        self.gate(self.task("M")["task"], "FAIL")
        cost = json.loads(self.b3("runlog", "cost").stdout)
        self.assertEqual(cost["missing"]["runs_without_tokens"], 0)

    def test_plan_without_mode(self):
        """#41 agy always plans, so its plan counts without --mode plan."""
        task = self.task("L")["task"]
        r = self.b3("run", "agy", "--brief", str(self.tmp / "brief.md"), "--task", task)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertNotIn("planner expected", str(self.gate(task, "FAIL")))

    def test_leftover_files(self):
        """#40 Files that agy leaves beside the brief are removed, links are not followed."""
        folder = self.tmp / "x.brief"
        folder.mkdir()
        (folder / "brief.md").write_text("x")
        (folder / "scratch").write_text("x")
        (folder / "link").symlink_to(self.tmp / "brief.md")
        b3.remove_brief(folder)
        self.assertFalse(folder.exists())
        self.assertTrue((self.tmp / "brief.md").exists())

    def test_prune(self):
        """#40 Pruning respects current runs and symlinks."""
        victim = self.tmp / "brief.md"
        for i in range(3):
            folder = self.repo / ("20010101T120000-abc12%d.brief" % i)
            if i == 1:
                folder.symlink_to(self.tmp)
            else:
                folder.mkdir()
                (folder / "brief.md").write_text("old")
            os.utime(folder, (1, 1), follow_symlinks=False)
        b3.prune_runs(self.repo, folder.stem)
        self.assertTrue(victim.exists())
        self.assertEqual(len(list(self.repo.glob("*.brief"))), 2)
        self.assertTrue(folder.exists())

    def test_same_run_id(self):
        """#40 A run never removes the brief folder of another run."""
        stamp, short = "20270101T000000", "abcdef"
        folder = self.repo / ".3brains/runs" / f"{stamp}-{short}.brief"
        folder.mkdir(parents=True)
        (folder / "brief.md").write_text("other run")
        args = ["run", "agy", "--mode", "plan", "--brief", str(self.tmp / "brief.md"), "--workdir", str(self.repo)]
        with mock.patch.dict(os.environ, self.env), mock.patch.object(b3.time, "strftime", return_value=stamp), \
                mock.patch.object(b3.uuid, "uuid4", return_value=mock.Mock(hex=short)):
            self.assertNotEqual(b3.main(args), 0)
        self.assertEqual((folder / "brief.md").read_text(), "other run")
