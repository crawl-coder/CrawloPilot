<template>
  <div class="run-log-viewer">
    <div class="toolbar">
      <el-select v-if="workerOptions.length > 1" v-model="worker" size="small" style="width: 150px" @change="reload">
        <el-option v-for="w in workerOptions" :key="w.value" :label="w.label" :value="w.value" />
      </el-select>
      <el-select v-model="level" size="small" clearable placeholder="全部级别" style="width: 130px" @change="reload">
        <el-option v-for="lv in levels" :key="lv" :label="`≥ ${lv}`" :value="lv" />
      </el-select>
      <el-input v-model="keyword" size="small" clearable placeholder="关键词（回车搜索）" style="width: 220px"
                @keyup.enter="reload" @clear="reload">
        <template #prefix><el-icon><Search /></el-icon></template>
      </el-input>
      <el-switch v-if="!terminal" v-model="follow" size="small" active-text="实时跟随" @change="onFollowChange" />
      <el-tag v-if="streaming" type="success" size="small" effect="plain">实时推送中</el-tag>
      <el-tag v-else-if="!terminal && follow && reconnecting" type="warning" size="small" effect="plain">重连中…</el-tag>
      <div class="spacer" />
      <span class="meta">
        <template v-if="size != null">{{ fmtBytes(size) }}</template>
        <el-tag v-if="hasCheckpoint" type="success" size="small" effect="plain" style="margin-left: 6px">有断点</el-tag>
      <el-tag v-if="truncated" type="warning" size="small" effect="plain" style="margin-left: 6px">已截断</el-tag>
      </span>
      <el-button size="small" :loading="loading" @click="reload">
        <el-icon><Refresh /></el-icon> 刷新
      </el-button>
      <el-button size="small" :loading="downloading" @click="handleDownload">
        <el-icon><Download /></el-icon> 下载
      </el-button>
    </div>

    <div ref="boxRef" class="log-box" v-loading="loading && !lines.length" @scroll="onScroll">
      <div class="older">
        <el-button v-if="!bof && lines.length" size="small" text :loading="loadingOlder" @click="loadOlder">加载更早</el-button>
        <span v-else-if="lines.length" class="hint">— 已到开头 —</span>
      </div>
      <div v-if="!lines.length && !loading" class="empty">{{ emptyText }}</div>
      <div v-for="ln in lines" :key="ln._k" class="line" :class="levelClass(ln.level)">
        <span v-if="showWorkerTag && ln.worker" class="wtag">[{{ ln.worker }}]</span>{{ ln.text }}
      </div>
      <div class="newer">
        <el-button v-if="!eof && !streaming && lines.length" size="small" text :loading="loadingNewer" @click="loadNewer">加载更新</el-button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, watch, onMounted, onUnmounted, nextTick } from 'vue'
import { Refresh, Download, Search } from '@element-plus/icons-vue'
import { getRunLogs, downloadRunLogs, runEventsUrl } from '@/api/run'
import { notifyError } from '@/api/request'
import { SSEClient } from '@/utils/sse'
import { LOG_LEVELS, fmtBytes, levelRank } from '@/utils/run'

const props = defineProps({
  runId: { type: [String, Number], required: true },
  terminal: { type: Boolean, default: false },
  // 详情接口的 workers（[{worker_id, ...}]），用于首屏 worker 下拉；之后以日志接口返回的 workers 为准
  workers: { type: Array, default: () => [] },
  hasCheckpoint: { type: Boolean, default: false }
})
const emit = defineEmits(['status', 'stats', 'end', 'connected'])

const PAGE = 500
const MAX_LINES = 5000
const levels = LOG_LEVELS

const boxRef = ref(null)
const lines = ref([])
const worker = ref('')
const level = ref('')
const keyword = ref('')
const follow = ref(true)
const streaming = ref(false)
const reconnecting = ref(false)
const loading = ref(false)
const loadingOlder = ref(false)
const loadingNewer = ref(false)
const downloading = ref(false)
const serverWorkers = ref([])
const startCursor = ref(null)
const nextCursor = ref(null)
const bof = ref(true)
const eof = ref(true)
const size = ref(null)
const truncated = ref(false)
let seq = 0
let sse = null
let atBottom = true
let loadToken = 0

