"""项目代码版本（V3 P3，计划 4.2 / 6.2）：上传、发布 / 回滚、只读浏览、爬虫发现与同步。

- 项目 = 一个 Crawlo 代码源；版本 = 不可变代码包（code_revision，按项目编号）；
- 发布 = 把 current_revision_id 指向某个版本；回滚 = 指回旧版本；
- 上传/同步得到的版本就绪时做静态爬虫发现并写入 revision.spiders；
- 发布（以及后续 discover）按当前版本同步 spider 表：新增 / 更新 / 标记 missing，
  对消失爬虫的启用调度置 enabled=false。
"""
from __future__ import annotations

import logging
import os
import shutil
import tarfile
import tempfile
from typing import Dict, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.time_utils import cn_now
from app.models import (
    CodeRevision, Project, RevisionEvent, Schedule, Spider, SpiderStatus, SpiderType,
)
from app.services import code_revision as revisions
from app.services import spider_discovery
from app.services.file_service import BINARY_EXTENSIONS
from app.services import safe_archive
from app.services.safe_archive import (
    ALLOWED_SUFFIXES, ArchiveError, archive_suffix, safe_extract,
)

logger = logging.getLogger(__name__)

MAX_READ_FILE_BYTES = 1024 * 1024  # 只读浏览单文件上限 1MB


class PackageError(ValueError):
    """代码包内容不符合要求（接口返回 400）"""


# ==================== 序列化 ====================

def _iso(dt):
    return dt.isoformat() if dt else None


def revision_item(rev: CodeRevision, current_revision_id: Optional[int]) -> dict:
    """列表项：digest 显示前 12 位，spiders 给计数；同时保留 digest_full"""
    spiders = rev.spiders if isinstance(rev.spiders, list) else []
    is_current = current_revision_id is not None and int(current_revision_id) == int(rev.id)
    return {
        "id": rev.id,
        "project_id": rev.project_id,
        "seq": rev.seq,
        "digest": rev.digest[:12],
        "digest_short": rev.digest[:12],
        "digest_full": rev.digest,
        "source": rev.source,
        "git_commit": rev.git_commit,
        "message": rev.message,
        "spiders": len(spiders),
        "spiders_count": len(spiders),
        "spider_count": len(spiders),
        "is_current": is_current,
        "current": is_current,
        "status": rev.status,
        "size": rev.size,
        "requirements_digest": rev.requirements_digest,
        "python_version": rev.python_version,
        "crawlo_version": rev.crawlo_version,
        "created_by": rev.created_by,
        "created_at": _iso(rev.created_at),
        "last_used_at": _iso(rev.last_used_at),
    }


def revision_detail(rev: CodeRevision, current_revision_id: Optional[int]) -> dict:
    data = revision_item(rev, current_revision_id)
    data.update({
        "digest": rev.digest,
        "spiders": rev.spiders or [],
        "check_result": rev.check_result,
        "build_log": rev.build_log,
    })
    return data


def event_item(ev: RevisionEvent) -> dict:
    return {
        "id": ev.id,
        "project_id": ev.project_id,
        "from_revision_id": ev.from_revision_id,
        "to_revision_id": ev.to_revision_id,
        "action": ev.action,
        "actor": ev.actor,
        "created_at": _iso(ev.created_at),
    }


def _record_event(db, project_id: int, action: str, from_revision_id: Optional[int],
                  to_revision_id: Optional[int], actor) -> RevisionEvent:
    ev = RevisionEvent(
        project_id=project_id,
        from_revision_id=from_revision_id,
        to_revision_id=to_revision_id,
        action=action,
        actor=(getattr(actor, "username", None) or (str(actor) if actor else None)),
        created_at=cn_now(),
    )
    db.add(ev)
    return ev


# ==================== 上传 ====================

def _flatten_single_top_dir(extract_dir: str) -> str:
    try:
        entries = [e for e in os.listdir(extract_dir) if e not in (".DS_Store",)]
    except OSError:
        return extract_dir
    if len(entries) == 1:
        only = os.path.join(extract_dir, entries[0])
        if os.path.isdir(only) and not os.path.islink(only):
            return only
    return extract_dir


def validate_upload_filename(filename: str) -> str:
    ext = archive_suffix(filename or "")
    if not ext:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件类型: {os.path.splitext(filename or '')[1].lower()}，支持: {list(ALLOWED_SUFFIXES)}",
        )
    return ext


