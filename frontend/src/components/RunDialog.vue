<template>
  <el-dialog v-model="visible" :title="`运行爬虫${spider ? ' - ' + spider.name : ''}`" width="680px"
             :close-on-click-modal="false" @open="onOpen">
    <el-alert
      v-if="spider && (spider.missing || spider.enabled === false)"
      type="warning"
      :closable="false"
      show-icon
      style="margin-bottom: 12px"
      :title="spider.missing
        ? '该爬虫在当前版本中已不存在（missing），无法运行：请先在项目中重新发现并发布包含该爬虫的版本。'
        : '该爬虫已禁用，无法运行：请先在爬虫设置中启用。'"
    />
    <el-form label-width="96px" class="run-form">
      <el-form-item label="运行目标">
        <el-radio-group v-model="form.kind">
          <el-radio-button value="server">指定服务器</el-radio-button>
          <el-radio-button value="labels">按标签</el-radio-button>
          <el-radio-button value="any">任意服务器</el-radio-button>
          <el-radio-button value="legacy">旧节点（弃用）</el-radio-button>
        </el-radio-group>
      </el-form-item>

      <el-form-item v-if="form.kind === 'server'" label="服务器" required>
        <el-select v-model="form.serverId" filterable placeholder="选择服务器" style="width: 100%" :loading="loadingTargets">
          <el-option v-for="s in servers" :key="s.id" :value="s.id" :disabled="s.admin_state !== 'active'"
                     :label="s.name">
            <div class="opt-row">
              <span>{{ s.name }} <span class="muted">{{ s.host }}</span></span>
              <span>
                <el-tag size="small" :type="agentStateMeta(s.agent_state).type">{{ agentStateMeta(s.agent_state).label }}</el-tag>
                <el-tag v-if="s.admin_state !== 'active'" size="small" :type="adminStateMeta(s.admin_state).type">
                  {{ adminStateMeta(s.admin_state).label }}
                </el-tag>
                <span class="muted">{{ s.runs_inflight }}/{{ s.agent?.capacity ?? '-' }}</span>
              </span>
            </div>
          </el-option>
        </el-select>
        <div v-if="selectedServer && selectedServer.agent_state !== 'online'" class="hint warn">
          该服务器的 Agent 当前不在线，任务会排队，直到 Agent 上线领取（排队超时后判失败）。
        </div>
      </el-form-item>

      <el-form-item v-if="form.kind === 'labels'" label="服务器标签" required>
        <KeyValueTable v-model="form.labels" key-placeholder="标签名，如 region" value-placeholder="值，如 sh" add-label="标签" />
        <div class="hint">标签全部匹配、团队可见、在线且有空槽的服务器才会领取。</div>
      </el-form-item>

      <el-form-item v-if="form.kind === 'any'" label="说明">
        <span class="hint">由任意团队可见、在线、有空槽的服务器领取。</span>
      </el-form-item>

      <el-form-item v-if="form.kind === 'legacy'" label="旧节点">
        <el-select v-model="form.nodeId" clearable placeholder="不选 = 本地运行（仅管理员，需开启本地执行）" style="width: 100%">
          <el-option v-for="n in nodes" :key="n.id" :value="n.id" :label="`${n.name}（${n.connect_type}）`"
                     :disabled="n.status !== 'online'" />
        </el-select>
        <div class="hint warn">旧执行器（SSH / Docker / 旧 Agent）将在 3.1 删除；关闭 LEGACY_EXECUTORS 后不可用。</div>
      </el-form-item>

      <template v-if="showDistributed">
        <el-form-item label="运行模式">
          <el-radio-group v-model="form.mode">
            <el-radio-button value="standalone">单机</el-radio-button>
            <el-radio-button value="distributed">分布式（多 worker 共享 Redis 队列）</el-radio-button>
          </el-radio-group>
          <div class="hint">分布式：一次运行创建 N 个 worker，由匹配的服务器 Agent 分别领取；可在运行详情暂停 / 恢复 / 停止集群。</div>
        </el-form-item>
        <template v-if="form.mode === 'distributed'">
          <el-form-item label="集群连接" required>
            <el-select v-model="form.clusterConnectionId" placeholder="选择 Redis 集群连接" style="width: 100%" :loading="loadingConnections">
              <el-option v-for="c in clusterConnections" :key="c.id" :value="c.id"
                         :label="`${c.name}（${c.host || '?'}:${c.port || '?'}，${c.team_id ? '团队级' : '平台级'}）`">
                <div class="opt-row">
                  <span>{{ c.name }} <span class="muted">{{ c.host }}:{{ c.port }}</span></span>
                  <el-tag size="small" :type="c.team_id ? 'info' : 'warning'" effect="plain">
                    {{ c.team_id ? '团队级' : '平台级' }}
                  </el-tag>
                </div>
              </el-option>
            </el-select>
            <div class="hint">连接地址加密保存；运行记录只存引用，领取时由控制面解析。不显示 Redis 密码。</div>
          </el-form-item>
          <el-form-item label="Worker 数" required>
            <el-input-number v-model="form.workerCount" :min="1" :max="64" controls-position="right" />
            <span class="hint inline">目标服务器按空闲槽位合计需满足该数量（1..64）</span>
          </el-form-item>
          <el-form-item label="项目命名空间">
            <el-input v-model="form.projectName" maxlength="64" placeholder="留空则由项目 / 爬虫名生成（字母数字下划线连字符）" />
            <div class="hint">对应 Crawlo 的 <code>PROJECT_NAME</code>，决定 Redis Key 命名空间（crawlo:{project}:{spider}:*）。</div>
          </el-form-item>
        </template>
      </template>

      <el-alert v-if="spider?.checkpoint_enabled" type="info" :closable="false" show-icon
                style="margin-bottom: 12px"
                title="该爬虫已开启断点续爬：手动 / 调度运行会显式带 --fresh 从头开始；运行中可在任务详情选择“停止并保留断点”，结束后“从断点继续”。" />

      <el-form-item label="Crawlo 设置">
        <KeyValueTable v-model="form.settings" key-placeholder="如 LOG_LEVEL" value-placeholder="如 DEBUG（留空用默认）" add-label="设置（-s）" />
        <div class="hint">留空则用项目 / 爬虫 / 调度默认值；本次填写的键覆盖默认值（-s KEY=VALUE）。</div>
      </el-form-item>
      <el-form-item label="爬虫参数">
        <KeyValueTable v-model="form.spiderArgs" key-placeholder="如 start_date" value-placeholder="如 2026-12-01（留空用默认）" add-label="参数（-a）" />
        <div class="hint">留空则用项目 / 爬虫 / 调度默认值；本次填写的键覆盖默认值（-a key=value）。</div>
      </el-form-item>
      <el-form-item label="环境变量">
        <KeyValueTable v-model="form.env" key-placeholder="如 API_REGION" value-placeholder="值，或 secret:<名称>（留空用默认）" add-label="环境变量" />
        <div class="hint">留空则用项目 / 爬虫 / 调度默认值；env 值可写 <code>secret:&lt;名称&gt;</code> 引用密钥，解析结果在运行详情中显示为 <code>******</code>。</div>
      </el-form-item>
      <el-form-item label="超时（秒）">
        <el-input-number v-model="form.timeout" :min="0" :step="600" controls-position="right"
                         :placeholder="timeoutPlaceholder" />
        <span class="hint inline">留空 = 爬虫默认值{{ spider?.timeout_seconds != null ? `（${spider.timeout_seconds}s）` : '' }}或全局默认；0 = 不限</span>
      </el-form-item>

      <el-alert type="info" :closable="false" class="effective-tip">
        <template #title>最终生效参数</template>
        <div class="effective-body">
          四层合并：项目默认 → 爬虫默认 → 调度 → 本次运行（同键后者覆盖，值为 <code>null</code> 表示删除该键）；本次留空不会覆盖项目 / 爬虫 / 调度默认值。
          调度运行时会自动叠加该调度的 spider_args / settings / env；env 中的 <code>secret:&lt;名称&gt;</code> 在任务领取时解析注入。
        </div>
      </el-alert>

      <el-collapse class="adv">
        <el-collapse-item title="高级" name="adv">
          <el-form-item label="资源限制">
            <el-input v-model="form.memory" placeholder="内存，如 512m / 1g" style="width: 160px" />
            <el-input-number v-model="form.cpus" :min="0" :max="64" :step="0.5" :precision="1" placeholder="CPU 核"
                             controls-position="right" style="margin-left: 8px" />
          </el-form-item>
          <el-form-item label="代码版本">
            <el-switch v-model="form.useLatest" active-text="使用最新代码打包" inactive-text="沿用最近一个版本" />
          </el-form-item>
          <el-form-item label="附加参数">
            <el-input v-model="form.args" placeholder="整串命令行参数（兼容旧用法，追加到命令末尾）" />
          </el-form-item>
        </el-collapse-item>
      </el-collapse>
    </el-form>
    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :loading="submitting" :disabled="cannotRun" @click="submit">确认运行</el-button>
    </template>
  </el-dialog>
