"""
项目文件管理服务
提供文件浏览、读取、编辑等功能
"""
import os
from typing import List, Dict, Optional
from pathlib import Path
import logging
from datetime import datetime

logger = logging.getLogger(__name__)

# 二进制文件扩展名
BINARY_EXTENSIONS = {
    '.pyc', '.pyo', '.so', '.dll', '.exe',
    '.jpg', '.jpeg', '.png', '.gif', '.bmp', '.ico',
    '.zip', '.tar', '.gz', '.rar', '.7z',
    '.pdf', '.doc', '.docx', '.xls', '.xlsx',
    '.db', '.sqlite', '.sqlite3',
    '.class', '.jar', '.war'
}

# 允许编辑的文件类型
EDITABLE_EXTENSIONS = {
    '.py', '.js', '.ts', '.jsx', '.tsx',
    '.json', '.yaml', '.yml', '.xml', '.html', '.css',
    '.md', '.txt', '.rst', '.log',
    '.cfg', '.ini', '.conf', '.env',
    '.sh', '.bash', '.bat', '.cmd',
    '.sql', '.graphql', '.toml',
    '.dockerfile', '.gitignore', '.gitattributes'
}


def _nofollow_opener(path, flags):
    return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0))


def _nofollow_write_opener(path, flags):
    return os.open(path, flags | getattr(os, "O_NOFOLLOW", 0), 0o644)


