"""从已核验的清单重建浏览目录，不依赖原项目。"""

import os
from pathlib import Path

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
    """只接受本库内按项目生成的快照链接。"""
    p = path.expanduser().absolute()
    if not p.parent.is_symlink():
        return local(p)
    require(p.name == "manifest.json" and len(p.parents) >= 5, "unsafe_path")
    snapshot, sid, host = p.parents[:3]
    require(
        store.HEX.fullmatch(snapshot.name)
        and store.SAFE.fullmatch(sid.name)
        and store.SAFE.fullmatch(host.name),
        "unsafe_path",
    )
    for base in host.parents:
        if base.name != "projects":
            continue
        root = base.parent
        target = root / "sessions" / host.name / sid.name / snapshot.name
        if os.readlink(snapshot) != os.path.relpath(target, sid):
            continue
        link(snapshot, target, False)
        manifest = target / p.name
        _, meta, _ = store.open_archive(manifest, [])
        require(sid in projects(root, meta), "wrong_project")
        return manifest
    raise store.Gap("unsafe_path")


def materialize(root, chain):
    refs = []
    migrated = 0
    for meta in chain:
        key = store.digest(store.encode(meta))
        folder = root / "sessions" / meta["harness"] / meta["session"] / key
        require(local(folder).is_dir(), "missing_snapshot")
        for ref in meta["attachments"]:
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
        for project in projects(root, meta):
            link(project / key, folder)
            paths.append(str(project / key / "manifest.json"))
    return dict(project_manifests=paths, file_links=len(refs), migrated_assets=migrated)


def rebuild(root):
    sessions = local(root / "sessions")
    require(sessions.is_dir(), "missing_sessions")
    paths = sorted(sessions.glob("*/*/*/manifest.json"))
    migrated = files = links = 0
    for path in paths:
        _, chain, _ = store.resolve(path)
        result = materialize(root, chain)
        migrated += result["migrated_assets"]
        files += result["file_links"]
        links += len(result["project_manifests"])
    return dict(
        exit_code=0,
        snapshots=len(paths),
        migrated_assets=migrated,
        file_links=files,
        project_links=links,
    )
