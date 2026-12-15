/**
 * 代码只读预览：highlight.js 按需注册常见语言（全量引入约 900 KB）
 * 供项目版本文件浏览 / 爬虫只读代码页共用。
 */
import hljs from 'highlight.js/lib/core'
import hljsPython from 'highlight.js/lib/languages/python'
import hljsJson from 'highlight.js/lib/languages/json'
import hljsIni from 'highlight.js/lib/languages/ini'
import hljsBash from 'highlight.js/lib/languages/bash'
import hljsYaml from 'highlight.js/lib/languages/yaml'
import hljsXml from 'highlight.js/lib/languages/xml'
import hljsJavascript from 'highlight.js/lib/languages/javascript'
import hljsTypescript from 'highlight.js/lib/languages/typescript'
import hljsCss from 'highlight.js/lib/languages/css'
import hljsMarkdown from 'highlight.js/lib/languages/markdown'
import hljsSql from 'highlight.js/lib/languages/sql'
import hljsPlaintext from 'highlight.js/lib/languages/plaintext'
import 'highlight.js/styles/github.css'

hljs.registerLanguage('python', hljsPython)
hljs.registerLanguage('json', hljsJson)
hljs.registerLanguage('ini', hljsIni)       // 含 toml 别名；cfg / conf 也映射到 ini
hljs.registerLanguage('bash', hljsBash)
hljs.registerLanguage('yaml', hljsYaml)
hljs.registerLanguage('xml', hljsXml)       // 含 html 别名
hljs.registerLanguage('javascript', hljsJavascript)
hljs.registerLanguage('typescript', hljsTypescript)
hljs.registerLanguage('css', hljsCss)
hljs.registerLanguage('markdown', hljsMarkdown)
hljs.registerLanguage('sql', hljsSql)
hljs.registerLanguage('plaintext', hljsPlaintext) // 含 text 别名

const EXT_LANG = {
  py: 'python',
  js: 'javascript',
  mjs: 'javascript',
  ts: 'typescript',
  jsx: 'javascript',
  tsx: 'typescript',
  vue: 'xml',
  html: 'xml',
  htm: 'xml',
  css: 'css',
  scss: 'css',
  less: 'css',
  json: 'json',
  yaml: 'yaml',
  yml: 'yaml',
  xml: 'xml',
  md: 'markdown',
  markdown: 'markdown',
  sh: 'bash',
  bash: 'bash',
  zsh: 'bash',
  sql: 'sql',
  ini: 'ini',
  cfg: 'ini',
  conf: 'ini',
  toml: 'ini',
  txt: 'plaintext',
  log: 'plaintext'
}

export function getLanguage(filename) {
  if (!filename) return 'plaintext'
  const base = String(filename).split('/').pop() || ''
  const ext = base.includes('.') ? base.split('.').pop().toLowerCase() : ''
  return EXT_LANG[ext] || 'plaintext'
}

// 结果经 v-html 渲染：highlight.js 的输出已转义；失败回退时也必须转义原文，不能直接返回源码
export function escapeHtml(text) {
  return String(text)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

export function highlightCode(content, filename) {
  if (!content) return ''
  const lang = getLanguage(filename)
  try {
    if (lang && hljs.getLanguage(lang)) {
      return hljs.highlight(content, { language: lang }).value
    }
    return hljs.highlightAuto(content).value
  } catch {
    return escapeHtml(content)
  }
}

export default hljs
