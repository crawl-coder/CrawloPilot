// 通知渠道（补充）：钉钉 / 飞书 / 企业微信（webhook 指向本地 mock，后端对这些渠道的 URL 没有域名限制），
// 断言请求体格式与加签参数；邮件渠道走本地 mock SMTP，断言收到的邮件；
// 以及表单校验、按团队筛选、刷新、重新启用
import crypto from 'node:crypto'
import { expect, expectMessage, uniqName, dialog, formItem, confirmBox, tableRow } from '../fixtures/index.js'
import { test, uniqWebhook, waitWebhook, webhookRequests, pickOption } from '../fixtures/admin-helpers.js'

/** 打开"新建渠道"，填名称 / 类型 / 归属（默认团队） */
async function openCreate(page, name, typeLabel) {
  await page.goto('/alerts/channels')
  await page.getByRole('button', { name: '新建渠道' }).click()
  const dlg = dialog(page, '新建通知渠道')
  await formItem(dlg, '渠道名称').locator('input').fill(name)
  await pickOption(page, formItem(dlg, '渠道类型').locator('.el-select'), typeLabel)
  await pickOption(page, formItem(dlg, '归属').locator('.el-select'), '默认团队')
  return dlg
}

async function createAndTest(page, dlg, name) {
  await dlg.getByRole('button', { name: '创建' }).click()
  await expectMessage(page, '渠道已创建')
  const row = tableRow(page, name)
  await expect(row).toBeVisible()
  await row.getByRole('button', { name: '测试发送' }).click()
  await expect(page.locator('.el-message--success').first()).toBeVisible()
  return row
}

async function cleanup(page, name) {
  const row = tableRow(page, name)
  await row.getByRole('button', { name: '删除' }).click()
  await confirmBox(page)
  await expectMessage(page, '渠道已删除')
}

const b64hmac = (key, msg) => crypto.createHmac('sha256', key).update(msg).digest('base64')

