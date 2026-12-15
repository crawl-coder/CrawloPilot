// 本地 mock webhook：记录收到的请求体，供告警渠道"测试发送"与告警通知断言。
//   POST <任意路径>     记录 { path, headers, body, at }，返回 {"ok":true}
//   GET  /_requests     返回已记录的请求（?path=/xxx 只返回该路径）
//   DELETE /_requests   清空
import http from 'node:http'

const port = Number(process.argv[2] || 9151)
const received = []

const server = http.createServer((req, res) => {
  const url = new URL(req.url, `http://127.0.0.1:${port}`)
  if (url.pathname === '/_requests') {
    if (req.method === 'DELETE') {
      received.length = 0
      res.writeHead(204).end()
      return
    }
    const p = url.searchParams.get('path')
    const items = p ? received.filter((r) => r.path === p) : received
    res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify(items))
    return
  }
  const chunks = []
  req.on('data', (c) => chunks.push(c))
  req.on('end', () => {
    const raw = Buffer.concat(chunks).toString('utf8')
    let body = raw
    try { body = JSON.parse(raw) } catch { /* 非 JSON 原样记录 */ }
    received.push({ path: url.pathname, method: req.method, headers: req.headers, body, at: new Date().toISOString() })
    res.writeHead(200, { 'Content-Type': 'application/json' }).end('{"ok":true}')
  })
})

server.listen(port, '127.0.0.1', () => console.log(`mock webhook listening on ${port}`))
