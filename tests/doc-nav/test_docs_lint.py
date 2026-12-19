"""在独立目录里通过Kairos 命令测试。"""

import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SKILL = REPO / "skills/doc-nav"


class NavigationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "样例 项目"
        self.root.mkdir()
        self.cli = SKILL / "scripts/kairos-doc-nav"

    def write(self, path, contents=""):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(contents, encoding="utf-8")

    def check(self, status, *args):
        return self.invoke(status, "check", *args)

    def invoke(self, status, command, *args):
        result = subprocess.run(
            [str(self.cli), command, str(self.root), *args],
            check=False,
            text=True,
            capture_output=True,
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, status, output)
        return output

    def test_only_navigation_counts(self):
        self.write(
            "README.md",
            """[正文](a.md)
## 任务入口
### 子项
- [找到](b.md)
## 背景
[正文](c.md)
""",
        )
        self.write("a.md", "## 任务入口\n[互引](c.md)")
        self.write("b.md", "[背景](a.md)")
        self.write("c.md", "## 任务入口\n[互引](a.md)")
        output = self.check(1)
        self.assertIn("可达 2/4", output)
        self.assertIn("ERROR a.md", output)
        self.assertIn("ERROR c.md", output)

    def test_anchors_references_tables_and_code(self):
        self.write(
            "README.md",
            """## 任务入口
| 任务 |
| --- |
| [开始][guide] |

[guide]: 目录/a%20b.md#开始-1

`[不存在](missing.md)`

~~~md
[示例](missing.md)
~~~
<!-- [隐藏](missing.md) -->
[外部](https://example.org/docs) [邮件](mailto:x@example.org)
""",
        )
        self.write("目录/a b.md", "# **开始**\n# 开始\n[本页](#开始)\n[根](/README.md#任务入口)")
        self.assertIn("可达 2/2", self.check(0))

    def test_bad_links_and_broken_entry(self):
        self.write("README.md", "## 任务入口\n[任务](a.md#missing)\n\n![图](missing.png)")
        self.write("a.md", "[脚本](missing.py)")
        self.write("AGENTS.md", "[说明](missing.md)")
        output = self.check(1)
        self.assertIn("README.md:2 章节不存在", output)
        self.assertIn("README.md:4 目标不存在", output)
        self.assertIn("AGENTS.md:1", output)
        self.assertIn("a.md:1", output)
        self.assertIn("可达 1/2", output)

    def test_overrides_and_exclusions(self):
        self.write("start.md", "[模块](m/index.md)")
        self.write("m/index.md", "# 说明\n[读](a.md)\n# 任务入口\n[写](b.md)")
        self.write("m/a.md")
        self.write("m/b.md")
        self.write("templates/broken.md", "[示例](missing.md)")
        args = ["--entry", "start.md", "--nav", "start.md", "--exclude", "templates"]
        self.assertIn("ERROR m/b.md", self.check(1, *args, "--nav", "*/index.md#说明"))
        self.check(0, *args, "--nav", "*/index.md#说明", "--nav", "*/index.md#任务入口")

    def test_wildcard_is_relative_to_root(self):
        self.write("README.md", "# 任务入口\n[模块](m/index.md)")
        self.write("m/index.md", "# 概述\n[另一个](other/index.md)")
        self.write("m/other/index.md", "# 详情")
        self.check(0, "--nav", "*/index.md#概述")
        self.check(2, "--nav", "*/*/index.md#概述")

    def test_invalid_configuration(self):
        self.write("start.md")
        self.check(2)
        self.check(2, "--entry", "../start.md")
        self.check(2, "--entry", "start.md", "--nav", "start.md#不存在")
        self.check(2, "--entry", "start.md", "--nav", "*/index.md")
        self.check(2, "--entry", "start.md", "--max-depth", "-1")

    def test_shortcuts_cycles_and_warnings(self):
        self.write("README.md", "# 任务入口\n[模块](m/index.md) [快捷](m/a.md)")
        self.write("m/index.md", "# 任务入口\n[另一个](b.md) [上级](../README.md)")
        self.write("m/a.md")
        self.write("m/b.md", "# 任务入口\n[返回](index.md)")
        output = self.check(0, "--tree", "--max-depth", "1")
        self.assertIn("README.md → m/index.md → m/b.md", output)
        self.assertIn("WARN m/a.md 从模块", output)
        self.assertIn("WARN m/b.md 导航深度", output)
        self.assertIn("警告 2", output)

    def test_git_untracked_ignored_and_deleted(self):
        def git(*args):
            subprocess.run(["git", *args], cwd=self.root, check=True)

        git("init", "-q")
        self.write(".gitignore", "ignored/\n")
        self.write("ignored/file.md")
        self.write("README.md", "# 任务入口\n[读](old.md)")
        self.write("old.md")
        git("add", ".")
        self.check(0)
        (self.root / "old.md").rename(self.root / "new.md")
        output = self.check(1)
        self.assertIn("目标不存在", output)
        self.assertIn("ERROR new.md", output)
        self.assertIn("可达 1/2", output)

    def test_outside_symlink(self):
        outside = self.root.parent / "outside.md"
        outside.write_text("[不应读取](secret.md)", encoding="utf-8")
        (self.root / "link.md").symlink_to(outside)
        self.write("README.md", "[越界](link.md)")
        output = self.check(1)
        self.assertIn("超出项目目录", output)
        self.assertNotIn("secret.md", output)

    def test_forge_workspace(self):
        subprocess.run(
            [
                "bash",
                str(REPO / "skills/forge-workspace/scripts/workspace.sh"),
                "init",
                "--target",
                str(self.root / "demo"),
                "--name",
                "nav-demo",
            ],
            check=True,
            capture_output=True,
        )
        self.root /= "demo"
        args = [
            "--nav",
            "README.md",
            "--nav",
            "docs/index.md#工作流程",
            "--nav",
            "docs/projects/index.md",
            "--exclude",
            "docs/templates",
        ]
        self.check(0, *args)
        before = self.snapshot()
        self.invoke(0, "init", *args, "--guide", "docs/standards/documentation.md")
        after = self.snapshot()
        self.assertEqual(set(before), set(after))
        self.assertEqual(before["README.md"], after["README.md"])
        self.assertIn("文档导航约定".encode(), after["docs/standards/documentation.md"])
        self.check(0)
        self.write("docs/projects/new.md")
        self.assertIn("ERROR docs/projects/new.md", self.check(1))

    def snapshot(self):
        return {
            str(p.relative_to(self.root)): p.read_bytes() for p in self.root.rglob("*") if p.is_file()
        }

    def test_old_project_preview_and_idempotency(self):
        self.write("README.md", "# 旧项目\n## 任务入口\n[运行](run.md)\n## 其他\n正文")
        self.write("run.md")
        self.write("AGENTS.md", "# 本地规则\r\n保留我\r\n")
        before = self.snapshot()
        self.invoke(0, "init", "--dry-run")
        self.assertEqual(before, self.snapshot())
        self.invoke(0, "init")
        after = self.snapshot()
        self.assertEqual(set(after), set(before))
        self.assertEqual(
            {name for name in after if after[name] != before[name]}, {"AGENTS.md", "README.md"}
        )
        self.assertIn("README.md#文档导航约定".encode(), after["AGENTS.md"])
        self.assertIn(b"](#", after["README.md"])
        self.assertNotIn(b"sha256", after["AGENTS.md"])
        self.assertNotIn(b'"check":', after["AGENTS.md"])
        self.assertTrue(after["AGENTS.md"].startswith(before["AGENTS.md"]))
        self.assertEqual(after["AGENTS.md"].count(b"doc-nav:begin"), 1)
        self.check(0)
        self.invoke(0, "init")
        self.invoke(0, "update")
        self.assertEqual(after, self.snapshot())

    def test_upgrade_from_old_skill_retains_local_edits(self):
        original = self.cli
        old = self.root.parent / "old-skill"
        shutil.copytree(SKILL, old)
        self.cli = old / "scripts/kairos-doc-nav"
        module = old / "scripts/project.py"
        module.write_text(
            module.read_text()
            .replace('VERSION = "1.0.0"', 'VERSION = "0.9.0"')
            .replace("kairos-doc-nav check", "old-check")
        )
        (old / "assets/section.md").write_text("## 文档导航约定\n旧规范\n")
        self.write("README.md", "# 旧项目")
        self.invoke(0, "init")
        self.cli = original
        for name in ["README.md", "AGENTS.md"]:
            with (self.root / name).open("a") as out:
                out.write("\n我的约定\n")
        before = self.snapshot()
        self.assertIn("old-check", self.invoke(0, "update", "--dry-run"))
        self.assertEqual(before, self.snapshot())
        self.invoke(0, "update")
        after = self.snapshot()
        self.assertTrue(after["README.md"].endswith("我的约定\n".encode()))
        self.assertNotIn("旧规范".encode(), after["README.md"])
        self.assertIn(b"kairos-doc-nav check", after["AGENTS.md"])
        self.assertTrue(after["AGENTS.md"].endswith("我的约定\n".encode()))
        self.assertIn((SKILL / "assets/section.md").read_bytes(), after["README.md"])
        self.assertIn(b'"version":"1.0.0"', after["AGENTS.md"])
        self.check(0)

    def test_local_conflict_prevents_partial_upgrade(self):
        self.write("README.md")
        self.invoke(0, "init")
        agents = (self.root / "AGENTS.md").read_text()
        for local in [agents.replace("kairos-doc-nav check", "my-check"), agents + agents, ""]:
            self.write("AGENTS.md", local)
            before = self.snapshot()
            self.invoke(2, "update")
            self.assertEqual(before, self.snapshot())
        self.write("AGENTS.md", agents)
        self.write("README.md", (self.root / "README.md").read_text().replace("新增手册", "本地修改"))
        before = self.snapshot()
        self.assertIn("本地修改", self.invoke(2, "update"))
        self.assertEqual(before, self.snapshot())
        (self.root / "README.md").unlink()
        self.invoke(2, "update")
        self.assertFalse((self.root / "README.md").exists())

    def test_refuse_collisions_and_symlinks(self):
        self.write("README.md")
        self.invoke(2, "update")
        self.invoke(2, "init", "--guide", "../outside.md")
        self.write("docs/standards/doc-nav.md", "同名文档")
        before = self.snapshot()
        self.invoke(2, "init")
        self.assertEqual(before, self.snapshot())
        (self.root / "docs/standards/doc-nav.md").unlink()
        (self.root / ".doc-nav").symlink_to(self.root.parent, target_is_directory=True)
        self.invoke(2, "init")
        self.assertFalse((self.root.parent / "manifest.json").exists())
        self.assertFalse((self.root / "AGENTS.md").exists())

    def test_legacy_manifest(self):
        def checksum(text):
            return "sha256:" + hashlib.sha256(text.encode()).hexdigest()

        trigger = "<!-- doc-nav:begin -->\n旧提示\n<!-- doc-nav:end -->"
        self.write("AGENTS.md", trigger + "\n保留原有定制\n")
        self.write("README.md", "## 任务入口\n[规范](docs/documentation.md)")
        self.write("docs/documentation.md", "## 任务入口\n[通用](standards/doc-nav.md)")
        self.write("docs/standards/doc-nav.md", "旧规范")
        state = {
            "version": "1.0.0",
            "check": {"max_depth": 1},
            "guide": "docs/documentation.md",
            "managed": {"AGENTS.md": checksum(trigger), "docs/standards/doc-nav.md": checksum("旧规范")},
        }
        self.write(".doc-nav/manifest.json", json.dumps(state))
        before = self.snapshot()
        self.assertIn("警告 1", self.check(0))
        self.invoke(0, "update", "--dry-run")
        self.assertEqual(before, self.snapshot())
        self.invoke(0, "update")
        after = self.snapshot()
        self.assertEqual(set(before), set(after))
        self.assertTrue(after["AGENTS.md"].endswith("保留原有定制\n".encode()))
        self.assertEqual(before["docs/documentation.md"], after["docs/documentation.md"])
        self.assertEqual(
            after["docs/standards/doc-nav.md"], (SKILL / "assets/navigation.md").read_bytes()
        )
        self.assertIn("警告 1", self.check(0))
        self.write("docs/standards/doc-nav.md", "本地修改")
        self.invoke(2, "update")

    def test_custom_entry_and_options(self):
        self.write("handbook/index.md", "## 索引\n[规程](manual.md)")
        self.write("handbook/manual.md", "")
        self.write("old--docs/example.md", "")
        self.invoke(
            0,
            "init",
            "--entry",
            "handbook/index.md",
            "--nav",
            "handbook/index.md#索引",
            "--exclude",
            "old--docs",
            "--max-depth",
            "0",
        )
        after = self.snapshot()
        self.assertEqual(len(after), 4)
        self.assertIn("警告 1", self.check(0))
        self.assertIn("警告 0", self.check(0, "--max-depth", "1"))
        self.invoke(0, "update")
        self.assertEqual(after, self.snapshot())

    def test_explicit_new_guide(self):
        self.write("README.md", "# 示例")
        self.invoke(0, "init", "--guide", "docs/指南.md")
        self.assertIn("README.md → docs/指南.md", self.check(0, "--tree"))
        self.assertEqual(len(self.snapshot()), 3)
        self.invoke(0, "update")

    def test_dont_touch_same_title_or_unclosed_fence(self):
        for src in ("## 文档导航约定\n本地规则", "# 项目\n```text\n未闭合"):
            self.write("README.md", src)
            before = self.snapshot()
            self.invoke(2, "init")
            self.assertEqual(before, self.snapshot())

    def test_existing_guide_without_navigation(self):
        self.write("README.md", "# 旧项目")
        self.write("docs/documentation.md", "# 原有规范")
        self.assertIn("不可达", self.check(1))
        self.invoke(0, "init", "--guide", "docs/documentation.md")
        self.assertIn("README.md → docs/documentation.md", self.check(0, "--tree"))
        self.assertTrue((self.root / "docs/documentation.md").read_text().startswith("# 原有规范"))
        self.assertEqual(len(self.snapshot()), 3)

    def test_complete_guide_is_available_outside_project(self):
        output = subprocess.check_output([str(self.cli), "guide"], cwd=self.root, text=True)
        self.assertEqual(output, (SKILL / "assets/navigation.md").read_text())
        self.assertFalse(self.snapshot())
