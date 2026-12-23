// 本地 HTTPS Git 服务器（仅 E2E）：自签证书 + `git http-backend`（智能 HTTP 协议，只读克隆 / 拉取）。
// 后端只接受 https / ssh 的 Git 地址，E2E 栈用它测 Git 型项目的同步 / 自动同步；
// 后端进程通过 GIT_SSL_CAINFO 只信任这张测试证书（仅测试栈的环境变量，不改系统设置）。
//
// 用法：node git-https-server.js <port> <reposRoot> <certFile> <keyFile>
//   仓库：<reposRoot>/<name>.git（裸仓库）→ https://127.0.0.1:<port>/<name>.git
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import https from 'node:https'

const [port, reposRoot, certFile, keyFile] = process.argv.slice(2)

const server = https.createServer({ cert: fs.readFileSync(certFile), key: fs.readFileSync(keyFile) }, (req, res) => {
  const url = new URL(req.url, `https://127.0.0.1:${port}`)
  // 只开放拉取（upload-pack）；不允许推送
  if (url.pathname.endsWith('/git-receive-pack') || url.searchParams.get('service') === 'git-receive-pack') {
    res.writeHead(403).end('read only')
    return
  }
  const cgi = spawn('git', ['http-backend'], {
    env: {
      PATH: process.env.PATH,
      GIT_PROJECT_ROOT: reposRoot,
      GIT_HTTP_EXPORT_ALL: '1',
      REQUEST_METHOD: req.method,
      PATH_INFO: decodeURIComponent(url.pathname),
      QUERY_STRING: url.search.slice(1),
      CONTENT_TYPE: req.headers['content-type'] || '',
      CONTENT_LENGTH: req.headers['content-length'] || '',
      HTTP_CONTENT_ENCODING: req.headers['content-encoding'] || '',
      GIT_PROTOCOL: req.headers['git-protocol'] || '',
      REMOTE_ADDR: req.socket.remoteAddress || '127.0.0.1',
      SERVER_PROTOCOL: 'HTTP/1.1'
    },
    stdio: ['pipe', 'pipe', 'inherit']
  })
  req.pipe(cgi.stdin)
  // 解析 CGI 输出：头部（含 Status:）与正文之间以空行分隔
  let buf = Buffer.alloc(0)
  let headersDone = false
  cgi.stdout.on('data', (chunk) => {
    if (headersDone) { res.write(chunk); return }
    buf = Buffer.concat([buf, chunk])
    let sep = buf.indexOf('\r\n\r\n')
    let sepLen = 4
    if (sep < 0) { sep = buf.indexOf('\n\n'); sepLen = 2 }
    if (sep < 0) return
    const head = buf.subarray(0, sep).toString('utf8')
    let status = 200
    const headers = {}
    for (const line of head.split(/\r?\n/)) {
      const i = line.indexOf(':')
      if (i < 0) continue
      const k = line.slice(0, i).trim()
      const v = line.slice(i + 1).trim()
      if (k.toLowerCase() === 'status') status = parseInt(v, 10) || 200
      else headers[k] = v
    }
    headersDone = true
    res.writeHead(status, headers)
    res.write(buf.subarray(sep + sepLen))
  })
  cgi.on('close', () => res.end())
  cgi.on('error', () => { if (!res.headersSent) res.writeHead(500); res.end() })
})

server.listen(Number(port), '127.0.0.1', () => console.log(`git https server listening on ${port}`))
