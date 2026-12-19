"""隔离测试，不使用本机历史和真实输出目录。"""

import base64
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path

CLI = Path(__file__).resolve().parents[2] / "scripts/kairos-archive"
SID = str(uuid.uuid4())
IMAGE = b"fixture bytes"
B64 = base64.b64encode(IMAGE).decode()
IMG = dict(type="input_image", image_url="data:image/png;base64," + B64)


def msg(role, text, image=False):
    return dict(
        type="message",
        role=role,
        content=[dict(type="input_text", text=text)] + ([IMG] if image else []),
    )


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = self.home / ".kairos/archive"
        self.path = self.home / ".codex/sessions" / f"rollout-2026-{SID}.jsonl"
        self.path.parent.mkdir(parents=True)
        self.env = dict(
            os.environ, HOME=str(self.home), CODEX_HOME=str(self.home / ".codex")
        )
        for name, ver in [("codex", "0.178.0-alpha.5"), ("agy", "1.5.32")]:
            stub = self.home / name
            stub.write_text(f"#!/bin/sh\necho {ver}\n")
            stub.chmod(0o700)
        self.env["PATH"] = str(self.home) + os.pathsep + self.env["PATH"]
        self.host = "codex"
        self.rows = [
            msg("user", "原话", True),
            dict(type="function_call", name="test", arguments="{}", call_id="a"),
            dict(type="function_call", name="test", arguments="{}", call_id="b"),
            dict(type="function_call_output", call_id="b", output="failed"),
            dict(
                type="function_call_output",
                call_id="a",
                output=[dict(type="input_text", text="success"), IMG],
            ),
            msg("assistant", "答复", True),
            msg("user", "后来改口"),
            msg("assistant", "更正"),
        ]
        self.fixture()

    def home_path(self, path):
        return "~/" + str(path.relative_to(self.home))

    def fixture(self):
        rows = [
            dict(
                type="session_meta", payload=dict(id=SID, cli_version="0.178.0-alpha.5")
            )
        ]
        rows.extend(dict(type="response_item", payload=d) for d in self.rows)
        self.path.write_text("".join(json.dumps(r) + "\n" for r in rows))

    def call(self, *args, code=0):
        r = subprocess.run(
            [CLI, *args], env=self.env, capture_output=True, text=True, timeout=30
        )
        self.assertEqual(r.returncode, code, (r.stderr, r.stdout[:500]))
        return r.stdout if args[0] == "read" else json.loads(r.stdout)

    def plan(self, code=0):
        return self.call("plan", "--harness", self.host, "--session", SID, code=code)[
            "plan"
        ]

    def write(self, plan, code=0):
        return self.call("write", "--plan", plan, code=code)["sessions"][0]