</template>

<script setup>
import { computed, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import { notifyError } from '@/api/request'
import { getServers } from '@/api/server'
import { getNodes } from '@/api/node'
import { createRun } from '@/api/run'
import { runSpider } from '@/api/spider'
import { listClusterConnections } from '@/api/cluster-connection'
import { useUserStore } from '@/stores/user'
import KeyValueTable from '@/components/KeyValueTable.vue'
import { adminStateMeta, agentStateMeta, toObject } from '@/utils/serverState'

const visible = defineModel({ type: Boolean, default: false })
const props = defineProps({ spider: { type: Object, default: null } })
const emit = defineEmits(['started'])

const userStore = useUserStore()
const servers = ref([])
const nodes = ref([])
const clusterConnections = ref([])
const loadingTargets = ref(false)
const loadingConnections = ref(false)
const submitting = ref(false)
const blank = () => ({
  kind: 'server', serverId: null, labels: [{ key: '', value: '' }], nodeId: null,
  mode: 'standalone', workerCount: 2, clusterConnectionId: null, projectName: '',
  settings: [], spiderArgs: [], env: [], timeout: null, memory: '', cpus: null, useLatest: true, args: ''
})
const form = reactive(blank())
const showDistributed = computed(() => clusterConnections.value.length > 0 && canUseDistributed.value)
const canUseDistributed = computed(() => userStore.isAdmin || userStore.canAny('credential:read'))
const selectedServer = computed(() => servers.value.find((s) => s.id === form.serverId) || null)
const cannotRun = computed(() => !!props.spider && (!!props.spider.missing || props.spider.enabled === false || props.spider.status === 'disabled'))
const timeoutPlaceholder = computed(() => {
  const t = props.spider?.timeout_seconds
  return t != null ? `爬虫默认值（${t}s）` : '爬虫默认值'
})

const onOpen = async () => {
  Object.assign(form, blank())
  loadingConnections.value = true
  try {
    const list = await listClusterConnections({ include_inactive: false })
    clusterConnections.value = Array.isArray(list) ? list.filter((c) => c.is_active !== false) : []
    if (clusterConnections.value.length) form.clusterConnectionId = clusterConnections.value[0].id
  } catch (e) {
    clusterConnections.value = []
  } finally {
    loadingConnections.value = false
  }
  loadingTargets.value = true
  try {
    const res = await getServers({ limit: 200 })
    servers.value = res.items || []
    const online = servers.value.find((s) => s.admin_state === 'active' && s.agent_state === 'online')
    form.serverId = online ? online.id : null
    if (!servers.value.length) form.kind = 'legacy'
  } catch (e) {
    servers.value = []
  } finally {
    loadingTargets.value = false
  }
  try {
    const res = await getNodes()
    nodes.value = Array.isArray(res) ? res : []
  } catch (e) {
    nodes.value = []
  }
}

const buildTarget = () => {
  if (form.kind === 'server') return form.serverId ? { server_id: form.serverId } : null
  if (form.kind === 'labels') {
    const labels = toObject(form.labels)
    return Object.keys(labels).length ? { labels } : null
  }
  if (form.kind === 'any') return { any: true }
  return form.nodeId ? { node_id: form.nodeId } : undefined // undefined = 本地（走旧入口）
}

const submit = async () => {
  const spider = props.spider
  if (!spider) return
  if (cannotRun.value) {
    ElMessage.warning(spider.missing ? '爬虫在当前版本中已不存在，请先发现 / 发布包含它的版本' : '爬虫已禁用，请先启用')
    return
  }
  const target = buildTarget()
  if (target === null) {
    ElMessage.warning(form.kind === 'server' ? '请选择服务器' : '请至少填写一个标签')
    return
  }
  if (showDistributed.value && form.mode === 'distributed') {
    if (!form.clusterConnectionId) {
      ElMessage.warning('请选择集群连接')
      return
    }
    if (!form.workerCount || form.workerCount < 1) {
      ElMessage.warning('Worker 数至少为 1')
      return
    }
  }
  const body = {
    spider_id: spider.id,
    settings: toObject(form.settings),
    spider_args: toObject(form.spiderArgs),
    env: toObject(form.env),
    use_latest_code: form.useLatest
  }
  if (form.timeout !== null && form.timeout !== undefined && form.timeout !== '') body.timeout_seconds = form.timeout
  const resources = {}
  if (form.memory.trim()) resources.memory = form.memory.trim()
  if (form.cpus) resources.cpus = form.cpus
  if (Object.keys(resources).length) body.resources = resources
  if (form.args.trim()) body.args = form.args.trim()
  if (showDistributed.value && form.mode === 'distributed') {
    body.mode = 'distributed'
    body.worker_count = form.workerCount
    body.cluster_connection_id = form.clusterConnectionId
    if (form.projectName && form.projectName.trim()) body.project_name = form.projectName.trim()
  }
  for (const k of ['settings', 'spider_args', 'env']) if (!Object.keys(body[k]).length) delete body[k]

  submitting.value = true
  try {
    let res
    if (target === undefined) {
      // 本地运行：只有旧入口支持（POST /runs 必须给目标）
      res = await runSpider(spider.id, {
        settings: body.settings, spider_args: body.spider_args, env: body.env,
        timeout_seconds: body.timeout_seconds, args: body.args,
        memory_limit: resources.memory, cpu_limit: resources.cpus
      })
    } else {
      res = await createRun({ ...body, target })
    }
    ElMessage.success(res?.message || '任务已创建')
    visible.value = false
    emit('started', { id: res?.id ?? res?.task_id, ...res })
  } catch (error) {
    notifyError(error, '运行失败')
  } finally {
    submitting.value = false
  }
}
</script>

<style scoped>
.opt-row {
  display: flex;
  justify-content: space-between;
  gap: 12px;
}
.muted {
  color: var(--el-text-color-secondary);
  font-size: 12px;
  margin-left: 4px;
}
.hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  line-height: 1.6;
  margin-top: 4px;
}
.hint.inline {
  margin: 0 0 0 10px;
}
.hint.warn {
  color: var(--el-color-warning);
}
.hint code,
.effective-body code {
  background: var(--cp-page-bg, #f5f7fa);
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 12px;
}
.effective-tip {
  margin-bottom: 8px;
}
.effective-body {
  font-size: 12px;
  line-height: 1.7;
  color: var(--el-text-color-regular);
  margin-top: 4px;
}
.adv {
  border: none;
  margin-left: 0;
}
</style>
