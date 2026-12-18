"""Tests for install's registration of the status-page hooks in a settings file."""

import importlib.machinery
import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path

INSTALL_PATH = Path(__file__).resolve().parent.parent.parent / "install"
SCRIPTS = (
    "mark-status-page-active.sh",
    "mark-status-page-working.sh",
    "record-status-page-prompt.sh",
    "require-status-page-update.sh",
)


def load_install():
    loader = importlib.machinery.SourceFileLoader("install_script", str(INSTALL_PATH))
    spec = importlib.util.spec_from_loader("install_script", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def commands_under(settings, event):
    return [
        hook["command"]
        for entry in settings["hooks"][event]
        for hook in entry["hooks"]
    ]


class RegisterStatusPageHooksTestCase(unittest.TestCase):
    def setUp(self):
        self.install = load_install()
        self.dir = Path(tempfile.mkdtemp(prefix="install-settings-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = self.dir / "settings.json"

    def backups(self):
        return list(self.dir.glob("settings.json.bak-*"))

    def assert_all_registered_once(self, settings):
        everything = [c for event in settings["hooks"] for c in commands_under(settings, event)]
        for script in SCRIPTS:
            self.assertEqual(1, sum(script in command for command in everything), script)

    def test_missing_file_gets_all_four(self):
        self.install.register_status_page_hooks(self.path)
        settings = json.loads(self.path.read_text())
        self.assert_all_registered_once(settings)
        self.assertEqual([], self.backups())
        skill_entry = settings["hooks"]["PostToolUse"][0]
        self.assertEqual("Skill", skill_entry["matcher"])
        self.assertNotIn("matcher", settings["hooks"]["PostToolUse"][1])

    def test_already_registered_is_not_rewritten(self):
        forms = {
            "mark-status-page-active.sh": "bash ~/.claude/hooks/mark-status-page-active.sh",
            "mark-status-page-working.sh": "~/.claude/hooks/mark-status-page-working.sh",
            "record-status-page-prompt.sh": "/Users/x/.claude/hooks/record-status-page-prompt.sh",
            "require-status-page-update.sh": "bash ~/.claude/hooks/require-status-page-update.sh",
        }
        original = json.dumps({
            "hooks": {
                "PostToolUse": [
                    {"hooks": [{"type": "command", "command": forms["mark-status-page-active.sh"]}]},
                    {"hooks": [{"type": "command", "command": forms["mark-status-page-working.sh"]}]},
                ],
                "UserPromptSubmit": [
                    {"hooks": [{"type": "command", "command": forms["record-status-page-prompt.sh"]}]},
                ],
                "Stop": [
                    {"hooks": [{"type": "command", "command": forms["require-status-page-update.sh"]}]},
                ],
            }
        })
        self.path.write_text(original)
        self.install.register_status_page_hooks(self.path)
        self.assertEqual(original, self.path.read_text())
        self.assertEqual([], self.backups())

    def test_unrelated_settings_are_kept_and_backed_up(self):
        original = {
            "model": "opus",
            "hooks": {
                "PostToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "echo hi"}]}],
                "Notification": [{"hooks": [{"type": "command", "command": "say done"}]}],
            },
        }
        original_text = json.dumps(original, indent=2)
        self.path.write_text(original_text)
        self.install.register_status_page_hooks(self.path)
        settings = json.loads(self.path.read_text())
        self.assertEqual("opus", settings["model"])
        self.assertEqual(original["hooks"]["Notification"], settings["hooks"]["Notification"])
        self.assertEqual(original["hooks"]["PostToolUse"][0], settings["hooks"]["PostToolUse"][0])
        self.assert_all_registered_once(settings)
        backups = self.backups()
        self.assertEqual(1, len(backups))
        self.assertEqual(original_text, backups[0].read_text())

    def test_only_missing_entries_are_added(self):
        self.path.write_text(json.dumps({
            "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "bash ~/.claude/hooks/require-status-page-update.sh"}]}]}
        }))
        self.install.register_status_page_hooks(self.path)
        self.assert_all_registered_once(json.loads(self.path.read_text()))

    def test_invalid_json_is_left_untouched(self):
        self.path.write_text("{not json")
        self.install.register_status_page_hooks(self.path)
        self.assertEqual("{not json", self.path.read_text())
        self.assertEqual([], self.backups())


if __name__ == "__main__":
    unittest.main()