def create_revision_from_upload(
    db: Session,
    project: Project,
    upload_file,
    filename: str,
    *,
    message: Optional[str] = None,
    created_by: Optional[int] = None,
    actor=None,
    auto_publish: bool = False,
) -> Tuple[CodeRevision, bool]:
    """流式读取上传包 → 安全解压 → 规范化打包 → 生成 code_revision(source=upload)。

    同步函数（解压 / 打包 / 静态发现都是磁盘与 CPU 重活）：路由用普通 ``def``，由 FastAPI 放进线程池，
    不阻塞事件循环。``upload_file`` 是 FastAPI 的 UploadFile（读其底层 ``.file``，multipart 已由框架
    异步解析并落到临时文件）或任意可 ``read(n)`` 的二进制文件对象。"""
    ext = validate_upload_filename(filename)
    src = getattr(upload_file, "file", upload_file)
    tmp_dir = tempfile.mkdtemp(prefix="crawlo_upload_")
    try:
        archive_path = os.path.join(tmp_dir, "code" + ext)
        total = 0
        with open(archive_path, "wb") as f:
            while True:
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > safe_archive.MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="文件大小不能超过 100MB")
                f.write(chunk)
        if total == 0:
            raise HTTPException(status_code=400, detail="上传文件为空")

        extract_dir = os.path.join(tmp_dir, "extracted")
        os.makedirs(extract_dir)
        try:
            safe_extract(archive_path, ext, extract_dir)
        except ArchiveError as e:
            raise HTTPException(status_code=400, detail=str(e))
        extract_dir = _flatten_single_top_dir(extract_dir)
        cfg = os.path.join(extract_dir, "crawlo.cfg")
        if not os.path.isfile(cfg) or os.path.islink(cfg):
            raise HTTPException(status_code=400, detail="代码包根目录必须包含 crawlo.cfg")

        pack = revisions.pack_directory(extract_dir, out_dir=revisions.artifacts_dir() / ".tmp")
        try:
            rev, created = revisions.create_project_revision(
                db, project, pack, source="upload",
                message=(message or filename)[:512] if (message or filename) else None,
                created_by=created_by, discover=True,
            )
        finally:
            if pack.tmp_path.exists():
                pack.tmp_path.unlink(missing_ok=True)
        _record_event(db, project.id, "upload", project.current_revision_id, rev.id, actor)
        db.commit()
        if auto_publish and project.current_revision_id is None and rev.status == "ready":
            publish_revision(db, project, rev, actor=actor)
        return rev, created
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ==================== 发布 / 回滚 ====================

def ensure_discovered(db: Session, rev: CodeRevision) -> dict:
    """确保版本有发现结果；没有则从代码包静态解析并写回。返回分析结果。"""
    if rev.spiders is None or rev.check_result is None:
        path = revisions.ensure_available(rev)
        analysis = spider_discovery.analyze_artifact(path)
        rev.spiders = analysis["spiders"]
        rev.check_result = analysis["check_result"]
        if not rev.python_version:
            rev.python_version = analysis.get("python_version")
        if not rev.crawlo_version:
            rev.crawlo_version = analysis.get("crawlo_version")
        db.commit()
        return analysis
    return {
        "spiders": rev.spiders or [],
        "check_result": rev.check_result or {},
        "duplicates": (rev.check_result or {}).get("duplicates", []),
        "warnings": (rev.check_result or {}).get("warnings", []),
        "errors": (rev.check_result or {}).get("errors", []),
    }


def sync_spiders_for_revision(db: Session, project: Project, rev: CodeRevision) -> dict:
    """按版本发现结果同步 spider 表（当前版本）。返回统计与停用的调度清单。"""
    discovered = rev.spiders if isinstance(rev.spiders, list) else []
    stats = {
        "created": [], "updated": [], "missing": [],
        "disabled_schedules": [],
    }
    existing = db.query(Spider).filter(Spider.project_id == project.id).all()
    by_name = {s.name: s for s in existing}
    seen = set()
    for item in discovered:
        name = item.get("name")
        if not name:
            continue
        seen.add(name)
        module = item.get("module")
        class_name = item.get("class") or item.get("class_name")
        sp = by_name.get(name)
        if sp is None:
            sp = Spider(
                name=name, project_id=project.id, team_id=project.team_id,
                module=module, class_name=class_name, missing=False, enabled=True,
                status=SpiderStatus.ACTIVE, spider_type=SpiderType.CRAWLO,
            )
            db.add(sp)
            db.flush()
            by_name[name] = sp
            stats["created"].append(name)
        else:
            changed = False
            if sp.module != module:
                sp.module = module
                changed = True
            if sp.class_name != class_name:
                sp.class_name = class_name
                changed = True
            if sp.missing:
                sp.missing = False
                changed = True
            if changed:
                stats["updated"].append(name)
    for sp in existing:
        if sp.name in seen:
            continue
        if not sp.missing:
            sp.missing = True
            stats["missing"].append(sp.name)
        # 消失的爬虫：禁用其启用中的调度（保留调度定义，重新发布含该爬虫的版本后可手动重新启用）
        for sched in (db.query(Schedule)
                      .filter(Schedule.spider_id == sp.id, Schedule.enabled == True,  # noqa: E712
                              Schedule.deleted_at.is_(None)).all()):
            sched.enabled = False
            sched.next_run_time = None
            sched.next_fire_at = None
            stats["disabled_schedules"].append({
                "id": sched.id, "name": sched.name, "spider_id": sp.id, "spider_name": sp.name,
                "reason": f"爬虫 {sp.name} 在当前版本中已不存在（missing），已禁用调度",
            })
    db.flush()
    return stats


