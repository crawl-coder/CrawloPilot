// 本地 mock webhook（+ 可选 mock SMTP）：记录收到的请求体，供告警渠道"测试发送"与告警通知断言。
//   POST <任意路径>     记录 { path, headers, query, body, at }，返回 {"ok":true}
//                      （钉钉 / 飞书 / 企微渠道的 webhook 也指向这里：返回体不带 errcode，视为成功）
//   GET  /_requests     返回已记录的请求（?path=/xxx 只返回该路径）
//   DELETE /_requests   清空
// 第二个参数给出 SMTP 端口时同时起一个最小 SMTP 服务（不加密、不认证）：收到的邮件记为
//   { path: '/_smtp', from, to: [...], data, subject, at }，同样用 GET /_requests?path=/_smtp 查询
import http from 'node:http'
import net from 'node:net'

const port = Number(process.argv[2] || 9151)
const smtpPort = Number(process.argv[3] || 0)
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
    received.push({
      path: url.pathname, method: req.method, headers: req.headers,
      query: Object.fromEntries(url.searchParams), body, at: new Date().toISOString()
    })
    res.writeHead(200, { 'Content-Type': 'application/json' }).end('{"ok":true}')
  })
})

server.listen(port, '127.0.0.1', () => console.log(`mock webhook listening on ${port}`))

/** 解码 MIME encoded-word（=?utf-8?b?...?= / =?utf-8?q?...?=），用于记录邮件主题 */
function decodeWords(s) {
  return s.replace(/=\?([^?]+)\?([bqBQ])\?([^?]*)\?=/g, (_, _cs, enc, text) => {
    if (enc.toLowerCase() === 'b') return Buffer.from(text, 'base64').toString('utf8')
    return Buffer.from(text.replace(/_/g, ' ').replace(/=([0-9A-Fa-f]{2})/g, (_m, h) => String.fromCharCode(parseInt(h, 16))), 'latin1').toString('utf8')
  }).replace(/\?=\s+=\?/g, '')
}

if (smtpPort) {
  const smtp = net.createServer((sock) => {
    let buf = ''
    let inData = false
    let mail = { from: null, to: [], data: '' }
    const reply = (line) => sock.write(`${line}\r\n`)
    reply('220 e2e-mock-smtp ready')
    sock.on('data', (chunk) => {
      buf += chunk.toString('utf8')
      for (;;) {
        if (inData) {
          const end = buf.indexOf('\r\n.\r\n')
          if (end < 0) return
          mail.data = buf.slice(0, end).replace(/\r\n\.\./g, '\r\n.')
          buf = buf.slice(end + 5)
          inData = false
          const subj = /^Subject:\s*(.*(?:\r\n[ \t].*)*)/mi.exec(mail.data)
          received.push({
            path: '/_smtp', from: mail.from, to: mail.to, data: mail.data,
            subject: subj ? decodeWords(subj[1].replace(/\r\n[ \t]/g, ' ')) : '', at: new Date().toISOString()
          })
          mail = { from: null, to: [], data: '' }
          reply('250 OK queued')
          continue
        }
        const nl = buf.indexOf('\r\n')
        if (nl < 0) return
        const line = buf.slice(0, nl)
        buf = buf.slice(nl + 2)
        const addr = () => (/<([^>]*)>/.exec(line) || [])[1] || ''
        switch (line.slice(0, 4).toUpperCase()) {
          case 'EHLO':
            reply('250-e2e-mock-smtp')
            reply('250 8BITMIME')
            break
          case 'HELO':
            reply('250 e2e-mock-smtp')
            break
          case 'MAIL':
            mail.from = addr()
            reply('250 OK')
            break
          case 'RCPT':
            mail.to.push(addr())
            reply('250 OK')
            break
          case 'DATA':
            inData = true
            reply('354 End data with <CR><LF>.<CR><LF>')
            break
          case 'RSET':
            mail = { from: null, to: [], data: '' }
            reply('250 OK')
            break
          case 'NOOP':
            reply('250 OK')
            break
          case 'QUIT':
            reply('221 Bye')
            sock.end()
            return
          default:
            reply('502 Command not implemented')
        }
      }
    })
    sock.on('error', () => {})
  })
  smtp.listen(smtpPort, '127.0.0.1', () => console.log(`mock smtp listening on ${smtpPort}`))
}
