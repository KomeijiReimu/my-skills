import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "vault.py"
PROJECT_ID = "example.test/team/demo"
NOTE = Path(".agent-context/note.md")


class VaultPathsTest(unittest.TestCase):
    def fixture(self):
        # A fresh worktree and Vault per case, even when a rejected operation writes.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(self.home), "TMPDIR": str(self.home),
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_ALLOW_PROTOCOL": "file",
            "GIT_CEILING_DIRECTORIES": str(self.home),
            "GIT_AUTHOR_NAME": "Test", "GIT_COMMITTER_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.test", "GIT_COMMITTER_EMAIL": "test@example.test",
        }

        def git(*args):
            subprocess.run(["git", *args], cwd=self.home, env=self.env, check=True,
                           capture_output=True, text=True)

        git("init", "main")
        git("-C", "main", "commit", "--allow-empty", "-m", "initial")
        git("-C", "main", "worktree", "add", "--detach", "../work")
        git("init", "--bare", "-b", "main", "remote.git")
        self.root = self.home / "work"
        self.package = self.root / "packages/demo"
        self.package.mkdir(parents=True)
        self.config = self.home / "config.yaml"
        self.config.write_text(
            f"store:\n  remote: {self.home / 'remote.git'}\n  local_path: {self.home / 'vault'}\n"
        )
        self.local = self.root / NOTE
        self.remote = self.home / "vault/projects" / PROJECT_ID / NOTE
        self.local.parent.mkdir()
        self.local.write_text("remote")
        self.cli(self.package, "push", "--project-root", self.root)
        self.assertEqual(self.remote.read_text(), "remote")
        self.local.write_text("local")

    def cli(self, cwd, command, *args, project_id=PROJECT_ID, reject=False):
        before = self.snapshot() if reject else None
        if reject and command == "pull":
            args += ("--force",)
        result = subprocess.run(
            [sys.executable, "-B", SCRIPT, "--config", self.config, command, *args, "--project-id", project_id],
            cwd=cwd, env=self.env, text=True, capture_output=True,
        )
        output = result.stdout + result.stderr
        if reject:
            self.assertEqual(self.snapshot(), before, output)
            self.assertGreater(result.returncode, 0, output)
            self.assertNotIn("Traceback", result.stderr)
        else:
            self.assertEqual(result.returncode, 0, output)

    def snapshot(self):
        # Include empty directories and link destinations, but not Git bookkeeping.
        tree = {}
        for base, dirs, files in os.walk(self.home):
            dirs[:] = [d for d in dirs if d not in {".git", "remote.git"}]
            for name in dirs + files:
                path = Path(base) / name
                if path.is_symlink():
                    value = os.readlink(path)
                else:
                    value = None if path.is_dir() else path.read_bytes()
                tree[path.relative_to(self.home)] = value
        return tree

    def test_context_root_read_only(self):
        for case in ("absent", "wrong_root", "dangling", "hardlink"):
            with self.subTest(case=case):
                self.fixture()
                root = self.package if case == "wrong_root" else self.root
                link = self.local.parent / "nested/link.md"
                outside = self.home / "outside.md"
                if case == "absent":
                    self.local.unlink()
                    self.local.parent.rmdir()
                elif case in ("dangling", "hardlink"):
                    link.parent.mkdir()
                    if case == "dangling":
                        link.symlink_to(outside)
                    else:
                        outside.write_text("outside")
                        os.link(outside, link)

                before = self.snapshot()
                result = subprocess.run(
                    [sys.executable, "-B", SCRIPT.with_name("context_root.py"), "--project-root", root],
                    cwd=self.package, env=self.env, text=True, capture_output=True,
                )
                self.assertEqual(self.snapshot(), before)
                if case == "absent":
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout.strip(), str(self.local.parent))
                else:
                    self.assertGreater(result.returncode, 0, result.stdout)
                    self.assertNotIn("Traceback", result.stderr)
                    if case == "hardlink":
                        self.assertTrue(link.samefile(outside))

    def test_worktree_from_subdirectory(self):
        self.fixture()
        self.local.unlink()
        self.local.parent.rmdir()
        self.cli(self.package, "pull")
        self.assertFalse((self.package / NOTE.parent).exists())
        self.assertEqual(self.local.read_text(), "remote")
        self.local.write_text("updated")
        self.cli(self.package, "push")
        self.assertEqual(self.remote.read_text(), "updated")
        self.local.write_text("stale")
        self.cli(self.package, "pull", "--force", "--project-root", self.root)
        self.assertEqual(self.local.read_text(), "updated")

    def test_scan_is_opt_in(self):
        self.fixture()
        example = '文档中的占位示例：token = "example-only"\n'
        self.local.write_text(example, encoding="utf-8")
        self.cli(self.root, "push")
        self.assertEqual(self.remote.read_text(encoding="utf-8"), example)
        self.local.unlink()
        self.cli(self.root, "pull")
        self.assertEqual(self.local.read_text(encoding="utf-8"), example)

        scan = subprocess.run(
            [sys.executable, "-B", SCRIPT, "scan", "--path", self.local.parent],
            cwd=self.root, env=self.env, text=True, capture_output=True,
        )
        self.assertEqual(scan.returncode, 3, scan.stderr)
        self.assertIn("note.md:1: assignment_secret", scan.stdout)
        self.assertNotIn("example-only", scan.stdout)

    def test_sync_still_requires_utf8(self):
        self.fixture()
        self.local.write_bytes(b"\xff")
        self.cli(self.root, "push", reject=True)
        self.local.write_text("local")
        self.remote.write_bytes(b"\xe4\xb8")
        self.cli(self.root, "pull", reject=True)

    def test_wrong_root(self):
        for target in ("work/packages/demo", "main", "missing"):
            for command in ("push", "pull"):
                with self.subTest(target=target, command=command):
                    self.fixture()
                    root = self.home / target
                    if root.exists():
                        (root / NOTE.parent).mkdir()
                        (root / NOTE).write_text("other")
                    self.cli(self.package, command, "--project-root", root, reject=True)

    def test_non_git_current_directory_only(self):
        self.fixture()
        cwd = self.home / "plain"
        cwd.mkdir()
        self.cli(cwd, "pull", "--project-root", cwd)
        self.assertEqual((cwd / NOTE).read_text(), "remote")
        (cwd / NOTE).write_text("plain")
        self.cli(cwd, "push")
        self.assertEqual(self.remote.read_text(), "plain")
        self.cli(cwd, "pull", "--project-root", self.root, reject=True)

    def test_context_links(self):
        for side in ("local", "remote"):
            for kind in ("directory", "file"):
                for command in ("push", "pull"):
                    with self.subTest(side=side, kind=kind, command=command):
                        self.fixture()
                        note = self.local if side == "local" else self.remote
                        link = note.parent if kind == "directory" else note
                        target = self.home / "outside"
                        link.rename(target)
                        link.symlink_to(target, target_is_directory=kind == "directory")
                        self.cli(self.root, command, reject=True)

    def test_vault_slice_escape(self):
        for project_id in ("../../outside", "example.test/team/link"):
            for command in ("push", "pull"):
                with self.subTest(project_id=project_id, command=command):
                    self.fixture()
                    outside = self.home / "outside"
                    (outside / NOTE.parent).mkdir(parents=True)
                    (outside / NOTE).write_text("outside")
                    if project_id.endswith("/link"):
                        (self.home / "vault/projects" / project_id).symlink_to(outside, target_is_directory=True)
                    self.cli(self.root, command, project_id=project_id, reject=True)


if __name__ == "__main__":
    unittest.main()
