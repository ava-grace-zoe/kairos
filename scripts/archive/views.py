"""从已核验的清单重建浏览目录，不依赖原项目。"""

import os
from pathlib import Path

import current
import store
from store import local, private, require


def projects(root, meta):
    for cwd in [meta.get("cwd"), *meta.get("workspaces", [])]:
        if not isinstance(cwd, str) or not cwd.startswith("/") or "\0" in cwd:
            continue
        parts = Path(cwd).parts[1:]
        if ".." not in parts:
            yield root.joinpath("projects", *parts, meta["harness"], meta["session"])


def link(path, target, create=True):
    local(path.parent)
    relative = os.path.relpath(local(target), path.parent)
    if create:
        private(path.parent)
        try:
            path.symlink_to(relative)
            return
        except FileExistsError:
            pass
    require(path.is_symlink() and os.readlink(path) == relative, "view_conflict")


def canonical(path):
    """接受固定入口和旧版项目链接，逐层核对目标，不跟随任意链接。"""
    p = path.expanduser().absolute()
    require(p.name == "manifest.json" and len(p.parents) >= 5, "invalid_manifest")
    snapshot, sid, host = p.parents[:3]
    require(
        store.SAFE.fullmatch(sid.name) and store.SAFE.fullmatch(host.name),
        "unsafe_path",
    )
    if host.parent.name == "sessions" and sid.resolve() == sid:
        if snapshot.name == "current":
            folder = current.target(sid)
            require(folder, "missing_snapshot")
            return folder / p.name
        return local(p)
    require(
        snapshot.is_symlink()
        and (snapshot.name == "current" or store.HEX.fullmatch(snapshot.name)),
        "unsafe_path",
    )
    for base in host.parents:
        if base.name != "projects":
            continue
        root = base.parent
        target = root / "sessions" / host.name / sid.name / snapshot.name
        if os.readlink(snapshot) != os.path.relpath(target, sid):
            continue
        local(sid)
        manifest = canonical(target / p.name)
        _, meta, _ = store.open_archive(manifest, [])
        require(sid in projects(root, meta), "wrong_project")
        return manifest
    raise store.Gap("unsafe_path")


def materialize(root, chain, recheck=lambda: None):
    """先准备文件和项目入口，再用同一个 current 切换所有视图。"""
    meta = chain[-1]
    owner = local(root / "sessions" / meta["harness"] / meta["session"])
    folder = local(owner / store.digest(store.encode(meta)))
    require(folder.is_dir(), "missing_snapshot")
    refs = []
    migrated = 0
    for part in chain:
        for ref in part["attachments"]:
            asset = store.blob(root, ref["sha256"])
            if not asset.suffix:
                data = store.readfile(asset)
                require(store.digest(data) == asset.name, "corrupt_attachment")
                new = asset.with_suffix(store.extension(data))
                try:
                    os.link(asset, new)
                except FileExistsError:
                    require(local(new).samefile(asset), "asset_conflict")
                asset.unlink()
                asset = new
                migrated += 1
            refs.append(asset)
    for i, asset in enumerate(refs, 1):
        link(folder / "files" / f"{i:03}{asset.suffix}", asset)
    paths = []
    linked = []
    try:
        for project in projects(root, meta):
            private(project)
            entry = project / "current"
            relative = os.path.relpath(owner / "current", project)
            if not os.path.lexists(entry):
                entry.symlink_to(relative)
                linked.append(entry)
            require(
                entry.is_symlink() and os.readlink(entry) == relative, "view_conflict"
            )
            paths.append(str(entry / "manifest.json"))
        current.switch(folder, recheck)
    except Exception:
        for entry in linked:
            entry.unlink(missing_ok=True)
        raise
    return dict(project_manifests=paths, file_links=len(refs), migrated_assets=migrated)


def retire_links(root, owner, previous, meta):
    """只移除本工具生成的旧项目链接，不接管同名文件。"""
    active = set(projects(root, meta))
    for folder, old in previous.items():
        for project in projects(root, old):
            local(project)
            for key in [folder.name] + ([] if project in active else ["current"]):
                path = project / key
                if path.is_symlink() and os.readlink(path) == os.path.relpath(
                    owner / key, project
                ):
                    path.unlink()


def rebuild(root):
    require(local(root / "sessions").is_dir(), "missing_sessions")
    records, parents = current.inventory(root)
    tips = records.keys() - set(parents.values())
    migrated = files = links = 0
    for owner in sorted({p.parent for p in records}):
        head = current.target(owner)
        if not head:
            candidates = [p for p in tips if p.parent == owner]
            if not candidates:
                continue
            require(len(candidates) == 1, "ambiguous_current")
            head = candidates[0]
        _, chain, _ = store.resolve(head / "manifest.json")
        result = materialize(root, chain)
        retire_links(
            root, owner, {p: records[p] for p in current.parts(owner)}, chain[-1]
        )
        migrated += result["migrated_assets"]
        files += result["file_links"]
        links += len(result["project_manifests"])
    return dict(
        exit_code=0,
        snapshots=len(records),
        migrated_assets=migrated,
        file_links=files,
        project_links=links,
    )
