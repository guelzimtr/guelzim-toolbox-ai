import ast
import json
import os
import signal
import stat
import subprocess
import sys
import time
from unittest import mock

if __package__:
    from . import test_b3
else:
    import test_b3

Base, b3 = test_b3.Base, test_b3.b3


class Integrity(Base):
    def invoke(self, agent="agy", *args, **kw):
        result = self.b3("run", agent, "--brief", str(self.tmp / "brief.md"), *args, **kw)
        self.assertIn("STATUS:", result.stdout, result.stderr)
        return result

    def test_nested_ignored_credentials(self):
        sub = self.repo / "sub"
        self.git("init", "-q", "sub")
        (sub / ".gitignore").write_text(".env\nnode_modules/\n")
        self.git("add", ".", cwd=sub)
        self.git("commit", "-qm", "base", cwd=sub)
        for kind in ("untracked", "clean", "dirty"):
            if kind == "clean":
                self.git("add", "sub")
                self.git("commit", "-qm", "link")
            if kind == "dirty":
                (sub / "dirty").touch()
            check = b3.WriteCheck(self.repo, ["sub/"])
            (sub / ".env").write_text(kind)
            (sub / "node_modules").mkdir(exist_ok=True)
            (sub / "node_modules/test.key").write_text(kind)
            fields, ok, count = check.report()
            self.assertFalse(ok)
            self.assertEqual(json.loads(dict(fields)["SCOPE_VIOLATION"]), ["sub/.env"])
            self.assertEqual(count, 1)

    def test_broken_nested_repository(self):
        """An empty or dangling .git must not stop a run."""
        for name in ("empty", "dangling"):
            self.git("init", "-q", name)
            (self.repo / name / "f").touch()
            self.git("add", ".", cwd=self.repo / name)
            self.git("commit", "-qm", "base", cwd=self.repo / name)
            self.git("add", name)
        self.git("commit", "-qm", "links")
        b3.shutil.rmtree(self.repo / "empty/.git")
        (self.repo / "empty/.git").mkdir()
        b3.shutil.rmtree(self.repo / "dangling/.git")
        (self.repo / "dangling/.git").write_text("gitdir: /nowhere\n")
        self.assertEqual(set(b3.ignored_credentials(self.repo)), set())

    def test_ignored_metadata(self):
        (self.repo / ".gitignore").write_text("out/\n")
        out = self.repo / "out"
        out.mkdir()
        for name in ("edit", "gone"):
            (out / name).touch()
        check = b3.WriteCheck(self.repo, [], True)
        saved = json.loads(json.dumps(vars(check)))
        (out / "edit").write_text("hidden")
        (out / "gone").unlink()
        (out / "new").touch()
        for folder in ("node_modules", ".pytest_cache", "x.egg-info", ".3brains"):
            (out / folder).mkdir()
            (out / folder / "file").touch()
        fields, ok, count = b3.WriteCheck.restore(saved).report()
        self.assertEqual((ok, count), (True, 0))
        self.assertEqual(json.loads(dict(fields)["IGNORED_CHANGED"]), ["out/edit", "out/gone", "out/new"])
        with mock.patch.object(b3, "IGNORED_LIMIT", 1):
            fields, ok, count = check.report()
            self.assertIn("NOTE", dict(fields))
            self.assertEqual(json.loads(dict(fields)["IGNORED_CHANGED"]), ["out/edit"])
        with self.assertRaises(ValueError):
            b3.WriteCheck.restore(dict(saved, ignored=[]))
        del saved["ignored"]
        self.assertTrue(b3.WriteCheck.restore(saved).report()[1])

    def test_ignored_unreadable_folder(self):
        (self.repo / ".gitignore").write_text("out/\n")
        (self.repo / "out/closed").mkdir(parents=True)
        scandir = os.scandir

        def denied(path):
            if str(path).endswith("closed"):
                raise PermissionError(13, "denied")
            return scandir(path)

        with mock.patch.object(b3.os, "scandir", denied):
            check = b3.WriteCheck(self.repo, [], True)
            (self.repo / "out/new").touch()
            fields = dict(check.report()[0])
        self.assertIn("out/closed", check.ignored["files"])
        lstat = b3.Path.lstat

        def unreachable(path):
            if path.name == "new":
                raise PermissionError(13, "denied")
            return lstat(path)

        with mock.patch.object(b3.Path, "lstat", unreachable):
            self.assertEqual(set(b3.ignored_snapshot(self.repo, {})["files"]), set())
        self.assertEqual(json.loads(fields["IGNORED_CHANGED"]), ["out/new"])

    def test_ignored_listing_notes(self):
        (self.repo / ".gitignore").write_text("*.tmp\n")
        check = b3.WriteCheck(self.repo, [], True)
        for i in range(51):
            (self.repo / f"{i}.tmp").touch()
        fields, ok, count = check.report()
        self.assertEqual((ok, count), (True, 0))
        self.assertEqual(len(json.loads(dict(fields)["IGNORED_CHANGED"])), 50)
        self.assertIn("51", dict(fields)["NOTE"])
        with mock.patch.object(b3, "ignored_snapshot", return_value=dict(files={}, cut=False, error=True)):
            fields, ok, count = check.report()
            self.assertEqual((ok, count), (True, 0))
            self.assertIn("NOTE", dict(fields))
            self.assertNotIn("IGNORED_CHANGED", dict(fields))

    def test_read_only(self):
        for agent, path in (("agy", "a/x.txt"), ("codex", "new"), ("agy", "b/y.txt")):
            if path.startswith("b/"):
                (self.repo / path).write_text("dirty")
            r = self.invoke(agent, "--mode", "review", "--files", path, extra={"FAKE_WRITE": path})
            self.assertEqual(r.returncode, 13, r.stdout)
            self.assertIn("another", r.stdout)
        before = len(self.calls())
        r = self.invoke(mode="transient_after_write", extra={"FAKE_WRITE": "partial"})
        self.assertEqual((r.returncode, len(self.calls()) - before), (13, 1))
        self.assertIn("UNVERIFIED", self.invoke(cwd=self.tmp).stdout)
        self.assertEqual(self.invoke(mode="break_git").returncode, 12)

    def test_ignored_delete_and_dirty_restore(self):
        (self.repo / ".gitignore").write_text(".env*\n")
        secret = self.repo / ".env"
        secret.write_text("old")
        check = b3.WriteCheck(self.repo, [".env"])
        secret.unlink()
        self.assertFalse(check.report()[1])
        (self.repo / "a/x.txt").write_text("dirty")
        check = b3.WriteCheck(self.repo, ["a"], True)
        self.git("restore", "a/x.txt")
        self.assertFalse(check.report()[1])
        check = b3.WriteCheck(self.repo, [])
        self.git("checkout", "-qb", "new-head")
        self.assertFalse(check.report()[1])

    def test_protected(self):
        (self.repo / ".gitignore").write_text(".env*\ncredentials*\n")
        for file in (".env.example", ".env.sample", ".env.template", ".env.dist", "credentials.py", "credentials.md"):
            self.assertEqual(self.invoke(extra={"FAKE_WRITE": file}).returncode, 0, file)
        for name in (".env", ".env.production", "credentials", "credentials.json", ".git/hooks/pre-commit"):
            r = self.invoke("codex", "--files", name, extra={"FAKE_WRITE": name})
            self.assertEqual(r.returncode, 13, r.stdout)
        self.assertEqual(self.invoke("codex", extra={"FAKE_WRITE": ".env.other"}).returncode, 13)
        linked = self.tmp / "linked"
        self.git("worktree", "add", "-qb", "other", str(linked))
        hooks = self.tmp / "custom"
        hooks.mkdir()
        self.git("config", "core.hooksPath", str(hooks))
        hook = hooks / "pre-commit"
        hook.touch()
        local = self.repo / ".git/worktrees/linked/config.worktree"
        for path, change in [(self.repo / ".git/config", lambda p: self.git("config", "test.key", "changed")),
                             (local, lambda p: p.touch()), (hook, lambda p: p.chmod(0o755)),
                             (hook, lambda p: p.write_text("private text")), (hook, lambda p: p.unlink()),
                             (hook, lambda p: p.symlink_to(self.tmp / "brief.md"))]:
            check = b3.WriteCheck(linked, [])
            change(path)
            fields, ok, _ = check.report()
            self.assertFalse(ok, fields)
            self.assertNotIn("private text", str(fields))
        self.assertEqual(self.invoke("agy", "--workdir", str(linked)).returncode, 0)

    def test_branch_index_patterns(self):
        file = self.repo / "a/x.txt"
        file.write_text("first")
        self.git("add", "a")
        file.write_text("second")
        check = b3.WriteCheck(self.repo, [], True)
        self.git("add", "a")
        file.write_text("third")
        self.git("add", "a")
        file.write_text("second")
        self.assertFalse(check.report()[1])
        self.b3("scope", "start", "--files", "a")
        self.git("checkout", "-qb", "same")
        self.assertEqual(self.b3("scope", "check").returncode, 13)
        for pat in ("src", "src/", "src/**/*.py", "src/**"):
            self.assertTrue(b3.in_scope("src/sub/a.py", [pat]))
        self.assertFalse(b3.in_scope("src/sub/a.py", ["src/*.py"]))

    def test_output(self):
        key = "AKIA" + "A" * 16
        for token in ("ASIA" + "B" * 16, "github_pat_" + "z" * 82, "AIza" + "z" * 35,
                      "MY_API_TOKEN=" + '"abcdefghij"', "MY_API_KEY=" + "abcdefghij12"):
            self.assertTrue(b3.detect_leaks(token), token[:4])
            self.assertNotIn(token, b3.redact(token))
        for value in ("$SOME_VARIABLE", "fn(123456789abc)", "a/1234567890abc", "<abc123456789>", "abcdefghijkl"):
            self.assertFalse(b3.detect_leaks("API_KEY=" + value))
        for suffix in ("", "-----END PGP PRIVATE KEY BLOCK-----\n"):
            block = "-----BEGIN PGP " + "PRIVATE KEY BLOCK-----\n" + "abcd" * 12 + "\n" + suffix + "normal text"
            self.assertEqual(b3.redact(block).strip().splitlines()[-1], "normal text")
            self.assertNotIn("abcd", b3.redact(block))
        r = self.invoke("codex", mode="success_banner", extra={"FAKE_STDOUT": "done " + key + " " + key,
                                                             "B3_MAX_OUT_IMPLEMENT": "12"})
        self.assertNotIn("A" * 8, r.stdout)
        self.assertEqual(next((self.repo / ".3brains/runs").glob("*.out")).read_text().count("[REDACTED:"), 2)
        r = self.invoke(mode="failed_banner", extra={"FAKE_STDOUT": "", "FAKE_STDERR": "You've hit your usage limit. " + " " * 265 + key})
        self.assertEqual(r.returncode, 10, r.stdout)
        self.assertNotIn("AKIA", r.stdout)
        self.assertNotIn(key, self.b3("limits", "record", "codex", "--raw", key).stdout)
        self.assertNotIn(key, (self.repo / ".3brains/limits.json").read_text())

    def test_prune(self):
        runs = self.tmp / "state/runs"
        runs.mkdir(parents=True)
        old = runs / "20010101T120000-abc123.out"
        brief = old.with_suffix(".brief")
        fresh = runs / "20010101T120000-abc126.brief"
        link = runs / "20010101T120000-abc124.out"
        link.symlink_to(old)
        folder = runs / "20010101T120000-abc125.out"
        folder.mkdir()
        fresh.touch()
        for p in (old, brief, runs / "x.out", runs / "runs.jsonl"):
            p.touch()
            os.utime(p, (1, 1))
        with mock.patch.dict(os.environ, {"B3_KEEP_RUNS_DAYS": "0"}):
            b3.prune_runs(runs, "other")
        self.assertTrue(old.exists() and fresh.exists())
        self.assertFalse(brief.exists())  # one day, whatever the setting
        with mock.patch.dict(os.environ, {"B3_KEEP_RUNS_DAYS": "bad"}):
            b3.prune_runs(runs, "other")
        self.assertFalse(old.exists())
        self.assertTrue(link.is_symlink() and folder.exists() and (runs / "x.out").exists() and (runs / "runs.jsonl").exists())
        old.touch()
        os.utime(old, (1, 1))
        with mock.patch.object(type(old), "unlink", side_effect=FileNotFoundError):
            b3.prune_runs(runs, "other")

    def test_prune_patches(self):
        self.assertEqual(self.b3("split", "create", "--slices", "kept").returncode, 0)
        patches = self.repo / ".3brains/patches"
        patches.mkdir()
        for name in ("kept.patch", "gone.patch", "notes.txt", "new.patch"):
            (patches / name).touch()
            if name != "new.patch":
                os.utime(patches / name, (1, 1))

        def left(**env):
            self.assertEqual(self.invoke(extra=env).returncode, 0)
            return sorted(p.name for p in patches.iterdir())

        everything = ["gone.patch", "kept.patch", "new.patch", "notes.txt"]
        self.assertEqual(left(B3_KEEP_RUNS_DAYS="0"), everything)
        manifest = self.repo / ".3brains/worktrees.json"
        saved = manifest.read_text()
        manifest.write_text("{")
        self.assertEqual(left(), everything)
        manifest.write_text(saved)
        self.assertEqual(left(), ["kept.patch", "new.patch", "notes.txt"])

    def test_brief_cleanup_is_registered_first(self):
        def interrupted(path, flags):
            if path.name != "brief.md":
                return opened(path, flags)
            os.close(opened(path, flags))
            raise KeyboardInterrupt

        opened = b3.open_file
        with mock.patch.dict(os.environ, self.env), mock.patch.object(b3, "open_file", interrupted), \
                mock.patch("builtins.print"), self.assertRaises(KeyboardInterrupt):
            b3.main(["run", "agy", "--workdir", str(self.repo), "--brief", str(self.tmp / "brief.md")])
        self.assertFalse(list((self.repo / ".3brains/runs").glob("*.brief")))

    def test_names_do_not_shadow_functions(self):
        for args in ((), ("some tests cannot run", True)):
            result = b3.test_result("true", str(self.tmp / "no-folder"), *args)  # the command cannot start
            self.assertEqual(result["status"], "skipped")
            self.assertIn("no-folder", result["detail"])
        for module in ("b3", "guard"):
            tree = ast.parse((test_b3.ROOT / f"scripts/{module}.py").read_text())
            functions = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
            for node in ast.walk(tree):
                if isinstance(node, ast.arg):
                    self.assertNotIn(node.arg, functions, module)
                elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                    self.assertNotIn(node.id, functions, module)

    def test_codex_plan_is_read_only(self):
        argv = self.tmp / "args"
        for cwd in (self.repo, self.tmp):
            r = self.invoke("codex", "--mode", "plan", cwd=cwd, extra={"FAKE_ARGV": str(argv)})
            self.assertEqual(r.returncode, 0, r.stdout)
            args = json.loads(argv.read_text())
            self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
            self.assertIn("EMPTY_OUTPUT", self.invoke("codex", "--mode", "plan", mode="empty", cwd=cwd).stdout)
        r = self.invoke("codex", "--mode", "plan", "--files", "a", extra={"FAKE_WRITE": "a/new"})
        self.assertEqual(r.returncode, 13, r.stdout)
        r = self.invoke("codex", "--mode", "remediate", "--files", "a", extra={"FAKE_WRITE": "a/new2", "FAKE_ARGV": str(argv)})
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("workspace-write", argv.read_text())

    def test_ignored_submodule_changes_are_seen(self):
        sub = self.repo / "sub"
        sub.mkdir()
        self.git("init", "-q", cwd=sub)
        (sub / "f").write_text("one")
        self.git("add", "-A", cwd=sub)
        self.git("commit", "-qm", "sub", cwd=sub)
        (self.repo / ".gitmodules").write_text('[submodule "sub"]\n\tpath = sub\n\turl = ./sub\n\tignore = all\n')
        self.git("add", ".gitmodules", "sub")
        self.git("commit", "-qm", "link")
        self.git("config", "diff.ignoreSubmodules", "all")
        for change in (lambda: (sub / "f").write_text("two"), lambda: self.git("commit", "-qam", "more", cwd=sub)):
            ok, fields = self.check(change)
            self.assertFalse(ok)
            self.assertEqual(json.loads(fields["CHANGED_FILES"]), ["sub"])

    def test_unreadable_brief_reply(self):
        plan = "- Read the config.\n- If the script cannot read the input file, exit 1."
        for reply, code in ((plan, 0), ("The script cannot read the input file today. " * 12, 0),
                            ("Cannot read the brief file.", 12), ("I couldn\u2019t open the instructions.", 12)):
            r = self.invoke(mode="success_banner", extra={"FAKE_STDOUT": reply})
            self.assertEqual(r.returncode, code, r.stdout)
            self.assertEqual("could not read the brief" in r.stdout, code == 12)

    def test_assigned_secret_rule(self):
        mixed = "a1B2" * 3
        for line in ('cache_key = "user-profile"', 'sort_key="created_at"', '"primary_key": "customer_id"', "foreign_key='users.user_id'",
                     'partition-key: "tenant_id_1"', "token = 'continue_token'", '"token": "next-page"', 'cache_key = "userProfile"', 'sort_key="createdAt"',
                     'partitionKey: "TenantId"', "row_key: 'Orders.CustomerName'", 'monkey = "abcdefgh1234"'):
            self.assertEqual(b3.detect_leaks(line), [], line)
        for name in ("MY_API_TOKEN", "api_key", "client_secret", "private_key", "access-key", "token", "cache_key", "password",
                     "db-password", "aws_secret_access_key"):
            for form in ('{} = "{}"', "{}: '{}'", '"{}": "{}"'):
                line = form.format(name, mixed)
                self.assertEqual(b3.detect_leaks(line), ["assigned-secret"], name)
                self.assertNotIn(mixed, b3.redact(line))
        for name in ("api_key", "private_key", "access-key", "signing_key", "ssh_key", "token", "client_secret", "password"):
            self.assertTrue(b3.detect_leaks(name + ' = "' + "abcdEfgh" + "IjklMnop" + '"'), name)
        for name in ("password", "client_secret", "api_key", "MY_API_TOKEN"):  # ordinary words are no excuse here
            self.assertTrue(b3.detect_leaks(name + '="' + "correct-horse" + '"'), name)

    def test_pagination_tokens(self):
        for stem in ("page", "next", "next_page", "continuation", "csrf"):
            for sep in ("_", "-"):
                name = stem + sep + "token"
                line = name + ' = "' + "continue_here" + '"'
                self.assertEqual(b3.detect_leaks(line), [], name)
                for prefix in ("api_", "access_", "auth_", "refresh_", "secret_", "my_"):
                    self.assertEqual(b3.detect_leaks(prefix + line), ["assigned-secret"], prefix + name)
                for value in ("continueHere", "continue2", "12345678"):
                    self.assertEqual(b3.detect_leaks(name + '="' + value + '"'), ["assigned-secret"], name)

    def test_pattern_speed(self):
        header = "-----BEGIN " + "PRIVATE KEY-----"
        for unit in ("a-", "a_", "A_", "a", "0a1b", "x=", '{"k":"v",', header + "\n", "token ", "token='", "A_KEY=", "api_key", "\n ",
                     "retry 1", "permission "):
            text = unit * (200000 // len(unit))
            for run in (b3.redact, b3.detect_leaks, b3.classify, b3.permission_line):
                start = time.monotonic()
                run(text)
                self.assertLess(time.monotonic() - start, 5, (unit, run.__name__))

    def test_snapshot_error_reasons(self):
        key = "AKIA" + "C" * 16
        self.assertIn("index", self.invoke("codex", mode="break_git").stdout.split("SCOPE_CHECK: UNVERIFIED")[1].splitlines()[0])
        r = self.invoke("codex")
        self.assertIn("RAW: cannot record working tree state: git ls-files failed", r.stdout)
        error = RuntimeError("x" * 285 + "\n" + key + " tail")
        self.assertNotIn("AKIA", b3.error_line(error))
        self.assertEqual(len(b3.error_line(error).splitlines()), 1)
        self.assertLessEqual(len(b3.error_line(error)), 300)

    def check(self, change, scope=("a",)):
        check = b3.WriteCheck(self.repo, list(scope))
        change()
        fields, ok, _ = check.report()
        return ok, dict(fields)

    def test_hooks_in_the_repository_follow_the_scope(self):
        (self.repo / "hooks").mkdir()
        hook = self.repo / "hooks/pre-commit"
        hook.write_text("old")
        self.git("add", "-A")
        self.git("commit", "-qm", "hooks")
        self.git("config", "core.hooksPath", "hooks")
        self.assertTrue(self.check(lambda: hook.write_text("new"), ["hooks"])[0])
        self.assertTrue(self.check(lambda: (self.repo / "hooks/pre-push").write_text("new"), ["hooks"])[0])
        self.assertFalse(self.check(lambda: hook.write_text("newer"))[0])
        (self.repo / ".gitignore").write_text("hooks/_*\n")
        ok, fields = self.check(lambda: (self.repo / "hooks/_post-merge").write_text("new"), ["hooks"])
        self.assertFalse(ok)
        self.assertEqual(json.loads(fields["SCOPE_VIOLATION"]), ["hooks/_post-merge"])
        self.git("config", "core.hooksPath", ".git/hooks")
        self.assertFalse(self.check(lambda: (self.repo / ".git/hooks/pre-push").write_text("new"), [])[0])

    def test_hooks_path_without_a_folder(self):
        for value in ("/dev/null", "", "missing"):
            self.git("config", "core.hooksPath", value)
            r = self.invoke("codex", "--files", "a", extra={"FAKE_WRITE": "a/" + (value.strip("/").replace("/", "") or "empty")})
            self.assertEqual(r.returncode, 0, r.stdout)
        ok, fields = self.check(lambda: (self.repo / ".git/hooks/pre-commit").write_text("x"))
        self.assertFalse(ok, fields)

    def test_info_files(self):
        self.b3("limits", "status")  # b3 adds its own exclude entry before the baseline
        for name in ("exclude", "attributes"):
            path = self.repo / ".git/info" / name
            path.parent.mkdir(exist_ok=True)

            def change():
                with open(path, "a") as f:
                    f.write("evil.py\n")

            ok, fields = self.check(change)
            self.assertFalse(ok, name)
            self.assertIn("info/" + name, fields["SCOPE_VIOLATION"])
        path.unlink()
        (self.repo / ".git/info/exclude").unlink()
        self.assertEqual(self.invoke("codex", "--files", "a").returncode, 0)

    def test_fetched_tags_during_run(self):
        remote = self.tmp / "remote.git"
        self.git("clone", "--bare", ".", str(remote))
        self.git("remote", "add", "origin", str(remote))
        self.git("fetch", "origin")
        self.git("tag", "light", cwd=remote)
        self.git("tag", "-a", "annotated", "-m", "message", cwd=remote)
        agent = self.tmp / "codex"
        agent.write_text("#!/bin/sh\ngit fetch origin || exit 1\necho done\n")
        agent.chmod(0o755)
        r = self.invoke("codex", "--mode", "review", extra={"PATH": str(self.tmp) + ":" + self.env["PATH"]})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('NEW_TAGS: ["refs/tags/annotated", "refs/tags/light"]', r.stdout)
        self.assertNotIn("REFS_MOVED", r.stdout)
        self.assertIn("fetch", r.stdout)
        self.assertFalse(self.check(lambda: self.git("tag", "manual"))[0])
        self.git("commit", "--allow-empty", "-qm", "local")
        check = b3.WriteCheck(self.repo, [], True)
        self.git("tag", "local")
        self.git("tag", "-f", "light")
        self.git("tag", "-d", "annotated")
        self.git("fetch", "--no-tags", "origin")
        fields, ok, _ = check.report()
        self.assertFalse(ok)
        self.assertEqual(json.loads(dict(fields)["REFS_MOVED"]),
                         ["refs/tags/annotated", "refs/tags/light", "refs/tags/local"])

    def test_explicit_tag_fetch_and_old_scope(self):
        remote = self.tmp / "remote.git"
        self.git("clone", "--bare", ".", str(remote))
        self.git("tag", "explicit", cwd=remote)
        check = b3.WriteCheck(self.repo, [], True)
        saved = vars(check).copy()
        del saved["fetched"]
        self.git("fetch", str(remote), "tag", "explicit")
        self.assertFalse(any(check.changed()))
        self.assertTrue(check.report()[1])
        self.assertFalse(b3.WriteCheck.restore(saved).report()[1])
        self.git("tag", "own")
        self.git("fetch", ".", "tag", "own")
        self.assertIn("refs/tags/own", check.changed()[2])

    def test_refs(self):
        self.git("branch", "other")
        self.git("tag", "v1")
        (self.repo / "b/y.txt").write_text("edit")
        for change, names in ((("branch", "-D", "other"), ["refs/heads/other"]), (("tag", "-f", "v2"), ["refs/tags/v2"]),
                              (("tag", "-d", "v1"), ["refs/tags/v1"])):
            ok, fields = self.check(lambda: self.git(*change))
            self.assertFalse(ok)
            self.assertEqual(json.loads(fields["REFS_MOVED"]), names)
        self.assertEqual(json.loads(self.check(lambda: self.git("stash"))[1]["REFS_MOVED"]), ["refs/stash"])
        self.assertNotIn("REFS_MOVED", self.check(lambda: None)[1])
        self.b3("scope", "start", "--read-only", "--name", "main")
        self.assertEqual(self.b3("scope", "check", "--name", "main").returncode, 0)
        self.git("branch", "new")
        r = self.b3("scope", "check", "--name", "main")
        self.assertEqual(r.returncode, 13)
        self.assertIn('REFS_MOVED: ["refs/heads/new"]', r.stdout)

    def test_nested_repositories(self):
        nested = self.repo / "nested"
        nested.mkdir()
        self.git("init", "-q", cwd=nested)
        (nested / "f").write_text("one")
        self.git("add", "-A", cwd=nested)
        self.git("commit", "-qm", "nested", cwd=nested)
        file = nested / "f"

        def commit():
            self.git("commit", "-qam", "more", cwd=nested)

        self.assertTrue(self.check(lambda: None)[0])
        for kind in ("untracked", "submodule"):
            if kind == "submodule":
                self.git("add", "nested")
                self.git("commit", "-qm", "link")
            file.write_text(kind + " dirty")
            for change in (lambda: file.write_text(kind + " again"), commit):
                ok, fields = self.check(change)
                self.assertFalse(ok, kind)
                self.assertEqual(json.loads(fields["CHANGED_FILES"]), ["nested/" if kind == "untracked" else "nested"])
        with mock.patch.object(b3, "NESTED_FILES", 0):  # over the limit: metadata only
            self.assertFalse(self.check(lambda: file.write_text("a longer text"))[0])
        self.assertTrue(b3.fingerprint(file, False).startswith("metadata:"))
        with mock.patch.object(b3, "NESTED_DEPTH", 0):
            self.assertFalse(self.check(lambda: (nested / "g").touch())[0])
        (self.repo / "plain").mkdir()
        self.assertIsNone(b3.nested_fingerprint(self.repo / "plain", [1], 0))

    def test_output_of_gates_and_logs_is_redacted(self):
        key = "AKIA" + "D" * 16
        block = "-----BEGIN " + "PRIVATE KEY-----\n" + "QUJD\n" * 20
        script = self.tmp / "out.py"
        script.write_text(f"print({block!r}); print('1 passed', {key!r})")
        r = self.b3("gates", "--only", "tests", "--test-cmd", f"{sys.executable} {script} {key}")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertNotIn(key, r.stdout)
        self.assertNotIn("QUJD", r.stdout)  # the header is above the lines that are kept
        value = "abc123" * 3
        self.b3("runlog", "add", "--kv", "event=failover", "reason=uses " + key + " now", "MY_API_" + "KEY=" + value)
        log = (self.repo / ".3brains/runs/runs.jsonl").read_text()
        self.assertNotIn(key, log)
        self.assertNotIn(value, log)
        self.assertIn('"reason": "uses [REDACTED:aws-access-key] now"', log)
        self.assertIn('"event": "failover"', log)
        r = self.b3("split", "collect", "--slice", key)
        self.assertEqual(r.returncode, 12)
        self.assertIn("REDACTED", r.stderr)
        self.assertNotIn(key, r.stderr)

    def test_interrupted_writing_run(self):
        env = {**self.env, "FAKE_MODE": "child"}
        p = subprocess.Popen([sys.executable, str(test_b3.B3), "run", "codex", "--brief", str(self.tmp / "brief.md")],
                             cwd=self.repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        end = time.monotonic() + 10
        while not (self.repo / "child-started").exists() and time.monotonic() < end:
            time.sleep(0.02)
        p.send_signal(signal.SIGTERM)
        out, err = p.communicate(timeout=20)
        self.assertEqual(p.returncode, 128 + signal.SIGTERM, err)
        self.assertIn("SCOPE_CHECK: UNVERIFIED", out)
        self.assertIn("edits may exist", out)

    def test_keys_in_dependency_folders(self):
        folders = ("node_modules", ".venv", "venv", "site-packages", "vendor", "target")
        (self.repo / ".gitignore").write_text("".join(f + "/\n" for f in folders) + "certs/\n")
        for folder in folders + ("certs",):
            (self.repo / folder / "x").mkdir(parents=True)
            for name in ("cacert.pem", "test.key"):
                ok, fields = self.check(lambda: (self.repo / folder / "x" / name).write_text("x"))
                self.assertEqual(ok, folder != "certs", fields)
        self.assertFalse(self.check(lambda: (self.repo / "vendor/x/.env").write_text("x"))[0])
        self.assertFalse(self.check(lambda: (self.repo / "vendor/x/credentials.json").write_text("x"))[0])

    def test_translated_git_message(self):
        real = b3.shutil.which("git")
        fake = self.tmp / "bin/git"
        fake.parent.mkdir()
        fake.write_text(f"""#!/bin/sh
if [ "$LC_ALL" != C ] && [ "$2" = --is-inside-work-tree ]; then echo "fatal: kein Git-Repository" >&2; exit 128; fi
exec {real} "$@"
""")
        fake.chmod(0o755)
        r = self.invoke(cwd=self.tmp, extra={"PATH": f"{fake.parent}:{self.env['PATH']}", "LC_ALL": "de_DE.UTF-8"})
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("UNVERIFIED: outside a Git repository", r.stdout)

    # observed with codex, which gave "3:55 AM"; a fixed time would fail when the tests run just before it
    REAL_LIMIT = ("ERROR: You\u2019ve hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), visit "
                  "https://chatgpt.com/settings/usage to purchase more credits or try again at "
                  + (b3.dt.datetime.now() + b3.dt.timedelta(hours=3)).strftime("%I:%M %p").lstrip("0") + ".")

    def test_limit_after_quoted_permission_text(self):
        quoted = 'return "permission denied" if denied else ""\n'
        transcript = "running step\n" * 40 + quoted + self.REAL_LIMIT + "\n" + self.REAL_LIMIT
        r = self.invoke("codex", mode="failed_banner", extra={"FAKE_STDOUT": "", "FAKE_STDERR": transcript})
        self.assertEqual(r.returncode, 10, r.stdout)
        self.assertIn("RESET_ESTIMATED: false", r.stdout)
        self.assertIn("SCOPE: daily", r.stdout)
        limit = "You've hit your usage limit."
        for text, code in ((limit + "\nPermission denied", 15), (limit + " Permission denied", 15), ("Permission denied\n" + limit, 10),
                           ("Permission denied\n" + "step\n" * 30 + "fatal: boom", 12), ("12: permission denied\nfatal: boom", 12),
                           ("Permission denied (os error 13)", 15)):
            self.b3("limits", "clear", "codex")
            r = self.invoke("codex", mode="failed_banner", extra={"FAKE_STDOUT": "", "FAKE_STDERR": text})
            self.assertEqual(r.returncode, code, (text[:60], r.stdout))

    def test_recorded_codex_limit(self):
        """#33 The message of two real limits on 2026-12-29 (codex 0.180.0), word for word."""
        text = ("ERROR: You\u2019ve hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), visit "
                "https://chatgpt.com/settings/usage to purchase more credits or try again at 4:31 AM.")
        self.addCleanup(b3.time.tzset)  # runs after the patch is undone
        with mock.patch.dict(os.environ, {"TZ": "UTC0"}):
            b3.time.tzset()
            for at, secs in (((1, 18, 25), 11555), ((1, 25, 43), 11117)):
                with mock.patch.object(b3, "now", return_value=b3.dt.datetime(2026, 12, 29, *at, tzinfo=b3.UTC)):
                    for end in ("", "\ntokens used\n204,066\n"):
                        r = b3.classify_run("running step\n" * 40 + text + "\n" + text + end, "", 1, False)
                        self.assertEqual((r["kind"], r["scope"], r["reset_seconds"], r["raw"]), ("LIMIT", "daily", secs, text))

    def test_limit_in_the_middle_of_a_run(self):
        """#33 The second real limit came after Codex had changed files; its output ended with the token count."""
        fake = self.tmp / "limited" / "codex"
        fake.parent.mkdir()
        fake.write_text("#!/bin/sh\necho partial > a/partial.txt\nprintf '%s\\n' \"$LIMIT\" \"$LIMIT\" 'tokens used' '204,066' >&2\nexit 1\n")
        fake.chmod(0o755)
        r = self.invoke("codex", "--mode", "implement", "--files", "a/",
                        extra={"PATH": f"{fake.parent}:{self.env['PATH']}", "LIMIT": self.REAL_LIMIT})
        self.assertEqual(r.returncode, 10, r.stdout)
        self.assertIn("RESET_ESTIMATED: false", r.stdout)
        self.assertIn('PARTIAL_STATE: ["a/partial.txt"]', r.stdout)
        row = json.loads((self.repo / ".3brains/runs/runs.jsonl").read_text().splitlines()[-1])
        self.assertEqual((row["status"], row["tokens"], row["tokens_source"]), ("LIMIT", 204066, "reported"))

    def test_real_limit_message_on_exit_0(self):
        for text in (self.REAL_LIMIT, self.REAL_LIMIT.replace("ERROR: ", ""), self.REAL_LIMIT.replace("\u2019", "'")):
            verdict = b3.classify_run("", text, 0, False, True)
            self.assertEqual(verdict["kind"], "LIMIT", text)
            self.assertIsNotNone(verdict["reset_seconds"])
        for text in (self.REAL_LIMIT + " Handled correctly.", "The reply \u201cYou\u2019ve hit your usage limit\u201d is handled.",
                     "Quota exceeded. Visit the retry code, it looks right."):
            self.assertEqual(b3.classify_run("", text, 0, False, True)["kind"], "OK", text)

    def test_brief_and_settings(self):
        argv, capture = self.tmp / "args", self.tmp / "capture"
        brief = "long brief " * 25000
        (self.tmp / "brief.md").write_text(brief)
        extra = {"FAKE_ARGV": str(argv), "FAKE_BRIEF": str(capture)}
        r = self.invoke(extra=extra)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertTrue(capture.read_text().endswith(brief))
        self.assertNotIn("long brief", argv.read_text())
        args = json.loads(argv.read_text())
        deny = json.loads(args[args.index("--settings") + 1])["permissions"]["deny"]
        self.assertIn("command(rm)", deny)
        self.assertNotIn("command(rm)", b3.AGY_DENY)
        for env in ({"FAKE_HELP": "no support"}, {"FAKE_HELP_EXIT": "1"}, {"B3_AGY_EXTRA_ARGS": "--settings={}"}):
            r = self.invoke(extra={**extra, **env})
            self.assertIn("NOTE:", r.stdout)
            self.assertNotIn("--settings", json.loads(argv.read_text()))
        self.assertEqual(self.invoke("agy", "--timeout", "1", mode="child").returncode, 13)
        self.assertFalse(list((self.repo / ".3brains/runs").glob("*.brief")))
        for mode in ("error", "limit_daily"):
            self.assertNotEqual(self.invoke(mode=mode).returncode, 0)
        self.assertFalse(list((self.repo / ".3brains/runs").glob("*.brief")))

    def test_errors(self):
        self.assertIn("STATUS: ERROR", self.b3("run", "agy", "--brief", "missing").stdout)
        (self.repo / ".3brains.json").symlink_to(self.tmp / "brief.md")
        with self.assertRaises(OSError):
            b3.configured_test_cmd(self.repo)
        with mock.patch.dict(os.environ, self.env), mock.patch.object(b3, "agent_run", side_effect=PermissionError), mock.patch("builtins.print"):
            self.assertEqual(b3.main(["run", "agy", "--workdir", str(self.repo), "--brief", str(self.tmp / "brief.md")]), 12)
        self.assertFalse(list((self.repo / ".3brains/runs").glob("*.brief")))

    def test_staged(self):
        key = "AKIA" + "B" * 16
        unusual = ":odd\nfile"
        for name in ("a/x.txt", "b/y.txt", "-new", unusual):
            (self.repo / name).write_text(key)
        (self.repo / "binary").write_bytes(b"\0" + key.encode())
        (self.repo / "alias").symlink_to("a/x.txt")
        self.git("add", "-A")
        (self.repo / "a/x.txt").write_text("clean")
        (self.repo / "b/y.txt").unlink()
        (self.repo / "-new").write_text("clean")
        self.git("update-index", "--add", "--cacheinfo", "160000", self.git("rev-parse", "HEAD").stdout.strip(), "module")
        hits = b3.secret_hits(self.repo)
        self.assertEqual(hits.count("(staged)"), 3, hits)
        self.assertEqual(len(hits.splitlines()), 4)
        self.assertNotIn(key, hits)

    def test_shared_names_and_config(self):
        import guard
        for name in (".env", ".env.local", "credentials", "credentials.yaml", "id_rsa", "server.pem", ".npmrc"):
            self.assertTrue(guard.secret_name(name), name)
        for name in ("credentials.ts", "credentials.go", "credentials.md", ".env.example", ".env.sample", ".env.template", ".env.dist"):
            self.assertFalse(guard.secret_name(name), name)
        self.assertTrue(guard.protected(self.repo / ".3brains/scopes.json"))
        victim = self.repo / ".3brains.json"
        victim.symlink_to(self.tmp / "brief.md")
        self.assertEqual(self.b3("gates", "--only", "tests").returncode, b3.EXIT_ERROR)

    def test_corrupt_or_missing_state(self):
        for agent, mode in (("agy", "plan"), ("codex", "review")):
            self.assertEqual(self.invoke(agent, "--mode", mode, mode="success_banner",
                                         extra={"FAKE_STDOUT": "Cannot read the brief file."}).returncode,
                             12 if agent == "agy" else 0)
        self.assertEqual(self.b3("scope", "start", "--files", "a", "--name", "one").returncode, 0)
        path = self.repo / ".3brains/scopes.json"
        path.write_text('{"one": {}}')
        self.assertIn("STATUS: ERROR", self.b3("scope", "check", "--name", "one").stdout)
        path.unlink()
        self.assertEqual(self.b3("scope", "start", "--files", "a").returncode, 0)
        (self.repo / ".git/index").write_bytes(b"broken")
        self.assertEqual(self.b3("scope", "check").returncode, 12)

    def test_scope_guard_and_revert(self):
        self.b3("guard", "on")
        for tool, args in (("Write", {"file_path": ".3brains/scopes.json"}),
                           ("Edit", {"file_path": ".3brains/scopes.json"}),
                           ("Bash", {"command": "echo hi > .3brains/scopes.json"})):
            self.assertEqual(test_b3.TestGuard.run_guard(self, tool, args).returncode, 2)
        file = self.repo / "b/y.txt"
        file.write_text("dirty")
        self.assertEqual(self.b3("scope", "start", "--files", "a").returncode, 0)
        self.git("restore", "b/y.txt")
        self.assertEqual(self.b3("scope", "check").returncode, 13)

    def test_scope(self):
        for args in (("check",), ("start",), ("start", "--files", "a", "--name", "../x"),
                     ("start", "--name", ".hidden", "--read-only")):
            r = self.b3("scope", *args)
            self.assertEqual(r.returncode, 12, r.stderr)
            self.assertIn("STATUS: ERROR", r.stdout)
        self.assertEqual(self.b3("scope", "start", "--files", "a").returncode, 0)
        self.assertEqual(self.b3("scope", "start", "--read-only", "--name", "review").returncode, 0)
        path = self.repo / ".3brains/scopes.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        (self.repo / "a/x.txt").write_text("new")
        self.assertEqual(self.b3("scope", "check").returncode, 0)
        self.assertEqual(self.b3("scope", "check", "--name", "review").returncode, 13)
        (self.repo / "b/y.txt").unlink()
        for _ in range(2):
            self.assertEqual(self.b3("scope", "check").returncode, 13)
        path.write_text("{")
        self.assertIn("STATUS: ERROR", self.b3("scope", "check").stdout)

    def test_renew(self):
        self.assertIn("GUARD: off", self.invoke("codex").stdout)
        self.b3("guard", "on", "--allow-commit", "--write-root", "a", "--ttl-min", "10")
        path = self.repo / ".3brains/guard.json"
        cfg = json.loads(path.read_text())
        cfg["expires"] = b3.iso(b3.now() + b3.dt.timedelta(minutes=1))
        path.write_text(json.dumps(cfg))
        self.assertIn("GUARD: active", self.b3("scope", "start", "--files", "a").stdout)
        new = json.loads(path.read_text())
        self.assertGreater(new.pop("expires"), cfg.pop("expires"))
        self.assertEqual(new, cfg)
        for value, state in (("{", "unsafe"), ("{}", "unsafe"), (json.dumps({"expires": "2001-01-01T00:00:00Z", **cfg}), "expired")):
            path.write_text(value)
            self.assertIn("GUARD: " + state, self.invoke("codex").stdout)
            self.assertEqual(path.read_text(), value)
        path.chmod(0)
        self.assertIn("GUARD: unsafe", self.invoke("codex").stdout)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0)
        path.unlink()
        path.symlink_to(self.tmp / "brief.md")
        self.assertIn("GUARD: unsafe", self.invoke("codex").stdout)
        self.assertTrue(path.is_symlink())