test.describe('告警 · 通知渠道（钉钉 / 飞书 / 企微 / 邮件）', () => {
  test('钉钉：加签密钥 → 测试发送 → URL 带 timestamp 与 sign（HmacSHA256 校验通过），消息为 markdown', async ({ adminPage: page }) => {
    const name = uniqName('ding')
    const hook = uniqWebhook('ding')
    const secret = 'SEC' + crypto.randomBytes(8).toString('hex')
    const dlg = await openCreate(page, name, '钉钉')
    // 未填 URL 时前端校验
    await dlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '请填写 Webhook URL')
    await formItem(dlg, 'Webhook URL').locator('input').fill(`${hook.url}?access_token=e2e-token`)
    await formItem(dlg, '加签密钥').locator('input').fill(secret)
    const row = await createAndTest(page, dlg, name)
    await expect(row).toContainText('钉钉')
    await expect(row).toContainText('已设加签密钥')
    // 配置摘要只显示主机（不回显 access_token 与密钥）
    await expect(row).not.toContainText('e2e-token')
    await expect(row).not.toContainText(secret)

    const req = await waitWebhook(hook.path)
    expect(req.query.access_token).toBe('e2e-token')
    expect(req.query.timestamp).toMatch(/^\d{13}$/)
    expect(Math.abs(Number(req.query.timestamp) - Date.now())).toBeLessThan(5 * 60_000)
    expect(req.query.sign).toBe(b64hmac(secret, `${req.query.timestamp}\n${secret}`))
    expect(req.body.msgtype).toBe('markdown')
    expect(req.body.markdown.title).toContain('测试通知')
    expect(req.body.markdown.text).toContain('渠道测试通知')
    await cleanup(page, name)
  })

  test('飞书：加签密钥 → 请求体带 timestamp 与 sign（密钥参与签名的 key），消息为文本', async ({ adminPage: page }) => {
    const name = uniqName('feishu')
    const hook = uniqWebhook('feishu')
    const secret = 'fs' + crypto.randomBytes(8).toString('hex')
    const dlg = await openCreate(page, name, '飞书')
    await formItem(dlg, 'Webhook URL').locator('input').fill(hook.url)
    await formItem(dlg, '加签密钥').locator('input').fill(secret)
    const row = await createAndTest(page, dlg, name)
    await expect(row).toContainText('飞书')

    const req = await waitWebhook(hook.path)
    expect(req.body.msg_type).toBe('text')
    expect(req.body.content.text).toContain('渠道测试通知')
    expect(req.body.timestamp).toMatch(/^\d{10}$/)
    expect(req.body.sign).toBe(crypto.createHmac('sha256', `${req.body.timestamp}\n${secret}`).update('').digest('base64'))
    await cleanup(page, name)
  })

  test('企业微信：没有加签密钥项 → 测试发送 → markdown 消息；不加签时 URL 不带签名参数', async ({ adminPage: page }) => {
    const name = uniqName('wecom')
    const hook = uniqWebhook('wecom')
    const dlg = await openCreate(page, name, '企业微信')
    await expect(formItem(dlg, '加签密钥')).toHaveCount(0)
    await formItem(dlg, 'Webhook URL').locator('input').fill(`${hook.url}?key=e2e-wecom-key`)
    const row = await createAndTest(page, dlg, name)
    await expect(row).toContainText('企业微信')
    await expect(row).not.toContainText('e2e-wecom-key')

    const req = await waitWebhook(hook.path)
    expect(req.query).toEqual({ key: 'e2e-wecom-key' })
    expect(req.body.msgtype).toBe('markdown')
    expect(req.body.markdown.content).toContain('渠道测试通知')
    await cleanup(page, name)
  })

  test('邮件：必填校验 → SMTP 主机 / 端口 / 发件人 / 多个收件人 → 测试发送 → mock SMTP 收到邮件', async ({ adminPage: page, stack }) => {
    const name = uniqName('mail')
    const to1 = `${name}-a@example.com`
    const to2 = `${name}-b@example.com`
    const dlg = await openCreate(page, name, '邮件')
    await dlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '请填写 SMTP 主机、发件人与收件人')
    await formItem(dlg, 'SMTP 主机').locator('input').fill(stack.smtp.host)
    const portInput = formItem(dlg, 'SMTP 端口').locator('input')
    await portInput.fill(String(stack.smtp.port))
    await portInput.blur()
    await formItem(dlg, '发件人').locator('input').fill('pilot-e2e@example.com')
    await formItem(dlg, '收件人').locator('input').fill(`${to1}, ${to2}`)
    const row = await createAndTest(page, dlg, name)
    await expect(row).toContainText('邮件')
    await expect(row).toContainText(`${stack.smtp.host}:${stack.smtp.port}`)

    const mail = await waitWebhook('/_smtp', (m) => m.to.includes(to1))
    expect(mail.from).toBe('pilot-e2e@example.com')
    expect(mail.to).toEqual([to1, to2])
    expect(mail.subject).toContain('测试通知')
    // 正文是 UTF-8（base64 传输编码）
    const raw = mail.data.split(/\r?\n\r?\n/).slice(1).join('\n').replace(/\s+/g, '')
    expect(Buffer.from(raw, 'base64').toString('utf8')).toContain('渠道测试通知')

    // 编辑：SMTP 密码只写不读，填写后列表显示"已设 SMTP 密码"
    await row.getByRole('button', { name: '编辑' }).click()
    const edlg = dialog(page, '编辑通知渠道')
    await expect(formItem(edlg, 'SMTP 主机').locator('input')).toHaveValue(stack.smtp.host)
    await formItem(edlg, 'SMTP 密码').locator('input').fill('e2e-smtp-pass')
    // 不填用户名：不会走 AUTH（mock 不支持认证），这里只验证密码的只写展示
    await edlg.getByRole('button', { name: '保存' }).click()
    await expectMessage(page, '渠道已更新')
    await expect(tableRow(page, name)).toContainText('已设 SMTP 密码')
    await expect(tableRow(page, name)).not.toContainText('e2e-smtp-pass')
    await cleanup(page, name)
  })

  test('按团队筛选、刷新；停用后重新启用；新建时关闭"启用"开关', async ({ adminPage: page, api }) => {
    const team = await api.post('/teams', { name: uniqName('chteam') })
    const inTeam = uniqName('cht')
    const inDefault = uniqName('chd')
    await api.post('/alerts/channels', { name: inTeam, channel_type: 'webhook', team_id: team.id, config: { url: uniqWebhook('x').url } })
    await api.post('/alerts/channels', { name: inDefault, channel_type: 'webhook', team_id: await api.defaultTeamId(), config: { url: uniqWebhook('y').url } })
    await page.goto('/alerts/channels')
    await expect(tableRow(page, inDefault)).toBeVisible()
    await pickOption(page, page.locator('.page-header .filters .el-select'), team.name)
    await expect(tableRow(page, inTeam)).toBeVisible()
    await expect(tableRow(page, inTeam)).toContainText(team.name)
    await expect(page.locator('.el-table__body tr').filter({ hasText: inDefault })).toHaveCount(0)

    // 刷新：接口新建的渠道刷新后出现
    const late = uniqName('chl')
    await api.post('/alerts/channels', { name: late, channel_type: 'webhook', team_id: team.id, config: { url: uniqWebhook('z').url } })
    await page.locator('.page-header').getByRole('button', { name: '刷新' }).click()
    await expect(tableRow(page, late)).toBeVisible()

    // 停用 → 重新启用
    const sw = tableRow(page, inTeam).locator('.el-switch')
    await sw.click()
    await expect.poll(async () => api.items(await api.get('/alerts/channels')).find((c) => c.name === inTeam)?.enabled).toBe(false)
    await sw.click()
    await expect.poll(async () => api.items(await api.get('/alerts/channels')).find((c) => c.name === inTeam)?.enabled).toBe(true)

    // 新建时关掉"启用"：创建出来就是停用的
    const off = uniqName('choff')
    const dlg = await openCreate(page, off, '通用 Webhook')
    await formItem(dlg, 'Webhook URL').locator('input').fill(uniqWebhook('off').url)
    await formItem(dlg, '启用').locator('.el-switch').click()
    await dlg.getByRole('button', { name: '创建' }).click()
    await expectMessage(page, '渠道已创建')
    await expect.poll(async () => api.items(await api.get('/alerts/channels')).find((c) => c.name === off)?.enabled).toBe(false)

    for (const c of api.items(await api.get('/alerts/channels'))) {
      if ([inTeam, inDefault, late, off].includes(c.name)) await api.del(`/alerts/channels/${c.id}`)
    }
    expect((await webhookRequests('/off')).length).toBe(0)
  })
})
