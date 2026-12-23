// Git 型项目用例的辅助：在栈的本地 HTTPS Git 服务器（stack.git）上建裸仓库，
// 用 Crawlo 项目模板生成提交并推送（推送走本地文件路径，后端同步走 https://127.0.0.1:<port>/<name>.git）
import { execFileSync } from 'node:child_process'
import crypto from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { stackState } from './index.js'
import { buildCrawloProject } from './crawlo-project.js'

const GIT_ENV = {
  ...process.env,
  GIT_AUTHOR_NAME: 'e2e', GIT_AUTHOR_EMAIL: 'e2e@example.com',
  GIT_COMMITTER_NAME: 'e2e', GIT_COMMITTER_EMAIL: 'e2e@example.com',
  GIT_CONFIG_NOSYSTEM: '1'
}

function git(cwd, ...args) {
  return execFileSync('git', ['-c', 'init.defaultBranch=main', '-c', 'commit.gpgsign=false', ...args],
    { cwd, env: GIT_ENV, encoding: 'utf8' }).trim()
}

/**
 * 新建一个裸仓库与工作目录。返回 { url, commit(spiders, tag, message) → sha }：
 * 每次 commit 用同一个包名生成 Crawlo 项目（tag 写进 settings 与 tagged 爬虫的输出），提交并推送到 main
 */
export function createGitRepo(label = 'repo') {
  const st = stackState()
  if (!st.git) throw new Error('栈没有 HTTPS Git 服务器')
  const name = `${label}-${crypto.randomBytes(3).toString('hex')}`
  const bare = path.join(st.git.reposRoot, `${name}.git`)
  git(st.git.reposRoot, 'init', '-q', '--bare', bare)
  const work = fs.mkdtempSync(path.join(st.tmp, 'gitwork-'))
  git(work, 'init', '-q')
  git(work, 'remote', 'add', 'origin', bare)
  const pkg = `e2e_${crypto.randomBytes(3).toString('hex')}`
  return {
    name,
    pkg,
    url: `${st.git.baseUrl}/${name}.git`,
    commit(spiders, tag, message = `e2e ${tag}`) {
      const zip = buildCrawloProject({ pkg, spiders, demoUrl: st.demoUrl, tag })
      // 用新生成的项目内容整体替换工作目录（保留 .git）
      for (const f of fs.readdirSync(work)) if (f !== '.git') fs.rmSync(path.join(work, f), { recursive: true, force: true })
      fs.cpSync(path.join(path.dirname(zip), 'src'), work, { recursive: true })
      git(work, 'add', '-A')
      git(work, 'commit', '-q', '-m', message)
      git(work, 'push', '-q', 'origin', 'HEAD:main')
      return git(work, 'rev-parse', 'HEAD')
    }
  }
}