const allWorkers = computed(() => {
  const fromServer = serverWorkers.value || []
  if (fromServer.length) return fromServer
  return (props.workers || []).map((w) => w.worker_id).filter(Boolean)
})
const workerOptions = computed(() => {
  const ws = allWorkers.value
  if (ws.length <= 1) return ws.map((w) => ({ value: w, label: w }))
  return [{ value: 'all', label: '合并视图' }, ...ws.map((w) => ({ value: w, label: w }))]
})
const showWorkerTag = computed(() => worker.value === 'all' || (!worker.value && allWorkers.value.length > 1))
const emptyText = computed(() => (keyword.value || level.value ? '没有匹配的日志行' : '暂无日志'))

const params = (extra = {}) => ({
  worker: worker.value || undefined,
  level: level.value || undefined,
  q: keyword.value || undefined,
  limit: PAGE,
  ...extra
})

const wrap = (arr) => (arr || []).map((l) => ({ ...l, _k: ++seq }))

const levelClass = (lv) => {
  const r = levelRank(lv)
  if (r >= 3) return 'lv-error'
  if (r === 2) return 'lv-warn'
  if (r === 0) return 'lv-debug'
  return ''
}

// SSE 推来的行未经服务端过滤：按当前的级别与关键词在本地过滤
const matches = (ln) => {
  if (level.value) {
    const r = levelRank(ln.level)
    if (r !== -1 && r < levelRank(level.value)) return false
    if (r === -1 && levelRank(level.value) > 1) return false
  }
  if (keyword.value && !String(ln.text || '').toLowerCase().includes(keyword.value.toLowerCase())) return false
  return true
}

const applyMeta = (res) => {
  if (Array.isArray(res.workers)) serverWorkers.value = res.workers
  if (res.size != null) size.value = res.size
  if (res.truncated != null) truncated.value = !!res.truncated
  if (!worker.value && res.worker) worker.value = res.worker
}

const scrollToBottom = () => nextTick(() => {
  const el = boxRef.value
  if (el) el.scrollTop = el.scrollHeight
})

const onScroll = () => {
  const el = boxRef.value
  if (!el) return
  atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 40
}

/** 从尾部重新读（筛选、worker 变化、刷新），然后按需重连事件流 */
const reload = async () => {
  const token = ++loadToken
  closeStream()
  loading.value = true
  try {
    const res = await getRunLogs(props.runId, params(), { silent: true })
    if (token !== loadToken) return
    applyMeta(res)
    lines.value = wrap(res.lines)
    startCursor.value = res.start_offset ?? null
    nextCursor.value = res.next_offset ?? null
    bof.value = res.bof !== false
    eof.value = res.eof !== false
    atBottom = true
    scrollToBottom()
  } catch (error) {
    if (token === loadToken) notifyError(error, '加载日志失败')
  } finally {
    if (token === loadToken) loading.value = false
  }
  if (token === loadToken) openStream()
}

const loadOlder = async () => {
  if (bof.value || startCursor.value == null) return
  loadingOlder.value = true
  const el = boxRef.value
  const before = el ? el.scrollHeight : 0
  try {
    const res = await getRunLogs(props.runId, params({ offset: startCursor.value, direction: 'backward' }), { silent: true })
    applyMeta(res)
    lines.value = [...wrap(res.lines), ...lines.value]
    startCursor.value = res.start_offset ?? startCursor.value
    bof.value = res.bof !== false || !(res.lines || []).length
    nextTick(() => {
      if (el) el.scrollTop += el.scrollHeight - before
    })
  } catch (error) {
    notifyError(error, '加载更早的日志失败')
  } finally {
    loadingOlder.value = false
  }
}

const loadNewer = async () => {
  if (nextCursor.value == null) return
  loadingNewer.value = true
  try {
    const res = await getRunLogs(props.runId, params({ offset: nextCursor.value, direction: 'forward' }), { silent: true })
    applyMeta(res)
    appendLines(res.lines)
    nextCursor.value = res.next_offset ?? nextCursor.value
    eof.value = res.eof !== false
  } catch (error) {
    notifyError(error, '加载日志失败')
  } finally {
    loadingNewer.value = false
  }
}

