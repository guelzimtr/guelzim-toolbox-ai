import json
import os
import subprocess
import time
from test_b3 import Base


class TestReviewDiff(Base):
    def test_diff(self):
        task = json.loads(self.b3("runlog", "task", "--class", "M").stdout)["task"]
        args = ("review-diff", "--task", task, "--round")
        self.assertIsNone(json.loads(self.b3(*args, "0").stdout)["diff"])
        (self.repo / "a/x.txt").unlink()
        self.git("commit", "-qam", "delete")
        (self.repo / "added").write_text("staged")
        self.git("add", "added")
        (self.repo / "new").write_text("new")
        (self.repo / ".env").write_text("hidden")
        git = self.repo / ".git"
        def state():
            return (self.git("--no-optional-locks", "status", "--short").stdout, (git / "index").read_bytes(),
                    {p: p.read_bytes() for p in (git / "objects").rglob("*") if p.is_file()})
        before = state()
        for _ in range(2):
            result = json.loads(self.b3(*args, "1", cwd=self.repo / "b").stdout)
            self.assertEqual(result["files"], ["a/x.txt", "added", "new"])
            self.assertEqual(result["omitted"], [".env"])
            self.assertNotIn("hidden", (self.repo / result["diff"]).read_text())
            self.assertEqual(state(), before)
        folder = self.repo / ".3brains/reviews"
        folder.rename(self.tmp / "saved")
        folder.symlink_to(self.tmp / "saved")
        self.assertEqual(self.b3(*args, "2").returncode, 12)

    def test_rounds_and_worktrees(self):
        fresh = self.tmp / "fresh"
        fresh.mkdir()
        self.git("init", "-q", cwd=fresh)
        linked = self.tmp / "linked"
        self.git("worktree", "add", "-q", "--detach", str(linked))
        for repo in (fresh, linked):
            with self.subTest(repo=repo.name):
                task = json.loads(self.b3("runlog", "task", "--class", "L", cwd=repo).stdout)["task"]
                text = ""
                for n in range(3):
                    (repo / "new.txt").write_text(f"round {n}\n")
                    result = self.b3("review-diff", "--task", task, "--round", str(n), cwd=repo)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    result = json.loads(result.stdout)
                    self.assertEqual(result["since_round"], n - 1 if n else None)
                with open(result["diff"]) as f:
                    text = f.read()
                self.assertIn("-round 1\n+round 2", text)
                self.assertNotIn("round 0", text)

    def test_secrets_stay_out(self):
        task = json.loads(self.b3("runlog", "task", "--class", "M").stdout)["task"]
        key = "ghp_" + "a1B2c3D4e5F6" * 3
        (self.repo / "a/x.txt").write_text(f"token = '{key}'\n")
        (self.repo / "server.pem").write_text("untracked secret")
        self.b3("review-diff", "--task", task, "--round", "0")
        (self.repo / "a/x.txt").write_text("token = load()\n")
        result = json.loads(self.b3("review-diff", "--task", task, "--round", "1").stdout)
        self.assertEqual((result["files"], result["omitted"]), (["a/x.txt"], ["server.pem"]))
        with open(result["diff"]) as f:
            text = f.read()
        self.assertIn("+token = load()", text)
        self.assertNotIn(key, text)
        blob = subprocess.run(["git", "hash-object", "server.pem"], cwd=self.repo, capture_output=True, text=True).stdout.strip()
        self.assertFalse((self.repo / ".3brains/reviews" / task / "objects" / blob[:2] / blob[2:]).exists())

    def test_prune_old_tasks(self):
        task = json.loads(self.b3("runlog", "task", "--class", "M").stdout)["task"]
        self.b3("review-diff", "--task", task, "--round", "0")
        reviews = self.repo / ".3brains/reviews"
        old, fresh, outside = "t20200101T000000-abcdef", "t20200101T000000-aaaaaa", self.tmp / "outside"
        outside.mkdir()
        (outside / "keep").touch()
        for name in (old, fresh, "notes"):
            (reviews / name).mkdir()
            (reviews / name / "rounds.json").write_text("{}")
        link = reviews / "t20200101T000000-bbbbbb"
        link.symlink_to(outside)
        past = time.time() - 40 * 86400
        for path in (reviews / old / "rounds.json", reviews / task / "rounds.json", reviews / "notes/rounds.json", outside):
            os.utime(path, (past, past))
        args = ("run", "codex", "--brief", str(self.tmp / "brief.md"), "--task", task)
        self.b3(*args, extra={"B3_KEEP_RUNS_DAYS": "0"})
        self.assertTrue((reviews / old).exists())
        self.b3(*args)
        self.assertEqual({p.name for p in reviews.iterdir()}, {task, fresh, "notes", link.name})
        self.assertTrue((outside / "keep").exists())
