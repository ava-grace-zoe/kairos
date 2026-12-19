"""内容寻址存储。清单只允许引用本档案目录内的固定文件。"""

from collections import Counter
from contextlib import contextmanager
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from model import Gap, digest, encode

HEX = re.compile("[a-f0-9]{64}")
SAFE = re.compile("[a-zA-Z0-9_-]{1,160}")
STREAMS = ("dialogue", "tools", "unknown", "context")


def require(ok, reason):
    if not ok:
        raise Gap(reason)


def local(path):
    p = path.expanduser().absolute()
    require(p.resolve() == p, "unsafe_path")
    return p


def private(path):
    local(path).mkdir(parents=True, mode=0o700, exist_ok=True)


def readfile(path):
    require(local(path).is_file(), "missing_file")
    return path.read_bytes()


def publish(path, data):
    private(path.parent)
    with tempfile.NamedTemporaryFile(dir=path.parent) as tmp:
        tmp.write(data)
        tmp.flush()
        os.fsync(tmp.fileno())
        try:
            os.link(tmp.name, path)
        except FileExistsError:
            pass
    require(readfile(path) == data, "content_conflict")


SIGNATURES = {
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".gif": (b"GIF87a", b"GIF89a"),
    ".pdf": (b"%PDF-",),
    ".zip": (b"PK\x03\x04", b"PK\x05\x06"),
    ".tiff": (b"II*\x00", b"MM\x00*"),
}
RIFF = {b"WEBP": ".webp", b"WAVE": ".wav"}
SUFFIXES = (*SIGNATURES, *RIFF.values(), ".bin")


def extension(data):
    for suffix, magic in SIGNATURES.items():
        if data.startswith(magic):
            return suffix
    if data.startswith(b"RIFF"):
        return RIFF.get(data[8:12], ".bin")
    return ".bin"


def blob(root, key, data=None):
    require(HEX.fullmatch(key), "unsafe_asset")
    base = root / "assets" / "sha256" / key[:2] / key
    if data is not None:
        return base if os.path.lexists(base) else base.with_suffix(extension(data))
    for suffix in ("", *SUFFIXES):
        path = base.with_suffix(suffix)
        if os.path.lexists(path):
            return local(path)
    return base


