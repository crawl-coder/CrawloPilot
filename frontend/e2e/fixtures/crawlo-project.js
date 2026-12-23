// 现场生成 E2E 用的 Crawlo 项目压缩包（以仓库 examples/hello_crawlo 为模板，起始地址改为本地演示站点）。
//
// 演示站点（Crawlo examples/simple_quickstart/demo_server.py）：
//   /CATList-2800-8100-ee-1.html  列表页（3 条新闻链接）   /news/<id>  详情页
//
// 爬虫种类：
//   ok      列表页 → 3 个详情页，产出 3 条 item（成功）
//   fail    start_requests 抛异常（失败 / 告警流程）
//   slow    逐个请求 /news/1..N，DOWNLOAD_DELAY 较大，用于停止 / 断点续爬
//   secret  打印环境变量 E2E_SECRET 的值（验证日志打码）与其 SHA-256 前 16 位，并产出 1 条 item
//   degrade 分布式：第一个启动的 worker 故意失败、其余成功（降级成功）
//   pausable 12 页、每页间隔 1 秒（约 15 秒），用于暂停 / 恢复后继续完成
//   deadletter 请求 3 个必然连接失败的地址，分布式运行时进入死信流
//   tagged  打印 E2E_CODE_TAG=<压缩包 tag>（验证运行使用的代码版本）
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { E2E_ROOT } from '../stack/stack.js'

const SPIDER_CODE = {
  ok: (name, cls, base) => `
from crawlo import Request, Spider

from ..items import PageItem


class ${cls}(Spider):
    name = '${name}'
    start_urls = ['${base}/CATList-2800-8100-ee-1.html']

    def parse(self, response):
        for href in response.xpath('//div[@class="model_right model_right2"]/h3/a/@href').getall():
            yield Request(response.urljoin(href), callback=self.parse_detail)

    def parse_detail(self, response):
        yield PageItem(title=response.xpath('//h1/text()').get(default=''), url=response.url)
`,
  fail: (name, cls) => `
from crawlo import Spider


class ${cls}(Spider):
    name = '${name}'

    def start_requests(self):
        raise RuntimeError('e2e: 故意失败的爬虫')
`,
  slow: (name, cls, base) => `
from crawlo import Request, Spider

from ..items import PageItem


class ${cls}(Spider):
    name = '${name}'
    custom_settings = {'DOWNLOAD_DELAY': 1.0, 'CONCURRENCY': 1}

    def start_requests(self):
        for i in range(1, 121):
            yield Request('${base}/news/%d' % i, callback=self.parse)

    def parse(self, response):
        yield PageItem(title=response.xpath('//h1/text()').get(default=''), url=response.url)
`,
  secret: (name, cls, base) => `
import hashlib
import os

from crawlo import Spider

from ..items import PageItem


class ${cls}(Spider):
    name = '${name}'
    start_urls = ['${base}/news/7']

    def parse(self, response):
        print('E2E_SECRET=' + os.environ.get('E2E_SECRET', '<unset>'), flush=True)
        # 值本身在日志里被打码：另打印其 SHA-256 前 16 位，用于验证运行拿到的是哪个值（密钥轮换）
        print('E2E_SECRET_SHA=' + hashlib.sha256(os.environ.get('E2E_SECRET', '').encode()).hexdigest()[:16], flush=True)
        self.logger.info('E2E_SECRET in log: %s', os.environ.get('E2E_SECRET', '<unset>'))
        yield PageItem(title=response.xpath('//h1/text()').get(default=''), url=response.url)
`,
  // 可暂停：12 个页面、每页间隔 1 秒（约 15 秒爬完），用于暂停 / 恢复后继续完成
  pausable: (name, cls, base) => `
from crawlo import Request, Spider

from ..items import PageItem


class ${cls}(Spider):
    name = '${name}'
    custom_settings = {'DOWNLOAD_DELAY': 1.0, 'CONCURRENCY': 1}

    def start_requests(self):
        for i in range(1, 13):
            yield Request('${base}/news/%d' % i, callback=self.parse)

    def parse(self, response):
        print('E2E_PAGE ' + response.url, flush=True)
        yield PageItem(title=response.xpath('//h1/text()').get(default=''), url=response.url)
`,
  // 分布式降级：同一次运行的多个 worker 里，第一个抢到锁文件的 worker 故意失败，其余正常爬完
  // （锁文件按包名 + 运行 PROJECT_NAME 区分，放在系统临时目录，运行结束后无需清理）
  degrade: (name, cls, base) => `
import os
import tempfile

from crawlo import Request, Spider

from ..items import PageItem


class ${cls}(Spider):
    name = '${name}'

    def start_requests(self):
        ns = str(self.crawler.settings.get('PROJECT_NAME') or 'x')
        lock = os.path.join(tempfile.gettempdir(), 'e2e-degrade-%s-%s.lock' % (__name__.split('.')[0], ns))
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.close(fd)
        except FileExistsError:
            pass
        else:
            raise RuntimeError('e2e: 该 worker 故意失败（分布式降级）')
        for i in range(1, 4):
            yield Request('${base}/news/%d' % i, callback=self.parse)

    def parse(self, response):
        yield PageItem(title=response.xpath('//h1/text()').get(default=''), url=response.url)
`,
  // 死信：请求 3 个必然连接失败的地址（重试次数很少），分布式运行时该请求进入 Crawlo 死信流
  deadletter: (name, cls, base) => `
from crawlo import Request, Spider

from ..items import PageItem


class ${cls}(Spider):
    name = '${name}'
    custom_settings = {'MAX_RETRY_TIMES': 1, 'DOWNLOAD_TIMEOUT': 3}

    def start_requests(self):
        yield Request('${base}/news/2', callback=self.parse)
        for i in range(1, 4):
            yield Request('http://127.0.0.1:1/e2e-dead-letter-%d' % i, callback=self.parse)

    def parse(self, response):
        yield PageItem(title=response.xpath('//h1/text()').get(default=''), url=response.url)
`,
  // 打印版本标记（生成压缩包时的 tag），用于验证运行使用了哪个代码版本
  tagged: (name, cls, base, tag) => `
from crawlo import Spider

from ..items import PageItem


class ${cls}(Spider):
    name = '${name}'
    start_urls = ['${base}/news/5']

    def parse(self, response):
        print('E2E_CODE_TAG=${tag}', flush=True)
        yield PageItem(title=response.xpath('//h1/text()').get(default=''), url=response.url)
`
}

