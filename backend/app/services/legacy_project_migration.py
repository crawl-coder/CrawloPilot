"""P3 存量项目 / 代码数据迁移（docs/v3-refactor-plan.md 第 8 节）

幂等；由 alembic 迁移 p3_code 在结构加列之后、加新唯一约束之前调用，也可单独调用测试。

规则：
1. 同一旧项目下 git_url + git_branch 相同的爬虫合并为一个 V3 项目；
   不同仓库或上传型的爬虫各拆成一个新项目，命名 "旧项目名/爬虫名"。
   第一个分组复用原项目行（保留 id / name），其余新建项目。
2. 爬虫行原地保留（spider_id 不变），挂到对应项目；其调度 / 历史任务的 project_id 跟随新项目。
3. 每个爬虫代码目录（{UPLOAD_DIR}/project_{旧项目id}/spider_{spider_id}）当前内容打包为
   code_revision(source='migrated')；git 型记录代码目录 .git 的 HEAD commit；发现结果写入 spiders。
   每个项目把第一个爬虫目录的版本设为 current_revision_id。
4. P1 按爬虫的旧 code_revision 行保留为历史：按爬虫所属新项目改 project_id、
   同项目内按 (created_at, id) 重新编号 seq、同 digest 去重（任务引用改指保留行并删重复行）。
5. 项目 source_type：有 git_url 或名下爬虫有 git_url → git，否则 upload；git_ref ← 存量爬虫 git_branch 或 main。
"""
from __future__ import annotations

import logging
import os
import subprocess
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

import sqlalchemy as sa

from app.core.time_utils import cn_now
from app.services import code_revision as revisions
from app.services import spider_discovery

logger = logging.getLogger(__name__)


def _head_commit(code_dir: str) -> Optional[str]:
    if not os.path.isdir(os.path.join(code_dir, ".git")):
        return None
    try:
        proc = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
             "rev-parse", "HEAD"],
            cwd=code_dir, capture_output=True, text=True, timeout=10,
            env={**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"},
        )
        sha = (proc.stdout or "").strip()
        if proc.returncode == 0 and len(sha) == 40:
            return sha
    except Exception:  # noqa: BLE001
        pass
    return None


def _detect_subdir(code_dir: str) -> Optional[str]:
    if os.path.isfile(os.path.join(code_dir, "crawlo.cfg")):
        return None
    found: List[str] = []
    try:
        for cur, dirs, files in os.walk(code_dir):
            rel = os.path.relpath(cur, code_dir).replace(os.sep, "/")
            depth = 0 if rel == "." else len(rel.split("/"))
            if depth >= 3:
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", ".venv", "venv")
                       and not d.startswith(".")]
            if "crawlo.cfg" in files:
                if rel == ".":
                    return None
                found.append(rel)
        if len(found) == 1:
            return found[0]
    except OSError:
        pass
    return None


def _unique_project_name(base: str, used: set, fallback: str) -> str:
    name = (base or fallback or "project").strip()[:128]
    if name not in used:
        used.add(name)
        return name
    suffix = f"-{fallback}"
    trimmed = base[: max(1, 128 - len(suffix))] if base else "project"
    candidate = (trimmed + suffix)[:128]
    i = 2
    while candidate in used and i < 10000:
        tail = f"-{fallback}-{i}"
        candidate = (base[: max(1, 128 - len(tail))] + tail)[:128]
        i += 1
    used.add(candidate)
    return candidate


def _store_artifact(pack, upload_path: Path):
    """把打包结果落盘到 {upload_dir}/artifacts/<digest>.tar.gz，返回 (path, size)"""
    adir = upload_path / "artifacts"
    adir.mkdir(parents=True, exist_ok=True)
    final = adir / f"{pack.digest}.tar.gz"
    if final.exists():
        try:
            pack.tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
    else:
        os.replace(pack.tmp_path, final)
    return final, final.stat().st_size


