"""爬虫静态发现（V3 P3，计划 4.2 / 6.2）

**不执行用户代码**（不在控制面 import 爬虫包、不调用 `crawlo list`）：
- 从代码包（或目录）读 ``crawlo.cfg`` → settings 模块（如 ``pkg.settings``）；
- AST 解析 settings.py 里的 ``SPIDER_MODULES`` 字面量（默认 ``<project_package>.spiders``）；
- 扫描这些模块下的 ``*.py``，用 AST 找继承名以 ``Spider`` 结尾的类；
- 读取类属性 ``name`` / ``allowed_domains`` 的字面量。

同名爬虫以最后出现的定义为准，并在 check_result.duplicates 中标注。
"""
from __future__ import annotations

import ast
import configparser
import logging
import os
import re
import tarfile
from typing import Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

MAX_PARSE_BYTES = 2 * 1024 * 1024
_SKIP_DIRS = {"__pycache__", ".git", ".venv", "venv", "node_modules"}


class _Source:
    """代码包 / 目录的统一只读访问（成员路径相对代码根，posix 分隔）"""

    def names(self) -> List[str]:
        raise NotImplementedError

    def read(self, name: str) -> Optional[bytes]:
        raise NotImplementedError


class _TarSource(_Source):
    def __init__(self, path):
        self._tar = tarfile.open(path, "r:gz")
        self._members = {}
        for m in self._tar.getmembers():
            name = m.name.replace("\\", "/")
            if name.startswith("./"):
                name = name[2:]
            if name.startswith("code/"):
                name = name[len("code/"):]
            elif name == "code":
                continue
            if m.isfile() and name:
                self._members[name] = m

    def close(self):
        try:
            self._tar.close()
        except Exception:
            pass

    def names(self) -> List[str]:
        return sorted(self._members)

    def read(self, name: str) -> Optional[bytes]:
        m = self._members.get(name)
        if m is None or m.size > MAX_PARSE_BYTES:
            return None
        f = self._tar.extractfile(m)
        if f is None:
            return None
        with f:
            return f.read()


class _DirSource(_Source):
    def __init__(self, root: str):
        self.root = os.path.abspath(root)
        self._names = []
        for cur, dirs, files in os.walk(self.root):
            dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS and not d.startswith("."))
            for f in sorted(files):
                full = os.path.join(cur, f)
                if os.path.islink(full):
                    continue
                rel = os.path.relpath(full, self.root).replace(os.sep, "/")
                self._names.append(rel)

    def names(self) -> List[str]:
        return sorted(self._names)

    def read(self, name: str) -> Optional[bytes]:
        path = os.path.join(self.root, *name.split("/"))
        try:
            if os.path.getsize(path) > MAX_PARSE_BYTES:
                return None
            with open(path, "rb") as f:
                return f.read()
        except OSError:
            return None


class _MappingSource(_Source):
    def __init__(self, files: Dict[str, object]):
        self._files = {}
        for name, data in (files or {}).items():
            key = str(name).replace("\\", "/")
            while key.startswith("./"):
                key = key[2:]
            if key.startswith("code/"):
                key = key[len("code/"):]
            if isinstance(data, str):
                data = data.encode("utf-8")
            self._files[key] = data or b""

    def names(self) -> List[str]:
        return sorted(self._files)

    def read(self, name: str) -> Optional[bytes]:
        return self._files.get(name)


def _decode(data: Optional[bytes]) -> Optional[str]:
    if data is None:
        return None
    for enc in ("utf-8", "utf-8-sig", "gbk", "latin-1"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return None


def _parse_crawlo_cfg(text: str) -> Optional[str]:
    """返回 settings 模块名（如 hello_crawlo.settings）；解析不了返回 None"""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(text or "")
    except Exception:
        parser = None
    if parser is not None:
        for section in parser.sections():
            for key in ("default", "settings", "settings_module"):
                val = parser.get(section, key, fallback=None)
                if val and val.strip():
                    val = val.strip().strip("'\"")
                    if val:
                        return val
        # 只有 DEFAULT 段 / 无段名的写法
        for key in ("default", "settings", "settings_module"):
            val = parser.defaults().get(key)
            if val and str(val).strip():
                return str(val).strip().strip("'\"")
    # 容错：形如 "default = pkg.settings" 的裸行
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        if key.strip().lower() in ("default", "settings", "settings_module"):
            val = val.strip().strip("'\"")
            if val:
                return val
    return None


def _literal_spider_modules(tree: ast.AST) -> Optional[List[str]]:
    """AST 找顶层 SPIDER_MODULES = [...] 字面量（取最后一次赋值）；找不到返回 None"""
    found = None
    for node in getattr(tree, "body", []):
        value = None
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "SPIDER_MODULES" for t in node.targets):
            value = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) \
                and node.target.id == "SPIDER_MODULES":
            value = node.value
        if value is not None:
            try:
                lit = ast.literal_eval(value)
            except Exception:
                continue
            if isinstance(lit, (list, tuple)) and all(isinstance(x, str) for x in lit):
                found = [x.strip() for x in lit if x.strip()]
    return found


