# -*- coding: UTF-8 -*-
"""
hello_crawlo 项目配置（最小版，由 `crawlo startproject hello_crawlo minimal` 生成后精简）

注意：不要在这里写数据库口令、Webhook、手机号等凭据。
需要时从环境变量读取，例如 os.environ.get("MYSQL_PASSWORD", "")。
"""

PROJECT_NAME = 'hello_crawlo'
RUN_MODE = 'standalone'      # 单机：内存队列与内存去重，不依赖 Redis
CONCURRENCY = 2
DOWNLOAD_DELAY = 1.0

DOWNLOADER = 'crawlo.downloader.AioHttpDownloader'

SPIDER_MODULES = ['hello_crawlo.spiders']

# 日志输出到标准输出，由平台采集；不写本地日志文件
LOG_LEVEL = 'INFO'