def _group_project_spiders(p, proj_spiders) -> tuple:
    """分组：同一 git_url + git_branch 合并；上传型（或不同仓库）各拆一个。
    返回 (group_order, group_map)，Git 分组排在前面（第一个分组复用原项目行）。迁移与 dry-run 共用。"""
    group_order: List[tuple] = []
    group_map: Dict[tuple, dict] = OrderedDict()
    project_git_url = (p.get("git_url") or "").strip()
    for sp in proj_spiders:
        sp_git_url = (sp.get("git_url") or "").strip()
        effective_url = sp_git_url or project_git_url
        if effective_url:
            branch = ((sp.get("git_branch") or "").strip() if sp_git_url else "") or "main"
            key = ("git", effective_url, branch)
            source_type, git_url, git_ref = "git", effective_url, branch
        else:
            key = ("upload", int(sp["id"]))
            source_type, git_url, git_ref = "upload", None, None
        if key not in group_map:
            group_map[key] = {
                "source_type": source_type, "git_url": git_url, "git_ref": git_ref,
                "git_credential_id": sp.get("git_credential_id"),
                "spiders": [],
            }
            group_order.append(key)
        grp = group_map[key]
        grp["spiders"].append(dict(sp))
        if grp.get("git_credential_id") is None and sp.get("git_credential_id"):
            grp["git_credential_id"] = sp.get("git_credential_id")

    # Git 分组优先复用原项目行（上传型 / 其他仓库拆为新项目）
    group_order = [k for k in group_order if k[0] == "git"] + [k for k in group_order if k[0] != "git"]
    return group_order, group_map


def _code_dir_usable(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink()


def plan_legacy_projects(bind, upload_dir: Optional[str] = None) -> List[dict]:
    """决策 8 的 dry-run：只读统计 p3_code 会怎样拆分 / 合并存量项目，不写库、不打包。

    可在 p3_code 之前（project 还没有 source_type 列）或之后（只看 source_type 为空的旧项目）调用。
    返回每个旧项目一条：
    {"old_project_id", "old_project_name", "team_id", "groups": [
        {"project_name", "reuse_existing", "source_type", "git_url", "git_ref",
         "spiders": [{"id", "name"}], "package_first_revision", "first_revision_from_spider",
         "missing_code_dirs": [{"id", "name", "path"}]}]}
    path 是相对 UPLOAD_DIR 的路径（不输出本机绝对路径）。
    """
    upload_path = Path(os.path.abspath(upload_dir or __import__("app.core.config", fromlist=["settings"]).settings.UPLOAD_DIR))
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())
    if "project" not in tables or "spider" not in tables:
        return []
    md = sa.MetaData()
    project = sa.Table("project", md, autoload_with=bind)
    spider = sa.Table("spider", md, autoload_with=bind)
    q = sa.select(project).order_by(project.c.id)
    if "source_type" in project.c:
        q = q.where(project.c.source_type.is_(None))
    legacy_projects = bind.execute(q).mappings().all()
    if not legacy_projects:
        return []
    used_names = {r[0] for r in bind.execute(sa.select(project.c.name)) if r[0]}
    spiders_by_project: Dict[int, list] = {}
    for sp in bind.execute(sa.select(spider).order_by(spider.c.id)).mappings().all():
        if sp["project_id"] is not None:
            spiders_by_project.setdefault(int(sp["project_id"]), []).append(dict(sp))

    out: List[dict] = []
    for p in legacy_projects:
        old_pid = int(p["id"])
        proj_spiders = spiders_by_project.get(old_pid, [])
        group_order, group_map = _group_project_spiders(p, proj_spiders)
        item = {"old_project_id": old_pid, "old_project_name": p["name"], "team_id": p.get("team_id"),
                "groups": []}
        if not group_order:
            project_git_url = (p.get("git_url") or "").strip()
            item["groups"].append({
                "project_name": p["name"], "reuse_existing": True,
                "source_type": "git" if project_git_url else "upload",
                "git_url": project_git_url or None, "git_ref": "main" if project_git_url else None,
                "spiders": [], "package_first_revision": False, "first_revision_from_spider": None,
                "missing_code_dirs": [],
            })
            out.append(item)
            continue
        for idx, key in enumerate(group_order):
            grp = group_map[key]
            primary = grp["spiders"][0]
            if idx == 0:
                name = p["name"]
            else:
                name = _unique_project_name(f"{p['name']}/{primary['name']}", used_names, str(primary["id"]))
            missing, first_from = [], None
            for sp in grp["spiders"]:
                rel = f"project_{old_pid}/spider_{sp['id']}"
                if _code_dir_usable(upload_path / rel):
                    if first_from is None:
                        first_from = int(sp["id"])
                else:
                    missing.append({"id": int(sp["id"]), "name": sp["name"], "path": rel})
            item["groups"].append({
                "project_name": name, "reuse_existing": idx == 0,
                "source_type": grp["source_type"], "git_url": grp["git_url"],
                "git_ref": (grp["git_ref"] or "main") if grp["source_type"] == "git" else None,
                "spiders": [{"id": int(sp["id"]), "name": sp["name"]} for sp in grp["spiders"]],
                "package_first_revision": first_from is not None,
                "first_revision_from_spider": first_from,
                "missing_code_dirs": missing,
            })
        out.append(item)
    return out


