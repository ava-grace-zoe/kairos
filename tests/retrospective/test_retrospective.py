#!/usr/bin/env python3
"""用临时用户目录和项目验证两级规则及生成入口，绝不接触正式库。"""

import hashlib
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

RUNNER = Path(__file__).resolve().parents[2] / "skills/retrospective/scripts/experience.sh"


def rule(body="根据实际消费的数据判断结果；底层成功不能替代目标入口的验证。", example="示例只用于说明，不进入原生入口。"):
    return f"# 按实际消费链路判断\n\n- 检索词：数据、Runtime、[cache].*\n\n## 规则正文\n\n{body}\n\n## 通用示例\n\n示例性质：假设示例\n{example}\n\n## 依据与验证状态\n\n- 已实测：暂无。\n- 从过程推断：示范。\n- 尚未验证：跨环境效果。\n"


class RulesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="retrospective-test-")
        self.base = Path(self.tmp.name).resolve()
        self.home = self.base / "home with spaces"
        self.project = self.base / "project"
        self.other = self.base / "other"
        for path in (self.home, self.project, self.other):
            path.mkdir()
        self.global_root = self.home / ".agent-retrospectives"
        self.project_root = self.project / ".agent-retrospectives"
        self.env = dict(os.environ, HOME=str(self.home), CODEX_HOME=str(self.home / ".codex"), AGENT_RETROSPECTIVES_DIR=str(self.global_root), PYTHONDONTWRITEBYTECODE="1")
        self.env.pop("GIT_DIR", None)
        self.env.pop("GIT_WORK_TREE", None)
        self.draft = self.base / "draft.md"
        self.draft.write_text(rule())

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args, ok=True, cwd=None, env=None):
        result = subprocess.run(["bash", str(RUNNER), *map(str, args)], cwd=cwd or self.project, env=env or self.env, capture_output=True, text=True)
        if ok:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def config(self, scope="global", harnesses=("codex", "antigravity", "claude-code"), **kwargs):
        return self.run_cli("configure", "--scope", scope, "--project", self.project, "--harness", *harnesses, **kwargs)

    def put(self, key="check-result", scope="global", *extra, **kwargs):
        return self.run_cli("put", key, "--scope", scope, "--project", self.project, "--file", self.draft, *extra, **kwargs)

    def hash(self, scope="global", key="check-result", archived=False):
        root = self.global_root if scope == "global" else self.project_root
        return hashlib.sha256((root / ("archive" if archived else "entries") / f"{key}.md").read_bytes()).hexdigest()

    def test_read_only_empty_and_invalid_inputs(self):
        self.run_cli("list")
        self.run_cli("search", "中文")
        self.run_cli("doctor")
        self.assertFalse(self.global_root.exists())
        self.assertFalse(self.project_root.exists())
        for args in (("search",), ("search", " "), ("show", "../escape"), ("list", "--scope", "project")):
            self.run_cli(*args, ok=False)
        self.run_cli("list", env=dict(self.env, AGENT_RETROSPECTIVES_DIR="relative"), ok=False)
        self.run_cli("list", env=dict(self.env, AGENT_RETROSPECTIVES_DIR=""), ok=False)
        self.put(ok=False)
        self.assertFalse(self.global_root.exists())

    def test_preview_has_no_side_effect_and_requires_selected_harness(self):
        self.run_cli("configure", "--scope", "global", "--harness", "codex", "--dry-run")
        self.assertFalse(self.global_root.exists())
        self.config()
        self.assertFalse((self.home / ".codex/AGENTS.md").exists())
        output = self.put("check-result", "global", "--dry-run")
        self.assertIn("规则正文", output)
        self.assertFalse((self.global_root / "entries").exists())
        self.assertFalse((self.home / ".gemini/GEMINI.md").exists())
        self.config(harnesses=("none",))
        self.put(ok=False)

    def test_generate_all_harnesses_preserve_original_and_no_examples(self):
        original = "# 手写指令\r\n\r\n使用简体中文。\r\n"
        target = self.home / ".codex/AGENTS.md"
        target.parent.mkdir()
        target.write_bytes(original.encode())
        self.config()
        self.put()
        for path in (target, self.home / ".gemini/GEMINI.md", self.home / ".claude/CLAUDE.md"):
            text = path.read_text()
            self.assertIn("底层成功", text)
            self.assertNotIn("示例只用于说明", text)
            self.assertNotIn("已实测：暂无", text)
            self.assertIn("global/check-result", text)
        self.assertTrue(target.read_bytes().startswith(original.encode()))
        before = target.read_bytes()
        self.run_cli("sync", "--scope", "global")
        self.assertEqual(before, target.read_bytes())
        self.run_cli("doctor", "--scope", "global")

    def test_two_scopes_literal_search_and_project_isolation(self):
        self.config()
        self.config("project")
        self.put()
        self.draft.write_text(rule("项目内提交必须覆盖配置副本，受共享目录约束。"))
        self.put("check-result", "project")
        output = self.run_cli("list", "--project", self.project)
        self.assertIn("global/check-result", output)
        self.assertIn("project/check-result", output)
        self.run_cli("show", "check-result", "--project", self.project, ok=False)
        output = self.run_cli("search", "--project", self.project, "副本", "runtime")
        self.assertIn("global/check-result", output)
        self.assertIn("project/check-result", output)
        self.assertIn("global/check-result", self.run_cli("search", "[cache].*"))
        self.assertNotIn("project/check-result", self.run_cli("list", "--project", self.other))
        self.assertFalse((self.other / "AGENTS.md").exists())
        self.assertNotIn("副本", (self.home / ".codex/AGENTS.md").read_text())
        self.assertIn("@AGENTS.md", (self.project / "CLAUDE.md").read_text())
        self.assertIn("副本", (self.project / "AGENTS.md").read_text())

    def test_git_root_discovery_from_subdirectory(self):
        subprocess.run(["git", "init", "-q", str(self.project)], env=self.env, check=True)
        child = self.project / "nested"
        child.mkdir()
        self.config("project", ("codex",))
        self.put("check-result", "project")
        self.assertIn("project/check-result", self.run_cli("list", cwd=child))
        self.assertFalse((child / ".agent-retrospectives").exists())

    def test_existing_claude_import_is_preserved_without_duplicate(self):
        text = "# 原说明\n\n@AGENTS.md\n"
        (self.project / "CLAUDE.md").write_text(text)
        (self.project / "AGENTS.md").write_text("# 原有项目约束\n")
        self.config("project")
        self.put("check-result", "project")
        self.assertEqual((self.project / "CLAUDE.md").read_text(), text)
        self.assertTrue((self.project / "AGENTS.md").read_text().startswith("# 原有项目约束\n"))

    def test_update_version_and_stale_write(self):
        self.config()
        self.put()
        previous = self.hash()
        self.draft.write_text(rule("新边界：实际输入已确认时继续定位后续逻辑。"))
        self.put(ok=False)
        self.put("check-result", "global", "--expect", previous)
        self.assertIn("新边界", (self.home / ".codex/AGENTS.md").read_text())
        self.put("check-result", "global", "--expect", previous, ok=False)
        self.assertEqual(len(list((self.global_root / "entries").glob("*.md"))), 1)

    def test_archive_restore_delete_and_clean_generated_entries(self):
        target = self.home / ".codex/AGENTS.md"
        target.parent.mkdir()
        target.write_text("保留用户原文。\n")
        self.config()
        self.put()
        original_hash = self.hash()
        self.run_cli("archive", "check-result", "--scope", "global", "--expect", original_hash)
        self.assertNotIn("底层成功", target.read_text())
        self.assertIn("保留用户原文", target.read_text())
        self.assertFalse((self.home / ".gemini/GEMINI.md").exists())
        self.assertNotIn("global/check-result", self.run_cli("list"))
        self.assertIn("global/check-result", self.run_cli("list", "--archived"))
        self.run_cli("restore", "check-result", "--scope", "global", "--expect", original_hash)
        self.assertIn("底层成功", target.read_text())
        self.run_cli("delete", "check-result", "--scope", "global", "--expect", original_hash)
        self.assertFalse((self.global_root / "entries/check-result.md").exists())
        self.run_cli("doctor", "--scope", "global")

    def test_disconnect_one_harness_then_all(self):
        self.config()
        self.put()
        self.config(harnesses=("codex",))
        self.assertTrue((self.home / ".codex/AGENTS.md").exists())
        self.assertFalse((self.home / ".gemini/GEMINI.md").exists())
        self.assertFalse((self.home / ".claude/CLAUDE.md").exists())
        self.config(harnesses=("none",))
        self.assertFalse((self.home / ".codex/AGENTS.md").exists())
        self.assertTrue((self.global_root / "entries/check-result.md").exists())

    def test_doctor_detects_drift_and_sync_repairs_it(self):
        self.config()
        self.put()
        path = self.global_root / "entries/check-result.md"
        path.write_text(rule("手工修订后的规则。"))
        self.run_cli("doctor", "--scope", "global", ok=False)
        self.run_cli("sync", "--scope", "global")
        self.run_cli("doctor", "--scope", "global")
        self.assertIn("手工修订", (self.home / ".codex/AGENTS.md").read_text())

    def test_invalid_marker_override_budget_and_broken_link_do_not_write_source(self):
        self.config()
        target = self.home / ".codex/AGENTS.md"
        target.parent.mkdir()
        target.write_text("<!-- retrospective:global:start -->\n用户内容")
        self.put(ok=False)
        self.assertFalse((self.global_root / "entries").exists())
        target.unlink()
        override = target.with_name("AGENTS.override.md")
        override.write_text("优先指令")
        self.put(ok=False)
        override.unlink()
        target.symlink_to(self.base / "missing-native-file.md")
        self.put(ok=False)
        self.assertTrue(target.is_symlink())
        target.unlink()
        self.run_cli("configure", "--scope", "global", "--harness", "codex", "--budget", "20")
        self.put(ok=False)
        self.assertFalse((self.global_root / "entries").exists())

    def test_legacy_readable_but_requires_reviewed_migration(self):
        path = self.global_root / "entries/check-result.md"
        path.parent.mkdir(parents=True)
        path.write_text("# 老规则\n\n## 规范\n旧内容。\n")
        self.assertIn("旧内容", self.run_cli("show", "check-result", "--scope", "global"))
        output = self.config()
        self.assertIn("旧格式待迁移，未加载", output)
        self.assertFalse((self.home / ".codex/AGENTS.md").exists())
        self.put("new-rule")
        self.assertNotIn("旧内容", (self.home / ".codex/AGENTS.md").read_text())
        self.assertIn("旧内容", path.read_text())
        self.assertIn("待迁移", self.run_cli("doctor", "--scope", "global"))
        self.put("check-result", "global", "--expect", self.hash())
        self.assertNotIn("待迁移", self.run_cli("doctor", "--scope", "global"))
        self.run_cli("doctor", "--scope", "global")

    def test_first_put_previews_and_applies_configuration_and_rule_together(self):
        output = self.put("check-result", "global", "--harness", "codex", "--dry-run")
        self.assertIn("config.json", output)
        self.assertIn("AGENTS.md", output)
        self.assertIn("底层成功", output)
        self.assertFalse(self.global_root.exists())
        self.assertFalse((self.home / ".codex").exists())
        self.put("check-result", "global", "--harness", "codex")
        self.run_cli("doctor", "--scope", "global")

    def test_malformed_new_format_is_not_silently_treated_as_legacy(self):
        self.config()
        self.put()
        path = self.global_root / "entries/check-result.md"
        path.write_text("# 损坏的新规则\n\n## 规则正文\n正文仍存在。\n")
        self.run_cli("sync", "--scope", "global", ok=False)
        self.run_cli("doctor", "--scope", "global", ok=False)
        self.assertNotIn("正文仍存在", (self.home / ".codex/AGENTS.md").read_text())

    def test_reading_does_not_execute_content_or_follow_nested_entries(self):
        self.config()
        self.draft.write_text(rule(example="$(touch SHOULD_NOT_EXIST) --version"))
        self.put()
        nested = self.global_root / "entries/nested"
        nested.mkdir()
        (nested / "ignored.md").write_text("忽略嵌套")
        (self.global_root / "entries/.ignore").write_text("*.md")
        self.assertNotIn("ignored", self.run_cli("list"))
        self.assertIn("$(touch SHOULD_NOT_EXIST)", self.run_cli("search", "$(touch SHOULD_NOT_EXIST)"))
        self.assertIn("--version", self.run_cli("search", "--", "--version"))
        self.assertFalse((self.project / "SHOULD_NOT_EXIST").exists())

    def test_concurrent_edits_have_one_winner(self):
        self.config(harnesses=("codex",))
        self.put()
        expected = self.hash()
        another = self.base / "another.md"
        another.write_text(rule("第二个修改者的规则。"))
        self.draft.write_text(rule("第一个修改者的规则。"))
        processes = [subprocess.Popen(["bash", str(RUNNER), "put", "check-result", "--scope", "global", "--file", str(p), "--expect", expected], env=self.env, cwd=self.project, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for p in (self.draft, another)]
        for process in processes:
            process.communicate(timeout=20)
        self.assertEqual(sorted(p.returncode for p in processes), [0, 2])
        self.run_cli("doctor", "--scope", "global")

    def test_partial_configuration_failure_is_reported_and_recoverable(self):
        self.config(harnesses=("codex",))
        self.put()
        spec = importlib.util.spec_from_file_location("retrospective_test_module", RUNNER.with_name("retrospective.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        args = module.parser().parse_args(["configure", "--scope", "global", "--project", str(self.project), "--harness", "antigravity"])
        original_write = module.atomic_write

        def fail_on_old_target(path, content):
            if path == self.home / ".codex/AGENTS.md":
                raise OSError("模拟原生入口暂时不可写")
            original_write(path, content)

        with patch.dict(os.environ, self.env, clear=True), patch.object(module, "atomic_write", side_effect=fail_on_old_target):
            with self.assertRaisesRegex(module.RuleError, "可能部分更新"):
                module.mutate(args, self.home, self.project, self.global_root)
        self.run_cli("doctor", "--scope", "global", ok=False)
        self.run_cli("sync", "--scope", "global")
        self.assertFalse((self.home / ".codex/AGENTS.md").exists())
        self.assertIn("底层成功", (self.home / ".gemini/GEMINI.md").read_text())
        self.run_cli("doctor", "--scope", "global")

    def test_archive_collision_and_permanent_archive_deletion(self):
        self.config(harnesses=("codex",))
        self.put()
        checksum = self.hash()
        archive = self.global_root / "archive/check-result.md"
        archive.parent.mkdir()
        archive.write_text("已有归档，不应覆盖。")
        self.run_cli("archive", "check-result", "--scope", "global", "--expect", checksum, ok=False)
        self.assertEqual(archive.read_text(), "已有归档，不应覆盖。")
        self.assertTrue((self.global_root / "entries/check-result.md").exists())
        archived_hash = hashlib.sha256(archive.read_bytes()).hexdigest()
        self.run_cli("delete", "check-result", "--scope", "global", "--archived", "--expect", archived_hash)
        self.assertFalse(archive.exists())
        self.run_cli("doctor", "--scope", "global")

    def test_interrupted_archive_requires_source_reconciliation(self):
        self.config(harnesses=("codex",))
        self.put()
        checksum = self.hash()
        spec = importlib.util.spec_from_file_location("retrospective_archive_test", RUNNER.with_name("retrospective.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        args = module.parser().parse_args(["archive", "check-result", "--scope", "global", "--expect", checksum])
        original_write = module.atomic_write

        def fail_removing_source(path, content):
            if content is None:
                raise OSError("模拟源文件删除中断")
            original_write(path, content)

        with patch.dict(os.environ, self.env, clear=True), patch.object(module, "atomic_write", side_effect=fail_removing_source):
            with self.assertRaisesRegex(module.RuleError, "可能部分更新"):
                module.mutate(args, self.home, self.project, self.global_root)
        self.assertIn("同名规则", self.run_cli("doctor", "--scope", "global", ok=False))
        self.run_cli("sync", "--scope", "global", ok=False)
        # 原授权是归档，确认副本一致后移除仍残留的有效条目即可完成。
        self.assertEqual(self.hash(archived=True), checksum)
        self.run_cli("delete", "check-result", "--scope", "global", "--expect", checksum)
        self.run_cli("doctor", "--scope", "global")
        self.assertFalse((self.home / ".codex/AGENTS.md").exists())

    def test_shared_native_symlinks_preserve_links_and_generate_once(self):
        shared = self.home / ".agent-shared/GLOBAL.md"
        shared.parent.mkdir()
        shared.write_text("共享的用户原文。\n")
        codex = self.home / ".codex/AGENTS.md"
        claude = self.home / ".claude/CLAUDE.md"
        for path in (codex, claude):
            path.parent.mkdir()
            path.symlink_to(shared)
        preview = self.put("check-result", "global", "--harness", "codex", "claude-code", "--dry-run")
        self.assertIn(str(shared), preview)
        self.assertEqual(shared.read_text(), "共享的用户原文。\n")
        self.put("check-result", "global", "--harness", "codex", "claude-code")
        self.assertEqual(shared.read_text().count('<retrospective scope="global">'), 1)
        self.config(harnesses=("claude-code",))
        self.assertIn("底层成功", shared.read_text())
        self.config(harnesses=("none",))
        self.assertNotIn("底层成功", shared.read_text())
        self.assertIn("共享的用户原文", shared.read_text())
        self.assertTrue(codex.is_symlink())
        self.assertTrue(claude.is_symlink())
        self.run_cli("doctor", "--scope", "global")

    def test_project_shared_link_does_not_import_itself(self):
        agents = self.project / "AGENTS.md"
        agents.write_text("")
        claude = self.project / "CLAUDE.md"
        claude.symlink_to(agents)
        self.config("project")
        self.put("check-result", "project")
        self.assertIn("底层成功", agents.read_text())
        self.assertNotIn("@AGENTS.md", agents.read_text())
        self.assertTrue(claude.is_symlink())
        self.run_cli("doctor", "--scope", "project", "--project", self.project)
        self.run_cli("archive", "check-result", "--scope", "project", "--project", self.project, "--expect", self.hash("project"))
        self.assertTrue(agents.exists())
        self.assertTrue(claude.is_file())
        self.assertEqual(agents.read_text(), "")

    def test_native_link_must_not_overwrite_rule_source(self):
        self.config(harnesses=("codex",))
        self.put()
        source = self.global_root / "entries/check-result.md"
        before = source.read_bytes()
        target = self.home / ".codex/AGENTS.md"
        target.unlink()
        target.symlink_to(source)
        self.run_cli("sync", "--scope", "global", ok=False)
        self.assertEqual(source.read_bytes(), before)

    def test_legacy_wrappers_migrate_in_both_scopes_without_changing_rules(self):
        for scope in ("global", "project"):
            with self.subTest(scope=scope):
                self.config(scope, ("codex",))
                self.put("check-result", scope)
                target = self.home / ".codex/AGENTS.md" if scope == "global" else self.project / "AGENTS.md"
                text = target.read_text().replace(f'<retrospective scope="{scope}">', f"<!-- retrospective:{scope}:start -->").replace("</retrospective>", f"<!-- retrospective:{scope}:end -->")
                target.write_text("前面的用户指令。\n" + text + "后面的用户指令。\n")
                checksum = self.hash(scope)
                self.run_cli("sync", "--scope", scope, "--project", self.project)
                updated = target.read_text()
                self.assertNotIn("<!-- retrospective:", updated)
                self.assertEqual(updated.count(f'<retrospective scope="{scope}">'), 1)
                self.assertTrue(updated.startswith("前面的用户指令。\n"))
                self.assertTrue(updated.endswith("后面的用户指令。\n"))
                self.assertEqual(self.hash(scope), checksum)
                self.run_cli("sync", "--scope", scope, "--project", self.project)
                self.assertEqual(updated, target.read_text())

    def test_scoped_tag_replacement_preserves_other_scope(self):
        self.config(harnesses=("codex",))
        self.put()
        target = self.home / ".codex/AGENTS.md"
        other = '<retrospective scope="project">\n其他范围的原文。\n</retrospective>\n'
        target.write_text(target.read_text() + other)
        self.draft.write_text(rule("更新当前范围。"))
        self.put("check-result", "global", "--expect", self.hash())
        self.assertIn(other, target.read_text())
        self.run_cli("archive", "check-result", "--scope", "global", "--expect", self.hash())
        self.assertIn(other, target.read_text())
        self.assertNotIn('<retrospective scope="global">', target.read_text())

    def test_invalid_or_mixed_wrappers_do_not_overwrite_native_content(self):
        self.config(harnesses=("codex",))
        self.put()
        target = self.home / ".codex/AGENTS.md"
        valid = target.read_text()
        old = "<!-- retrospective:global:start -->\n旧正文\n<!-- retrospective:global:end -->\n"
        for broken in (
            valid.replace("</retrospective>", ""),
            valid + valid,
            valid + old,
            '<retrospective scope="global">\n<retrospective scope="project">\n</retrospective>\n</retrospective>\n',
        ):
            with self.subTest(content=broken):
                target.write_text(broken)
                self.run_cli("sync", "--scope", "global", ok=False)
                self.assertEqual(target.read_text(), broken)


if __name__ == "__main__":
    unittest.main(verbosity=2)
