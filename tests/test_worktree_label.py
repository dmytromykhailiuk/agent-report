import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import helpers  # noqa: F401
from reportlib import readiness

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@t"}


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, env=ENV)


def ctx_for(root, repo_state):
    return {"sids": ["s1"], "statuses": {"s1": {"repos": {"k": repo_state}}}, "pending": {}, "parsed": {},
            "members": {}, "subagents": {}}


class WorktreeLabel(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wtlabel-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.main = self.tmp / "proj"
        self.main.mkdir()
        git(self.main, "init", "-q")
        (self.main / "a.txt").write_text("a")
        git(self.main, "add", ".")
        git(self.main, "commit", "-qm", "init")
        self.wt = self.main / ".worktrees" / "feat"
        git(self.main, "worktree", "add", "-q", str(self.wt), "-b", "feat")

    def collect(self, root, **state):
        repos, _ = readiness._collect_repos(ctx_for(root, {"root": str(root), "touched": ["a.txt"], **state}))
        return repos

    def test_worktree_without_vloop_slug(self):
        repos = self.collect(self.wt)
        self.assertEqual(repos[0]["slug"], "proj (worktree feat)")

    def test_worktree_label_overrides_vloop_slug(self):
        repos = self.collect(self.wt, slug="feat-slug")
        self.assertEqual(repos[0]["slug"], "proj (worktree feat)")

    def test_main_root_from_vloop_status(self):
        repos = self.collect(self.wt, slug="x", main_root=str(self.main))
        self.assertEqual(repos[0]["slug"], "proj (worktree feat)")

    def test_status_main_root_wins_over_git_computation(self):
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        repos = self.collect(self.wt, main_root=str(elsewhere))
        self.assertEqual(repos[0]["slug"], "elsewhere (worktree feat)")

    def test_status_main_root_equal_to_root_means_no_label(self):
        repos = self.collect(self.wt, slug="custom", main_root=str(self.wt))
        self.assertEqual(repos[0]["slug"], "custom")

    def test_plain_repo_unchanged(self):
        repos = self.collect(self.main)
        self.assertEqual(repos[0]["slug"], "proj")
        repos = self.collect(self.main, slug="custom")
        self.assertEqual(repos[0]["slug"], "custom")

    def make_submodule(self):
        src = self.tmp / "subsrc"
        src.mkdir()
        git(src, "init", "-q")
        (src / "s.txt").write_text("s")
        git(src, "add", ".")
        git(src, "commit", "-qm", "init")
        git(self.main, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(src), "sub")
        return Path(os.path.realpath(self.main / "sub"))

    def test_submodule_has_no_worktree_label(self):
        sub = self.make_submodule()
        self.assertTrue((sub / ".git").is_file())
        self.assertEqual(readiness._main_root_of(sub), str(sub))
        repos = self.collect(sub)
        self.assertEqual(repos[0]["slug"], "sub")
        self.assertNotIn("worktree", repos[0]["slug"])

    def test_separate_git_dir_repo_has_no_worktree_label(self):
        work = self.tmp / "sepwork"
        subprocess.run(["git", "init", "-q", "--separate-git-dir", str(self.tmp / "sepgit"), str(work)], check=True,
                       capture_output=True, env=ENV)
        self.assertEqual(readiness._main_root_of(work), str(work))
        (work / "a.txt").write_text("a")
        repos = self.collect(work)
        self.assertEqual(repos[0]["slug"], "sepwork")

    def test_non_git_dir_unchanged(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        repos, _ = readiness._collect_repos({"sids": ["s1"], "statuses": {}, "pending": {}, "parsed": {
            "s1": {"edits": [{"file_path": str(plain / "f.txt")}], "cwd": str(plain)}}, "members": {},
            "subagents": {}})
        self.assertEqual(repos[0]["slug"], "plain")


if __name__ == "__main__":
    unittest.main()
