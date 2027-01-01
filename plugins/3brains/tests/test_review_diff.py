import json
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