def _base_name(base: ast.AST) -> Optional[str]:
    if isinstance(base, ast.Name):
        return base.id
    if isinstance(base, ast.Attribute):
        return base.attr
    return None


def _class_literals(node: ast.ClassDef) -> Tuple[Optional[str], Optional[List[str]]]:
    name = None
    domains = None
    for stmt in node.body:
        targets = []
        value = None
        if isinstance(stmt, ast.Assign):
            targets, value = stmt.targets, stmt.value
        elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
            targets, value = [stmt.target], stmt.value
        for t in targets:
            if not isinstance(t, ast.Name):
                continue
            if t.id == "name":
                try:
                    lit = ast.literal_eval(value)
                except Exception:
                    lit = None
                if isinstance(lit, str):
                    name = lit
            elif t.id == "allowed_domains":
                try:
                    lit = ast.literal_eval(value)
                except Exception:
                    lit = None
                if isinstance(lit, (list, tuple)) and all(isinstance(x, str) for x in lit):
                    domains = list(lit)
    return name, domains


def _find_settings(source: _Source, names: List[str], warnings: List[str]):
    cfg_text = _decode(source.read("crawlo.cfg"))
    if cfg_text is None:
        return None, None, None
    settings_mod = _parse_crawlo_cfg(cfg_text)
    settings_path = None
    if settings_mod:
        cand = settings_mod.replace(".", "/") + ".py"
        if cand in names:
            settings_path = cand
        else:
            warnings.append(f"crawlo.cfg 指向的 settings 模块 {settings_mod} 不存在：{cand}")
    if settings_path is None:
        # 兜底：根目录 settings.py 或唯一的一层子目录 settings.py
        candidates = [n for n in names if n == "settings.py" or (n.count("/") == 1 and n.endswith("/settings.py"))]
        if len(candidates) == 1:
            settings_path = candidates[0]
            if not settings_mod:
                settings_mod = settings_path[:-3].replace("/", ".")
    return settings_mod, settings_path, cfg_text


def _resolve_spider_modules(source: _Source, names: List[str], spider_modules: Iterable[str]) -> List[str]:
    """把模块路径（pkg.spiders / pkg.spiders.mod / pkg.spiders.*）展开为 .py 文件列表"""
    name_set = set(names)
    out: List[str] = []
    seen = set()
    for entry in spider_modules:
        entry = (entry or "").strip()
        if not entry:
            continue
        if entry.endswith(".*"):
            base = entry[:-2].replace(".", "/")
            files = [n for n in names if n.startswith(base + "/") and n.endswith(".py")]
        elif entry.endswith("*"):
            base = entry[:-1].rstrip(".").replace(".", "/")
            files = [n for n in names if n.startswith(base + "/") and n.endswith(".py")]
        else:
            module_path = entry.replace(".", "/")
            file_path = module_path + ".py"
            if file_path in name_set:
                files = [file_path]
            else:
                files = [n for n in names
                         if n.startswith(module_path + "/") and n.endswith(".py")]
            if not files and "." in entry:
                # 容错：包根被拍平/包名与目录不一致时，退回去掉第一段包名后的路径
                alt = entry.split(".", 1)[1].replace(".", "/")
                alt_file = alt + ".py"
                if alt_file in name_set:
                    files = [alt_file]
                elif alt:
                    files = [n for n in names if n.startswith(alt + "/") and n.endswith(".py")]
        for f in sorted(files):
            if os.path.basename(f) == "__init__.py":
                continue
            if any(part in _SKIP_DIRS for part in f.split("/")[:-1]):
                continue
            if f not in seen:
                seen.add(f)
                out.append(f)
    return out


