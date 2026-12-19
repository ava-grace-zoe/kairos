"""管理单一会话入口及内部记录段的生命周期。"""

import fcntl
import os
import re
import tempfile
from contextlib import contextmanager
from pathlib import Path

import store
from store import local, require


@contextmanager
def locked(root, *, exclusive):
    # 直接锁定目录，读取离线档案无需创建锁文件。
    fd = os.open(local(root), os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield
    finally:
        os.close(fd)


def target(folder):
    """只允许 current 指向同一会话内以清单指纹命名的真实目录。"""
    link = local(folder) / "current"
    if not os.path.lexists(link):
        return None
    require(link.is_symlink(), "view_conflict")
    key = os.readlink(link)
    require(store.HEX.fullmatch(key), "unsafe_path")
    dest = local(folder / key)
    require(dest.is_dir(), "missing_snapshot")
    return dest


def switch(folder, recheck):
    link = folder.parent / "current"
    prior = target(folder.parent)
    if prior == folder:
        recheck()
        return
    with tempfile.TemporaryDirectory(dir=folder.parent) as stage:
        tmp = Path(stage) / "current"
        tmp.symlink_to(folder.name)
        recheck()
        os.replace(tmp, link)


def parts(folder):
    if local(folder).is_dir():
        for path in folder.iterdir():
            if store.HEX.fullmatch(path.name):
                yield local(path)


def snapshots(root):
    # 遍历失败不能当作“没有依赖”，因此不用可能跳过权限错误的通配扫描。
    for host in local(root / "sessions").iterdir():
        if local(host).is_dir():
            for owner in host.iterdir():
                yield from parts(owner)


def previous(owner, chain, level):
    """检查已有入口，避免用提取不全或截短的来源覆盖原档。"""
    records = {p: store.open_archive(p / "manifest.json", [])[1] for p in parts(owner)}
    head = target(owner)
    if not records or head == owner / store.digest(store.encode(chain[-1])):
        return records
    require(level < 2, "incomplete_update")
    # 旧版没有 current，按同一会话各段的累计终点检查。
    old = [records[head]] if head else records.values()
    require(
        max(m.get("end_ordinal", 0) for m in old) <= chain[-1].get("end_ordinal", 0),
        "shorter_history",
    )
    if head:
        _, old, _ = store.resolve(head / "manifest.json", [])
    assets = {a["sha256"] for m in chain for a in m["attachments"]}
    require(
        all(a["sha256"] in assets for m in old for a in m["attachments"]),
        "missing_previous_attachment",
    )
    return records


def inventory(root):
    """只读清单构建引用图，避免每处理一个会话就扫描或解压整个库。"""
    records = {}
    parents = {}
    for path in snapshots(root):
        _, meta, _ = store.open_archive(path / "manifest.json", [])
        records[path] = meta
        ref = meta.get("history_ref")
        if ref:
            require(
                store.SAFE.fullmatch(ref["session"])
                and store.HEX.fullmatch(ref["snapshot"]),
                "invalid_history_ref",
            )
            parents[path] = path.parents[1] / ref["session"] / ref["snapshot"]
    require(set(parents.values()) <= records.keys(), "missing_archived_history")
    return records, parents


def remove_part(path, meta):
    # 不递归删除未知内容，文件夹中有手工文件时保留并报告。
    names = {"manifest.json", *(k + ".jsonl.zst" for k in meta["streams"])}
    files = local(path / "files")
    require(
        {p.name for p in path.iterdir()} <= names | {"files"}, "unexpected_archive_file"
    )
    links = list(files.iterdir()) if files.exists() else []
    require(
        all(p.is_symlink() and re.fullmatch(r"\d+\.\w+", p.name) for p in links),
        "unexpected_archive_file",
    )
    require(
        all(local(path / name).is_file() for name in names), "unexpected_archive_file"
    )
    size = sum((path / name).stat().st_size for name in names)
    # 先移出可寻址的记录集合，中断时不会留下半份可见快照。
    with tempfile.TemporaryDirectory(dir=path.parent) as stage:
        path.rename(Path(stage) / "retired")
    return size


def collect(root, updated):
    """只回收已切换会话中的旧段及它们已失去最后引用的旧前缀。"""
    if not updated:
        return {}
    records, parents = inventory(root)
    selected = {p for p in records if p.parent in updated}
    # 跨会话释放依赖时，旧库没有当前入口的父会话不做推断。
    for p in list(selected):
        while p in parents and parents[p] not in selected:
            p = parents[p]
            if not target(p.parent):
                break
            selected.add(p)
    keep = records.keys() - selected
    for owner in {p.parent for p in selected}:
        head = target(owner)
        require(head in records, "missing_snapshot")
        keep.add(head)
    for p in list(keep):
        while p in parents and parents[p] not in keep:
            p = parents[p]
            keep.add(p)
    pending = selected - keep
    freed = {}
    while pending:
        # 先删引用方，再删它的依赖，半途失败仍能读剩余归档。
        leaves = pending - {parents[p] for p in pending if p in parents}
        require(leaves, "invalid_history_ref")
        for p in leaves:
            owner = p.parent
            freed[owner] = freed.get(owner, 0) + remove_part(p, records[p])
        pending -= leaves
    return freed
