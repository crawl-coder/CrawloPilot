"""
上传目录服务
负责解析爬虫代码在上传目录下的存放位置。

V3 P0：删除了无调用方的项目级代码包上传 / 解压 / 列表 / 删除逻辑
（upload_code_package、_extract_archive、list_uploaded_files、
delete_uploaded_file、get_project_code_dir）。爬虫代码只存放在
project_{project_id}/spider_{spider_id}/ 下，不再回退到项目级目录。
"""
import os
import logging
from typing import Optional

from app.core.config import settings

logger = logging.getLogger(__name__)


class UploadService:
    """上传目录服务"""

    def __init__(self, upload_base_dir: str = None):
        """
        Args:
            upload_base_dir: 上传文件基础目录（默认取 settings.UPLOAD_DIR）
        """
        self.upload_base_dir = upload_base_dir or settings.UPLOAD_DIR
        os.makedirs(self.upload_base_dir, exist_ok=True)

    def get_spider_code_dir(self, project_id: int, spider_id: int) -> Optional[str]:
        """获取爬虫的代码目录：project_{project_id}/spider_{spider_id}/；不存在时返回 None"""
        spider_dir = os.path.join(self.upload_base_dir, f"project_{project_id}", f"spider_{spider_id}")
        if not os.path.exists(spider_dir):
            return None
        return spider_dir