class ArchiveTest(Fixture):
    def test_single_current_and_legacy_migration(self):
        self.path.write_text(
            self.path.read_text().replace(
                '"cli_version"', '"cwd":"/work","cli_version"'
            )
        )
        first = self.write(self.plan())
        m = Path(first["manifest"])
        old = m.parent.resolve()
        view = Path(first["project_manifests"][0])
        self.assertEqual(m.parent.name, "current")
        # 模拟只有指纹目录和旧项目链接的归档。
        m.parent.unlink()
        view.parent.unlink()
        legacy = view.parents[1] / first["snapshot"]
        legacy.symlink_to(os.path.relpath(old, legacy.parent))
        self.call("verify", "--manifest", legacy / "manifest.json")
        with self.path.open("a") as f:
            f.write(
                json.dumps(dict(type="response_item", payload=msg("user", "继续")))
                + "\n"
            )
        plan = self.plan()
        self.assertTrue(old.is_dir())
        second = self.write(plan)
        self.assertEqual(second["manifest"], first["manifest"])
        self.assertEqual(second["project_manifests"], first["project_manifests"])
        self.assertFalse(legacy.is_symlink())
        self.assertFalse(old.exists())
        self.assertGreater(second["reclaimed_bytes"], 0)
        self.assertEqual(len(list(m.parents[1].iterdir())), 2)
        self.assertEqual(self.write(plan)["added_bytes"], 0)
        self.assertEqual(self.call("rebuild-views")["snapshots"], 1)
        self.assertIn("继续", self.call("read", "--manifest", view))
        self.call("verify", "--manifest", m, "--compare-source")

    def test_switch_failure_keeps_previous(self):
        import sys
        from unittest.mock import patch
        from types import SimpleNamespace

        sys.path.insert(0, str(CLI.parent / "archive"))
        self.addCleanup(sys.path.pop, 0)
        import main

        m = Path(self.write(self.plan())["manifest"])
        before = m.resolve()
        self.rows.append(msg("user", "待提交的新内容"))
        self.fixture()
        plan = Path(self.plan())
        with patch.dict(os.environ, self.env), patch(
            "current.os.replace", side_effect=OSError("中断")
        ):
            result = main.run(SimpleNamespace(command="write", plan=plan, attach=[]))
        self.assertEqual(result["exit_code"], 3)
        self.assertEqual(m.resolve(), before)
        self.assertEqual(len(list(m.parents[1].iterdir())), 2)
        self.call("verify", "--manifest", m)
        self.assertNotIn("待提交的新内容", self.call("read", "--manifest", m))
        self.write(plan)
        self.assertIn("待提交的新内容", self.call("read", "--manifest", m))

    def test_protect_old_data(self):
        m = Path(self.write(self.plan())["manifest"])
        old = m.resolve()
        self.rows.append(dict(type="unknown"))
        self.fixture()
        self.assertEqual(self.write(self.plan(2), 2)["error"], "incomplete_update")
        self.rows = self.rows[:-2]
        self.fixture()
        self.assertEqual(self.write(self.plan(), 2)["error"], "shorter_history")
        self.assertEqual(m.resolve(), old)
        self.call("verify", "--manifest", m)

    def test_cleanup_does_not_remove_user_files(self):
        m = Path(self.write(self.plan())["manifest"])
        extra = m.resolve().parent / "note.txt"
        extra.write_text("保留")
        self.rows.append(msg("user", "继续"))
        self.fixture()
        plan = self.plan()
        row = self.write(plan, 1)
        self.assertEqual(row["issues"][-1]["issue"], "cleanup_pending")
        self.assertEqual(extra.read_text(), "保留")
        self.call("verify", "--manifest", m, "--compare-source")
        extra.unlink()
        self.assertGreater(self.write(plan)["reclaimed_bytes"], 0)

    def test_project_views(self):
        self.path.write_text(
            self.path.read_text().replace(
                '"cli_version"', '"cwd":"/a b/project","cli_version"'
            )
        )
        row = self.write(self.plan())
        m = Path(row["manifest"])
        view = self.root / "projects/a b/project/codex" / SID / m.parent.name
        self.assertEqual(row["project_manifests"], [str(view / "manifest.json")])
        self.assertFalse(view.readlink().is_absolute())
        self.assertEqual(
            self.call("read", "--manifest", m),
            self.call("read", "--manifest", view / "manifest.json"),
        )
        link = m.parent / "files/001.bin"
        asset = link.resolve()
        self.assertEqual(asset.read_bytes(), IMAGE)
        self.assertEqual((view / "files/002.bin").resolve(), asset)
        text = self.call("read", "--manifest", m)
        self.assertIn(
            f"[附件 {self.home_path(link)} · {len(IMAGE)} B · 用户上传]", text
        )
        selected = self.call("read", "--manifest", m, "--location", "7")
        self.assertIn(
            f"{self.home_path(link.parent)}/002.bin · {len(IMAGE)} B · 助手交付",
            selected,
        )
        self.assertNotIn(self.home_path(link), selected)
        self.assertNotIn(str(self.home), text)
        link.unlink()
        link.symlink_to(self.path)
        self.assertIn(self.home_path(asset), self.call("read", "--manifest", m))
        link.unlink()
        view.unlink()
        asset.rename(asset.with_suffix(""))
        self.call("verify", "--manifest", m)
        self.assertEqual(self.call("rebuild-views")["migrated_assets"], 1)
        self.assertEqual(self.call("rebuild-views")["migrated_assets"], 0)
        self.assertEqual(link.read_bytes(), IMAGE)
        self.call("verify", "--manifest", view / "manifest.json")
        view.unlink()
        view.symlink_to(self.home)
        self.call("read", "--manifest", view / "manifest.json", code=2)
        self.call("rebuild-views", code=2)
        self.assertEqual(view.readlink(), self.home)

    def test_file_signature(self):
        data = b"%PDF-1.7"
        self.path.write_text(
            self.path.read_text().replace(B64, base64.b64encode(data).decode())
        )
        m = Path(self.write(self.plan())["manifest"])
        self.assertEqual((m.parent / "files/001.pdf").read_bytes(), data)

    def test_external_copy(self):
        f = self.home / "report.txt"
        f.write_text("原始版本")
        opt = ["--attach", "9=" + str(f)]
        plan = self.call("plan", "--harness", "codex", "--session", SID, *opt, code=1)[
            "plan"
        ]
        row = self.call("write", "--plan", plan, *opt, code=1)["sessions"][0]
        self.assertEqual(row["attachments"], 3)
        self.call(
            "verify", "--manifest", row["manifest"], "--compare-source", *opt, code=1
        )
        f.write_text("变更")
        self.call("write", "--plan", plan, *opt, code=2)
        f.unlink()
        self.call("verify", "--manifest", row["manifest"], code=1)

    def test_roundtrip(self):
        self.assertEqual(self.call("scan", "--harness", "codex")["count"], 1)
        plan = self.plan()
        self.assertFalse((self.root / "sessions").exists())
        row = self.write(plan)
        path = row["manifest"]
        self.assertEqual(self.write(plan)["added_bytes"], 0)
        self.call("verify", "--manifest", path, "--compare-source")
        self.path.unlink()
        self.call("verify", "--manifest", path)
        text = self.call("read", "--manifest", path)
        self.assertIn("后来改口", text)
        self.assertNotIn("failed", text)
        text = self.call("read", "--manifest", path, "--include-tools")
        self.assertLess(text.index("failed"), text.index("success"))
        self.assertNotIn(B64, text)
        out = self.home / "out"
        self.call("read", "--manifest", path, "--export-dir", out)
        self.assertEqual(len(list(out.iterdir())), 3)
        refs = json.loads((out / "attachments.json").read_bytes())
        self.assertEqual((out / refs[0]["path"]).read_bytes(), IMAGE)
        self.assertIn(
            "[附件 " + refs[0]["path"] + " · ", (out / "conversation.txt").read_text()
        )
        self.call("read", "--manifest", path, "--export-dir", out, code=2)
        assets = list((self.root / "assets/sha256").glob("*/*"))
        self.assertEqual(len(assets), 1)
        self.assertEqual(assets[0].read_bytes(), IMAGE)
        assets[0].write_bytes(b"corrupt")
        self.call("verify", "--manifest", path, code=2)

    def test_mirror_version_and_corruption(self):
        with self.path.open("a") as out:
            out.write(
                json.dumps(
                    dict(
                        type="event_msg",
                        payload=dict(
                            type="item_completed",
                            item=dict(
                                type="UserMessage",
                                content=[dict(type="text", text="原话")],
                            ),
                        ),
                    )
                )
                + "\n"
            )
        (self.home / "codex").write_text("#!/bin/sh\necho 999.0\n")
        self.path.write_text(self.path.read_text().replace("0.178.0-alpha.5", "0.99.0"))
        plan = self.plan()
        (self.home / "codex").write_text("#!/bin/sh\necho 1000.0\n")
        row = self.write(plan)
        self.assertEqual(row["counts"]["dialogue"], 4)
        self.assertEqual(row["issues"], [])
        m = Path(row["manifest"])
        meta = json.loads(m.read_text())
        self.assertEqual(
            (meta["host_version"], meta["cli_version"]), ("999.0", "0.99.0")
        )
        self.call("verify", "--manifest", m, "--compare-source")
        tools = m.parent / "tools.jsonl.zst"
        tools.write_bytes(b"corrupt")
        self.assertIn("答复", self.call("read", "--manifest", m))
        self.call("verify", "--manifest", m, code=2)
        self.call("read", "--manifest", m, "--include-tools", code=2)

    def test_batch_continues(self):
        other = str(uuid.uuid4())
        f = self.path.with_name("rollout-" + other + ".jsonl")
        f.write_bytes(b"truncated")
        out = self.call("plan", "--harness", "codex", "--all", code=2)
        self.assertEqual(sorted(r["exit_code"] for r in out["sessions"]), [0, 2])
        self.assertEqual(self.write(out["plan"])["session"], SID)

    def test_symlink_and_disk_full(self):
        folder = self.home / "target"
        folder.mkdir()
        self.root.parent.mkdir()
        self.root.symlink_to(folder)
        self.call("plan", "--harness", "codex", "--all", code=2)
        self.assertFalse(list(folder.iterdir()))
        self.root.unlink()
        plan = self.plan()
        import sys
        from unittest.mock import patch
        from types import SimpleNamespace

        sys.path.insert(0, str(CLI.parent / "archive"))
        self.addCleanup(sys.path.pop, 0)
        import main

        with patch.dict(os.environ, self.env), patch(
            "store.shutil.disk_usage", return_value=SimpleNamespace(free=0)
        ):
            report = main.run(
                SimpleNamespace(command="write", plan=Path(plan), attach=[])
            )
            self.assertEqual(report["exit_code"], 3)
        self.assertFalse(list(self.root.rglob("manifest.json")))
        self.assertTrue(self.path.exists())

    def test_stale(self):
        plan = self.plan()
        self.rows.append(msg("user", "追加"))
        self.fixture()
        self.assertEqual(self.write(plan, 2)["error"], "stale_plan")
        self.assertFalse((self.root / "sessions").exists())

    def test_compressed_wrong_header(self):
        f = Path(str(self.path) + ".zst")
        self.path.write_text(
            self.path.read_text().replace(SID, str(uuid.uuid4())) + " " * 1000000
        )
        f.write_bytes(subprocess.check_output(["zstd", "-qc", self.path]))
        self.path.unlink()
        report = self.call("plan", "--harness", "codex", "--all", code=2)
        self.assertEqual(report["sessions"][0]["error"], "identity_or_header_mismatch")
        self.assertNotIn("plan", report)

    def test_compressed(self):
        f = Path(str(self.path) + ".zst")
        f.write_bytes(subprocess.check_output(["zstd", "-qc", self.path]))
        self.path.unlink()
        path = self.write(self.plan())["manifest"]
        self.call("verify", "--manifest", path, "--compare-source")
        f.write_bytes(b"bad")
        self.call("plan", "--harness", "codex", "--all", code=2)

    def test_unknown(self):
        self.rows.extend(
            [
                dict(type="new_type", secret="sensitive-probe-42"),
                dict(
                    type="message",
                    role="user",
                    content=[dict(type="input_file", file_id="unavailable")],
                ),
            ]
        )
        self.fixture()
        row = self.write(self.plan(2), 2)
        self.assertEqual(row["counts"]["unknown"], 2)
        self.assertNotIn("sensitive-probe-42", str(row))
        self.call("verify", "--manifest", row["manifest"], code=2)

    def test_paths(self):
        self.call(
            "plan", "--root", self.path.parent, "--harness", "codex", "--all", code=2
        )
        p = Path(self.plan())
        p.write_bytes(b"{}")
        self.call("write", "--plan", p, code=2)