def publish_revision(db: Session, project: Project, rev: CodeRevision, actor=None, action: Optional[str] = None) -> dict:
    """把某个版本设为项目当前版本（发布 / 回滚），同步爬虫并写 revision_event。"""
    if rev.status != "ready":
        raise ValueError(f"版本 #{rev.seq} 状态为 {rev.status}，不能发布")
    revisions.ensure_available(rev)
    ensure_discovered(db, rev)
    old_id = project.current_revision_id
    old_rev = db.get(CodeRevision, old_id) if old_id else None
    if action is None:
        action = "rollback" if (old_rev is not None and old_rev.seq > rev.seq) else "publish"
    project.current_revision_id = rev.id
    db.flush()
    sync = sync_spiders_for_revision(db, project, rev)
    ev = _record_event(db, project.id, action, old_id, rev.id, actor)
    db.commit()
    db.refresh(rev)
    db.refresh(project)
    return {
        "revision": revision_detail(rev, project.current_revision_id),
        "action": action,
        "event": event_item(ev),
        "current_revision_id": project.current_revision_id,
        "spiders_synced": sync,
        "disabled_schedules": sync["disabled_schedules"],
        "missing": sync["missing"],
    }


# ==================== 发现 ====================

def discover_project(db: Session, project: Project, revision_id: Optional[int] = None) -> dict:
    """对指定版本（默认当前版本 / 最新就绪版本）做静态发现；若是当前版本则同步 spider 表。"""
    rev = None
    if revision_id is not None:
        rev = (db.query(CodeRevision)
               .filter(CodeRevision.id == int(revision_id), CodeRevision.project_id == project.id).first())
        if rev is None:
            raise HTTPException(status_code=404, detail="代码版本不存在")
    elif project.current_revision_id:
        rev = db.get(CodeRevision, project.current_revision_id)
    if rev is None:
        rev = (db.query(CodeRevision)
               .filter(CodeRevision.project_id == project.id, CodeRevision.status == "ready")
               .order_by(CodeRevision.seq.desc()).first())
    if rev is None:
        raise HTTPException(status_code=400, detail="项目还没有可发现的代码版本")
    if rev.status != "ready":
        raise HTTPException(status_code=400, detail=f"版本 #{rev.seq} 状态为 {rev.status}，无法发现")
    path = revisions.ensure_available(rev)
    analysis = spider_discovery.analyze_artifact(path)
    rev.spiders = analysis["spiders"]
    rev.check_result = analysis["check_result"]
    if not rev.python_version:
        rev.python_version = analysis.get("python_version")
    if not rev.crawlo_version:
        rev.crawlo_version = analysis.get("crawlo_version")
    db.commit()
    result = {
        "revision_id": rev.id,
        "seq": rev.seq,
        "spiders": analysis["spiders"],
        "spiders_count": len(analysis["spiders"]),
        "duplicates": analysis["duplicates"],
        "warnings": analysis["warnings"],
        "errors": analysis["errors"],
        "check_result": analysis["check_result"],
        "synced": False,
    }
    if project.current_revision_id is None or int(project.current_revision_id) == int(rev.id):
        sync = sync_spiders_for_revision(db, project, rev)
        db.commit()
        result.update({"synced": True, **sync})
    return result


# ==================== 只读浏览 ====================

def _safe_rel_path(path: str, allow_empty: bool = False) -> str:
    rel = (path or "").strip()
    if "\x00" in rel:
        raise ValueError("非法路径访问")
    rel = rel.replace("\\", "/")
    if rel.startswith("/") or (len(rel) >= 2 and rel[1] == ":"):
        raise ValueError("非法路径访问")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError("非法路径访问")
    if any(p.lower() == ".git" for p in parts):
        raise ValueError("不允许访问 .git 目录")
    if not parts and not allow_empty:
        raise ValueError("路径不能为空，也不能是代码根目录")
    return "/".join(parts)