/** 生成文件放在栈的临时目录里（随栈一起删除）；取不到时放在 E2E 临时目录根下 */
function workDir() {
  const file = process.env.E2E_STACK_STATE
  if (file && fs.existsSync(file)) {
    const tmp = JSON.parse(fs.readFileSync(file, 'utf8')).tmp
    if (tmp && fs.existsSync(tmp)) return tmp
  }
  fs.mkdirSync(E2E_ROOT, { recursive: true })
  return E2E_ROOT
}

function className(name) {
  return name.split(/[^a-zA-Z0-9]/).filter(Boolean).map((s) => s[0].toUpperCase() + s.slice(1)).join('') + 'Spider'
}

/**
 * 生成 Crawlo 项目压缩包（zip），返回文件路径。
 * @param {object} opts
 * @param {string} opts.pkg       Python 包名（项目名），如 e2e_abc
 * @param {Array<{name: string, kind: 'ok'|'fail'|'slow'|'secret'|'pausable'|'degrade'|'deadletter'|'tagged'}>} opts.spiders
 * @param {string} opts.demoUrl   演示站点地址
 * @param {string} [opts.tag]     文件名后缀（区分版本）
 */
export function buildCrawloProject({ pkg, spiders, demoUrl, tag = 'v1' }) {
  const root = fs.mkdtempSync(path.join(workDir(), 'proj-'))
  const projDir = path.join(root, 'src')
  const files = {
    'crawlo.cfg': `[settings]\ndefault = ${pkg}.settings\n`,
    'requirements.txt': '# e2e 项目：crawlo 由运行环境提供\n',
    [`${pkg}/__init__.py`]: '',
    [`${pkg}/items.py`]: 'from crawlo.items import Item, Field\n\n\nclass PageItem(Item):\n    title = Field(default="")\n    url = Field(desc="页面地址")\n',
    [`${pkg}/settings.py`]: `PROJECT_NAME = '${pkg}'\nRUN_MODE = 'standalone'\nCONCURRENCY = 2\nDOWNLOAD_DELAY = 0\nDOWNLOADER = 'crawlo.downloader.AioHttpDownloader'\nSPIDER_MODULES = ['${pkg}.spiders']\nLOG_LEVEL = 'INFO'\n# ${tag}\n`,
    [`${pkg}/spiders/__init__.py`]: ''
  }
  for (const s of spiders) {
    files[`${pkg}/spiders/${s.name}.py`] = SPIDER_CODE[s.kind](s.name, className(s.name), demoUrl, tag).trimStart()
  }
  for (const [rel, content] of Object.entries(files)) {
    const p = path.join(projDir, rel)
    fs.mkdirSync(path.dirname(p), { recursive: true })
    fs.writeFileSync(p, content)
  }
  const zipPath = path.join(root, `${pkg}-${tag}.zip`)
  // 用 Python 标准库 zipfile 打包（压缩包根目录即项目根，含 crawlo.cfg）
  const python = process.env.CRAWLOPILOT_PYTHON || 'python3'
  execFileSync(python, ['-I', '-c', [
    'import os, sys, zipfile',
    'src, out = sys.argv[1], sys.argv[2]',
    'with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:',
    '    for d, _, fs in os.walk(src):',
    '        for f in fs:',
    '            p = os.path.join(d, f); z.write(p, os.path.relpath(p, src))'
  ].join('\n'), projDir, zipPath])
  return zipPath
}