ORPHAN_SAMPLE_SIZE = 10


def plan_orphan_resources(bind, sample_size: int = ORPHAN_SAMPLE_SIZE) -> Dict[str, dict]:
    """第 8 节"找不到项目的资源"：列出 team_id 为空的爬虫 / 调度 / 运行（计数 + id 样本），只读不改。
    表或 team_id 列不存在时跳过该项。返回 {"spider": {"count", "sample_ids"}, ...}（只含 count > 0 的项）。"""
    insp = sa.inspect(bind)
    tables = set(insp.get_table_names())
    out: Dict[str, dict] = {}
    for label, tname in (("spider", "spider"), ("schedule", "schedule"), ("run", "task_instance")):
        if tname not in tables:
            continue
        cols = {c["name"] for c in insp.get_columns(tname)}
        if "team_id" not in cols:
            continue
        t = sa.table(tname, sa.column("id"), sa.column("team_id"))
        cond = t.c.team_id.is_(None)
        count = bind.execute(sa.select(sa.func.count()).select_from(t).where(cond)).scalar() or 0
        if not count:
            continue
        ids = [int(r[0]) for r in bind.execute(sa.select(t.c.id).where(cond).order_by(t.c.id).limit(sample_size))]
        out[label] = {"count": int(count), "sample_ids": ids}
    return out