def var(n):
    return bytes([n]) if n < 128 else bytes([(n & 127) | 128]) + var(n >> 7)


def pb(*pairs):
    out = b""
    for k, v in pairs:
        out += var(k * 8 + (0 if isinstance(v, int) else 2))
        out += var(v) if isinstance(v, int) else var(len(v)) + v
    return out


class AgyTest(Fixture):
    def db(self):
        path = self.home / ".gemini/antigravity-cli/conversations" / f"{SID}.db"
        path.parent.mkdir(parents=True)
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.executescript("""pragma journal_mode=wal;
        create table trajectory_meta(trajectory_id,cascade_id);
        create table steps(idx integer primary key, step_type,status,has_subtrajectory,metadata,error_details,permissions,task_details,render_info,step_payload,step_format);""")
        db.execute("insert into trajectory_meta values(?,?)", (SID, SID))
        call = pb((1, b"one"), (2, b"tool"), (3, b"{}"))

        def add(t, k, value, meta=b""):
            payload = pb((1, t), (4, 3), (5, meta), (k, value))
            db.execute(
                "insert into steps(step_type,status,has_subtrajectory,step_payload,step_format) values (?,3,0,?,0)",
                (t, payload),
            )

        add(14, 19, pb((2, "问题".encode()), (9, pb((1, b"image/png"), (2, IMAGE)))))
        add(15, 20, pb((7, call), (3, b"not_visible")))
        add(132, 140, pb((2, pb((1, b"xyz")))), pb((4, call)))
        add(15, 20, pb((1, "回答".encode())))
        db.commit()
        self.host = "agy"
        return db

    def test_workspace_index(self):
        self.db()
        with sqlite3.connect(
            self.home / ".gemini/antigravity-cli/conversation_summaries.db"
        ) as db:
            self.addCleanup(db.close)
            db.execute(
                "create table conversation_summaries(conversation_id,app_data_dir,workspace_uris)"
            )
            for app, paths in [
                ("antigravity", ["file:///other"]),
                (
                    "antigravity-cli",
                    [
                        "file:///a%20b",
                        "file:///c",
                        "file:///../outside",
                        "file://remote/foo",
                    ],
                ),
            ]:
                db.execute(
                    "insert into conversation_summaries values(?,?,?)",
                    (SID, app, json.dumps(paths)),
                )
        row = self.write(self.plan())
        self.assertEqual(
            json.loads(Path(row["manifest"]).read_text())["workspaces"], ["/a b", "/c"]
        )
        self.assertEqual(len(row["project_manifests"]), 2)
        for path in row["project_manifests"]:
            self.call("verify", "--manifest", path)

    def test_wal_and_shared(self):
        codex = self.write(self.plan())
        db = self.db()
        row = self.write(self.plan())
        self.assertEqual(row["reused_bytes"], len(IMAGE))
        self.assertEqual(row["counts"], {"dialogue": 2, "tools": 2})
        path = row["manifest"]
        self.call("verify", "--manifest", path, "--compare-source")
        db.close()
        text = self.call("read", "--manifest", path, "--include-tools")
        self.assertIn("问题", text)
        self.assertIn("回答", text)
        self.assertIn("xyz", text)
        self.assertNotIn("not_visible", text)
        self.call("verify", "--manifest", codex["manifest"])

    def test_desktop_sidecars(self):
        db = self.db()
        base = self.home / ".gemini/antigravity"
        brain = base / "brain" / SID
        upload = brain / ".user_uploaded/image.png"
        upload.parent.mkdir(parents=True)
        upload.write_bytes(IMAGE)
        log = brain / ".system_generated/steps/3/output.txt"
        log.parent.mkdir(parents=True)
        log.write_text("完整工具结果")

        def user(path):
            media = pb((1, b"image/png"), (5, str(path).encode()))
            return pb((1, 14), (4, 3), (19, pb((2, b"question"), (9, media))))

        db.execute("update steps set step_payload=? where idx=1", (user(upload),))
        result = pb(
            (1, 132),
            (4, 3),
            (5, pb((4, pb((1, b"one"))))),
            (140, pb((2, pb((1, b"short"), (7, log.as_uri().encode()))))),
        )
        db.execute("update steps set step_payload=? where idx=3", (result,))
        db.commit()
        target = base / "conversations" / f"{SID}.db"
        target.parent.mkdir()
        other = sqlite3.connect(target)
        self.addCleanup(other.close)
        db.backup(other)
        self.host = "antigravity"
        p = self.plan()
        row = self.write(p)
        self.assertEqual(row["attachments"], 1)
        self.call("verify", "--manifest", row["manifest"], "--compare-source")
        log.write_text("改变")
        self.assertEqual(self.write(p, 2)["error"], "stale_plan")
        upload.unlink()
        self.plan(2)
        self.assertIn(
            "完整工具结果",
            self.call("read", "--manifest", row["manifest"], "--include-tools"),
        )
        private = self.home / "secret"
        private.write_bytes(IMAGE)
        other.execute("update steps set step_payload=? where idx=1", (user(private),))
        other.commit()
        failure = self.write(self.plan(2), 2)
        self.assertIn("unsafe_upload", str(failure["issues"]))
        self.assertEqual(failure["attachments"], 0)

    def test_empty_trajectory(self):
        db = self.db()
        db.execute("delete from steps")
        db.commit()
        report = self.call("plan", "--harness", "agy", "--all")
        self.assertEqual(report["excluded_empty"], 1)
        self.assertNotIn("plan", report)

    def test_unknown_step(self):
        db = self.db()
        db.execute("update steps set step_format=99 where idx=1")
        db.commit()
        row = self.write(self.plan(2), 2)
        self.assertIn("unsupported_format", str(row["issues"]))


