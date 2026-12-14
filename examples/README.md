# 示例爬虫项目

`hello_crawlo/` 是一个最小的 Crawlo 1.8 项目，由
`crawlo startproject hello_crawlo minimal` 与 `crawlo genspider hello example.com`
生成后精简而来。它只抓取占位站点 `https://example.com/` 的页面标题，用来验证
「上传代码 → 运行 → 看日志」这条链路。

> 示例中不包含任何凭据。真实项目中的数据库口令、Webhook、手机号等，请从环境变量读取，
> 不要写进 `settings.py`，更不要提交到仓库。

## 目录结构

```text
hello_crawlo/
├── crawlo.cfg              # Crawlo 以此定位项目根目录（必须在压缩包根部）
├── requirements.txt        # 项目自身的额外依赖（可为空）
└── hello_crawlo/
    ├── settings.py         # RUN_MODE = 'standalone'，不依赖 Redis
    ├── items.py
    └── spiders/
        └── hello.py        # name = 'hello'
```

## 本地运行

要求 Python 3.12 与 Crawlo ≥ 1.7.5（推荐 1.8）：

```bash
pip install "crawlo>=1.7.5"
cd examples/hello_crawlo
crawlo list          # 应列出 hello
crawlo check hello   # 静态检查，不发请求
crawlo run hello     # 实际抓取 example.com
```

## 打包并上传到平台

1. 打包。`crawlo.cfg` 要在压缩包根目录；只有一层外层目录时平台会自动去掉这一层，
   所以下面两种方式都可以：

   ```bash
   cd examples
   zip -r hello_crawlo.zip hello_crawlo -x '*/__pycache__/*' '*/logs/*'
   # 或
   tar czf hello_crawlo.tar.gz --exclude='__pycache__' --exclude='logs' hello_crawlo
   ```

   支持 `.zip` / `.tar` / `.tar.gz` / `.tar.bz2`，单个文件不超过 100 MB。

2. 在平台中：项目 → 新建爬虫：
   - 爬虫名填 `hello`（必须与 Spider 类的 `name` 一致）；
   - 代码来源选「本地上传」，选择打好的压缩包；
   - 入口文件留空，平台会执行 `crawlo run hello`。
3. 创建完成时压缩包会随之上传并解压。注意：爬虫的代码目录非空时平台会拒绝再次上传（不覆盖已有代码）。
4. 点击「运行」，在任务详情页查看日志与统计。

只想换成自己的站点时，修改 `spiders/hello.py` 中的 `allowed_domains` 与 `start_urls`，
以及 `parse()` 的解析逻辑即可。