def migrate_legacy_projects(bind=None, upload_dir: Optional[str] = None) -> dict:
    """幂等迁移存量项目 / 爬虫 / 代码版本。返回统计信息。

    bind 为空时使用当前 Alembic 迁移上下文的连接（便于在迁移 upgrade() 内直接调用）。
    """
    if bind is None:
        from alembic import op
        bind = op.get_bind()
    upload_path = Path(os.path.abspath(upload_dir or __import__("app.core.config", fromlist=["settings"]).settings.UPLOAD_DIR))
    md = sa.MetaData()
    project = sa.Table("project", md, autoload_with=bind)
    spider = sa.Table("spider", md, autoload_with=bind)
    revision = sa.Table("code_revision", md, autoload_with=bind)
    schedule = sa.Table("schedule", md, autoload_with=bind)
    task = sa.Table("task_instance", md, autoload_with=bind)

    stats = {
        "projects_processed": 0, "projects_created": 0, "spiders_moved": 0,
        "revisions_migrated": 0, "revisions_created": 0, "revisions_deduped": 0,
        "revisions_deleted": 0, "current_set": 0, "artifacts_stored": 0,
    }
    if "source_type" not in project.c:
        raise RuntimeError("project.source_type 列不存在：请先执行 p3_code 的结构迁移步骤")

    legacy_projects = bind.execute(
        sa.select(project).where(project.c.source_type.is_(None)).order_by(project.c.id)
    ).mappings().all()
    if not legacy_projects:
        return stats

    all_projects = bind.execute(sa.select(project)).mappings().all()
    used_names = {p["name"] for p in all_projects if p["name"]}
    all_spiders = bind.execute(sa.select(spider).order_by(spider.c.id)).mappings().all()
    spiders_by_project: Dict[int, list] = {}
    for sp in all_spiders:
        spiders_by_project.setdefault(int(sp["project_id"]), []).append(dict(sp))
    legacy_revisions = bind.execute(sa.select(revision).order_by(revision.c.id)).mappings().all()
    revisions_by_spider: Dict[int, List[dict]] = {}
    for rev in legacy_revisions:
        if rev["spider_id"] is not None:
            revisions_by_spider.setdefault(int(rev["spider_id"]), []).append(dict(rev))

    spider_new_project: Dict[int, int] = {}
    groups: Dict[int, dict] = {}  # target project id -> group meta
    now = cn_now()

    def _insert_project(values: dict) -> int:
        res = bind.execute(project.insert().values(**values))
        try:
            pid = res.inserted_primary_key[0]
        except Exception:
            pid = None
        if pid is None:
            pid = bind.execute(sa.select(sa.func.max(project.c.id))).scalar()
        return int(pid)

    for p in legacy_projects:
        old_pid = int(p["id"])
        stats["projects_processed"] += 1
        proj_spiders = spiders_by_project.get(old_pid, [])
        base_row = {k: p[k] for k in p.keys() if k in project.c}
        base_row["source_type"] = None  # 占位，下面每个分组覆盖
        project_git_url = (p.get("git_url") or "").strip()
        group_order, group_map = _group_project_spiders(p, proj_spiders)
        if not group_order:
            # 空项目：按 project.git_url 判断来源
            source_type = "git" if project_git_url else "upload"
            bind.execute(project.update().where(project.c.id == old_pid).values(
                source_type=source_type,
                git_ref=("main" if source_type == "git" else (p.get("git_ref") or "main")),
                git_credential_id=p.get("git_credential_id"),
                auto_sync=bool(p.get("auto_sync") or False),
            ))
            groups[old_pid] = {
                "old_pid": old_pid, "source_type": source_type, "git_url": project_git_url if source_type == "git" else None,
                "git_ref": "main", "git_credential_id": p.get("git_credential_id"), "subdir": p.get("subdir"),
                "spiders": [], "primary": True,
            }
            continue

        for idx, key in enumerate(group_order):
            grp = group_map[key]
            grp_spiders = grp["spiders"]
            primary_spider = grp_spiders[0]
            # 子目录：从第一个爬虫代码目录探测（仅 git 型记录）
            subdir = None
            if grp["source_type"] == "git":
                first_dir = upload_path / f"project_{old_pid}" / f"spider_{primary_spider['id']}"
                if first_dir.is_dir() and not first_dir.is_symlink():
                    subdir = _detect_subdir(str(first_dir))
            if idx == 0:
                target_pid = old_pid
                updates = {
                    "source_type": grp["source_type"],
                    "git_url": grp["git_url"],
                    "git_ref": grp["git_ref"] or "main",
                    "git_credential_id": grp["git_credential_id"],
                    "subdir": subdir,
                    "auto_sync": bool(p.get("auto_sync") or False),
                }
                bind.execute(project.update().where(project.c.id == old_pid).values(**updates))
            else:
                new_name = _unique_project_name(
                    f"{p['name']}/{primary_spider['name']}", used_names, str(primary_spider["id"])
                )
                values = {
                    "name": new_name,
                    "team_id": p["team_id"],
                    "description": p.get("description"),
                    "git_url": grp["git_url"],
                    "status": p.get("status"),
                    "created_at": p.get("created_at") or now,
                    "updated_at": now,
                    "source_type": grp["source_type"],
                    "git_ref": grp["git_ref"] or "main",
                    "git_credential_id": grp["git_credential_id"],
                    "subdir": subdir,
                    "auto_sync": False,
                    "current_revision_id": None,
                    "default_settings": None,
                    "default_env": None,
                }
                target_pid = _insert_project(values)
                stats["projects_created"] += 1
            groups[target_pid] = {
                "old_pid": old_pid, "source_type": grp["source_type"], "git_url": grp["git_url"],
                "git_ref": grp["git_ref"] or "main", "git_credential_id": grp["git_credential_id"],
                "subdir": subdir, "spiders": grp_spiders, "primary": idx == 0,
            }
            moved_ids = []
            for sp in grp_spiders:
                sid = int(sp["id"])
                spider_new_project[sid] = target_pid
                if int(sp["project_id"]) != target_pid:
                    bind.execute(spider.update().where(spider.c.id == sid).values(project_id=target_pid))
                    moved_ids.append(sid)
                    stats["spiders_moved"] += 1
                else:
                    moved_ids.append(sid)
            if target_pid != old_pid and moved_ids:
                bind.execute(schedule.update().where(schedule.c.spider_id.in_(moved_ids))
                             .values(project_id=target_pid))
                bind.execute(task.update().where(task.c.spider_id.in_(moved_ids))
                             .values(project_id=target_pid))

    # ---- P1 按爬虫版本迁移到项目：改 project_id、重新编号 seq、同项目 digest 去重 ----
    legacy_rev_rows = [dict(r) for r in legacy_revisions]
    target_of_rev: Dict[int, int] = {}
    moved_by_target: Dict[int, List[dict]] = {}
    first_project_id = next(iter(groups.keys()), None)
    for rev in legacy_rev_rows:
        rid = int(rev["id"])
        target_pid = None
        if rev.get("spider_id") is not None:
            target_pid = spider_new_project.get(int(rev["spider_id"]))
        if target_pid is None:
            target_pid = int(rev["project_id"]) if rev.get("project_id") is not None else first_project_id
        if target_pid is None:
            continue
        target_of_rev[rid] = target_pid
        moved_by_target.setdefault(target_pid, []).append(rev)

    next_seq: Dict[int, int] = {}
    for pid, rows in moved_by_target.items():
        # 重新编号前先写负值，避免新唯一约束下的瞬时冲突
        rows.sort(key=lambda r: (r.get("created_at") or datetime.min, int(r["id"])))
        unique_rows: List[dict] = []
        dropped_map: Dict[int, int] = {}
        seen_digest: Dict[str, int] = {}
        for r in rows:
            rid = int(r["id"])
            digest = r["digest"]
            if digest in seen_digest:
                kept = seen_digest[digest]
                dropped_map[rid] = kept
                stats["revisions_deduped"] += 1
                continue
            seen_digest[digest] = rid
            unique_rows.append(r)
        if dropped_map:
            for old_id, kept_id in dropped_map.items():
                bind.execute(task.update().where(task.c.revision_id == old_id).values(revision_id=kept_id))
                bind.execute(revision.delete().where(revision.c.id == old_id))
                stats["revisions_deleted"] += 1
        for i, r in enumerate(unique_rows, start=1):
            rid = int(r["id"])
            values = {"project_id": pid, "seq": -i}
            if r.get("spider_id") is not None and int(r["spider_id"]) in spider_new_project:
                pass
            bind.execute(revision.update().where(revision.c.id == rid).values(**values))
            stats["revisions_migrated"] += 1
        for i, r in enumerate(unique_rows, start=1):
            rid = int(r["id"])
            bind.execute(revision.update().where(revision.c.id == rid).values(seq=i))
        next_seq[pid] = len(unique_rows) + 1

    # ---- 每个爬虫代码目录当前内容打包为第一个版本（source=migrated） ----
    for target_pid, grp in groups.items():
        if target_pid not in next_seq:
            next_seq[target_pid] = (bind.execute(
                sa.select(sa.func.coalesce(sa.func.max(revision.c.seq), 0))
                .where(revision.c.project_id == target_pid)).scalar() or 0) + 1
        current_rev_id = None
        for sp in grp["spiders"]:
            sid = int(sp["id"])
            # 注意：spider 行的 project_id 已被移动，代码目录仍按旧项目 id 定位
            code_dir = upload_path / f"project_{grp['old_pid']}" / f"spider_{sid}"
            if not code_dir.is_dir() or code_dir.is_symlink():
                continue
            try:
                pack = revisions.pack_directory(str(code_dir), out_dir=upload_path / "artifacts" / ".tmp")
            except Exception as e:  # noqa: BLE001
                logger.warning(f"迁移打包失败 project_{grp['old_pid']}/spider_{sid}: {e}")
                continue
            try:
                final_path, size = _store_artifact(pack, upload_path)
                stats["artifacts_stored"] += 1
                try:
                    analysis = spider_discovery.analyze_artifact(final_path)
                    spiders_json = analysis["spiders"]
                    check_json = analysis["check_result"]
                    py_ver = analysis.get("python_version")
                    crawlo_ver = analysis.get("crawlo_version")
                except Exception as e:  # noqa: BLE001
                    logger.warning(f"迁移静态发现失败 {final_path}: {e}")
                    spiders_json = []
                    check_json = {"ok": False, "error": str(e)[:200]}
                    py_ver = crawlo_ver = None
                git_commit = _head_commit(str(code_dir)) if grp["source_type"] == "git" else None
                existing = bind.execute(
                    sa.select(revision.c.id, revision.c.source).where(
                        revision.c.project_id == target_pid, revision.c.digest == pack.digest)
                ).first()
                if existing is not None:
                    rev_id = int(existing[0])
                    values = {"last_used_at": now}
                    if existing[1] in ("snapshot",):
                        values.update({
                            "source": "migrated", "git_commit": git_commit,
                            "message": f"migrated from project_{grp['old_pid']}/spider_{sid}",
                            "python_version": py_ver, "crawlo_version": crawlo_ver,
                            "spiders": spiders_json, "check_result": check_json,
                            "artifact_key": revisions.artifact_key(pack.digest), "size": size,
                            "status": "ready",
                        })
                    elif existing[1] is None:
                        values.update({"source": "migrated", "git_commit": git_commit})
                    bind.execute(revision.update().where(revision.c.id == rev_id).values(**values))
                else:
                    seq = next_seq.get(target_pid, 1)
                    next_seq[target_pid] = seq + 1
                    res = bind.execute(revision.insert().values(
                        project_id=target_pid, spider_id=None, seq=seq, digest=pack.digest,
                        artifact_key=revisions.artifact_key(pack.digest), size=size,
                        source="migrated", git_commit=git_commit,
                        message=f"migrated from project_{grp['old_pid']}/spider_{sid}",
                        requirements_digest=pack.requirements_digest,
                        python_version=py_ver, crawlo_version=crawlo_ver,
                        spiders=spiders_json, check_result=check_json, build_log=None,
                        status="ready", created_by=None, created_at=now, last_used_at=now,
                    ))
                    try:
                        rev_id = int(res.inserted_primary_key[0])
                    except Exception:
                        rev_id = int(bind.execute(sa.select(sa.func.max(revision.c.id))).scalar())
                    stats["revisions_created"] += 1
                # 把发现结果里同名爬虫的 module/class 补到 spider 行（不标记 missing）
                for item in spiders_json:
                    if item.get("name") == sp["name"]:
                        bind.execute(spider.update().where(spider.c.id == sid).values(
                            module=item.get("module"), class_name=item.get("class")))
                        break
                if current_rev_id is None:
                    current_rev_id = rev_id
            finally:
                try:
                    if pack.tmp_path.exists():
                        pack.tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        if current_rev_id is not None:
            bind.execute(project.update().where(project.c.id == target_pid).values(
                current_revision_id=current_rev_id))
            stats["current_set"] += 1
    bind.execute(project.update().where(project.c.source_type.is_(None)).values(source_type="upload"))
    return stats