class FileService:
    """文件管理服务"""
    
    def __init__(self, base_path: str):
        """
        初始化文件服务
        
        Args:
            base_path: 项目根目录路径
        """
        self.base_path = os.path.abspath(base_path)

        # 确保目录存在（代码目录本身不能是符号链接）
        if not os.path.isdir(self.base_path) or os.path.islink(self.base_path):
            raise ValueError(f"项目目录不存在: {self.base_path}")
        self.real_base = os.path.realpath(self.base_path)

    def _safe_path(self, relative_path: str, allow_root: bool = False) -> str:
        """
        安全路径转换（S5）

        - realpath + commonpath 判断目标是否在代码目录内（不再用字符串前缀比较：
          /x/spider_1 与 /x/spider_10 前缀相同）
        - 拒绝空路径 / 根目录（allow_root=True 时除外，仅文件树浏览使用）
        - 拒绝任何 .git 路径段（大小写不敏感：macOS 默认文件系统不区分大小写）
        - 拒绝路径上任何一级是符号链接
        - 拒绝空字节

        Args:
            relative_path: 相对路径
            allow_root: 是否允许指向代码目录本身

        Returns:
            绝对路径
        """
        rel = (relative_path or "").strip()
        if "\x00" in rel:
            raise ValueError("非法路径访问")
        rel = rel.replace("\\", "/")
        parts = [p for p in rel.split("/") if p not in ("", ".")]
        if any(p.lower() == ".git" for p in parts):
            raise ValueError("不允许访问 .git 目录")
        if os.path.isabs(rel) or any(p == ".." for p in parts):
            raise ValueError("非法路径访问")
        if not parts:
            if allow_root:
                return self.base_path
            raise ValueError("路径不能为空，也不能是代码根目录")

        # 逐级检查符号链接（存在的部分）
        current = self.base_path
        for part in parts:
            current = os.path.join(current, part)
            if os.path.islink(current):
                raise ValueError("不允许访问符号链接")

        full_path = os.path.join(self.base_path, *parts)
        real = os.path.realpath(full_path)
        if os.path.commonpath([self.real_base, real]) != self.real_base or real == self.real_base:
            raise ValueError("非法路径访问")
        return full_path

    def get_file_tree(self, relative_path: str = "", max_depth: int = 3) -> Dict:
        """
        获取文件树结构
        
        Args:
            relative_path: 相对路径
            max_depth: 最大深度
            
        Returns:
            文件树结构
        """
        try:
            target_path = self._safe_path(relative_path, allow_root=True)

            if not os.path.exists(target_path):
                return {"error": "路径不存在"}
            
            return self._build_tree(target_path, self.base_path, max_depth)
        except Exception as e:
            logger.error(f"Failed to get file tree: {e}")
            return {"error": str(e)}
    
    def _build_tree(self, path: str, base_path: str, max_depth: int, current_depth: int = 0) -> Dict:
        """
        递归构建文件树
        
        Args:
            path: 当前路径
            base_path: 基础路径
            max_depth: 最大深度
            current_depth: 当前深度
            
        Returns:
            文件树节点
        """
        name = os.path.basename(path)
        relative_path = os.path.relpath(path, base_path)

        # 不跟随符号链接（指向目录外的链接会把宿主机目录列出来）
        if os.path.islink(path) and current_depth > 0:
            return None

        # 跳过隐藏文件和常见忽略目录
        if name.startswith('.') and name not in ['.env', '.gitignore']:
            return None
        
        # 跳过常见忽略目录
        skip_dirs = {'node_modules', '__pycache__', '.git', '.venv', 'venv', 'env'}
        if os.path.isdir(path) and name in skip_dirs:
            return None
        
        # 跳过常见忽略文件
        skip_files = {
            'adaptive_fingerprints.db', 'fingerprints.db', 'requests.db',
            'scrapy.cfg',
            '.DS_Store', 'Thumbs.db',
            'run_exists_checker.py',
        }
        if name in skip_files:
            return None
        
        node = {
            "name": name,
            "path": relative_path,
            "type": "directory" if os.path.isdir(path) else "file"
        }
        
        if os.path.isdir(path):
            # 目录
            if current_depth < max_depth:
                children = []
                try:
                    items = sorted(os.listdir(path))
                    # 目录排在前面，文件排在后面
                    def _is_link(i):
                        return os.path.islink(os.path.join(path, i))
                    dirs = [i for i in items if not _is_link(i) and os.path.isdir(os.path.join(path, i))]
                    files = [i for i in items if not _is_link(i) and os.path.isfile(os.path.join(path, i))]
                    for item in dirs + files:
                        child_path = os.path.join(path, item)
                        child_node = self._build_tree(
                            child_path, base_path, max_depth, current_depth + 1
                        )
                        if child_node:
                            children.append(child_node)
                except PermissionError:
                    pass
                
                node["children"] = children
        else:
            # 文件
            try:
                stat = os.stat(path)
                node["size"] = stat.st_size
                node["extension"] = os.path.splitext(name)[1]
                node["modified_at"] = datetime.fromtimestamp(stat.st_mtime).isoformat()
            except:
                pass
        
        return node
    
    def read_file(self, relative_path: str) -> Dict:
        """
        读取文件内容
        
        Args:
            relative_path: 相对路径
            
        Returns:
            文件内容信息
        """
        try:
            target_path = self._safe_path(relative_path)
            
            if not os.path.exists(target_path):
                return {"error": "文件不存在"}
            
            if os.path.isdir(target_path):
                return {"error": "不能读取目录"}
            
            # 检查文件大小（限制1MB）
            file_size = os.path.getsize(target_path)
            if file_size > 1024 * 1024:
                return {"error": "文件太大（超过1MB）"}
            
            # 检查是否为二进制文件
            extension = os.path.splitext(target_path)[1].lower()
            is_binary = extension in BINARY_EXTENSIONS
            
            if is_binary:
                return {
                    "path": relative_path,
                    "content": "",
                    "encoding": "binary",
                    "size": file_size,
                    "is_binary": True
                }
            
            # 读取文件内容
            encodings = ['utf-8', 'gbk', 'gb2312', 'latin-1']
            content = None
            used_encoding = 'utf-8'
            
            with open(target_path, 'rb', opener=_nofollow_opener) as f:
                raw = f.read()
            for encoding in encodings:
                try:
                    content = raw.decode(encoding)
                    used_encoding = encoding
                    break
                except (UnicodeDecodeError, LookupError):
                    continue
            
            if content is None:
                return {
                    "path": relative_path,
                    "content": "",
                    "encoding": "unknown",
                    "size": file_size,
                    "is_binary": True
                }
            
            return {
                "path": relative_path,
                "content": content,
                "encoding": used_encoding,
                "size": file_size,
                "is_binary": False
            }
            
        except Exception as e:
            logger.error(f"Failed to read file: {e}")
            return {"error": str(e)}
    
    def write_file(self, relative_path: str, content: str) -> Dict:
        """
        写入文件内容
        
        Args:
            relative_path: 相对路径
            content: 文件内容
            
        Returns:
            操作结果
        """
        try:
            target_path = self._safe_path(relative_path)
            
            # 检查扩展名是否允许编辑
            extension = os.path.splitext(target_path)[1].lower()
            if extension and extension not in EDITABLE_EXTENSIONS:
                return {"success": False, "message": f"不支持编辑 {extension} 文件"}
            
            if os.path.isdir(target_path):
                return {"success": False, "message": "目标是目录"}

            # 确保父目录存在
            os.makedirs(os.path.dirname(target_path), exist_ok=True)

            # 写入文件（不跟随符号链接）
            with open(target_path, 'w', encoding='utf-8', opener=_nofollow_write_opener) as f:
                f.write(content)
            
            return {
                "success": True,
                "message": "文件保存成功",
                "data": {"path": relative_path, "size": len(content)}
            }
            
        except Exception as e:
            logger.error(f"Failed to write file: {e}")
            return {"success": False, "message": f"保存失败: {str(e)}"}
    
    def create_file(self, relative_path: str, is_directory: bool = False) -> Dict:
        """
        创建文件或目录
        
        Args:
            relative_path: 相对路径
            is_directory: 是否创建目录
            
        Returns:
            操作结果
        """
        try:
            target_path = self._safe_path(relative_path)
            
            if os.path.lexists(target_path):
                return {"success": False, "message": "文件/目录已存在"}
            
            if is_directory:
                os.makedirs(target_path, exist_ok=True)
                return {"success": True, "message": "目录创建成功"}
            else:
                # 确保父目录存在
                os.makedirs(os.path.dirname(target_path), exist_ok=True)
                Path(target_path).touch()
                return {"success": True, "message": "文件创建成功"}
                
        except Exception as e:
            logger.error(f"Failed to create: {e}")
            return {"success": False, "message": f"创建失败: {str(e)}"}
    
    def delete_file(self, relative_path: str) -> Dict:
        """
        删除文件或目录
        
        Args:
            relative_path: 相对路径
            
        Returns:
            操作结果
        """
        try:
            target_path = self._safe_path(relative_path)
            
            if not os.path.lexists(target_path):
                return {"success": False, "message": "文件/目录不存在"}

            if os.path.isdir(target_path) and not os.path.islink(target_path):
                import shutil
                shutil.rmtree(target_path)
            else:
                os.remove(target_path)
            
            return {"success": True, "message": "删除成功"}
            
        except Exception as e:
            logger.error(f"Failed to delete: {e}")
            return {"success": False, "message": f"删除失败: {str(e)}"}
    
    def rename_file(self, old_relative_path: str, new_name: str) -> Dict:
        """
        重命名文件或目录
        
        Args:
            old_relative_path: 原相对路径
            new_name: 新名称
            
        Returns:
            操作结果
        """
        try:
            old_path = self._safe_path(old_relative_path)

            if not os.path.exists(old_path):
                return {"success": False, "message": "文件/目录不存在"}

            # 新名字只能是单个路径段，并且同样经过 _safe_path 校验
            new_name = (new_name or "").strip()
            if not new_name or "/" in new_name or "\\" in new_name or new_name in (".", ".."):
                return {"success": False, "message": "新名称非法"}
            old_rel_parent = os.path.dirname(os.path.relpath(old_path, self.base_path))
            new_path = self._safe_path(os.path.join(old_rel_parent, new_name))

            if os.path.lexists(new_path):
                return {"success": False, "message": "目标名称已存在"}
            
            os.rename(old_path, new_path)
            
            return {"success": True, "message": "重命名成功"}
            
        except Exception as e:
            logger.error(f"Failed to rename: {e}")
            return {"success": False, "message": f"重命名失败: {str(e)}"}
