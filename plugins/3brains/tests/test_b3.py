import json, os, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
B3 = ROOT / "scripts" / "b3.py"
GUARD = ROOT / "scripts" / "guard.py"
FAKEBIN = ROOT / "tests" / "fakebin"
sys.path.insert(0, str(ROOT / "scripts"))
import b3  # noqa: E402

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.env = {**os.environ, **GIT_ENV, "PATH": f"{FAKEBIN}:{os.environ['PATH']}", "B3_RETRY_DELAY": "0",
                    "FAKE_COUNTER": str(self.tmp / "counter"), "FAKE_LOG": str(self.tmp / "calls.log"),
                    "B3_AGY_SETTINGS": str(self.tmp / "agy" / "settings.json")}
        self.git("init", "-q", "-b", "main")
        (self.repo / "a").mkdir(); (self.repo / "b").mkdir()
        (self.repo / "a" / "x.txt").write_text("1\n"); (self.repo / "b" / "y.txt").write_text("1\n")
        self.git("add", "-A"); self.git("commit", "-qm", "init")
        (self.tmp / "brief.md").write_text("Implement the thing.\n")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def git(self, *a, cwd=None):
        return subprocess.run(["git", *a], cwd=cwd or self.repo, env=self.env, capture_output=True, text=True, check=True)

    def b3(self, *args, mode="ok", cwd=None, extra=None):
        env = {**self.env, "FAKE_MODE": mode, **(extra or {})}
        return subprocess.run([sys.executable, str(B3), *args], cwd=cwd or self.repo, env=env, capture_output=True, text=True)

    def calls(self):
        p = self.tmp / "calls.log"
        return p.read_text().split() if p.exists() else []


class TestClassify(unittest.TestCase):
    def test_cases(self):
        c = b3.classify
        self.assertEqual(c("x", 0)["kind"], "OK")
        self.assertEqual(c("You've hit your usage limit. Resets in 3 hours.")["kind"], "LIMIT")
        r = c("You've hit your usage limit. Resets in 3 hours.")
        self.assertAlmostEqual(r["reset_seconds"], 3 * 3600, delta=5)
        self.assertEqual(r["scope"], "daily")
        w = c("weekly usage limit reached. Try again at 2099-01-01T00:00:00Z")
        self.assertEqual((w["kind"], w["scope"]), ("LIMIT", "weekly"))
        self.assertEqual(c("HTTP 429 Too Many Requests")["kind"], "TRANSIENT")
        self.assertEqual(c("HTTP 503 overloaded")["kind"], "TRANSIENT")
        self.assertEqual(c("rate limit exceeded, retry after 2")["kind"], "TRANSIENT")
        self.assertEqual(c("rate limit hit, retry after 7200")["kind"], "LIMIT")
        self.assertEqual(c("usage limit reached. resets in 30 seconds")["kind"], "TRANSIENT")
        self.assertEqual(c("fatal: unknown option")["kind"], "ERROR")
        self.assertEqual(c("error at line 502 of parser.c")["kind"], "ERROR")

    def test_real_limit_messages(self):
        known_ok = {"You have exhausted your capacity on this model.",
                    "You hit your spend cap set in your workspace. Increase your spend cap to continue."}
        # wording found in codex-cli 0.174.0 and agy 1.6.2, plus common provider error codes
        for text in ("You've hit your usage limit.", "ERROR: You've reached your usage limit. Try again later.",
                     "You have reached your workspace credit limit", "You are out of credits.",
                     "Quota exceeded. Check your plan and billing details.", "You have reached your quota limit.",
                     "Individual quota reached.", "You have exhausted your capacity on this model.",
                     "5-hour limit reached", "daily message limit reached",
                     "You hit your spend cap set in your workspace. Increase your spend cap to continue.",
                     "You've reached your usage limits", "usage limits reached",
                     '{"error":{"type":"usage_limit_reached"}}', '{"code":"insufficient_quota"}'):
            with self.subTest(text=text):
                self.assertEqual(b3.classify(text)["kind"], "LIMIT")
                if not text.startswith("{"):
                    expected = "OK" if text in known_ok else "LIMIT"
                    self.assertEqual(b3.classify_run("", text, 0, False, True)["kind"], expected)
        for text in ("HTTP 429 rate limit", "rate_limit_exceeded", "RESOURCE_EXHAUSTED", "rateLimitExceeded", "RateLimitError: slow down"):
            with self.subTest(text=text):
                self.assertEqual(b3.classify(text)["kind"], "TRANSIENT")

    def test_ordinary_errors_are_not_limits(self):
        for text in ("AssertionError: token limit", "ValueError: maximum token limit exceeded",
                     "error: input exceeds the token limit", "You have exceeded your token limit for this context",
                     "recursion limit reached", "file size limit exceeded", "message limit = 5",
                     "tests/test_api.py:12: usage limit reached", "FAILED test_quota - quota exceeded",
                     "E   assert 'usage limit reached' in out", '+    print("usage limit reached")',
                     "expected 'rate limit' in reply", "src/rate_limiter.py failed to compile",
                     "OSError: [Errno 122] Disk quota exceeded", "write failed: disk quota exceeded",
                     "OSError: [Errno 69] Disc quota exceeded"):
            with self.subTest(text=text):
                r = b3.classify(text)
                self.assertEqual((r["kind"], r["rate_limited"]), ("ERROR", False))

    def test_reset_time_comes_from_the_limit_message(self):
        r = b3.classify("will retry in 10 seconds\nweek 3 report\nYou've hit your usage limit.\nResets in 3 hours.")
        self.assertEqual((r["kind"], r["scope"], r["reset_seconds"]), ("LIMIT", "daily", 3 * 3600))
        self.assertEqual(r["raw"], "You've hit your usage limit.")

    def test_reset_durations_and_clock_times(self):
        for text, secs in (("Resets in 3h20m15s.", 12015), ("Resets in 3h20m.", 12000), ("Resets in 2h 5m", 7500),
                           ("try again in 1.898s", 1.898), ("Resets in 1 day, 2 hours", 93600)):
            with self.subTest(text=text):
                self.assertAlmostEqual(b3.parse_reset_seconds(text), secs)
        now = b3.dt.datetime(2026, 12, 23, 14, 0, tzinfo=b3.UTC)
        for text, secs in (("try again at 3:15 PM UTC", 4500), ("resets 3pm (UTC)", 3600), ("try again at 1:59 PM UTC", 0),
                           ("try again at 9:00 AM UTC", 19 * 3600), ("try again at 12:30 AM UTC", 10.5 * 3600),
                           ("try again at Dec 24th, 2026 3:15 PM UTC", 86400 + 4500), ("resets Jan 2 at 2pm UTC", 10 * 86400),
                           ("resets 3pm (Europe/Paris)", None), ("resets 3pm PST", None),
                           ("resets tomorrow at 3pm UTC", None), ("resets Monday at 3pm UTC", None), ("resets 3pm UTC or later", 3600), ("resets 13pm", None), ("resets Feb 31 at 3pm UTC", None)):
            with self.subTest(text=text):
                self.assertEqual(b3.clock_seconds(b3.CLOCK_RE.search(text), now), secs)

    def test_local_reset_time_after_a_clock_change(self):
        self.addCleanup(b3.time.tzset)  # runs after the patch is undone
        with mock.patch.dict(os.environ, {"TZ": "CET-1CEST,M3.5.0,M10.5.0/3"}):
            b3.time.tzset()  # clocks change on 29 March 2026: 3 PM on the 30th is 13:00 UTC
            now = b3.dt.datetime(2026, 3, 28, 12, 0, tzinfo=b3.UTC)
            self.assertEqual(b3.clock_seconds(b3.CLOCK_RE.search("try again at Mar 30, 2026 3:00 PM"), now), 49 * 3600)

    def test_streams_are_classified_separately(self):
        limit = "You've hit your usage limit. Resets in 3 hours."
        self.assertEqual(b3.classify_run(limit, ("y" * 400 + "\n") * 20, 1, False)["kind"], "LIMIT")
        self.assertEqual(b3.classify_run("You've hit your usage limit.", "week 3 report", 1, False)["scope"], "unknown")
        self.assertEqual(b3.classify_run("fatal: boom", limit, 1, False)["kind"], "LIMIT")

    def test_secret_scan(self):
        self.assertIn("aws-access-key", b3.detect_leaks("key=AKIA" "ABCDEFGHIJKLMNOP"))
        self.assertEqual(b3.detect_leaks("plain text"), [])