def _open_artifact(rev: CodeRevision):
    if rev.status != "ready":
        raise HTTPException(status_code=400, detail=f"版本 #{rev.seq} 状态为 {rev.status}")
    path = revisions.ensure_available(rev)
    return tarfile.open(path, "r:gz")


def _member_map(tar: tarfile.TarFile) -> Dict[str, tarfile.TarInfo]:
    out = {}
    for m in tar.getmembers():
        name = m.name.replace("\\", "/")
        if name.startswith("./"):
            name = name[2:]
        if name == "code":
            continue
        if not name.startswith("code/"):
            continue
        rel = name[len("code/"):].rstrip("/")
        if not rel:
            continue
        if any(p == ".." for p in rel.split("/")):
            continue
        out[rel] = m
    return out


def browse_tree(rev: CodeRevision, path: str = "", max_depth: int = 3) -> dict:
    """从代码包读取文件树（不落盘）；max_depth 默认 3，范围 1..10。"""
    try:
        target_rel = _safe_rel_path(path, allow_empty=True)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    max_depth = max(1, min(int(max_depth if max_depth is not None else 3), 10))

    tar = _open_artifact(rev)
    try:
        members = _member_map(tar)
        dirs = set()
        files = {}
        for rel, m in members.items():
            if m.isdir():
                dirs.add(rel)
            elif m.isfile():
                files[rel] = m
        for rel in files:
            parts = rel.split("/")
            for i in range(1, len(parts)):
                dirs.add("/".join(parts[:i]))
        if target_rel and target_rel not in dirs and target_rel not in files:
            raise HTTPException(status_code=404, detail="路径不存在")
        if target_rel in files:
            return {"name": target_rel.split("/")[-1], "path": target_rel, "type": "file",
                    "size": files[target_rel].size}

        def _children(prefix: str, depth: int) -> List[dict]:
            parent = prefix + "/" if prefix else ""
            dir_names, file_names = set(), set()
            for d in dirs:
                if not d.startswith(parent):
                    continue
                rest = d[len(parent):]
                if rest and "/" not in rest:
                    dir_names.add(rest)
            for f in files:
                if not f.startswith(parent):
                    continue
                rest = f[len(parent):]
                if rest and "/" not in rest:
                    file_names.add(rest)
            nodes = []
            for d in sorted(dir_names):
                rel = f"{prefix}/{d}" if prefix else d
                node = {"name": d, "path": rel, "type": "directory"}
                if depth > 0:
                    node["children"] = _children(rel, depth - 1)
                nodes.append(node)
            for f in sorted(file_names):
                rel = f"{prefix}/{f}" if prefix else f
                nodes.append({"name": f, "path": rel, "type": "file", "size": files[rel].size})
            return nodes

        root_name = target_rel.split("/")[-1] if target_rel else ""
        return {"name": root_name, "path": target_rel, "type": "directory",
                "children": _children(target_rel, max_depth - 1)}
    finally:
        tar.close()


def browse_content(rev: CodeRevision, path: str) -> dict:
    """只读读取代码包里的单个文件（≤1MB；路径安全校验，禁止 .. / 绝对路径 / .git）。"""
    try:
        rel = _safe_rel_path(path, allow_empty=False)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    tar = _open_artifact(rev)
    try:
        members = _member_map(tar)
        m = members.get(rel)
        if m is None:
            raise HTTPException(status_code=404, detail="文件不存在")
        if m.isdir():
            raise HTTPException(status_code=400, detail="不能读取目录")
        if m.size > MAX_READ_FILE_BYTES:
            raise HTTPException(status_code=400, detail="文件太大（超过1MB）")
        f = tar.extractfile(m)
        if f is None:
            raise HTTPException(status_code=400, detail="文件不存在")
        with f:
            raw = f.read()
    finally:
        tar.close()
    extension = os.path.splitext(rel)[1].lower()
    if extension in BINARY_EXTENSIONS:
        return {"path": rel, "content": "", "encoding": "binary", "size": len(raw), "is_binary": True}
    content = None
    used = "utf-8"
    for enc in ("utf-8", "gbk", "gb2312", "latin-1"):
        try:
            content = raw.decode(enc)
            used = enc
            break
        except (UnicodeDecodeError, LookupError):
            continue
    if content is None:
        return {"path": rel, "content": "", "encoding": "unknown", "size": len(raw), "is_binary": True}
    return {"path": rel, "content": content, "encoding": used, "size": len(raw), "is_binary": False}