class HistoryTest(Fixture):
    def branch(self, owner, parent, prefix, count, text, key=None):
        name = owner + ("_" + key if key else "")
        file = self.path.with_name("rollout-" + name + ".jsonl")
        meta = dict(
            id=owner,
            cli_version="0.178.0-alpha.5",
            history_base=dict(
                thread_id=parent,
                end_byte_offset=len(prefix),
                end_ordinal_exclusive=count,
            ),
        )
        file.write_bytes(
            (
                json.dumps(dict(type="session_meta", payload=meta))
                + "\n"
                + json.dumps(dict(type="response_item", payload=msg("user", text)))
                + "\n"
            ).encode()
        )
        return file

    def test_update_preserves_pinned_history(self):
        child = str(uuid.uuid4())
        prefix = b"".join(self.path.read_bytes().splitlines(True)[:2])
        self.branch(child, SID, prefix, 2, "分支")

        def write_child():
            return self.write(
                self.call("plan", "--harness", "codex", "--session", child)["plan"]
            )

        parent = self.write(self.plan())
        branch = write_child()
        pinned = Path(parent["manifest"]).parents[1] / branch["history_ref"]["snapshot"]
        self.rows[0] = msg("user", "修订", True)
        self.fixture()
        newer = self.write(self.plan())
        self.assertEqual(newer["manifest"], parent["manifest"])
        self.assertTrue(pinned.is_dir())
        self.assertIn("原话", self.call("read", "--manifest", branch["manifest"]))
        self.assertIn("修订", self.call("read", "--manifest", parent["manifest"]))
        self.call("rebuild-views")
        updated = write_child()
        self.assertEqual(updated["manifest"], branch["manifest"])
        self.assertFalse(pinned.exists())
        for m in [updated["manifest"], parent["manifest"]]:
            self.call("verify", "--manifest", m, "--compare-source")
            self.assertIn("修订", self.call("read", "--manifest", m))

    def test_current_attachment_path(self):
        child = str(uuid.uuid4())
        prefix = b"".join(self.path.read_bytes().splitlines(True)[:2])
        f = self.branch(child, SID, prefix, 2, "分支")
        with f.open("a") as stream:
            stream.write(
                json.dumps(
                    dict(type="response_item", payload=msg("user", "图片", True))
                )
                + "\n"
            )
        plan = self.call("plan", "--harness", "codex", "--session", child)
        m = Path(self.write(plan["plan"])["manifest"])
        text = self.call("read", "--manifest", m, "--current-only")
        self.assertIn(self.home_path(m.parent / "files/002.bin"), text)
        self.assertNotIn("001.bin", text)
        next((self.root / "sessions" / "codex" / SID).glob("*/manifest.json")).unlink()
        self.assertIn(
            self.home_path((m.parent / "files/002.bin").resolve()),
            self.call("read", "--manifest", m, "--current-only"),
        )

    def test_shared_history(self):
        child = str(uuid.uuid4())
        prefix = b"".join(self.path.read_bytes().splitlines(True)[:2])
        f = self.branch(child, SID, prefix, 2, "分支")
        key = str(uuid.uuid4())
        g = self.branch(child, child, f.read_bytes(), 4, "续段", key)
        compressed = Path(str(self.path) + ".zst")
        compressed.write_bytes(subprocess.check_output(["zstd", "-qc", self.path]))
        self.path.unlink()
        scan = self.call("scan", "--harness", "codex")
        self.assertEqual((scan["count"], scan["source_files"]), (2, 3))
        childplan = self.call("plan", "--harness", "codex", "--session", child)
        row = self.write(childplan["plan"])
        self.assertEqual(row["parts"], 3)
        self.assertEqual(
            (Path(row["manifest"]).parent / "files/001.bin").read_bytes(), IMAGE
        )
        self.assertEqual(len(list(self.root.rglob("manifest.json"))), 3)
        m = row["manifest"]
        self.call("verify", "--manifest", m, "--compare-source")
        parent = self.write(self.plan())
        self.assertEqual(len(list(self.root.rglob("manifest.json"))), 4)
        self.assertIn("更正", self.call("read", "--manifest", parent["manifest"]))
        compressed.unlink()
        f.unlink()
        g.unlink()
        self.call("verify", "--manifest", m)
        full = self.call("read", "--manifest", m)
        self.assertLess(full.index("原话"), full.index("分支"))
        self.assertNotIn("更正", full)
        self.assertIn("续段", full)
        current = self.call("read", "--manifest", m, "--current-only")
        self.assertNotIn("原话", current)
        self.assertIn("分支", current)
        out = self.home / "out"
        self.call("read", "--manifest", m, "--export-dir", out)
        self.assertEqual(len(json.loads((out / "attachments.json").read_bytes())), 1)
        ref = parent["history_ref"]
        (
            self.root / "sessions" / "codex" / SID / ref["snapshot"] / "manifest.json"
        ).unlink()
        self.assertEqual(
            self.call("verify", "--manifest", m, code=2)["error"],
            "missing_archived_history",
        )
        self.call("read", "--manifest", m, "--current-only")

    def test_invalid_reference(self):
        child = str(uuid.uuid4())
        prefix = self.path.read_bytes().splitlines(True)[0]
        for target, data, n, reason in [
            (child, prefix, 1, "history_cycle"),
            (str(uuid.uuid4()), prefix, 1, "missing_history_segment"),
            (SID, prefix[:-1], 1, "invalid_history_offset"),
            (SID, prefix, 2, "invalid_history_ordinal"),
        ]:
            self.branch(child, target, data, n, "测试")
            r = self.call("plan", "--harness", "codex", "--session", child, code=2)
            self.assertEqual(r["sessions"][0]["error"], reason)
            self.assertNotIn("plan", r)

    def test_changed_prefix(self):
        child = str(uuid.uuid4())
        prefix = b"".join(self.path.read_bytes().splitlines(True)[:2])
        self.branch(child, SID, prefix, 2, "分支")
        p = self.call("plan", "--harness", "codex", "--session", child)["plan"]
        self.rows[0] = msg("user", "修改", True)
        self.fixture()
        self.assertEqual(self.write(p, 2)["error"], "stale_plan")
        self.assertFalse((self.root / "sessions").exists())

    def test_grouped_checks(self):
        self.rows.append(
            msg("user", "<environment_context>混有用户正文</environment_context>")
        )
        self.fixture()
        other = str(uuid.uuid4())
        self.path.with_name("rollout-" + other + ".jsonl").write_text(
            self.path.read_text().replace(SID, other)
        )
        (self.home / "codex").write_text("#!/bin/sh\necho 999.0\n")
        r = self.call("plan", "--harness", "codex", "--all", code=1)
        self.assertEqual(r["totals"], {"agent_check": 2})
        self.assertEqual(len(r["agent_tasks"]), 1)
        self.assertEqual(r["agent_tasks"][0]["count"], 2)

    def test_archived_parent(self):
        child = str(uuid.uuid4())
        prefix = b"".join(self.path.read_bytes().splitlines(True)[:2])
        self.branch(child, SID, prefix, 2, "分支")
        self.write(self.plan())
        self.path.unlink()
        plan = self.call("plan", "--harness", "codex", "--session", child, code=1)
        self.assertEqual(plan["agent_tasks"][0]["issue"], "using_archived_history")
        row = self.write(plan["plan"], 1)
        self.assertIn("原话", self.call("read", "--manifest", row["manifest"]))
        self.call("verify", "--manifest", row["manifest"], "--compare-source", code=2)

    def test_tools_across_boundary(self):
        child = str(uuid.uuid4())
        prefix = b"".join(self.path.read_bytes().splitlines(True)[:3])
        self.branch(child, SID, prefix, 3, "分支")
        parent = self.write(self.plan())
        self.call("verify", "--manifest", parent["manifest"])
        branch = self.call("plan", "--harness", "codex", "--session", child)
        self.assertEqual(branch["agent_tasks"], [])
        self.assertEqual(
            branch["sessions"][0]["observations"]["source_missing_tool_output"], 1
        )

    def test_index_selects_active_segment(self):
        key = str(uuid.uuid4())
        f = self.path.with_name("rollout-" + SID + "_" + key + ".jsonl")
        f.write_text(self.path.read_text().replace("failed", "selected"))
        bad = self.call("plan", "--harness", "codex", "--all", code=2)
        self.assertEqual(bad["sessions"][0]["error"], "ambiguous_history_head")
        db = sqlite3.connect(self.home / ".codex/state_5.sqlite")
        self.addCleanup(db.close)
        db.execute("create table threads(id text,rollout_path text)")
        db.execute("insert into threads values (?,?)", (SID, str(f)))
        db.commit()
        plan = self.plan()
        row = self.write(plan)
        self.assertIn(
            "selected",
            self.call("read", "--manifest", row["manifest"], "--include-tools"),
        )
        db.execute("update threads set rollout_path=?", (str(self.path),))
        db.commit()
        self.assertEqual(self.write(plan, 2)["error"], "stale_plan")


