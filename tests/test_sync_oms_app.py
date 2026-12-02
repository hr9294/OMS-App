import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import sync_oms_app  # noqa: E402


def _remove_readonly(func, path, _exc_info):
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _rmtree(path: str) -> None:
    if os.path.exists(path):
        shutil.rmtree(path, onerror=_remove_readonly)


def _git(args, cwd):
    res = subprocess.run(
        ["git", *args],
        cwd=cwd,
        shell=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return res.stdout.strip()


class TestSyncOmsAppUnit(unittest.TestCase):
    def test_clones_contains_all_five_locations(self):
        expected = [
            r"D:\Antigravity\OMS-App",
            r"D:\Automation & Load Testing\Appium\Code\OMS-App",
            r"C:\Users\hrrah\git\OMS-App",
            r"C:\Users\hrrah\git\repository\OMS-App",
            r"D:\Appium\Code\OMS-App",
        ]
        self.assertEqual(sync_oms_app.CLONES, expected)

    def test_secret_redaction_strips_embedded_credentials_and_raw_tokens(self):
        sample = (
            "remote: fatal: Authentication failed for "
            "'https://ghp_SecretToken999@github.com/hr9294/OMS-App.git/'\n"
            "also http://user:pat_abc123@git.internal.local:8443/OMS-App.git\n"
            "raw ghp_RawToken123456 and github_pat_11ABCDEF_xyz789 and gho_OAuthToken99"
        )
        redacted = sync_oms_app.redact_secrets(sample)
        self.assertNotIn("ghp_SecretToken999", redacted)
        self.assertNotIn("pat_abc123", redacted)
        self.assertNotIn("ghp_RawToken123456", redacted)
        self.assertNotIn("github_pat_11ABCDEF_xyz789", redacted)
        self.assertNotIn("gho_OAuthToken99", redacted)
        self.assertIn("https://***@github.com/hr9294/OMS-App.git", redacted)
        self.assertIn("http://***@git.internal.local:8443/OMS-App.git", redacted)

    def test_main_rejects_conflicting_positional_and_flag_messages(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = sync_oms_app.main(["positional msg", "-m", "flag msg"])
        self.assertEqual(code, 1)
        self.assertIn("[ARG ERROR]", buf.getvalue())

    def test_run_git_uses_shell_false_and_redacts_output(self):
        fake_proc = subprocess.CompletedProcess(
            args=["git", "fetch", "origin", "main"],
            returncode=128,
            stdout="https://tok1@github.com/hr9294/OMS-App.git",
            stderr="fatal: could not read from https://user:tok2@github.com/hr9294/OMS-App.git",
        )
        with mock.patch("sync_oms_app.subprocess.run", return_value=fake_proc) as mocked_run:
            code, out, err = sync_oms_app.run_git(["fetch", "origin", "main"], REPO_ROOT)

        self.assertEqual(code, 128)
        self.assertEqual(out, "https://***@github.com/hr9294/OMS-App.git")
        self.assertEqual(err, "fatal: could not read from https://***@github.com/hr9294/OMS-App.git")
        self.assertNotIn("tok1", out)
        self.assertNotIn("tok2", err)
        _, kwargs = mocked_run.call_args
        self.assertIs(kwargs["shell"], False)

    def test_cli_arg_parsing_supports_all_flags(self):
        args1 = sync_oms_app.parse_args(["positional msg", "--dry-run", "--strict", "--no-pause"])
        self.assertEqual(args1.positional_message, "positional msg")
        self.assertIsNone(args1.flag_message)
        self.assertTrue(args1.dry_run)
        self.assertTrue(args1.strict)
        self.assertTrue(args1.no_pause)

        args2 = sync_oms_app.parse_args(["-m", "flag msg"])
        self.assertEqual(args2.flag_message, "flag msg")
        self.assertIsNone(args2.positional_message)
        self.assertFalse(args2.dry_run)
        self.assertFalse(args2.strict)
        self.assertFalse(args2.no_pause)


class TestSyncOmsAppIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp_root = tempfile.mkdtemp(prefix="oms_sync_test_")
        self.bare_origin = os.path.join(self.tmp_root, "origin.git")
        _git(["init", "--bare", "--initial-branch=main", self.bare_origin], self.tmp_root)

        # Seed initial commit via temporary seed clone
        seed = os.path.join(self.tmp_root, "seed")
        _git(["clone", self.bare_origin, seed], self.tmp_root)
        self._configure_git_user(seed)
        _git(["checkout", "-B", "main"], seed)
        with open(os.path.join(seed, "shared.txt"), "w", encoding="utf-8") as f:
            f.write("initial\n")
        _git(["add", "-A"], seed)
        _git(["commit", "-m", "initial commit"], seed)
        _git(["push", "-u", "origin", "main"], seed)
        _rmtree(seed)

    def tearDown(self):
        _rmtree(self.tmp_root)

    def _configure_git_user(self, repo_path: str) -> None:
        _git(["config", "user.name", "Test User"], repo_path)
        _git(["config", "user.email", "test@example.com"], repo_path)

    def _make_clone(self, name: str) -> str:
        path = os.path.join(self.tmp_root, name)
        _git(["clone", "--branch", "main", self.bare_origin, path], self.tmp_root)
        self._configure_git_user(path)
        return path

    def _run_sync(self, **kwargs):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = sync_oms_app.sync_all(**kwargs)
        return code, buf.getvalue()

    def test_special_characters_in_commit_message_shell_false(self):
        clone_a = self._make_clone("clone_a")
        with open(os.path.join(clone_a, "special.txt"), "w", encoding="utf-8") as f:
            f.write("content\n")

        special_msg = "fix: handle & | ; $(whoami) `id` 'single' \"double\" %PATH%"
        code, output = self._run_sync(commit_msg=special_msg, clones=[clone_a])
        self.assertEqual(code, 0, msg=output)
        recorded_msg = _git(["log", "-1", "--pretty=%s"], clone_a)
        self.assertEqual(recorded_msg, special_msg)

    def test_dirty_clone_commit_and_push_propagates_to_other_clone(self):
        clone_a = self._make_clone("clone_a")
        clone_b = self._make_clone("clone_b")

        with open(os.path.join(clone_a, "new_feature.txt"), "w", encoding="utf-8") as f:
            f.write("from clone A\n")

        code, output = self._run_sync(commit_msg="feat: add new_feature", clones=[clone_a, clone_b])
        self.assertEqual(code, 0, msg=output)
        self.assertIn("[PUSHED SUCCESS]", output)
        self.assertTrue(os.path.exists(os.path.join(clone_b, "new_feature.txt")))
        with open(os.path.join(clone_b, "new_feature.txt"), "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "from clone A\n")
        self.assertEqual(_git(["rev-parse", "HEAD"], clone_a), _git(["rev-parse", "HEAD"], clone_b))

    def test_simultaneous_non_conflicting_edits_across_clones(self):
        clone_a = self._make_clone("clone_a")
        clone_b = self._make_clone("clone_b")

        with open(os.path.join(clone_a, "file_a.txt"), "w", encoding="utf-8") as f:
            f.write("edit A\n")
        with open(os.path.join(clone_b, "file_b.txt"), "w", encoding="utf-8") as f:
            f.write("edit B\n")

        code, output = self._run_sync(commit_msg="sync: simultaneous", clones=[clone_a, clone_b])
        self.assertEqual(code, 0, msg=output)

        for clone in (clone_a, clone_b):
            self.assertTrue(os.path.exists(os.path.join(clone, "file_a.txt")))
            self.assertTrue(os.path.exists(os.path.join(clone, "file_b.txt")))
            self.assertEqual(_git(["status", "--porcelain"], clone), "")
        self.assertEqual(_git(["rev-parse", "HEAD"], clone_a), _git(["rev-parse", "HEAD"], clone_b))

    def test_conflicting_edits_abort_rebase_preserve_local_commit_and_exit_1(self):
        clone_a = self._make_clone("clone_a")
        clone_b = self._make_clone("clone_b")

        with open(os.path.join(clone_a, "shared.txt"), "w", encoding="utf-8") as f:
            f.write("change from A\n")
        with open(os.path.join(clone_b, "shared.txt"), "w", encoding="utf-8") as f:
            f.write("change from B\n")

        code, output = self._run_sync(commit_msg="local work", clones=[clone_a, clone_b])
        self.assertEqual(code, 1, msg=output)
        self.assertIn("[CONFLICT]", output)

        # Clone B must not remain mid-rebase
        self.assertFalse(os.path.exists(os.path.join(clone_b, ".git", "rebase-merge")))
        self.assertFalse(os.path.exists(os.path.join(clone_b, ".git", "rebase-apply")))

        # Clone B's local commit and file contents are preserved intact
        self.assertEqual(_git(["log", "-1", "--pretty=%s"], clone_b), "local work")
        with open(os.path.join(clone_b, "shared.txt"), "r", encoding="utf-8") as f:
            self.assertEqual(f.read(), "change from B\n")

        # Origin retains Clone A's commit, not overwritten by Clone B
        origin_head = _git(["rev-parse", "refs/heads/main"], self.bare_origin)
        self.assertEqual(origin_head, _git(["rev-parse", "HEAD"], clone_a))
        self.assertNotEqual(origin_head, _git(["rev-parse", "HEAD"], clone_b))

    def test_dry_run_performs_zero_mutations(self):
        clone_a = self._make_clone("clone_a")
        clone_b = self._make_clone("clone_b")
        clone_c = self._make_clone("clone_c")

        # Push one commit from clone_c so clone_b is behind origin/main by 1
        with open(os.path.join(clone_c, "upstream.txt"), "w", encoding="utf-8") as f:
            f.write("upstream\n")
        _git(["add", "-A"], clone_c)
        _git(["commit", "-m", "upstream commit"], clone_c)
        _git(["push", "origin", "main"], clone_c)

        # Make clone_a dirty
        with open(os.path.join(clone_a, "dirty.txt"), "w", encoding="utf-8") as f:
            f.write("uncommitted\n")

        head_a_before = _git(["rev-parse", "HEAD"], clone_a)
        head_b_before = _git(["rev-parse", "HEAD"], clone_b)

        code, output = self._run_sync(
            commit_msg="should not commit",
            dry_run=True,
            clones=[clone_a, clone_b],
        )
        self.assertEqual(code, 0, msg=output)
        self.assertIn("[DRY-RUN]", output)
        self.assertIn("ahead=0, behind=1", output)

        # Zero mutations on either clone
        self.assertEqual(_git(["rev-parse", "HEAD"], clone_a), head_a_before)
        self.assertIn("dirty.txt", _git(["status", "--porcelain"], clone_a))
        self.assertEqual(_git(["rev-parse", "HEAD"], clone_b), head_b_before)
        self.assertFalse(os.path.exists(os.path.join(clone_b, "upstream.txt")))

    def test_wrong_branch_returns_exit_code_1(self):
        clone_a = self._make_clone("clone_a")
        _git(["checkout", "-b", "feature/wrong"], clone_a)

        code, output = self._run_sync(clones=[clone_a])
        self.assertEqual(code, 1, msg=output)
        self.assertIn("[BRANCH ERROR]", output)

    def test_detached_head_returns_exit_code_1(self):
        clone_a = self._make_clone("clone_a")
        head_sha = _git(["rev-parse", "HEAD"], clone_a)
        _git(["checkout", "--detach", head_sha], clone_a)

        code, output = self._run_sync(clones=[clone_a])
        self.assertEqual(code, 1, msg=output)
        self.assertIn("[BRANCH ERROR]", output)
        self.assertIn("HEAD", output)

    def test_clean_clone_with_unpushed_commits_pushes_and_propagates(self):
        clone_a = self._make_clone("clone_a")
        clone_b = self._make_clone("clone_b")

        # Create a committed-but-unpushed commit in clone_a (clean working tree, ahead=1)
        with open(os.path.join(clone_a, "ahead_only.txt"), "w", encoding="utf-8") as f:
            f.write("committed locally\n")
        _git(["add", "-A"], clone_a)
        _git(["commit", "-m", "local committed work"], clone_a)
        self.assertEqual(_git(["status", "--porcelain"], clone_a), "")

        # Dry-run reports ahead=1 without pushing
        dry_code, dry_out = self._run_sync(dry_run=True, clones=[clone_a, clone_b])
        self.assertEqual(dry_code, 0, msg=dry_out)
        self.assertIn("ahead=1, behind=0", dry_out)
        self.assertFalse(os.path.exists(os.path.join(clone_b, "ahead_only.txt")))

        # Live sync rebases/pushes clone_a and pulls into clone_b
        code, output = self._run_sync(clones=[clone_a, clone_b])
        self.assertEqual(code, 0, msg=output)
        self.assertIn("[PUSHED SUCCESS]", output)
        self.assertTrue(os.path.exists(os.path.join(clone_b, "ahead_only.txt")))
        self.assertEqual(_git(["rev-parse", "HEAD"], clone_a), _git(["rev-parse", "HEAD"], clone_b))

    def test_data_boundary_guard_rejects_qoffice_paths(self):
        forbidden_relpaths = [
            os.path.join("qOffice data", "records.csv"),
            ".qoffice_sync_state.json",
            os.path.join(".qoffice_conflicts", "conflict.txt"),
        ]
        for idx, relpath in enumerate(forbidden_relpaths):
            clone = self._make_clone(f"boundary_untracked_{idx}")
            full_path = os.path.join(clone, relpath)
            os.makedirs(os.path.dirname(full_path), exist_ok=True)
            with open(full_path, "w", encoding="utf-8") as f:
                f.write("sensitive qoffice data\n")

            origin_before = _git(["rev-parse", "refs/heads/main"], self.bare_origin)
            head_before = _git(["rev-parse", "HEAD"], clone)

            code, output = self._run_sync(commit_msg="should abort", clones=[clone])
            self.assertEqual(code, 1, msg=output)
            self.assertIn("[DATA BOUNDARY ERROR]", output)
            self.assertEqual(_git(["rev-parse", "HEAD"], clone), head_before)
            self.assertEqual(_git(["rev-parse", "refs/heads/main"], self.bare_origin), origin_before)

        # Also verify guard rejects already-committed unpushed forbidden files before push
        clone_committed = self._make_clone("boundary_committed")
        state_file = os.path.join(clone_committed, ".qoffice_sync_state.json")
        with open(state_file, "w", encoding="utf-8") as f:
            f.write("{}\n")
        _git(["add", ".qoffice_sync_state.json"], clone_committed)
        _git(["commit", "-m", "accidental qoffice state commit"], clone_committed)

        origin_before = _git(["rev-parse", "refs/heads/main"], self.bare_origin)
        code, output = self._run_sync(clones=[clone_committed])
        self.assertEqual(code, 1, msg=output)
        self.assertIn("[DATA BOUNDARY ERROR]", output)
        self.assertEqual(_git(["rev-parse", "refs/heads/main"], self.bare_origin), origin_before)

    def test_missing_clone_behavior_with_and_without_strict(self):
        missing = os.path.join(self.tmp_root, "does_not_exist")
        non_git = os.path.join(self.tmp_root, "not_a_repo")
        os.makedirs(non_git, exist_ok=True)

        code_non_strict, out_non_strict = self._run_sync(strict=False, clones=[missing, non_git])
        self.assertEqual(code_non_strict, 0, msg=out_non_strict)
        self.assertIn("[SKIP]", out_non_strict)

        code_strict, out_strict = self._run_sync(strict=True, clones=[missing, non_git])
        self.assertEqual(code_strict, 1, msg=out_strict)
        self.assertIn("[MISSING ERROR]", out_strict)


@unittest.skipUnless(sys.platform == "win32", "Batch wrapper tests require Windows cmd.exe")
class TestSyncOmsAppBatchWrapper(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="oms_bat_test_")
        self.bat_path = os.path.join(self.tmp_dir, "sync_oms_app.bat")
        shutil.copy2(os.path.join(REPO_ROOT, "sync_oms_app.bat"), self.bat_path)

        stub_path = os.path.join(self.tmp_dir, "sync_oms_app.py")
        with open(stub_path, "w", encoding="utf-8") as f:
            f.write(
                "import json, os, sys\n"
                'print("ARGV_JSON:" + json.dumps(sys.argv[1:]))\n'
                'sys.exit(int(os.environ.get("STUB_EXIT_CODE", "0")))\n'
            )

        self.env = os.environ.copy()
        self.env.pop("SYNC_NO_PAUSE", None)
        self.env.pop("STUB_EXIT_CODE", None)

    def tearDown(self):
        _rmtree(self.tmp_dir)

    def _run_bat(self, args, extra_env=None):
        env = self.env.copy()
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ["cmd.exe", "/c", self.bat_path, *args],
            cwd=self.tmp_dir,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
        )

    def _extract_forwarded_argv(self, stdout: str):
        for line in stdout.splitlines():
            if line.startswith("ARGV_JSON:"):
                return json.loads(line[len("ARGV_JSON:") :])
        self.fail(f"ARGV_JSON marker not found in stdout:\n{stdout}")

    def test_batch_wrapper_forwards_special_args_and_skips_pause_with_flag(self):
        cases = [
            ["-m", "test with spaces", "--dry-run", "--strict", "--no-pause"],
            ["-m", "", "--dry-run", "--strict", "--no-pause"],
            ["-m", "fix: A & B", "--dry-run", "--strict", "--no-pause"],
            ["-m", "fix: urgent!", "--dry-run", "--strict", "--no-pause"],
            ["-m", "a!b!c", "--dry-run", "--strict", "--no-pause"],
        ]
        for args in cases:
            with self.subTest(args=args):
                res = self._run_bat(args)
                self.assertEqual(
                    res.returncode,
                    0,
                    msg=f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}",
                )
                self.assertNotIn("syntax of the command is incorrect", res.stderr.lower())
                self.assertNotIn("press any key", res.stdout.lower())
                self.assertEqual(self._extract_forwarded_argv(res.stdout), args)

    def test_batch_wrapper_skips_pause_with_env_var(self):
        args = ["-m", "env no pause", "--dry-run"]
        res = self._run_bat(args, extra_env={"SYNC_NO_PAUSE": "1"})
        self.assertEqual(res.returncode, 0, msg=f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}")
        self.assertNotIn("press any key", res.stdout.lower())
        self.assertEqual(self._extract_forwarded_argv(res.stdout), args)

    def test_batch_wrapper_preserves_nonzero_exit_code(self):
        for exit_code in (1, 2):
            with self.subTest(exit_code=exit_code):
                res = self._run_bat(
                    ["-m", "failing run", "--no-pause"],
                    extra_env={"STUB_EXIT_CODE": str(exit_code)},
                )
                self.assertEqual(
                    res.returncode,
                    exit_code,
                    msg=f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}",
                )
                self.assertNotIn("press any key", res.stdout.lower())


if __name__ == "__main__":
    unittest.main()