@contextmanager
def reader(path):
    proc = None
    if path.suffix in (".zst", ".zstd"):
        proc = subprocess.Popen(
            ["zstd", "-qdc", "--", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        f = proc.stdout
    else:
        f = path.open("rb")
    try:
        with f:
            yield f
            if proc and not f.peek(1) and proc.wait():
                raise Gap("invalid_zstd")
    finally:
        if proc:
            proc.wait()


def pack(a):
    streams = {}
    info = {}
    for k, rows in a.streams.items():
        raw = b"".join(encode(row) + b"\n" for row in rows)
        data = subprocess.run(
            ["zstd", "-q", "-3", "-c"], input=raw, capture_output=True, check=True
        ).stdout
        streams[k] = data
        info[k] = dict(
            sha256=digest(data), plain=digest(raw), count=len(rows), size=len(data)
        )
    a.meta["streams"] = info
    return streams


def unpack(path, spec):
    data = readfile(path)
    require(
        len(data) == spec["size"] and digest(data) == spec["sha256"], "corrupt_stream"
    )
    result = subprocess.run(["zstd", "-qdc"], input=data, capture_output=True)
    require(
        not result.returncode and digest(result.stdout) == spec["plain"],
        "invalid_stream",
    )
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    require(len(rows) == spec["count"], "wrong_count")
    return rows


def check(root, folder, meta, only=None):
    rows = []
    for name, spec in meta["streams"].items():
        require(name in STREAMS, "unknown_stream")
        if only is None or name in only:
            rows += unpack(folder / (name + ".jsonl.zst"), spec)
    rows.sort(key=lambda r: r["seq"])
    if only is None:
        require(
            [r["seq"] for r in rows] == list(range(1, len(rows) + 1)),
            "invalid_sequence",
        )
        require(all(isinstance(r["location"], int) for r in rows), "missing_location")
        used = [
            dict((k, v) for k, v in b.items() if k != "type")
            for r in rows
            if "blocks" in r
            for b in r["blocks"]
            if b.get("type") == "attachment"
        ]
        require(used == meta["attachments"], "reference_mismatch")
        for ref in meta["attachments"]:
            key = ref["sha256"]
            asset = blob(root, key)
            data = readfile(asset)
            require(
                not asset.suffix or asset.suffix == extension(data),
                "wrong_asset_extension",
            )
            require(
                len(data) == ref["bytes"] and digest(data) == key, "corrupt_attachment"
            )
    return rows


def open_archive(path, only=None):
    p = local(path)
    require(p.name == "manifest.json" and len(p.parents) >= 5, "invalid_manifest")
    folder = p.parent
    raw = readfile(p)
    require(digest(raw) == folder.name, "corrupt_manifest")
    m = json.loads(raw)
    require(
        m["format"] == 1
        and m["harness"] in ("codex", "agy", "dsh", "antigravity")
        and SAFE.fullmatch(m["session"]),
        "invalid_manifest",
    )
    require(
        folder.parent.name == m["session"]
        and folder.parents[1].name == m["harness"]
        and folder.parents[2].name == "sessions",
        "wrong_location",
    )
    root = folder.parents[3]
    return root, m, check(root, folder, m, only)


def commit(root, a, streams, recheck):
    raw = encode(a.meta)
    dest = root / "sessions" / a.meta["harness"] / a.meta["session"] / digest(raw)
    path = dest / "manifest.json"
    if dest.exists():
        open_archive(path)
        recheck()
        return path, 0
    private(dest.parent)
    need = len(raw) + sum(map(len, streams.values()))
    new = {k: v for k, v in a.assets.items() if not blob(root, k, v).exists()}
    need += sum(map(len, new.values()))
    if shutil.disk_usage(root).free < need:
        raise OSError("space")
    with tempfile.TemporaryDirectory(dir=dest.parent) as stage:
        tmp = Path(stage)
        for k, data in a.assets.items():
            publish(blob(root, k, data), data)
        for k, data in streams.items():
            publish(tmp / (k + ".jsonl.zst"), data)
        publish(tmp / "manifest.json", raw)
        check(root, tmp, a.meta)
        recheck()
        try:
            tmp.rename(dest)
        except OSError:
            if not dest.exists():
                raise
            need = 0
    open_archive(path)
    return path, need


def attachment_paths(root, chain, folder):
    """按完整清单定位，过滤行或略过压缩上下文不会改变编号。"""
    offset = 0
    if chain[0].get("history_ref") and any(m["attachments"] for m in chain):
        # 只读当前会话时，父清单只用于计算编号。缺失时仍可直接打开内容文件。
        try:
            _, full, _ = resolve(folder / "manifest.json", [])
            offset = sum(len(m["attachments"]) for m in full[: -len(chain)])
        except (OSError, ValueError, KeyError, TypeError):
            offset = None
    paths = {}
    for i, ref in enumerate((r for m in chain for r in m["attachments"]), 1):
        asset = blob(root, ref["sha256"])
        path = asset
        if offset is not None:
            link = folder / "files" / f"{offset+i:03}{asset.suffix}"
            if (
                link.parent.resolve() == link.parent
                and link.is_symlink()
                and os.readlink(link) == os.path.relpath(asset, link.parent)
            ):
                path = link
        paths.setdefault(encode(ref), []).append(path)
    return paths


def display_path(path):
    home = Path.home()
    if path.is_absolute() and path.is_relative_to(home):
        return "~/" + str(path.relative_to(home))
    return str(path)


def size_label(size):
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024


def render(rows, paths):
    used = Counter()
    generated = {}
    for r in rows:
        stamp = f"[{r['location']} {r['time'] or '-'}]"
        if "role" in r:
            if r.get("source") == "replacement_history":
                stamp += " [压缩快照，原始时间未知]"
            if r.get("source") == "environment_context":
                stamp += " [宿主环境上下文]"
            if r.get("source") == "instruction_context":
                stamp += " [技能或项目指令]"
            if r.get("source") == "item_completed":
                stamp += " [界面完成事件]"
            yield stamp + " " + r["role"] + "\n"
            for b in r["blocks"]:
                if b["type"] == "text":
                    yield b["text"]
                    continue
                key = encode({k: v for k, v in b.items() if k != "type"})
                path = paths[key][used[key]]
                used[key] += 1
                source = {"user": "用户上传", "assistant": "助手交付"}.get(
                    b["role"], "附件"
                )
                if b.get("evidence") == "explicit_copy":
                    source = "手动补件"
                elif b.get("evidence") == "inline_tool_image":
                    source = f"正文嵌图 {b['name']}，工具返回位置 {b['tool_location']}"
                elif r.get("phase") == "generated":
                    source = "助手生成"
                    generated[(r["location"], b["sha256"])] = path
                if path.is_absolute() and not path.is_file():
                    yield f"\n[附件缺失 {b['sha256']} · {source}]\n"
                    continue
                yield f"\n[附件 {display_path(path)} · {size_label(b['bytes'])} · {source}]\n"
        elif "action" in r:
            record = r.get("record")
            if (
                isinstance(record, dict)
                and isinstance(record.get("result"), dict)
                and isinstance(record["result"].get("sha256"), str)
            ):
                result = record["result"]
                path = generated.get((r["location"], result.get("sha256")))
                if path and (not path.is_absolute() or path.is_file()):
                    r = dict(
                        r,
                        record=dict(
                            record, result=dict(result, path=display_path(path))
                        ),
                    )
            yield stamp + " " + encode(r).decode()
        yield "\n\n"


def export(root, chain, rows, dest):
    refs = [r for m in chain for r in m["attachments"]]
    local(dest)
    require(
        not dest.exists() or (dest.is_dir() and not any(dest.iterdir())),
        "nonempty_export",
    )
    private(dest.parent)
    with tempfile.TemporaryDirectory(dir=dest.parent) as stage:
        tmp = Path(stage)
        paths = {}
        exported = []
        for ref in refs:
            key = ref["sha256"]
            data = readfile(blob(root, key))
            require(digest(data) == key, "corrupt_attachment")
            name = key + extension(data)
            publish(tmp / name, data)
            paths.setdefault(encode(ref), []).append(Path(name))
            exported.append(dict(ref, path=name))
        publish(tmp / "conversation.txt", "".join(render(rows, paths)).encode())
        publish(tmp / "attachments.json", encode(exported))
        tmp.rename(dest)


def resolve(path, only=None, current_only=False):
    """只沿档案内部的固定快照读取，绝不回退到宿主文件。"""
    root, m, rows = open_archive(path, only)
    sid = m["session"]
    chain = [m]
    groups = [rows]
    seen = {path.parent.name}
    while "history_ref" in m:
        ref = m["history_ref"]
        key = ref["snapshot"]
        owner = ref["session"]
        require(
            m["harness"] == "codex"
            and HEX.fullmatch(key)
            and SAFE.fullmatch(owner)
            and key not in seen,
            "invalid_history_ref",
        )
        if current_only and owner != sid:
            break
        seen.add(key)
        target = root / "sessions" / "codex" / owner / key / "manifest.json"
        require(target.is_file(), "missing_archived_history")
        _, parent, rows = open_archive(target, only)
        require(
            parent["end_ordinal"] == ref["end_ordinal"] == m["start_ordinal"]
            and parent["end_byte"] == ref["end_byte"],
            "history_boundary_mismatch",
        )
        if m["start_byte"]:
            require(
                parent["segment"] == m["segment"]
                and m["start_byte"] == ref["end_byte"],
                "history_segment_mismatch",
            )
        groups.append(rows)
        chain.append(parent)
        m = parent
    if not current_only:
        require(not m.get("start_ordinal"), "missing_archived_history")
    return root, chain[::-1], [r for group in reversed(groups) for r in group]


def archived_prefix(root, segment, end_byte, end_ordinal):
    """源段已移走时，只允许复用唯一命中两个截止位置的已校验快照。"""
    matches = []
    for path in (root / "sessions" / "codex").glob("*/*/manifest.json"):
        if not HEX.fullmatch(path.parent.name):
            continue
        m = json.loads(readfile(path))
        if (m.get("segment"), m.get("end_byte"), m.get("end_ordinal")) == (
            segment,
            end_byte,
            end_ordinal,
        ):
            matches.append(path)
    require(matches, "missing_history_segment")
    require(len(matches) == 1, "ambiguous_archived_history")
    _, chain, _ = resolve(matches[0])
    return chain