class EvidenceTest(Fixture):
    def append(self, kind, payload):
        with self.path.open("a") as f:
            f.write(json.dumps(dict(type=kind, payload=payload)) + "\n")

    def test_environment_context(self):
        env = "<environment_context><cwd>/work</cwd><shell>zsh</shell></environment_context>"
        self.append("response_item", msg("user", env))
        m = self.write(self.plan())["manifest"]
        self.assertNotIn(env, self.call("read", "--manifest", m))
        self.assertIn(env, self.call("read", "--manifest", m, "--include-context"))
        for t in [
            env + "帮我分析",
            env.replace("<cwd>", "用户原话<cwd>"),
            env.replace("cwd", "unknown"),
            env[:-2],
        ]:
            self.append("response_item", msg("user", t))
        row = self.write(self.plan(1), 1)
        self.assertEqual(row["issues"][0]["issue"], "review_injection")
        self.assertEqual(row["issues"][0]["occurrences"], 4)
        self.assertEqual(row["counts"]["unknown"], 4)

    def test_instruction_context(self):
        skill = (
            "<skill>\n<name>example</name>\n<path>/work/example/SKILL.md</path>\n"
            "# 测试\n输入 A & B\n</skill>"
        )
        project = "# AGENTS.md instructions for /work\n\n<INSTRUCTIONS>\n项目规范\n</INSTRUCTIONS>"
        for text in (skill, project):
            self.append("response_item", msg("user", text))
        row = self.write(self.plan())
        self.assertEqual(row["observations"]["instruction_context"], 2)
        self.assertEqual(row["issues"], [])
        m = row["manifest"]
        self.call("verify", "--manifest", m, "--compare-source")
        default = self.call("read", "--manifest", m)
        full = self.call("read", "--manifest", m, "--include-context")
        for text in (skill, project):
            self.assertNotIn(text, default)
            self.assertEqual(full.count(text), 1)
        mixed = [
            skill + "\n继续处理",
            project + "\n我的问题",
            skill + "\n正文\n" + skill,
            project.replace("\n\n", "\n正文\n"),
            skill.removesuffix("</skill>"),
            "<skill>用户原话</skill>",
        ]
        for text in mixed:
            self.append("response_item", msg("user", text))
        row = self.write(self.plan(1), 1)
        self.assertEqual(row["issues"][0]["issue"], "review_injection")
        self.assertEqual(row["issues"][0]["occurrences"], len(mixed))
        self.assertEqual(row["counts"]["unknown"], len(mixed))

    def show(self, cid, path, image=IMG):
        self.append(
            "response_item",
            dict(
                type="function_call",
                call_id=cid,
                name="view_image",
                arguments=json.dumps(dict(path=path)),
            ),
        )
        self.append(
            "response_item",
            dict(type="function_call_output", call_id=cid, output=[image]),
        )

    def test_inline_delivery(self):
        path = str(self.home / "截图.png")
        Path(path).write_bytes(b"new file")
        self.show("before", path)
        self.append(
            "response_item", msg("assistant", f"[定位]({path})  `![示例]({path})`")
        )
        self.assertEqual(self.write(self.plan())["attachments"], 2)
        self.append("response_item", msg("assistant", f"![截图](<{path}>)"))
        row = self.write(self.plan())
        self.assertEqual(row["attachments"], 3)
        m = row["manifest"]
        self.call("verify", "--manifest", m, "--compare-source")
        self.path.unlink()
        Path(path).unlink()
        out = self.home / "export"
        self.call("read", "--manifest", m, "--export-dir", out)
        last = json.loads((out / "attachments.json").read_text())[-1]
        self.assertEqual(last["name"], path)
        self.assertEqual((out / last["path"]).read_bytes(), IMAGE)
        self.assertIn("正文嵌图", (out / "conversation.txt").read_text())

    def test_ambiguous_and_stale_images(self):
        self.show("older", "/tmp/old.png")
        self.append("event_msg", dict(type="task_complete"))
        self.show("one", "/tmp/x.png")
        self.show(
            "two",
            "/tmp/x.png",
            dict(type="input_image", image_url="data:image/png;base64,YWJj"),
        )
        self.append(
            "response_item",
            msg(
                "assistant",
                "![旧](/tmp/old.png) ![冲突](/tmp/x.png) ![无](/tmp/absent.png)",
            ),
        )
        row = self.write(self.plan(1), 1)
        self.assertEqual(row["attachments"], 2)
        self.assertEqual(row["issues"][0]["issue"], "inline_image_unresolved")
        self.assertEqual(row["issues"][0]["occurrences"], 1)
        self.assertEqual(row["observations"]["local_reference"], 2)

    def test_ordered_batch(self):
        code = (
            'const base="/tmp";const files=["a.png","b.png"];'
            'const rs=await Promise.all(files.map(path=>tools.view_image({path:`${base}/${path}`,detail:"high"})));'
            "for(const r of rs) image(r.image_url);"
        )
        self.append(
            "response_item",
            dict(type="custom_tool_call", name="exec", call_id="batch", input=code),
        )
        self.append(
            "response_item",
            dict(
                type="custom_tool_call_output",
                call_id="batch",
                output=[
                    IMG,
                    dict(type="input_image", image_url="data:image/png;base64,YWJj"),
                ],
            ),
        )
        self.append("response_item", msg("assistant", "![第二张](/tmp/b.png)"))
        row = self.write(self.plan())
        self.assertEqual(row["attachments"], 3)
        self.assertEqual(
            json.loads(Path(row["manifest"]).read_text())["attachments"][-1]["bytes"], 3
        )

    def test_labelled_batch_requires_matching_paths(self):
        code = (
            'const paths=["/tmp/a.png"]; for (const p of paths) {'
            'const r = await tools.view_image({path:p,detail:"high"});'
            "text(p); image(r.image_url); }"
        )
        for cid, label in [("valid", "/tmp/a.png"), ("wrong", "/tmp/b.png")]:
            self.append(
                "response_item",
                dict(type="custom_tool_call", name="exec", call_id=cid, input=code),
            )
            self.append(
                "response_item",
                dict(
                    type="custom_tool_call_output",
                    call_id=cid,
                    output=[dict(type="text", text=label), IMG],
                ),
            )
        self.append(
            "response_item", msg("assistant", "![图一](/tmp/a.png) ![图二](/tmp/b.png)")
        )
        row = self.write(self.plan(1), 1)
        self.assertEqual(row["issues"][0]["occurrences"], 1)
        self.assertEqual(row["attachments"], 3)
        self.assertEqual(
            json.loads(Path(row["manifest"]).read_text())["attachments"][-1]["name"],
            "/tmp/a.png",
        )

    def test_screenshot_requires_same_variable(self):
        for var in ["shot", "other"]:
            code = (
                "const shot = await tab.screenshot({fullPage:false});\n"
                f'await fsPromises.writeFile("/tmp/{var}.png",shot);\n'
                f"await nodeRepl.emitImage({var});"
            )
            item = dict(
                id=var,
                type="McpToolCall",
                server="node_repl",
                tool="js",
                status="completed",
                arguments=dict(code=code),
                result=dict(content=[IMG]),
            )
            self.append("event_msg", dict(type="item_completed", item=item))
        self.append(
            "response_item",
            msg("assistant", "![截图](/tmp/shot.png) ![不匹配](/tmp/other.png)"),
        )
        row = self.write(self.plan(1), 1)
        self.assertEqual(row["issues"][0]["issue"], "inline_image_unresolved")
        self.assertEqual(row["issues"][0]["occurrences"], 1)
        self.assertEqual(row["observations"]["inline_image_saved"], 1)
        self.assertEqual(
            json.loads(Path(row["manifest"]).read_text())["attachments"][-1]["name"],
            "/tmp/shot.png",
        )

    def test_delivery_without_bytes(self):
        path = self.home / "报告.docx"
        path.write_bytes(b"outside")
        text = (
            f'[下载报告]({path}) :codex-file-citation{{path="{path}" purpose="output"}} '
            "[下载](sandbox:/files/a) ![截图](/absent.png)"
        )
        self.append("response_item", msg("assistant", text))
        plan = self.plan()
        path.unlink()
        row = self.write(plan)
        self.assertEqual(row["observations"]["local_reference"], 4)
        self.assertEqual(row["attachments"], 2)
        self.assertEqual(row["issues"], [])
        self.assertIn(text, self.call("read", "--manifest", row["manifest"]))
        self.call("verify", "--manifest", row["manifest"], "--compare-source")

    def test_snapshot_evidence(self):
        other = msg("user", "仅在快照")
        other["content"].append(
            dict(type="input_image", image_url="data:image/png;base64,YWJj")
        )
        for _ in range(2):
            self.append("compacted", dict(replacement_history=[self.rows[0], other]))
        row = self.write(self.plan())
        self.assertEqual(row["observations"]["snapshot_only_content"], 1)
        self.assertEqual(row["counts"]["context"], 1)
        self.assertEqual(row["attachments"], 3)
        manifest = row["manifest"]
        self.call("verify", "--manifest", manifest, "--compare-source")
        self.path.unlink()
        self.assertNotIn("仅在快照", self.call("read", "--manifest", manifest))
        text = self.call("read", "--manifest", manifest, "--include-context")
        self.assertEqual(text.count("仅在快照"), 1)
        self.assertIn("原始时间未知", text)
        self.assertEqual(text.count("原话"), 1)

    def test_bad_snapshot(self):
        self.append(
            "compacted",
            dict(
                replacement_history=[
                    msg("user", "说明")
                    | dict(
                        content=[
                            dict(
                                type="input_image", image_url="https://example.invalid"
                            )
                        ]
                    )
                ]
            ),
        )
        row = self.write(self.plan(2), 2)
        self.assertIn("unsupported_snapshot_block", str(row["issues"]))

    def test_guardian(self):
        header = json.loads(self.path.read_text().splitlines()[0])
        header["payload"]["thread_source"] = "guardian_review"
        self.path.write_text(json.dumps(header) + "\n")
        self.append("event_msg", dict(type="thread_settings_applied"))
        self.append(
            "response_item", dict(type="compaction", encrypted_content="fixture")
        )
        report = self.call("plan", "--harness", "codex", "--all")
        self.assertEqual(report["totals"], {"excluded": 1})
        self.assertNotIn("plan", report)
        self.append("response_item", msg("user", "自动审查输入"))
        self.append("response_item", msg("assistant", "deny"))
        report = self.call("plan", "--harness", "codex", "--session", SID)
        self.assertEqual(report["sessions"][0]["excluded"], "guardian_review")
        self.assertNotIn("plan", report)
        other = str(uuid.uuid4())
        regular = self.path.with_name("rollout-" + other + ".jsonl")
        header["payload"].update(id=other, thread_source="user")
        regular.write_text(
            json.dumps(header)
            + "\n"
            + json.dumps(
                dict(
                    type="response_item",
                    payload=msg("user", "Guardian review guardian_review"),
                )
            )
            + "\n"
        )
        scan = self.call("scan", "--harness", "codex")
        self.assertEqual((scan["count"], scan["excluded_guardian"]), (1, 1))
        mixed = self.call("plan", "--harness", "codex", "--all")
        self.assertEqual([r["session"] for r in mixed["sessions"]], [other])
        self.assertEqual(self.write(mixed["plan"])["session"], other)
        self.assertFalse((self.root / "sessions" / "codex" / SID).exists())

    def test_guardian_stale_plan(self):
        plan = self.plan()
        rows = self.path.read_text().splitlines(True)
        head = json.loads(rows[0])
        head["payload"]["thread_source"] = "guardian_review"
        self.path.write_text(json.dumps(head) + "\n" + "".join(rows[1:]))
        self.assertEqual(self.write(plan, 2)["error"], "stale_plan")
        self.assertFalse((self.root / "sessions").exists())

    def test_interrupt(self):
        self.append(
            "response_item",
            dict(type="function_call", name="test", arguments="{}", call_id="new"),
        )
        self.plan()
        self.append("event_msg", dict(type="turn_aborted", reason="cancelled"))
        row = self.write(self.plan())
        self.assertEqual(row["observations"]["interrupted_tool"], 1)
        self.assertIn(
            "cancelled",
            self.call("read", "--manifest", row["manifest"], "--include-tools"),
        )

    def test_missing_output_retry(self):
        self.append(
            "response_item",
            dict(type="function_call", name="wait", arguments="{}", call_id="later"),
        )
        plan = self.plan()
        first = self.write(plan)
        self.assertEqual(first["issues"], [])
        self.assertEqual(first["observations"]["source_missing_tool_output"], 1)
        self.assertIn(
            "later",
            self.call(
                "read",
                "--manifest",
                first["manifest"],
                "--include-tools",
                "--location",
                "10",
            ),
        )
        self.assertEqual(self.plan(), plan)
        self.assertEqual(self.write(plan)["added_bytes"], 0)
        self.call("verify", "--manifest", first["manifest"], "--compare-source")
        self.append(
            "response_item",
            dict(type="function_call_output", call_id="later", output="done"),
        )
        self.assertEqual(self.write(plan, 2)["error"], "stale_plan")
        second = self.write(self.plan())
        self.assertNotIn("source_missing_tool_output", second["observations"])
        self.assertEqual(first["manifest"], second["manifest"])
        self.assertNotEqual(first["snapshot"], second["snapshot"])
        self.assertGreater(second["reclaimed_bytes"], 0)
        self.call("verify", "--manifest", first["manifest"])
        self.call("verify", "--manifest", second["manifest"], "--compare-source")

    def test_invalid_pair_is_not_missing_output(self):
        request = dict(
            type="function_call", name="wait", arguments="{}", call_id="later"
        )
        output = dict(type="function_call_output", call_id="later", output="done")
        for records in [
            [output],
            [request, request],
            [request, output, output],
            [request, dict(type="function_call_output", call_id="later")],
        ]:
            self.fixture()
            for record in records:
                self.append("response_item", record)
            row = self.write(self.plan(2), 2)
            self.assertIn("unpaired_tool", str(row["issues"]))
            self.assertNotIn("source_missing_tool_output", str(row["issues"]))

    def test_named_output(self):
        result = dict(
            type="function_call_output",
            name="browser_tabs",
            namespace="agent",
            id="event",
            output="available",
        )
        self.append("response_item", result)
        self.append(
            "event_msg", dict(type="thread_goal_updated", goal={"text": "目标"})
        )
        row = self.write(self.plan())
        rendered = self.call("read", "--manifest", row["manifest"], "--include-tools")
        self.assertIn("available", rendered)
        self.assertIn("目标", rendered)
        self.append("response_item", result | dict(name="other"))
        self.plan(2)

    def test_generated_deliveries(self):
        image = b"\x89PNG\r\n\x1a\nexample"
        result = base64.b64encode(image).decode()
        item = dict(
            type="Extension",
            kind="image_gen.generation",
            status="completed",
            result=result,
            revisedPrompt="保留提示词",
        )
        self.append("event_msg", dict(type="item_completed", item=item))
        self.append("response_item", dict(type="image_generation_call", result=result))
        self.append(
            "event_msg",
            dict(type="item_completed", item=dict(item, status="failed", result=None)),
        )
        row = self.write(self.plan())
        m = Path(row["manifest"])
        self.call("verify", "--manifest", m, "--compare-source")
        self.assertEqual(row["attachments"], 4)
        files = m.parent / "files"
        self.assertEqual((files / "003.png").read_bytes(), image)
        self.assertEqual((files / "003.png").resolve(), (files / "004.png").resolve())
        text = self.call("read", "--manifest", m, "--include-tools")
        self.assertNotIn(result, text)
        self.assertIn("保留提示词", text)
        self.assertIn("助手生成", text)
        self.assertIn('"path":"' + self.home_path(files / "003.png") + '"', text)
        self.assertIn("failed", text)
        self.append(
            "event_msg", dict(type="item_completed", item=dict(item, result=None))
        )
        self.assertIn(
            "check_generated_file", str(self.write(self.plan(2), 2)["issues"])
        )
        self.append(
            "event_msg", dict(type="item_completed", item=dict(item, result="!"))
        )
        self.assertIn("invalid_base64", str(self.write(self.plan(2), 2)["issues"]))

    def test_item_only(self):
        for text in ["更正", "单独提问"]:
            self.append(
                "event_msg",
                dict(
                    type="item_completed",
                    item=dict(
                        type="AgentMessage", content=[dict(type="Text", text=text)]
                    ),
                ),
            )
        self.append("response_item", msg("user", "回应"))
        row = self.write(self.plan())
        self.assertEqual(row["observations"]["event_only_message"], 1)
        self.assertEqual(row["issues"], [])
        self.call("verify", "--manifest", row["manifest"], "--compare-source")
        out = self.call("read", "--manifest", row["manifest"])
        self.assertEqual(out.count("更正"), 1)
        self.assertEqual(out.count("单独提问"), 1)
        self.assertLess(out.index("单独提问"), out.index("回应"))

    def test_incomplete_agent_message(self):
        for block in [dict(type="Text", text=" "), dict(type="unknown", text="问")]:
            self.append(
                "event_msg",
                dict(
                    type="item_completed",
                    item=dict(type="AgentMessage", content=[block]),
                ),
            )
        row = self.write(self.plan(2), 2)
        self.assertEqual(row["issues"][0]["issue"], "check_mirror_blocks")
        self.assertEqual(row["issues"][0]["occurrences"], 2)
        self.assertNotIn("event_only_message", row["observations"])

    def test_local_image(self):
        self.append("response_item", msg("user", "说明", True))
        self.append("response_item", msg("developer", "额外指令"))
        item = dict(
            type="UserMessage",
            content=[
                dict(type="text", text="说明"),
                dict(type="local_image", path="/missing"),
            ],
        )
        self.append("event_msg", dict(type="item_completed", item=item))
        self.assertEqual(self.write(self.plan())["attachments"], 3)
        self.append("event_msg", dict(type="item_completed", item=item))
        self.plan(2)

    def test_audio(self):
        self.append(
            "response_item",
            dict(type="function_call", arguments="{}", name="test", call_id="x"),
        )
        self.append(
            "response_item",
            dict(
                type="function_call_output",
                call_id="x",
                output=[
                    dict(type="input_audio", audio_url="data:audio/wav;base64," + B64)
                ],
            ),
        )
        out = self.call(
            "read", "--manifest", self.write(self.plan())["manifest"], "--include-tools"
        )
        self.assertNotIn(B64, out)
        self.assertIn("audio/wav", out)


