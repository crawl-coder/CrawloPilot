"""
从模板创建项目（3.0.x）：控制面内置最小 Crawlo 项目模板（与 Crawlo 1.8 ``crawlo startproject <name> minimal``
+ ``crawlo genspider <爬虫> <域名>`` 生成的结构一致），渲染项目包名 / 示例爬虫名 / 起始 URL 后
打包成项目的第 1 个版本（source=template）。只做文本渲染与打包，**不执行任何用户代码**；
爬虫由静态发现得出（与上传代码包相同）。

模板文件：``app/templates/crawlo_project/``（``*.tmpl``，``{{key}}`` 占位；``package/`` 目录渲染为包名）。
生成的布局（打包时以 crawlo.cfg 所在目录为根）::

    crawlo.cfg
    run.py
    <package>/__init__.py, items.py, middlewares.py, pipelines.py, settings.py
    <package>/spiders/__init__.py, <spider>.py

与 Crawlo 模板的差异（为在平台上直接运行成功）：数据项只启用示例爬虫用到的 title / url（其他字段写法保留为注释），
LOG_FILE 注释掉（平台按标准输出收集日志，代码目录只读）。
"""
from __future__ import annotations

import keyword
import re
import shutil
import tempfile
from pathlib import Path
from typing import Dict
from urllib.parse import urlsplit

TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "templates" / "crawlo_project"
TEMPLATE_NAME = "minimal"

_IDENT_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class TemplateError(ValueError):
    """模板参数不合法（422）"""


def _title(name: str) -> str:
    return "".join(w.capitalize() for w in name.replace("_", " ").split())


def validate_package(name: str) -> str:
    """包名规则同 crawlo startproject：小写字母开头，只含小写字母、数字、下划线，不以数字结尾，非关键字，≤ 50"""
    name = (name or "").strip()
    if not name:
        raise TemplateError("包名不能为空")
    if len(name) > 50:
        raise TemplateError("包名太长（最多 50 个字符）")
    if keyword.iskeyword(name) or name in ("crawlo", "test", "tests"):
        raise TemplateError(f"'{name}' 不能用作包名")
    if not _IDENT_RE.match(name):
        raise TemplateError("包名应以小写字母开头，只能包含小写字母、数字和下划线")
    if name[-1].isdigit():
        raise TemplateError("包名不应以数字结尾")
    return name


def validate_spider_name(name: str) -> str:
    name = (name or "").strip()
    if not name:
        raise TemplateError("爬虫名不能为空")
    if len(name) > 64 or not _IDENT_RE.match(name) or keyword.iskeyword(name):
        raise TemplateError("爬虫名应以小写字母开头，只能包含小写字母、数字和下划线（最多 64 个字符）")
    return name


def validate_start_url(url: str) -> str:
    url = (url or "").strip()
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise TemplateError("起始 URL 必须是 http:// 或 https:// 开头的完整地址")
    if len(url) > 2048 or any(c in url for c in "'\"\\") or any(c.isspace() or ord(c) < 32 for c in url):
        raise TemplateError("起始 URL 含有不允许的字符（引号、反斜杠、空白）")
    return url


def template_context(package: str, spider_name: str, start_url: str) -> Dict[str, str]:
    package = validate_package(package)
    spider_name = validate_spider_name(spider_name)
    start_url = validate_start_url(start_url)
    spider_class = _title(spider_name)
    if not spider_class.endswith("Spider"):
        spider_class += "Spider"
    return {
        "package": package,
        "package_class": _title(package),
        "spider_name": spider_name,
        "spider_class": spider_class,
        "start_url": start_url,
        "domain": urlsplit(start_url).hostname or "",
    }


def _render(text: str, ctx: Dict[str, str]) -> str:
    for key, value in ctx.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def render_project(dest: Path, ctx: Dict[str, str]) -> Path:
    """把模板渲染到 dest（dest 即项目根目录：crawlo.cfg 所在处）。返回 dest。"""
    dest.mkdir(parents=True, exist_ok=True)
    for src in sorted(TEMPLATE_DIR.rglob("*.tmpl")):
        rel = src.relative_to(TEMPLATE_DIR)
        parts = [ctx["package"] if p == "package" else p for p in rel.parts]
        if parts[-1] == "spider.py.tmpl":
            parts[-1] = f"{ctx['spider_name']}.py.tmpl"
        out = dest.joinpath(*parts).with_suffix("")  # 去掉 .tmpl
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(_render(src.read_text(encoding="utf-8"), ctx), encoding="utf-8")
    return dest


def create_template_revision(db, project, ctx: Dict[str, str], *, created_by=None, actor=None):
    """渲染 → 打包 → 记为项目版本（source=template，静态发现爬虫）。返回 (revision, created)。"""
    from app.services import code_revision as revisions
    from app.services.project_revisions import _record_event

    tmp = Path(tempfile.mkdtemp(prefix="crawlo_template_"))
    try:
        root = render_project(tmp / ctx["package"], ctx)
        pack = revisions.pack_directory(str(root), out_dir=revisions.artifacts_dir() / ".tmp")
        try:
            rev, created = revisions.create_project_revision(
                db, project, pack, source="template",
                message=f"从模板创建（{TEMPLATE_NAME}）：包 {ctx['package']}，示例爬虫 {ctx['spider_name']}",
                created_by=created_by, discover=True,
            )
        finally:
            if pack.tmp_path.exists():
                pack.tmp_path.unlink(missing_ok=True)
        _record_event(db, project.id, "upload", project.current_revision_id, rev.id, actor)
        db.commit()
        return rev, created
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
