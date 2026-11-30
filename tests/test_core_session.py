import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import helpers  # noqa: F401
from reportlib import core


class RootSessionIdTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state = Path(self._tmp.name)
        base = {
            "AGENT_REPORT_STATE_DIR": str(self.state),
            "HERDR_ROOT_SESSION_ID": "",
            "CLAUDE_CODE_SESSION_ID": "",
            "CLAUDE_SESSION_ID": "",
        }
        patcher = mock.patch.dict(os.environ, base)
        patcher.start()
        self.addCleanup(patcher.stop)
        self._member("root-1", {"child-1": {}, "a*b": {}})

    def _member(self, root, members):
        core.write_json(self.state / "sessions" / root / "session.json", {"members": members})

    def _env(self, **kw):
        return mock.patch.dict(os.environ, kw)

    def test_explicit_beats_env_and_resolves_member_root(self):
        with self._env(HERDR_ROOT_SESSION_ID="env-root"):
            self.assertEqual(core.root_session_id("child-1", explicit=True), "root-1")

    def test_explicit_unknown_sid_falls_back_to_itself(self):
        with self._env(HERDR_ROOT_SESSION_ID="env-root"):
            self.assertEqual(core.root_session_id("zzz", explicit=True), "zzz")

    def test_without_explicit_env_wins(self):
        with self._env(HERDR_ROOT_SESSION_ID="env-root"):
            self.assertEqual(core.root_session_id("child-1"), "env-root")

    def test_no_env_member_resolves_root(self):
        self.assertEqual(core.root_session_id("child-1"), "root-1")

    def test_child_tab_without_sid_uses_env_root(self):
        with self._env(HERDR_ROOT_SESSION_ID="env-root", CLAUDE_CODE_SESSION_ID="child-1"):
            self.assertEqual(core.root_session_id(), "env-root")
            self.assertEqual(core.root_session_id(explicit=True), "env-root")

    def test_glob_characters_match_literally(self):
        self.assertEqual(core.root_session_id("a*b", explicit=True), "root-1")
        self.assertEqual(core.root_session_id("a?b", explicit=True), "a?b")
        self.assertEqual(core.root_session_id("*", explicit=True), "*")


if __name__ == "__main__":
    unittest.main()