class DshTest(Fixture):
    def setUp(self):
        super().setUp()
        self.host = "dsh"
        self.base = self.home / ".dsh"
        self.env["DSH_HOME"] = str(self.base)
        stub = self.home / "dsh"
        stub.write_text("#!/bin/sh\necho 0.2.2-rc.5\n")
        stub.chmod(0o700)
        self.folder = self.base / "sessions" / "project" / SID
        self.folder.mkdir(parents=True)
        self.events = []

    def add(self, kind, **data):
        self.events.append(
            dict(type=kind, seq=len(self.events), time=1700000000000, data=data)
        )

    def save(self, version=4, compressed=True):
        header = dict(
            type="session",
            id=SID,
            version=version,
            createdAt=1700000000000,
            delegationDepth=0,
        )
        raw = "".join(json.dumps(r) + "\n" for r in [header, *self.events]).encode()
        name = "session" + (f".v{version}" if version else "") + ".jsonl"
        if compressed:
            raw = subprocess.check_output(["zstd", "-qc"], input=raw)
            name += ".zstd"
        path = self.folder / name
        path.write_bytes(raw)
        return path

    def say(self, text):
        self.add(
            "user/message",
            role="user",
            source={"kind": "user"},
            content=[dict(type="text", text=text)],
        )

    def test_migration_and_tools(self):
        self.say("旧副本")
        self.save(0)
        self.events = []
        self.say("当前问题")
        self.add(
            "user/message",
            role="user",
            source={"kind": "runtime-context"},
            content=[dict(type="text", text="环境注入")],
        )
        self.add(
            "assistant/message",
            turn=1,
            step=0,
            message=dict(
                role="assistant",
                content=[
                    dict(type="reasoning", text="隐藏"),
                    dict(type="tool-call", id="x"),
                ],
            ),
        )
        self.add("tool/call", callId="x", name="read", arguments="{}")

        def result(text):
            self.add(
                "tool/result",
                message=dict(
                    role="tool",
                    id="m",
                    source=dict(callId="x"),
                    toolCallId="x",
                    content=[dict(type="text", text=text)],
                ),
            )

        result("完整输出")
        self.add("compaction/prune", shadowedSeqs=[4])
        result("缩短版")
        self.add(
            "assistant/message",
            turn=1,
            step=1,
            message=dict(role="assistant", content=[dict(type="text", text="已完成")]),
        )
        self.save()
        scan = self.call("scan", "--harness", "dsh")
        self.assertEqual((scan["count"], scan["source_files"]), (1, 2))
        plan = self.plan()
        row = self.write(plan)
        self.assertEqual(self.write(plan)["added_bytes"], 0)
        self.assertEqual(row["observations"]["pruned_tool_copy"], 1)
        self.assertEqual(row["source_version"], 4)
        self.call("verify", "--manifest", row["manifest"], "--compare-source")
        out = self.call("read", "--manifest", row["manifest"], "--include-tools")
        for value in ["当前问题", "完整输出", "已完成"]:
            self.assertIn(value, out)
        for value in ["旧副本", "环境注入", "隐藏"]:
            self.assertNotIn(value, out)

    def test_legacy_tool_result(self):
        self.say("原话")
        self.add(
            "assistant/message",
            turn=1,
            step=0,
            message=dict(role="assistant", content=[dict(type="tool-call", id="x")]),
        )
        self.add("tool/call", callId="x", name="test", arguments="{}")
        self.add(
            "tool/result",
            message=dict(
                role="user",
                source=dict(callId="x"),
                content=[
                    dict(
                        type="tool-result",
                        toolCallId="x",
                        content=[dict(type="text", text="工具内容")],
                    )
                ],
            ),
        )
        self.save(0)
        row = self.write(self.plan())
        self.assertEqual(row["counts"], {"dialogue": 1, "tools": 2})
        self.assertNotIn("工具内容", self.call("read", "--manifest", row["manifest"]))
        self.assertIn(
            "工具内容",
            self.call("read", "--manifest", row["manifest"], "--include-tools"),
        )

    def test_generation_changes(self):
        self.say("消息")
        self.save(3, False)
        plan = self.plan()
        self.save(4)
        self.assertEqual(self.write(plan, 2)["error"], "stale_plan")
        self.save(5)
        r = self.call("plan", "--harness", "dsh", "--all", code=2)
        self.assertEqual(r["sessions"][0]["error"], "unsupported_dsh_version")
        self.assertNotIn("plan", r)

    def test_dsh_upload(self):
        import hashlib

        h = hashlib.sha256(IMAGE).hexdigest()
        image = self.base / "attachments" / "v1" / "objects" / h[:2] / h
        image.parent.mkdir(parents=True)
        image.write_bytes(IMAGE)
        self.add(
            "user/message",
            role="user",
            source={"kind": "user"},
            content=[
                dict(
                    type="image",
                    attachment=dict(
                        attachmentId="sha256:" + h,
                        bytes=len(IMAGE),
                        mediaType="image/png",
                    ),
                )
            ],
        )
        self.save()
        row = self.write(self.plan())
        self.assertEqual(row["attachments"], 1)
        image.write_bytes(b"changed")
        self.plan(2)
        self.call("verify", "--manifest", row["manifest"])

    def test_unknown_and_empty(self):
        self.add("permission/preset", preset="default")
        self.save()
        r = self.call("plan", "--harness", "dsh", "--all")
        self.assertEqual(r["excluded_empty"], 1)
        self.assertNotIn("plan", r)
        self.add("unknown/event", value="unexpected")
        self.save()
        self.assertIn("unknown_dsh_event", str(self.write(self.plan(2), 2)["issues"]))
