"""
爬虫代码目录定位

代码目录固定为 {UPLOAD_DIR}/project_{project_id}/spider_{spider_id}。
不做任何回退：旧的 UploadService.get_spider_code_dir 在爬虫目录不存在时会回退到
"项目下最新的目录"，可能是相邻爬虫的目录（B.3：文件接口能读到相邻爬虫的目录）。
"""
import os
from typing import Optional

from app.core.config import settings


def spider_code_path(project_id: int, spider_id: int) -> str:
    """爬虫代码目录的绝对路径（不保证存在）"""
    base = os.path.abspath(settings.UPLOAD_DIR)
    return os.path.join(base, f"project_{int(project_id)}", f"spider_{int(spider_id)}")


def existing_spider_code_dir(project_id: int, spider_id: int) -> Optional[str]:
    """存在且是真实目录（不是符号链接）时返回路径，否则返回 None"""
    path = spider_code_path(project_id, spider_id)
    if os.path.isdir(path) and not os.path.islink(path):
        return path
    return None