const appendLines = (arr) => {
  if (!arr || !arr.length) return
  const stick = atBottom
  let next = [...lines.value, ...wrap(arr)]
  if (next.length > MAX_LINES) {
    // 只在内存里保留最近 MAX_LINES 行；被丢弃的部分可以通过"加载更早"重新取回
    next = next.slice(next.length - MAX_LINES)
    if (next[0]?.offset != null) {
      startCursor.value = next[0].offset
      bof.value = false
    }
  }
  lines.value = next
  if (stick && follow.value) scrollToBottom()
}

// ==================== 实时事件流（SSE） ====================

const openStream = () => {
  if (props.terminal || !follow.value || sse) return
  const client = new SSEClient(runEventsUrl(props.runId), {
    getParams: () => ({ worker: worker.value || undefined, offset: nextCursor.value }),
    onOpen: () => {
      streaming.value = true
      reconnecting.value = false
      emit('connected', true)
    },
    onClose: () => {
      streaming.value = false
      reconnecting.value = !client.closed && !client.ended
      emit('connected', false)
    },
    onError: (err) => {
      if (client.closed) {
        // 致命错误（鉴权 / 不存在）：不再重连，回退到父组件的轮询
        streaming.value = false
        reconnecting.value = false
        emit('connected', false)
        if (err?.status && err.status !== 401) console.warn('事件流不可用：', err.message)
      }
    },
    onEvent: (type, data) => {
      if (client !== sse) return
      if (type === 'log' && data) {
        appendLines((data.lines || []).filter(matches))
        if (data.cursor != null) nextCursor.value = data.cursor
        else if (data.next_offset != null) nextCursor.value = data.next_offset
      } else if (type === 'status' && data) {
        emit('status', data)
      } else if (type === 'stats' && data) {
        emit('stats', data)
      } else if (type === 'end') {
        eof.value = true
        streaming.value = false
        reconnecting.value = false
        emit('connected', false)
        emit('end', data || {})
      }
    }
  })
  sse = client
  client.connect()
}

const closeStream = () => {
  if (sse) {
    const c = sse
    sse = null
    c.close()
  }
  streaming.value = false
  reconnecting.value = false
}

const onFollowChange = (on) => {
  if (on) {
    atBottom = true
    scrollToBottom()
    openStream()
  } else {
    closeStream()
    emit('connected', false)
  }
}

const handleDownload = async () => {
  downloading.value = true
  try {
    await downloadRunLogs(props.runId, { worker: worker.value && worker.value !== 'all' ? worker.value : undefined })
  } catch (error) {
    notifyError(error, '下载日志失败')
  } finally {
    downloading.value = false
  }
}

watch(() => props.terminal, (t) => {
  if (t) closeStream()
  else openStream()
})

onMounted(reload)
onUnmounted(closeStream)

const selectWorker = (w) => {
  if (!w) return
  worker.value = w
  reload()
}

defineExpose({ reload, selectWorker })
</script>

<style scoped>
.toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}
.spacer {
  flex: 1;
}
.meta {
  font-size: 12px;
  color: var(--cp-text-secondary);
}
.log-box {
  height: 520px;
  overflow-y: auto;
  background: var(--cp-terminal-bg);
  border-radius: var(--cp-radius-sm);
  padding: var(--cp-space-sm);
  color: var(--cp-terminal-text);
  font-family: 'SF Mono', Menlo, Consolas, monospace;
  font-size: 12px;
  line-height: 1.6;
}
.line {
  white-space: pre-wrap;
  word-break: break-all;
}
.wtag {
  color: #7aa2f7;
  margin-right: 6px;
}
.lv-error { color: #f56c6c; }
.lv-warn { color: #e6a23c; }
.lv-debug { opacity: 0.6; }
.older, .newer {
  text-align: center;
  min-height: 4px;
}
.hint, .empty {
  font-size: 12px;
  opacity: 0.6;
  text-align: center;
  padding: 4px 0;
}
</style>
