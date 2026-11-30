import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import helpers  # noqa: F401
from helpers import ROOT
from reportlib import diffs


def git(root, *args, input=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update({"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_NOSYSTEM": "1", "GIT_OPTIONAL_LOCKS": "0"})
    p = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, env=env, input=input,
                       check=True)
    return p.stdout.strip()


def snapshot_git_state(root):
    gd = Path(root) / ".git"
    idx = (gd / "index").read_bytes() if (gd / "index").exists() else b""
    refs = git(root, "for-each-ref", "--format=%(refname) %(objectname)")
    objs = sorted(str(p.relative_to(gd)) for p in (gd / "objects").rglob("*") if p.is_file())
    return hashlib.sha1(idx).hexdigest(), refs, objs, git(root, "status", "--porcelain=v1", "-uall")


class RepoCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(dir=ROOT))
        self.repo = self.tmp / "boom"
        self.repo.mkdir()
        self.out = self.tmp / "report"
        git(self.repo, "init", "-q", "-b", "main")
        (self.repo / "src").mkdir()
        (self.repo / "src" / "a.py").write_text("def a():\n    return 1\n\n\ndef b():\n    return 2\n")
        (self.repo / "old.txt").write_text("one\ntwo\nthree\nfour\nfive\nsix\n")
        (self.repo / "gone.md").write_text("bye\n")
        (self.repo / "img.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01\x02")
        (self.repo / "keep.py").write_text("x = 1\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "init")
        self.base = git(self.repo, "rev-parse", "HEAD^{tree}")

    def change_everything(self):
        (self.repo / "src" / "a.py").write_text("def a():\n    return 10\n\n\ndef b():\n    return 2\n")
        (self.repo / "old.txt").rename(self.repo / "new.txt")
        (self.repo / "gone.md").unlink()
        (self.repo / "img.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x09\x09\x09")
        (self.repo / "tests").mkdir()
        (self.repo / "tests" / "test_a.py").write_text("import a\n")
        (self.repo / "noeol.js").write_text("let x = 1")
        (self.repo / "keep.py").write_text("x = 2\n")
        return ["src/a.py", "old.txt", "new.txt", "gone.md", "img.png", "tests/test_a.py",
                str(self.repo / "noeol.js")]

    def by_path(self, res):
        return {f["path"]: f for f in res["files"]}


class GitStrategyTest(RepoCase):
    def test_all_change_kinds(self):
        touched = self.change_everything()
        before = snapshot_git_state(self.repo)
        res = diffs.build_repo_diff(self.repo, self.base, touched, self.out, rk="boom")
        self.assertEqual(snapshot_git_state(self.repo), before)
        self.assertEqual(res["diff_source"], "git")
        f = self.by_path(res)
        self.assertNotIn("keep.py", f)
        a = f["src/a.py"]
        self.assertEqual((a["status"], a["added"], a["removed"], a["lang"], a["class"]),
                         ("modified", 1, 1, "python", "source"))
        self.assertEqual(a["id"], "file:boom/src/a.py")
        self.assertEqual(a["hunks"][0]["id"], "hunk:boom/src/a.py#H1")
        lines = a["hunks"][0]["lines"]
        self.assertIn(["-", 2, None, "    return 1"], lines)
        self.assertIn(["+", None, 2, "    return 10"], lines)
        self.assertIn([" ", 1, 1, "def a():"], lines)
        r = f["new.txt"]
        self.assertEqual((r["status"], r["old_path"]), ("renamed", "old.txt"))
        self.assertIn("renamed", r["flags"])
        d = f["gone.md"]
        self.assertEqual((d["status"], d["removed"], d["class"]), ("deleted", 1, "docs"))
        b = f["img.png"]
        self.assertEqual((b["status"], b["class"], b["hunks"]), ("binary", "binary", []))
        n = f["tests/test_a.py"]
        self.assertEqual((n["status"], n["class"], n["added"]), ("added", "test", 1))
        self.assertIn("new", n["flags"])
        e = f["noeol.js"]
        self.assertEqual(e["hunks"][0]["lines"][-1][0], "\\")
        self.assertGreater(a["priority"], n["priority"])
        self.assertEqual(sorted(x["rank"] for x in res["files"]), list(range(1, len(res["files"]) + 1)))
        patch = (self.out / res["patch"]).read_text()
        self.assertIn("rename from old.txt", patch)
        self.assertEqual(res["patch"], "diff/boom.patch")
        self.assertFalse(any(p.name.startswith(".diff-tmp") for p in self.out.iterdir()))

    def test_untracked_and_index_untouched_with_staged_changes(self):
        (self.repo / "keep.py").write_text("x = 3\n")
        git(self.repo, "add", "keep.py")
        (self.repo / "fresh.ts").write_text("export const y = 1;\n")
        before = snapshot_git_state(self.repo)
        res = diffs.build_repo_diff(self.repo, self.base, ["fresh.ts"], self.out)
        self.assertEqual(snapshot_git_state(self.repo), before)
        self.assertEqual([f["path"] for f in res["files"]], ["fresh.ts"])
        self.assertEqual(res["files"][0]["lang"], "typescript")
        self.assertEqual(res["rk"], "boom")

    def test_missing_touched_path_ignored(self):
        (self.repo / "keep.py").write_text("x = 5\n")
        res = diffs.build_repo_diff(self.repo, self.base, ["keep.py", "never/existed.py"], self.out)
        self.assertEqual([f["path"] for f in res["files"]], ["keep.py"])

    def ignore_session_dir(self):
        with open(self.repo / ".git" / "info" / "exclude", "a") as fh:
            fh.write(".agent-session/\n")
        (self.repo / ".agent-session" / "x").mkdir(parents=True)
        (self.repo / ".agent-session" / "x" / "plan.md").write_text("# plan\nstep\n")
        (self.repo / "keep.py").write_text("x = 7\n")

    def test_ignored_path_does_not_break_git_strategy(self):
        self.ignore_session_dir()
        touched = ["keep.py", ".agent-session/x/plan.md"]
        res = diffs.build_repo_diff(self.repo, self.base, touched, self.out)
        self.assertEqual(res["diff_source"], "git")
        self.assertFalse([w for w in res["warnings"] if "git diff unavailable" in w])
        f = self.by_path(res)
        self.assertEqual(f["keep.py"]["diff_source"], "git")
        self.assertEqual(f["keep.py"]["added"], 1)
        self.assertIn(".agent-session/x/plan.md", f)
        self.assertEqual(f[".agent-session/x/plan.md"]["status"], "ignored")
        self.assertEqual(f[".agent-session/x/plan.md"]["hunks"], [])

    def test_ignored_path_uses_transcript_hunks(self):
        self.ignore_session_dir()
        plan = str(self.repo / ".agent-session" / "x" / "plan.md")
        edits = [{"file_path": plan, "type": "create", "content": "# plan\nstep\n"}]
        res = diffs.build_repo_diff(self.repo, self.base, ["keep.py", plan], self.out, transcript_edits=edits)
        self.assertEqual(res["diff_source"], "git")
        self.assertFalse(res["warnings"])
        f = self.by_path(res)[".agent-session/x/plan.md"]
        self.assertEqual(f["diff_source"], "transcript")
        self.assertEqual(f["added"], 2)
        self.assertEqual(self.by_path(res)["keep.py"]["diff_source"], "git")

    def test_only_ignored_paths(self):
        self.ignore_session_dir()
        res = diffs.build_repo_diff(self.repo, self.base, [".agent-session/x/plan.md"], self.out)
        self.assertEqual(res["diff_source"], "git")
        self.assertEqual([f["status"] for f in res["files"]], ["ignored"])
        self.assertFalse(res["warnings"])

    def test_numstat_paths_flags_and_signals(self):
        (self.repo / "keep.py").write_text("x = 9\n")
        (self.repo / "src" / "a.py").write_text("def a():\n    return 3\n")
        numstat = [{"path": "keep.py", "flags": ["risky", "source"]}]
        res = diffs.build_repo_diff(self.repo, self.base, ["src/a.py"], self.out, numstat=numstat,
                                    findings={"keep.py": 2}, notes={"keep.py": ["d:1"]})
        f = self.by_path(res)
        self.assertIn("keep.py", f)
        self.assertIn("risky", f["keep.py"]["flags"])
        self.assertEqual(res["files"][0]["path"], "keep.py")

    def test_truncation(self):
        (self.repo / "big.py").write_text("".join(f"v{i} = {i}\n" for i in range(50)))
        (self.repo / "keep.py").write_text("x = 2\n")
        res = diffs.build_repo_diff(self.repo, self.base, ["big.py", "keep.py"], self.out, line_budget=10)
        f = self.by_path(res)
        self.assertTrue(res["truncated"])
        self.assertTrue(f["big.py"]["truncated"])
        self.assertEqual(f["big.py"]["hunks"][0]["lines"], [])
        self.assertEqual(f["big.py"]["hunks"][0]["id"], "hunk:boom/big.py#H1")
        self.assertIn("+v49 = 49", (self.out / res["patch"]).read_text())

    def test_vloop_private_objects(self):
        objdir = self.tmp / "snapobjs"
        objdir.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update({"GIT_INDEX_FILE": str(self.tmp / "vidx"), "GIT_OBJECT_DIRECTORY": str(objdir),
                    "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(self.repo / ".git" / "objects")})
        (self.repo / "keep.py").write_text("x = 100\n")
        subprocess.run(["git", "-C", str(self.repo), "read-tree", "HEAD"], env=env, check=True)
        subprocess.run(["git", "-C", str(self.repo), "add", "-A"], env=env, check=True)
        base = subprocess.run(["git", "-C", str(self.repo), "write-tree"], env=env, check=True, capture_output=True,
                              text=True).stdout.strip()
        (self.repo / "keep.py").write_text("x = 200\n")
        res = diffs.build_repo_diff(self.repo, base, ["keep.py"], self.out)
        self.assertEqual(res["diff_source"], "none")
        res = diffs.build_repo_diff(self.repo, base, ["keep.py"], self.out, object_dirs=[str(objdir)])
        self.assertEqual(res["diff_source"], "git")
        lines = res["files"][0]["hunks"][0]["lines"]
        self.assertEqual(lines, [["-", 1, None, "x = 100"], ["+", None, 1, "x = 200"]])


PATCH = """diff --git a/src/a.py b/src/a.py
index 1111111..2222222 100644
--- a/src/a.py
+++ b/src/a.py
@@ -1,3 +1,3 @@ def a():
 one
--- not a header
+++ also not a header
diff --git a/x.bin b/x.bin
new file mode 100644
index 0000000..3333333
Binary files /dev/null and b/x.bin differ
diff --git "a/sp ace\\303\\251.md" "b/sp ace\\303\\251.md"
deleted file mode 100644
--- "a/sp ace\\303\\251.md"
+++ /dev/null
@@ -1 +0,0 @@
-gone
\\ No newline at end of file
"""


class ParserAndFallbackTest(RepoCase):
    def test_parse_patch(self):
        files = {f["path"]: f for f in diffs.parse_patch(PATCH)}
        a = files["src/a.py"]
        self.assertEqual(a["hunks"][0]["header"], "def a():")
        self.assertEqual(a["hunks"][0]["lines"], [[" ", 1, 1, "one"], ["-", 2, None, "-- not a header"],
                                                  ["+", None, 2, "++ also not a header"]])
        self.assertEqual((a["added"], a["removed"]), (1, 1))
        self.assertTrue(files["x.bin"]["binary"])
        self.assertEqual(files["x.bin"]["status"], "added")
        d = files["sp aceé.md"]
        self.assertEqual(d["status"], "deleted")
        self.assertEqual(d["hunks"][0]["lines"][-1], ["\\", None, None, "No newline at end of file"])

    def test_missing_base_uses_patches(self):
        p1 = self.tmp / "r1.patch"
        p1.write_text(PATCH)
        res = diffs.build_repo_diff(self.repo, "0" * 40, ["src/a.py"], self.out, fallback_patches=[p1])
        self.assertEqual(res["diff_source"], "vloop-attempt")
        f = self.by_path(res)
        self.assertEqual(f["src/a.py"]["diff_source"], "vloop-attempt")
        self.assertEqual(f["x.bin"]["class"], "binary")
        self.assertTrue(res["warnings"])
        self.assertIn("diff --git a/src/a.py", (self.out / res["patch"]).read_text())

    def test_no_git_transcript_replay(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        edits = [
            {"tool": "Write", "type": "create", "file_path": str(plain / "n.py"), "content": "a = 1\nb = 2\n"},
            {"tool": "Edit", "file_path": str(plain / "m.py"), "structuredPatch": [
                {"oldStart": 3, "oldLines": 3, "newStart": 3, "newLines": 4,
                 "lines": [" ctx", "-old", "+new", "+more", " tail"]}]},
            {"tool": "Write", "file_path": str(self.tmp / "outside.py"), "content": "z\n", "type": "create"},
        ]
        res = diffs.build_repo_diff(plain, None, None, self.out, transcript_edits=edits,
                                    via_bash=[str(plain / "sh.txt"), "m.py"])
        self.assertEqual(res["diff_source"], "transcript")
        f = self.by_path(res)
        self.assertNotIn("outside.py", " ".join(f))
        n = f["n.py"]
        self.assertEqual((n["status"], n["added"]), ("added", 2))
        self.assertEqual(n["hunks"][0]["lines"], [["+", None, 1, "a = 1"], ["+", None, 2, "b = 2"]])
        m = f["m.py"]
        self.assertEqual(m["hunks"][0]["lines"], [[" ", 3, 3, "ctx"], ["-", 4, None, "old"],
                                                  ["+", None, 4, "new"], ["+", None, 5, "more"],
                                                  [" ", 5, 6, "tail"]])
        self.assertIn("via_bash", m["flags"])
        self.assertEqual(f["sh.txt"]["diff_source"], "bash-unknown")
        self.assertIn("via_bash", f["sh.txt"]["flags"])
        reparsed = {x["path"]: x for x in diffs.parse_patch((self.out / res["patch"]).read_text())}
        self.assertEqual(reparsed["m.py"]["hunks"][0]["lines"], m["hunks"][0]["lines"])


class ClassifyTest(unittest.TestCase):
    def test_classes(self):
        cases = {
            "package-lock.json": "lock", "sub/yarn.lock": "lock", "go.sum": "lock",
            "node_modules/x/index.js": "vendored", "vendor/lib.go": "vendored",
            "dist/app.js": "generated", "build/out.css": "generated", "app.min.js": "generated",
            "logo.png": "binary", "src/test_x.py": "test", "tests/helpers.py": "test", "a.spec.ts": "test",
            "pkg/x_test.go": "test", "README.md": "docs", "docs/guide.rst": "docs", "LICENSE": "docs",
            "package.json": "config", "tsconfig.base.json": "config", ".github/workflows/ci.yml": "config",
            "Dockerfile": "config", "vite.config.ts": "config", "requirements-dev.txt": "config",
            "src/app.tsx": "source", "docs/index.html": "source",
        }
        for path, cls in cases.items():
            self.assertEqual(diffs.classify(path), cls, path)
        self.assertEqual(diffs.classify("x.bin", binary=True), "binary")
        self.assertEqual(diffs.classify("api.py", added_lines=["# @generated by protoc"]), "generated")
        self.assertEqual(diffs.classify("bundle.js", added_lines=["x" * 3000]), "generated")

    def test_priority_and_keys(self):
        self.assertGreater(diffs.priority("source", 10, 2), diffs.priority("docs", 10, 2))
        self.assertGreater(diffs.priority("source", 1, 0, ["risky"], findings=2), diffs.priority("source", 1, 0))
        self.assertLessEqual(diffs.priority("source", 10 ** 6, 0, ["risky", "security", "ui"], 99, 99), 100)
        self.assertLess(diffs.priority("lock", 5000, 4000), 10)
        taken = set()
        self.assertEqual(diffs.repo_key("/x/Boom Repo", taken), "boom-repo")
        self.assertEqual(diffs.repo_key("/y/boom_repo", taken), "boom-repo-2")
        self.assertEqual(diffs.repo_key("/", None), "repo")


if __name__ == "__main__":
    unittest.main()