def _parse_settings_versions(settings_text: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    req = None
    # crawlo_version 从 settings 里的 CRAWLO_VERSION? 或 requirements 里解析
    if settings_text:
        m = re.search(r"CRAWLO_VERSION\s*=\s*['\"]([^'\"]+)['\"]", settings_text)
        if m:
            req = m.group(1)
    return None, req


def _detect_runtime_versions(source: _Source, settings_text: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
    crawlo_version = None
    if settings_text:
        _, v = _parse_settings_versions(settings_text)
        crawlo_version = v
    req_text = _decode(source.read("requirements.txt"))
    if req_text and not crawlo_version:
        for line in req_text.splitlines():
            line = line.split("#", 1)[0].strip()
            if re.match(r"^crawlo(\[.*\])?\s*(==|~=|>=|<=|>|<)?\s*([0-9][0-9A-Za-z.\-+]*)", line, re.I):
                m = re.match(r"^crawlo(\[.*\])?\s*(==|~=|>=|<=|>|<)?\s*([0-9][0-9A-Za-z.\-+]*)", line, re.I)
                crawlo_version = m.group(3) if m and m.group(3) else None
                if crawlo_version:
                    break
    python_version = None
    pv = _decode(source.read(".python-version"))
    if pv:
        python_version = pv.strip().splitlines()[0].strip()[:32] or None
    if not python_version:
        pyproject = _decode(source.read("pyproject.toml"))
        if pyproject:
            m = re.search(r"""requires-python\s*=\s*["']([^"']+)["']""", pyproject)
            if m:
                python_version = m.group(1).strip()[:32]
    return python_version, crawlo_version


def _discover(source: _Source) -> dict:
    warnings: List[str] = []
    errors: List[str] = []
    names = source.names()
    check: dict = {"ok": True, "crawlo_cfg": "crawlo.cfg" in names, "spider_modules": [],
                   "warnings": warnings, "errors": errors, "duplicates": []}
    settings_mod, settings_path, _cfg = _find_settings(source, names, warnings)
    settings_text = _decode(source.read(settings_path)) if settings_path else None
    package = None
    if settings_mod:
        package = settings_mod.split(".")[0]
    elif settings_path and "/" in settings_path:
        package = settings_path.split("/")[0]
    if settings_path is None and "crawlo.cfg" in names:
        errors.append("crawlo.cfg 指向的 settings 模块不存在，无法确定 SPIDER_MODULES")
    if settings_path is None and "crawlo.cfg" not in names:
        errors.append("代码包缺少 crawlo.cfg")

    spider_modules = None
    if settings_text is not None:
        try:
            tree = ast.parse(settings_text, filename=settings_path or "settings.py")
            spider_modules = _literal_spider_modules(tree)
        except SyntaxError as e:
            errors.append(f"settings 语法错误：{settings_path}: {e}")
    if spider_modules is None:
        if package:
            spider_modules = [f"{package}.spiders"]
            if settings_text is not None:
                warnings.append(f"settings 未声明 SPIDER_MODULES，使用默认 {package}.spiders")
        else:
            # 找不到包名时尝试根目录 spiders / 任意一层 spiders
            spider_modules = [m for m in ("spiders",) if any(
                n.startswith("spiders/") and n.endswith(".py") for n in names)]
            if not spider_modules:
                parent_dirs = sorted({n.split("/")[0] for n in names if n.count("/") >= 2 and n.endswith(".py")})
                spider_modules = [f"{d}.spiders" for d in parent_dirs]
    check["spider_modules"] = list(spider_modules or [])

    files = _resolve_spider_modules(source, names, spider_modules or [])
    raw_entries: List[dict] = []
    for rel in files:
        text = _decode(source.read(rel))
        if text is None:
            warnings.append(f"跳过无法读取或过大的文件：{rel}")
            continue
        try:
            tree = ast.parse(text, filename=rel)
        except SyntaxError as e:
            warnings.append(f"跳过语法错误的文件 {rel}: {e}")
            continue
        module = rel[:-3].replace("/", ".")
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            bases = [_base_name(b) or "" for b in node.bases]
            if not any(b.endswith("Spider") for b in bases):
                continue
            name, domains = _class_literals(node)
            if not name:
                warnings.append(f"跳过没有 name 字面量的爬虫类 {module}.{node.name}")
                continue
            raw_entries.append({
                "name": name,
                "class": node.name,
                "module": module,
                "allowed_domains": domains or [],
            })

    by_name: Dict[str, dict] = {}
    order: List[str] = []
    all_modules: Dict[str, List[str]] = {}
    for entry in raw_entries:
        n = entry["name"]
        all_modules.setdefault(n, []).append(entry["module"])
        if n not in by_name:
            order.append(n)
        by_name[n] = entry  # 同名以最后出现的定义为准
    duplicates = [
        {"name": n, "modules": modules, "kept": by_name[n]["module"]}
        for n, modules in all_modules.items() if len(modules) > 1
    ]
    if duplicates:
        warnings.append("同名爬虫冲突：" + ", ".join(d["name"] for d in duplicates))
    check["duplicates"] = duplicates
    check["count"] = len(order)
    if not order:
        warnings.append("未发现任何 Spider 子类")
    check["ok"] = not errors

    python_version, crawlo_version = _detect_runtime_versions(source, settings_text)
    return {
        "spiders": [by_name[n] for n in order],
        "duplicates": duplicates,
        "warnings": warnings,
        "errors": errors,
        "check_result": check,
        "python_version": python_version,
        "crawlo_version": crawlo_version,
    }


def analyze_artifact(artifact_path) -> dict:
    """从确定性代码包（tar.gz，顶层 code/）静态发现爬虫"""
    source = _TarSource(str(artifact_path))
    try:
        return _discover(source)
    finally:
        source.close()


def discover_spiders_from_dir(code_dir: str) -> dict:
    return _discover(_DirSource(code_dir))


def discover_spiders_from_files(files: Dict[str, object]) -> dict:
    return _discover(_MappingSource(files))