class TestRun(Base):
    def test_timeout_note_and_log(self):
        for agent, mode in (("agy", "timeout"), ("codex", "timeout"), ("codex", "exit124")):
            with self.subTest(agent=agent, mode=mode):
                r = self.b3("run", agent, "--brief", str(self.tmp / "brief.md"), "--timeout", "1", mode=mode)
                self.assertEqual(r.returncode, b3.EXIT_ERROR, r.stdout + r.stderr)
                self.assertIn("EXIT: 124", r.stdout)
                if mode == "timeout":
                    self.assertIn("NOTE: timed out after 1s; raise --timeout or narrow the brief", r.stdout)
                    self.assertIn("RAW: ", r.stdout.splitlines())
                else:
                    self.assertNotIn("timed out", r.stdout)
                log = self.repo / ".3brains/runs/runs.jsonl"
                self.assertIs(json.loads(log.read_text().splitlines()[-1])["timed_out"], mode == "timeout")

    def test_codex_ok_in_scope(self):
        r = self.b3("run", "codex", "--brief", str(self.tmp / "brief.md"), "--files", "a/", extra={"FAKE_WRITE": "a/new.txt"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("STATUS: OK", r.stdout)
        self.assertIn('"a/new.txt"', r.stdout)

    def test_scope_violation(self):
        r = self.b3("run", "codex", "--brief", str(self.tmp / "brief.md"), "--files", "a/", mode="scope_violation")
        self.assertEqual(r.returncode, b3.EXIT_SCOPE)
        self.assertIn("SCOPE_VIOLATION", r.stdout)

    def run_on_dirty(self, content, rel="b/y.txt", **kw):
        """Leave a user edit in b/y.txt, then run codex scoped to a/ while it writes `rel`."""
        (self.repo / "b" / "y.txt").write_text(content)
        return self.b3("run", "codex", "--mode", "remediate", "--brief", str(self.tmp / "brief.md"), "--files", "a/",
                       extra={"FAKE_WRITE": rel}, **kw)

    def test_edit_to_already_dirty_file_is_a_scope_violation(self):
        r = self.run_on_dirty("user edit\n")
        self.assertEqual(r.returncode, b3.EXIT_SCOPE, r.stdout + r.stderr)
        self.assertIn('CHANGED_FILES: ["b/y.txt"]', r.stdout)
        self.assertIn('SCOPE_VIOLATION: ["b/y.txt"]', r.stdout)

    def test_edit_to_already_untracked_file_is_a_scope_violation(self):
        (self.repo / "b" / "caf\u00e9 n.txt").write_text("user file\n")
        r = self.run_on_dirty("1\n", rel="b/caf\u00e9 n.txt")
        self.assertEqual(r.returncode, b3.EXIT_SCOPE, r.stdout + r.stderr)

    def test_reverting_a_user_edit_is_a_scope_violation(self):
        (self.repo / "b" / "y.txt").write_text("generated\n")
        self.git("commit", "-qam", "base")
        r = self.run_on_dirty("user edit\n")  # the fake writes the committed content back
        self.assertEqual(self.git("status", "--porcelain").stdout, "")
        self.assertEqual(r.returncode, b3.EXIT_SCOPE, r.stdout + r.stderr)

    def test_untouched_dirty_file_is_not_reported(self):
        r = self.run_on_dirty("user edit\n", rel="a/new.txt")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('CHANGED_FILES: ["a/new.txt"]', r.stdout)

    def test_partial_state_lists_edit_to_already_dirty_file(self):
        r = self.run_on_dirty("user edit\n", mode="limit_after_write")
        self.assertEqual(r.returncode, b3.EXIT_LIMIT, r.stdout + r.stderr)
        self.assertIn('PARTIAL_STATE: ["b/y.txt"]', r.stdout)

    def test_no_retry_on_top_of_partial_edits(self):
        r = self.run_on_dirty("1\n", rel="a/x.txt", mode="transient_after_write")
        self.assertEqual(r.returncode, b3.EXIT_TRANSIENT, r.stdout + r.stderr)
        self.assertEqual(len(self.calls()), 1, "must not run twice over partial edits")
        self.assertIn("NOTE: not retried", r.stdout)
        self.assertIn('CHANGED_FILES: ["a/x.txt"]', r.stdout)
        self.assertEqual(json.loads(self.b3("limits", "check", "codex").stdout)["state"], "available")

    def test_failed_run_reports_changes_and_violations(self):
        r = self.run_on_dirty("1\n", mode="error_after_write")
        self.assertEqual(r.returncode, b3.EXIT_ERROR, r.stdout + r.stderr)
        self.assertIn('SCOPE_VIOLATION: ["b/y.txt"]', r.stdout)

    def test_agent_commit_cannot_hide_changes(self):
        r = self.run_on_dirty("1\n", mode="commit")
        self.assertEqual(r.returncode, b3.EXIT_SCOPE, r.stdout + r.stderr)
        self.assertIn('SCOPE_VIOLATION: ["b/y.txt"]', r.stdout)
        self.assertIn("HEAD_MOVED", r.stdout)

    def test_agent_not_invoked_when_state_cannot_be_recorded(self):
        (self.repo / ".git" / "index").write_bytes(b"corrupt")
        r = self.b3("run", "codex", "--brief", str(self.tmp / "brief.md"))
        self.assertEqual(r.returncode, b3.EXIT_ERROR, r.stdout + r.stderr)
        self.assertIn("agent not invoked", r.stdout)
        self.assertEqual(self.calls(), [])

    def test_unverifiable_result_is_not_ok(self):
        r = self.b3("run", "codex", "--brief", str(self.tmp / "brief.md"), mode="break_git")
        self.assertEqual(r.returncode, b3.EXIT_ERROR, r.stdout + r.stderr)
        self.assertIn("SCOPE_CHECK: UNVERIFIED", r.stdout)
        self.assertNotIn("STATUS: OK", r.stdout)

    def test_rerun_with_same_result_reports_no_changes(self):
        for want in ('["a/x.txt"]', "[]"):
            r = self.run_on_dirty("user edit\n", rel="a/x.txt")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("CHANGED_FILES: " + want, r.stdout)

    def test_repo_without_commits(self):
        fresh = self.tmp / "fresh"
        fresh.mkdir()
        self.git("init", "-q", cwd=fresh)
        r = self.b3("run", "codex", "--brief", str(self.tmp / "brief.md"), cwd=fresh, extra={"FAKE_WRITE": "n.txt"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('CHANGED_FILES: ["n.txt"]', r.stdout)

    def test_rename_out_of_scope_reports_both_paths(self):
        self.git("mv", "a/x.txt", "b/x.txt")
        self.assertEqual(sorted(b3.dirty_snapshot(str(self.repo))), ["a/x.txt", "b/x.txt"])

    def test_daily_limit_recorded_and_short_circuits(self):
        r = self.b3("run", "codex", "--brief", str(self.tmp / "brief.md"), mode="limit_daily")
        self.assertEqual(r.returncode, b3.EXIT_LIMIT, r.stdout + r.stderr)
        self.assertIn("STATUS: LIMIT_REACHED", r.stdout)
        self.assertIn("SCOPE: daily", r.stdout)
        st = json.loads(self.b3("limits", "check", "codex").stdout)
        self.assertEqual(st["state"], "limited")
        n = len(self.calls())
        r2 = self.b3("run", "codex", "--brief", str(self.tmp / "brief.md"), mode="ok")
        self.assertEqual(r2.returncode, b3.EXIT_LIMIT)
        self.assertIn("cached", r2.stdout)
        self.assertEqual(len(self.calls()), n, "agent must not be invoked while limited")

    def test_weekly_limit_scope(self):
        r = self.b3("run", "agy", "--mode", "plan", "--brief", str(self.tmp / "brief.md"), mode="limit_weekly")
        self.assertEqual(r.returncode, b3.EXIT_LIMIT)
        self.assertIn("SCOPE: weekly", r.stdout)
        self.assertIn("RESET_AT: 2099-01-01T00:00:00Z", r.stdout)

    def test_probe_due_runs_and_clears(self):
        self.b3("limits", "record", "codex", "--seconds", "0", "--scope", "daily")
        r = self.b3("run", "codex", "--brief", str(self.tmp / "brief.md"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(json.loads(self.b3("limits", "check", "codex").stdout)["state"], "available")

    def test_transient_then_ok(self):
        r = self.b3("run", "codex", "--brief", str(self.tmp / "brief.md"), mode="transient_then_ok")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.calls()), 2)

    def test_server_down_not_a_limit(self):
        r = self.b3("run", "codex", "--brief", str(self.tmp / "brief.md"), mode="server_down")
        self.assertEqual(r.returncode, b3.EXIT_TRANSIENT)
        self.assertEqual(json.loads(self.b3("limits", "check", "codex").stdout)["state"], "available")

    def test_error_is_error(self):
        r = self.b3("run", "codex", "--brief", str(self.tmp / "brief.md"), mode="error")
        self.assertEqual(r.returncode, b3.EXIT_ERROR)
        self.assertIn("STATUS: ERROR", r.stdout)

    def test_brief_with_secret_refused(self):
        (self.tmp / "bad.md").write_text("use key AKIA" "ABCDEFGHIJKLMNOP please\n")
        r = self.b3("run", "codex", "--brief", str(self.tmp / "bad.md"))
        self.assertEqual(r.returncode, b3.EXIT_REFUSED)
        self.assertEqual(self.calls(), [])

    def test_review_mode_read_only(self):
        r = self.b3("run", "codex", "--mode", "review", "--brief", str(self.tmp / "brief.md"))
        self.assertEqual(r.returncode, 0)
        self.assertIn("CHANGED_FILES: []", r.stdout)

    def test_runlog_written(self):
        self.b3("run", "codex", "--brief", str(self.tmp / "brief.md"))
        s = json.loads(self.b3("runlog", "summary").stdout)
        self.assertEqual(s["total"], 1)
        self.assertIn("codex:OK", s["by_agent_status"])

    def test_state_dir_excluded_from_git(self):
        self.b3("limits", "status")
        self.assertEqual(self.git("status", "--porcelain").stdout.strip(), "")


class TestSilentFailures(Base):
    def test_success_limit_banner(self):
        for agent, mode, env in (("agy", "plan", {}), ("codex", "review", {"FAKE_STDOUT": "", "FAKE_STDERR": "Error: Your quota exceeded"})):
            r = self.b3("run", agent, "--mode", mode, "--brief", str(self.tmp / "brief.md"), mode="success_banner", extra=env)
            self.assertEqual(r.returncode, 10, r.stdout + r.stderr)
            self.assertIn("STATUS: LIMIT_REACHED", r.stdout)
            self.assertIn(agent, json.loads((self.repo / ".3brains/limits.json").read_text()))

    def test_success_reply_and_permission_precedence(self):
        for mode in ("implement", "remediate", "review"):
            env = {"FAKE_STDOUT": "APPROVED.", "FAKE_STDERR": "Quota exceeded"} if mode == "review" else {}
            r = self.b3("run", "codex", "--mode", mode, "--brief", str(self.tmp / "brief.md"), mode="success_banner", extra=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.b3("run", "agy", "--brief", str(self.tmp / "brief.md"), mode="failed_banner",
                    extra={"FAKE_STDOUT": "", "FAKE_STDERR": "You've hit your usage limit. Permission denied"})
        self.assertEqual(r.returncode, b3.EXIT_PERMISSION, r.stdout)
        self.assertEqual(json.loads(self.b3("limits", "status").stdout), {})

    def test_banner_boundaries(self):
        for tail in ("Retry.", "Retry later.", "Retry in 5m."):
            self.assertEqual(b3.classify_run("", "Quota exceeded. " + tail, 0, False, True)["kind"], "LIMIT")
        self.assertEqual(b3.classify_run("", "Quota exceeded. Retry handling looks right.", 0, False, True)["kind"], "OK")
        limit = "Usage limit reached."
        for reply in ("APPROVED. Handles usage limit reached.", "Update b3.py classify() for usage limit reached.",
                      limit + "\n- Retry", limit + "\nReview complete", limit + " `code`",
                      "Quota exceeded errors are now handled correctly.", "Usage limit reached handling looks right.",
                      "Usage limit reached: handling looks right.", "Quota exceeded. The retry path handles this correctly. Approved.",
                      "Quota exceeded. Retry later. Approved.", limit + " AssertionError", limit.ljust(400), limit + "\nRetry" * 4, limit + " resets in 2 seconds"):
            self.assertEqual(b3.classify_run("", reply, 0, False, True)["kind"], "OK", reply)
        self.assertEqual(b3.classify(limit, 0)["kind"], "OK")
        self.assertEqual(b3.classify_run("", limit, 0, True, True), b3.classify_run("", limit, 0, True))
        self.assertEqual(b3.classify_run("", "Error: You've hit your usage limit.\n\nUpgrade now\nRetry later\nResets in 1 hour",
                                         0, False, True)["kind"], "LIMIT")
        self.assertEqual(b3.classify_run("", "You've hit your usage limit. Upgrade to Pro (https://example.com/pro), or try again in 3 hours.",
                                         0, False, True)["kind"], "LIMIT")

    def test_permission_denied_is_not_ok(self):
        r = self.b3("run", "agy", "--mode", "plan", "--effort", "high", "--brief", str(self.tmp / "brief.md"), mode="perm_denied")
        self.assertEqual(r.returncode, b3.EXIT_PERMISSION, r.stdout + r.stderr)
        self.assertIn("STATUS: PERMISSION_DENIED", r.stdout)
        self.assertIn("agy-permissions apply", r.stdout)
        self.assertEqual(json.loads(self.b3("limits", "check", "agy").stdout)["state"], "available")
        s = json.loads(self.b3("runlog", "summary").stdout)
        self.assertIn("agy:PERMISSION_DENIED", s["by_agent_status"])

    def test_empty_agy_output_is_a_failure(self):
        r = self.b3("run", "agy", "--mode", "plan", "--brief", str(self.tmp / "brief.md"), mode="empty")
        self.assertEqual(r.returncode, b3.EXIT_ERROR)
        self.assertIn("STATUS: EMPTY_OUTPUT", r.stdout)

    def test_preamble_only_agy_output_is_a_failure(self):
        r = self.b3("run", "agy", "--mode", "plan", "--brief", str(self.tmp / "brief.md"), mode="preamble")
        self.assertEqual(r.returncode, b3.EXIT_ERROR, r.stdout)
        self.assertIn("STATUS: PREAMBLE_ONLY", r.stdout)
        s = json.loads(self.b3("runlog", "summary").stdout)
        self.assertIn("agy:PREAMBLE_ONLY", s["by_agent_status"])

    def test_short_real_plan_summary_is_not_a_preamble(self):
        r = self.b3("run", "agy", "--mode", "plan", "--brief", str(self.tmp / "brief.md"), mode="plan_summary")
        self.assertEqual(r.returncode, b3.EXIT_ERROR, r.stdout)
        self.assertIn("STATUS: NO_PLAN_BODY", r.stdout)
        self.assertIn("Retry once", r.stdout)
        self.assertIn("agy:NO_PLAN_BODY", json.loads(self.b3("runlog", "summary").stdout)["by_agent_status"])

    def test_short_structured_real_plan_is_ok(self):
        r = self.b3("run", "agy", "--mode", "plan", "--brief", str(self.tmp / "brief.md"), mode="structured_plan")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("STATUS: OK", r.stdout)

    def test_is_preamble_only_unit(self):
        self.assertTrue(b3.is_preamble_only("I'll check the repository metadata before drafting the execution plan."))
        self.assertTrue(b3.is_preamble_only("I\u2019ll check the repository metadata first."))
        self.assertFalse(b3.is_preamble_only(""))
        self.assertFalse(b3.is_preamble_only("I'll do it.\n\n# Plan\n- step one"))
        self.assertFalse(b3.is_preamble_only("x" * 500))
        self.assertFalse(b3.is_preamble_only("done: implemented"))

    def test_empty_codex_review_is_a_failure_but_implement_may_be_silent(self):
        r = self.b3("run", "codex", "--mode", "review", "--brief", str(self.tmp / "brief.md"), mode="empty")
        self.assertEqual(r.returncode, b3.EXIT_ERROR)
        r = self.b3("run", "codex", "--mode", "implement", "--brief", str(self.tmp / "brief.md"), mode="empty")
        self.assertEqual(r.returncode, 0)

    def test_doctor_probe(self):
        ok = self.b3("doctor", "--probe", mode="ok")
        self.assertIn("PASS  agy headless probe", ok.stdout)
        bad = self.b3("doctor", "--probe", mode="perm_denied")
        self.assertEqual(bad.returncode, 1)
        self.assertIn("FAIL  agy headless probe", bad.stdout)
        mixed = self.b3("doctor", "--probe", mode="perm_with_output")
        self.assertIn("FAIL  agy headless probe", mixed.stdout)
        self.assertIn("auto-denied", mixed.stdout)

    def test_doctor_probe_preamble_is_inconclusive_not_pass(self):
        r = self.b3("doctor", "--probe", mode="preamble")
        self.assertIn("WARN  agy headless probe", r.stdout)
        self.assertNotIn("PASS  agy headless probe", r.stdout)


class TestOutputCaps(Base):
    def test_implement_output_is_tailed_but_plan_is_full(self):
        brief = str(self.tmp / "brief.md")
        r = self.b3("run", "codex", "--mode", "implement", "--brief", brief, mode="big")
        self.assertEqual(r.returncode, 0)
        self.assertLess(len(r.stdout), 4500)
        self.assertIn("FINAL SUMMARY: all done", r.stdout)
        self.assertIn("full output in", r.stdout)
        full = Path(next(l.split(": ", 1)[1] for l in r.stdout.splitlines() if l.startswith("OUTPUT_FILE: ")))
        self.assertGreater(len(full.read_text()), 100000)
        p = self.b3("run", "agy", "--mode", "plan", "--brief", brief, mode="big")
        self.assertGreater(len(p.stdout), 50000)
        self.assertIn("truncated", p.stdout)

    def test_cap_is_configurable(self):
        r = self.b3("run", "codex", "--mode", "implement", "--brief", str(self.tmp / "brief.md"), mode="big",
                    extra={"B3_MAX_OUT_IMPLEMENT": "100"})
        self.assertLess(len(r.stdout), 1500)


class TestSplit(Base):
    def test_create_collect_apply_clean(self):
        r = self.b3("split", "create", "--slices", "a", "b")
        self.assertEqual(r.returncode, 0, r.stderr)
        wts = json.loads(r.stdout)["worktrees"]
        (Path(wts["a"]) / "a" / "new.txt").write_text("A\n")
        (Path(wts["b"]) / "b" / "y.txt").write_text("2\n")
        ca = self.b3("split", "collect", "--slice", "a", "--files", "a/")
        cb = self.b3("split", "collect", "--slice", "b", "--files", "b/")
        self.assertEqual((ca.returncode, cb.returncode), (0, 0), ca.stdout + cb.stdout + ca.stderr)
        patches = [json.loads(ca.stdout)["patch"], json.loads(cb.stdout)["patch"]]
        ap = self.b3("split", "apply", "--patches", *patches)
        self.assertEqual(ap.returncode, 0, ap.stdout + ap.stderr)
        self.assertEqual((self.repo / "a" / "new.txt").read_text(), "A\n")
        self.assertEqual((self.repo / "b" / "y.txt").read_text(), "2\n")
        self.assertEqual(self.b3("split", "clean").returncode, 0)
        self.assertFalse(Path(wts["a"]).exists())

    def test_scope_violation_on_collect(self):
        wts = json.loads(self.b3("split", "create", "--slices", "a").stdout)["worktrees"]
        (Path(wts["a"]) / "b" / "y.txt").write_text("hijack\n")
        c = self.b3("split", "collect", "--slice", "a", "--files", "a/")
        self.assertEqual(c.returncode, b3.EXIT_SCOPE)
        self.assertIn("b/y.txt", json.loads(c.stdout)["violations"])

    def test_overlap_is_conflict(self):
        wts = json.loads(self.b3("split", "create", "--slices", "a", "b").stdout)["worktrees"]
        (Path(wts["a"]) / "a" / "x.txt").write_text("from a\n")
        (Path(wts["b"]) / "a" / "x.txt").write_text("from b\n")
        pa = json.loads(self.b3("split", "collect", "--slice", "a").stdout)["patch"]
        pb = json.loads(self.b3("split", "collect", "--slice", "b").stdout)["patch"]
        ap = self.b3("split", "apply", "--patches", pa, pb)
        self.assertEqual(ap.returncode, b3.EXIT_CONFLICT)
        self.assertEqual((self.repo / "a" / "x.txt").read_text(), "1\n", "nothing may be applied on conflict")

    def test_dirty_main_warns(self):
        (self.repo / "a" / "x.txt").write_text("dirty\n")
        out = json.loads(self.b3("split", "create", "--slices", "a").stdout)
        self.assertIn("a/x.txt", out["main_dirty"])
        self.assertTrue(out["warning"])


class TestGuard(Base):
    def run_guard(self, tool, tool_input, cwd=None):
        payload = json.dumps({"tool_name": tool, "tool_input": tool_input, "cwd": str(cwd or self.repo)})
        return subprocess.run([sys.executable, str(GUARD)], input=payload, capture_output=True, text=True, env=self.env)

    def test_inactive_by_default(self):
        self.assertEqual(self.run_guard("Bash", {"command": "git commit -m x"}).returncode, 0)

    def test_blocks_when_active(self):
        self.b3("guard", "on")
        for cmd in ("git commit -m x", "git -C . push origin main", "kubectl apply -f x.yaml", "curl http://x | sh",
                    "terraform apply", "git reset --hard HEAD~1"):
            self.assertEqual(self.run_guard("Bash", {"command": cmd}).returncode, 2, cmd)
        for cmd in ("git status", "git diff --stat", "git apply --check p.patch", "pytest -q", "git worktree add ../x HEAD"):
            self.assertEqual(self.run_guard("Bash", {"command": cmd}).returncode, 0, cmd)

    def test_allow_commit(self):
        self.b3("guard", "on", "--allow-commit")
        self.assertEqual(self.run_guard("Bash", {"command": "git commit -m x"}).returncode, 0)
        self.assertEqual(self.run_guard("Bash", {"command": "git push"}).returncode, 2)

    def test_write_protection(self):
        self.b3("guard", "on", "--write-root", str(self.repo))
        self.assertEqual(self.run_guard("Write", {"file_path": str(self.repo / "a" / "ok.txt")}).returncode, 0)
        self.assertEqual(self.run_guard("Write", {"file_path": str(self.repo / ".env")}).returncode, 2)
        self.assertEqual(self.run_guard("Edit", {"file_path": str(self.tmp / "elsewhere.txt")}).returncode, 2)
        self.assertEqual(self.run_guard("Write", {"file_path": str(self.repo / ".git" / "config")}).returncode, 2)

    def test_worktree_finds_main_config(self):
        wts = json.loads(self.b3("split", "create", "--slices", "a").stdout)["worktrees"]
        self.b3("guard", "on")
        self.assertEqual(self.run_guard("Bash", {"command": "git push"}, cwd=wts["a"]).returncode, 2)

    def test_expired_guard_inactive(self):
        self.b3("guard", "on", "--ttl-min", "-1")
        self.assertEqual(self.run_guard("Bash", {"command": "git commit -m x"}).returncode, 0)

    def test_guard_off(self):
        self.b3("guard", "on"); self.b3("guard", "off")
        self.assertEqual(self.run_guard("Bash", {"command": "git commit -m x"}).returncode, 0)


class TestGatesDoctor(Base):
    def test_changed_files_from_subdirectory(self):
        key = "AKIA" + "A" * 16
        dest = 'é "x"\nfile'
        self.write_test(key + "\n" + "same\n" * 40, "old")
        self.git("add", "old")
        self.git("commit", "-qm", "base")
        self.git("mv", "old", dest)
        self.write_test(key + "\n" + "same\n" * 40 + "edit", dest)
        self.write_test("x" * 1000001 + "\n" + key + " " + key + "\npassword =\n'abcdefgh'", "new")
        (self.repo / "bad").write_bytes(b"\xff\n" + key.encode())
        (self.repo / "binary").write_bytes(b"\0" + key.encode())
        (self.repo / "link").symlink_to("new")
        r = self.b3("gates", "--only", "secrets", cwd=self.repo / "b")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertNotIn(key, r.stdout)
        self.assertEqual(json.loads(r.stdout)["results"][0]["detail"].splitlines(),
                         ["bad:2: aws-access-key", "new:2: aws-access-key", "new:3: assigned-secret",
                          'é "x"\\nfile:1: aws-access-key', 'é "x"\\nfile (staged):1: aws-access-key'])
        self.write_test((key + "\n") * 52, "new")
        self.assertEqual(b3.secret_hits(self.repo).splitlines()[-1], "and 5 more")

    def test_replaced_parent_and_index_only_secret(self):
        key = "AKIA" + "A" * 16
        for name in ("plain", "linked"):
            (self.repo / name).mkdir()
            self.write_test("old", name + "/f")
            self.git("add", name)
            (self.repo / name / "f").unlink()
            (self.repo / name).rmdir()
        self.write_test("replacement", "plain")
        (self.tmp / "f").write_text(key)
        (self.repo / "linked").symlink_to(self.tmp)
        self.write_test(key, "staged")
        self.git("add", "staged")
        self.write_test("clean", "staged")
        self.assertIn("staged (staged)", b3.secret_hits(self.repo))
        (self.repo / "staged").unlink()
        self.assertIn("staged (staged)", b3.secret_hits(self.repo))
        with mock.patch.object(b3, "status_paths", return_value=[("UD", "plain", None)]):
            self.write_test(key, "plain")
            self.assertIn("plain:1:", b3.secret_hits(self.repo))

    def test_secret_scan_errors(self):
        r = self.b3("gates", "--only", "secrets", cwd=self.tmp)
        self.assertEqual(json.loads(r.stdout)["results"][0]["status"], "fail")
        with mock.patch.object(b3, "git_paths", side_effect=RuntimeError("status failed")), mock.patch("builtins.print") as emit:
            self.assertEqual(b3.cmd_gates(mock.Mock(workdir=str(self.repo), only="secrets")), 1)
            self.assertIn("status failed", json.loads(emit.call_args.args[0])["results"][0]["detail"])
        with mock.patch.object(b3, "open_file", side_effect=FileNotFoundError):
            self.write_test("x", "new")
            self.assertEqual(b3.secret_hits(self.repo), "")
        with mock.patch.object(b3, "open_file", side_effect=PermissionError("unreadable")), \
                mock.patch("builtins.print") as emit:
            self.assertEqual(b3.cmd_gates(mock.Mock(workdir=str(self.repo), only="secrets")), 1)
            self.assertIn("unreadable", json.loads(emit.call_args.args[0])["results"][0]["detail"])

    def test_all_suites_and_make(self):
        self.write_test('{"scripts":{"test":"true"}}', "package.json")
        self.write_test("", "pyproject.toml")
        self.write_test("test:\n\tfalse\n", "Makefile")
        args = mock.Mock(test_cmd=None)
        with mock.patch.object(b3, "run_command", return_value=(0, "1 passed")) as run:
            result = b3.tests_gate(args, str(self.repo))
            self.assertEqual((result["status"], result["command"]), ("pass", "npm test --silent"))
            self.assertIn("test_cmd", result["note"])
            self.write_test("", "go.mod")
            self.write_test("", "Cargo.toml")
            self.write_test(self.UNITTEST.format(False))
            run.reset_mock()
            run.side_effect = [(0, "1 passed"), (1, "broken"), (0, "no output"), (0, "running 0 tests")]
            result = b3.tests_gate(args, str(self.repo))
            self.assertEqual(result["status"], "fail")
            self.assertEqual(run.call_count, 4)
            for value in ("npm", "Python", "broken", "go test ./...", "cargo test", "skipped"):
                self.assertIn(value, result["detail"])
            self.assertIn("Go", result["note"])
            run.side_effect = [(0, "1 passed")] * 3 + [(0, "running 0 tests")]
            self.assertEqual(b3.tests_gate(args, str(self.repo))["status"], "skipped")
            run.side_effect = [(0, "1 passed"), (127, "missing"), (0, "1 passed"), (0, "1 passed")]
            result = b3.tests_gate(args, str(self.repo))
            self.assertEqual(result["status"], "skipped")
            self.assertIn("missing", result["detail"])
            run.side_effect = None
            with mock.patch.object(b3, "python_test_cmd", return_value=(None, "pytest unavailable")):
                result = b3.tests_gate(args, str(self.repo))
                self.assertEqual(result["status"], "skipped")
                self.assertIn("pytest unavailable", result["detail"])
            self.assertEqual(b3.tests_gate(args, str(self.repo))["status"], "pass")
            self.write_test('{"test_cmd":"config"}', ".3brains.json")
            self.assertEqual(b3.tests_gate(args, str(self.repo))["command"], "config")
            args.test_cmd = "override"
            self.assertEqual(b3.tests_gate(args, str(self.repo))["command"], "override")

    def test_make_and_python_detection(self):
        self.write_test("", "pyproject.toml")
        with mock.patch.object(b3, "_has_module", return_value=True), mock.patch.object(b3, "run_command", return_value=(0, "1 passed")):
            args = mock.Mock(test_cmd=None)
            self.assertIn("pytest", b3.tests_gate(args, str(self.repo))["command"])
            make = self.repo / "Makefile"
            make.mkdir()
            self.assertIn("pytest", b3.tests_gate(args, str(self.repo))["command"])
            make.rmdir()
            make.write_bytes(b"# \xff\ntest:\n\ttrue\n")
            self.assertEqual(b3.tests_gate(args, str(self.repo))["command"], "make test")
            self.write_test("", "pytest.ini")
            self.assertIn("pytest", b3.tests_gate(args, str(self.repo))["command"])

    def test_secret_gate(self):
        (self.repo / "a" / "leak.py").write_text('API_KEY = "AKIA' 'ABCDEFGHIJKLMNOP"\n')
        r = self.b3("gates", "--only", "secrets")
        self.assertEqual(r.returncode, 1)
        self.assertIn("secrets:builtin", json.loads(r.stdout)["failed"])

    def test_clean_gate_and_skips(self):
        r = self.b3("gates", "--only", "secrets,sast,audit")
        self.assertEqual(r.returncode, 0, r.stdout)
        names = {x["name"]: x["status"] for x in json.loads(r.stdout)["results"]}
        self.assertEqual(names["sast"], "skipped")
        self.assertEqual(names["audit"], "skipped")

    def test_tests_gate_with_command(self):
        r = self.b3("gates", "--only", "tests", "--test-cmd", "true")
        self.assertEqual(r.returncode, 0)
        r = self.b3("gates", "--only", "tests", "--test-cmd", "false")
        self.assertEqual(r.returncode, 1)

    def gate(self, *args, code, cwd=None):
        r = self.b3("gates", "--only", "tests", *args, cwd=cwd)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def write_test(self, body, rel="tests/test_x.py"):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)

    UNITTEST = "import unittest\nclass T(unittest.TestCase):\n    def test_a(self):\n        self.assertTrue({})\n"

    def test_no_tests_is_incomplete_not_a_pass(self):
        out = self.gate(code=b3.EXIT_INCOMPLETE)
        self.assertEqual((out["status"], out["failed"], out["skipped"]), ("INCOMPLETE", [], ["tests"]))
        self.assertIn(".3brains.json", out["results"][0]["detail"])
        self.write_test("import unittest\n")  # a test file without tests
        self.assertEqual(self.gate(code=b3.EXIT_INCOMPLETE)["status"], "INCOMPLETE")

    def test_zero_tests_from_any_command_is_incomplete(self):
        for output in ("Ran 0 tests in 0.000s\\n\\nOK", "no tests ran in 0.01s", "?   example.com/m [no test files]",
                       "ok   example.com/m 0.01s [no tests to run]", "running 0 tests\\n\\ntest result: ok. 0 passed; 0 failed"):
            with self.subTest(output=output):
                self.gate("--test-cmd", f"printf '{output}\\n'", code=b3.EXIT_INCOMPLETE)
        for output in ("Ran 0 tests in 0.0s\\nRan 3 tests in 0.1s", "running 0 tests\\nrunning 2 tests",
                       "? a [no test files]\\nok   b 0.01s", "? a [no test files]\\nok   b (cached)", "12 passed in 1s"):
            with self.subTest(output=output):
                self.assertNotIn("note", self.gate("--test-cmd", f"printf '{output}\\n'", code=0)["results"][0])
        self.assertEqual(self.gate("--test-cmd", "echo 'Ran 0 tests in 0s'; exit 1", code=1)["status"], "FAIL")
        self.assertIn("does not show", self.gate("--test-cmd", "true", code=0)["results"][0]["note"])

    def test_gate_names_are_checked(self):
        for names in ("test", "tests,lnt", "", ","):
            with self.subTest(names=names):
                r = self.b3("gates", "--only", names)
                self.assertEqual((r.returncode, r.stdout), (b3.EXIT_ERROR, ""))
                self.assertIn("choose from", r.stderr)
        r = self.b3("gates", "--only", " secrets , sast")
        self.assertEqual([x["name"] for x in json.loads(r.stdout)["results"]][0], "secrets:builtin")
        r = self.b3("gates", "--only", "sast")  # nothing ran at all
        self.assertEqual((r.returncode, json.loads(r.stdout)["status"]), (b3.EXIT_INCOMPLETE, "INCOMPLETE"))

    def test_tests_that_unittest_cannot_run_are_reported(self):
        cases = {"tests/unit/test_b.py": self.UNITTEST.format(False), "tests/b_test.py": self.UNITTEST.format(False),
                 "test_root.py": self.UNITTEST.format(False), "tests/test_b.py": "def test_b():\n    assert False\n"}
        with mock.patch.object(b3.shutil, "which", return_value=None), mock.patch.object(b3, "_has_module", return_value=False):
            for rel, body in cases.items():
                with self.subTest(rel=rel):
                    self.write_test(self.UNITTEST.format(True))
                    self.write_test(body, rel)
                    args = mock.Mock(test_cmd=None)
                    result = b3.tests_gate(args, str(self.repo))
                    self.assertEqual(result["status"], "skipped")
                    self.assertIn(rel, result["detail"])
                    self.write_test(self.UNITTEST.format(False))  # a real failure still wins
                    self.assertEqual(b3.tests_gate(args, str(self.repo))["status"], "fail")
                    (self.repo / rel).unlink()
            self.write_test(self.UNITTEST.format(True), "tests/unit/test_c.py")
            self.write_test("", "tests/unit/__init__.py")
            self.write_test(self.UNITTEST.format(True))
            self.assertEqual(b3.tests_gate(mock.Mock(test_cmd=None), str(self.repo))["status"], "pass")

    def test_pytest_suffix_names_are_detected(self):
        self.write_test("def test_a():\n    pass\n", "tests/foo_test.py")
        with mock.patch.object(b3, "_has_module", return_value=True):
            self.assertTrue(b3.python_test_cmd(self.repo)[0].endswith("-m pytest -q"))

    def test_a_failed_gate_wins_over_missing_tests(self):
        (self.repo / "a" / "leak.py").write_text('API_KEY = "AKIA' + 'ABCDEFGHIJKLMNOP"\n')
        r = self.b3("gates", "--only", "tests,secrets")
        self.assertEqual((r.returncode, json.loads(r.stdout)["status"]), (1, "FAIL"))

    def test_unittest_suites_are_detected(self):
        for rel in ("tests/test_x.py", "test_x.py"):
            with self.subTest(rel=rel):
                self.write_test(self.UNITTEST.format(True), rel)
                self.assertEqual(self.gate(code=0)["status"], "PASS")
                self.write_test(self.UNITTEST.format(False), rel)
                self.assertEqual(self.gate(code=1)["failed"], ["tests"])
                (self.repo / rel).unlink()

    def test_python_command_without_pytest(self):
        with mock.patch.object(b3.shutil, "which", return_value=None), mock.patch.object(b3, "_has_module", return_value=False):
            self.assertEqual(b3.python_test_cmd(self.repo), (None, ""))
            self.write_test(self.UNITTEST.format(True))
            self.assertTrue(b3.python_test_cmd(self.repo)[0].endswith("-m unittest discover -s tests"))
            self.write_test("", "tests/__init__.py")
            self.assertTrue(b3.python_test_cmd(self.repo)[0].endswith("-s tests -t ."))
            self.write_test("import pytest\nimport unittest\n")
            cmd, reason = b3.python_test_cmd(self.repo)
            self.assertIsNone(cmd)
            self.assertIn("pytest", reason)

    def test_project_test_command(self):
        config = self.repo / ".3brains.json"
        config.write_text(json.dumps({"test_cmd": "test -f a/x.txt"}))
        self.assertEqual(self.gate(code=0)["results"][0]["command"], "test -f a/x.txt")
        self.gate(code=0, cwd=self.repo / "b")  # found in, and run from, the repo root
        self.gate("--test-cmd", "false", code=1)
        for bad in ("{broken", "[]", "{}", '{"test_cmd": ""}', '{"test_cmd": 1}'):
            with self.subTest(bad=bad):
                config.write_text(bad)
                r = self.b3("gates", "--only", "tests")
                self.assertEqual(r.returncode, b3.EXIT_ERROR, r.stdout)
                self.assertNotIn("Traceback", r.stderr)

    def test_doctor_runs(self):
        r = self.b3("doctor")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("agy model/effort flags", r.stdout)


class TestAgyPermissions(Base):
    def setUp(self):
        super().setUp()
        self.settings = self.tmp / "agy" / "settings.json"
        self.env["B3_AGY_SETTINGS"] = str(self.settings)

    def test_check_missing_then_apply_idempotent(self):
        self.assertEqual(self.b3("agy-permissions", "check").returncode, 1)
        r = self.b3("agy-permissions", "apply")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        allow = json.loads(self.settings.read_text())["permissions"]["allow"]
        self.assertIn("command(git status)", allow)
        self.assertNotIn("command(git)", allow)
        self.assertNotIn("command(find)", allow)
        for r in ("command(cut)", "command(nl)", "command(diff)", "command(du)", "command(basename)",
                  "command(dirname)", "command(realpath)", "command(readlink)"):
            self.assertIn(r, allow)
        self.assertEqual(len(b3.AGY_ALLOW), 26)
        self.assertEqual(self.b3("agy-permissions", "check").returncode, 0)
        self.assertIn("unchanged", self.b3("agy-permissions", "apply").stdout)

    def test_preserves_existing_and_backs_up(self):
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text(json.dumps({"colorScheme": "dark", "permissions": {"allow": ["command(npm run test)"], "ask": ["command(*)"]}}))
        r = self.b3("agy-permissions", "apply", "--with-deny")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = json.loads(self.settings.read_text())
        self.assertEqual(d["colorScheme"], "dark")
        self.assertEqual(d["permissions"]["ask"], ["command(*)"])
        self.assertEqual(d["permissions"]["allow"][0], "command(npm run test)")
        self.assertIn("command(git push)", d["permissions"]["deny"])
        self.assertTrue(list(self.settings.parent.glob("settings.json.bak.*")))

    def test_upgrade_adds_only_new_rules(self):
        self.settings.parent.mkdir(parents=True)
        old = b3.AGY_ALLOW[:18]
        self.settings.write_text(json.dumps({"permissions": {"allow": old}}))
        self.assertEqual(self.b3("agy-permissions", "apply").returncode, 0)
        allow = json.loads(self.settings.read_text())["permissions"]["allow"]
        self.assertEqual(allow[:18], old)
        self.assertEqual(allow[18:], b3.AGY_ALLOW[18:])

    def test_readers_are_opt_in(self):
        self.b3("agy-permissions", "apply")
        self.assertNotIn("command(cat)", json.loads(self.settings.read_text())["permissions"]["allow"])
        self.b3("agy-permissions", "apply", "--with-readers")
        self.assertIn("command(cat)", json.loads(self.settings.read_text())["permissions"]["allow"])

    def test_invalid_json_untouched(self):
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text("{ not json")
        r = self.b3("agy-permissions", "apply")
        self.assertEqual(r.returncode, b3.EXIT_ERROR)
        self.assertEqual(self.settings.read_text(), "{ not json")
        self.assertFalse(list(self.settings.parent.glob("settings.json.bak.*")))

    def test_doctor_reports_permissions(self):
        self.assertIn("read-only rules missing", self.b3("doctor").stdout)
        self.b3("agy-permissions", "apply")
        self.assertIn("read-only allow rules present", self.b3("doctor").stdout)


class TestSetupAgy(Base):
    def setUp(self):
        super().setUp()
        self.settings = self.tmp / "agy" / "settings.json"
        self.env["B3_AGY_SETTINGS"] = str(self.settings)

    def agy_calls(self):
        return self.calls().count("agy")

    def test_applies_probes_and_caches(self):
        r = self.b3("setup-agy", mode="ok")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(json.loads(r.stdout)["status"], "ok")
        self.assertIn("command(git status)", json.loads(self.settings.read_text())["permissions"]["allow"])
        n = self.agy_calls()
        r2 = self.b3("setup-agy", "--if-needed", mode="ok")
        self.assertTrue(json.loads(r2.stdout)["cached"])
        self.assertEqual(self.agy_calls(), n, "cached run must not call agy")

    def test_failed_probe_reports_hint_and_clears_marker(self):
        r = self.b3("setup-agy", mode="perm_denied")
        self.assertEqual(r.returncode, 1)
        out = json.loads(r.stdout)
        self.assertEqual(out["status"], "PROBE_FAILED")
        self.assertIn("--with-readers", out["hint"])
        self.assertIn("auto-denied", out["probe"])
        self.assertFalse((self.repo / ".3brains" / "agy_probe_ok").exists())

    def test_inconclusive_probe_is_ok_but_unverified_and_retried_once(self):
        r = self.b3("setup-agy", mode="preamble")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["status"], "ok")
        self.assertFalse(out["verified"])
        self.assertEqual(self.agy_calls(), 2)

    def test_invalid_settings_not_touched(self):
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text("{ nope")
        r = self.b3("setup-agy", mode="ok")
        self.assertEqual(r.returncode, b3.EXIT_ERROR)
        self.assertEqual(self.settings.read_text(), "{ nope")
        self.assertEqual(self.agy_calls(), 0)


class TestRelease(unittest.TestCase):
    def test_release_consistency(self):
        import check_release
        self.assertEqual(check_release.check(), [])



class TestLintFiles(Base):
    def test_nested(self):
        for name in ("ruff", "shellcheck"):
            tool = self.tmp / name
            tool.write_text('#!/bin/sh\necho "$@" >> "$FAKE_LOG"\n')
            tool.chmod(0o755)
        for name in ("a/code.py", "-script.sh", "vendor/skip.sh"):
            path = self.repo / name
            path.parent.mkdir(exist_ok=True)
            path.touch()
        self.b3("gates", "--only", "lint", extra={"PATH": str(self.tmp) + ":" + self.env["PATH"]})
        self.assertEqual(self.calls(), ["check", ".", str(self.repo / "-script.sh")])
        for path, detail in ((self.tmp / "none", "no files for a supported linter"),
                             (self.repo, "ruff is not installed (Python files found); shellcheck is not installed (shell files found)")):
            path.mkdir(exist_ok=True)
            with mock.patch.object(b3.shutil, "which", return_value=None), mock.patch("builtins.print") as out:
                b3.main(["gates", "--only", "lint", "--workdir", str(path)])
            self.assertEqual(json.loads(out.call_args[0][0])["results"][0]["detail"], detail)


if __name__ == "__main__":
    unittest.main()
