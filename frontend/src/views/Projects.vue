<template>
  <div>
    <div style="display: flex; justify-content: space-between; margin-bottom: 20px">
      <h2>项目管理</h2>
      <el-button v-if="writableTeams.length" type="primary" @click="openCreate">
        <el-icon><Plus /></el-icon>
        创建项目
      </el-button>
    </div>
    
    <el-table :data="projects" v-loading="loading" style="width: 100%">
      <el-table-column prop="id" label="ID" width="80" />
      <el-table-column prop="name" label="项目名称" />
      <el-table-column label="团队" width="140">
        <template #default="{ row }">{{ teamName(row.team_id) }}</template>
      </el-table-column>
      <el-table-column label="代码源" width="90">
        <template #default="{ row }">
          <el-tag size="small" :type="row.source_type === 'git' ? 'primary' : 'info'" effect="plain">
            {{ row.source_type === 'git' ? 'Git' : '上传' }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="当前版本摘要" width="150">
        <template #default="{ row }">
          <span v-if="revisionInfo[row.id]" class="mono" :title="revisionInfo[row.id].digest_full">
            #{{ revisionInfo[row.id].seq }} · {{ revisionInfo[row.id].digest_short }}
          </span>
          <span v-else class="muted">—</span>
        </template>
      </el-table-column>
      <el-table-column label="最近同步" width="170">
        <template #default="{ row }">
          <span v-if="row.last_synced_at">{{ formatDateTime(row.last_synced_at) }}</span>
          <span v-else class="muted">—</span>
        </template>
      </el-table-column>
      <el-table-column prop="description" label="描述" />
      <el-table-column prop="status" label="状态" width="100">
        <template #default="{ row }">
          <el-tag :type="row.status === 'active' ? 'success' : 'info'">
            {{ row.status }}
          </el-tag>
        </template>
      </el-table-column>
      <el-table-column label="创建时间" width="180">
        <template #default="{ row }">{{ formatDateTime(row.created_at) }}</template>
      </el-table-column>
      <el-table-column label="操作" width="240">
        <template #default="{ row }">
          <el-button size="small" type="primary" @click="viewProject(row)">详情</el-button>
          <el-button v-can="{ perm: 'project:write', team: row.team_id }" size="small" @click="handleEdit(row)">编辑</el-button>
          <el-button v-can="{ perm: 'project:delete', team: row.team_id }" size="small" type="danger" @click="handleDelete(row)">删除</el-button>
        </template>
      </el-table-column>
    </el-table>
    
    <!-- 分页 -->
    <Pagination
      v-model:current-page="currentPage"
      v-model:page-size="pageSize"
      :total="total"
      @change="loadProjects"
    />
    
    <!-- 创建/编辑对话框 -->
    <el-dialog v-model="showCreateDialog" :title="editingProject ? '编辑项目' : '创建项目'">
      <el-form :model="projectForm" :rules="rules" ref="formRef" label-width="100px">
        <el-form-item label="项目名称" prop="name">
          <el-input v-model="projectForm.name" />
        </el-form-item>
        
        <el-form-item label="所属团队" prop="team_id">
          <el-select v-model="projectForm.team_id" placeholder="请选择团队" style="width: 100%"
                     :disabled="!!editingProject">
            <el-option
              v-for="team in writableTeams"
              :key="team.id"
              :label="team.name"
              :value="team.id"
            />
          </el-select>
        </el-form-item>

        <template v-if="!editingProject">
          <el-form-item label="代码源">
            <el-radio-group v-model="projectForm.source_mode">
              <el-radio-button value="git">Git 仓库</el-radio-button>
              <el-radio-button value="upload">上传代码包</el-radio-button>
              <el-radio-button value="template">从模板创建</el-radio-button>
              <el-radio-button value="empty">先建空项目</el-radio-button>
            </el-radio-group>
          </el-form-item>

          <template v-if="projectForm.source_mode === 'git'">
            <el-form-item label="Git地址" prop="git_url">
              <el-input v-model="projectForm.git_url" placeholder="https://github.com/user/repo.git 或 git@github.com:user/repo.git" />
            </el-form-item>
            <el-form-item label="分支 / Ref">
              <el-input v-model="projectForm.git_ref" placeholder="默认 main（可填分支 / tag / commit）" />
            </el-form-item>
          </template>
          <template v-if="projectForm.source_mode === 'template'">
            <el-form-item label="包名" prop="package">
              <el-input v-model="projectForm.package" placeholder="Python 包名，如 news_site（小写字母开头，不以数字结尾）" />
            </el-form-item>
            <el-form-item label="示例爬虫名" prop="spider_name">
              <el-input v-model="projectForm.spider_name" placeholder="如 news" />
            </el-form-item>
            <el-form-item label="起始 URL" prop="start_url">
              <el-input v-model="projectForm.start_url" placeholder="https://example.com/" />
            </el-form-item>
            <el-form-item label="自动发布">
              <el-switch v-model="projectForm.publish" />
              <span class="muted" style="margin-left: 8px; font-size: 12px">生成后设为当前版本并同步出示例爬虫</span>
            </el-form-item>
            <el-alert type="info" :closable="false" show-icon style="margin-bottom: 16px">
              <template #title>内置最小 Crawlo 项目模板（同 <code>crawlo startproject &lt;包名&gt; minimal</code>）</template>
              <div style="font-size: 12px; line-height: 1.7">
                生成 crawlo.cfg、run.py、settings / items / pipelines / middlewares 与一个示例爬虫，作为项目的第 1 个版本；
                控制面只渲染模板、不执行代码。之后可在项目工作台上传新版本或配置 Git。
              </div>
            </el-alert>
          </template>
          <el-alert
            v-if="projectForm.source_mode === 'upload' || projectForm.source_mode === 'empty'"
            type="info"
            :closable="false"
            show-icon
            style="margin-bottom: 16px"
          >
            <template #title>
              {{ projectForm.source_mode === 'upload' ? '创建后可在项目工作台「代码」页上传代码包' : '先建空项目，之后可在项目里上传代码包或配置 Git' }}
            </template>
            <div style="font-size: 12px; line-height: 1.7">
              上传需为 .zip / .tar / .tar.gz / .tgz / .tar.bz2（≤ 100 MB，根目录必须包含 <code>crawlo.cfg</code>）；
              配置 Git 后可在项目工作台点击「从 Git 同步」。
            </div>
          </el-alert>
        </template>

        <el-form-item label="描述" prop="description">
          <el-input v-model="projectForm.description" type="textarea" :rows="3" />
        </el-form-item>
      </el-form>
      
      <template #footer>
        <el-button @click="showCreateDialog = false">取消</el-button>
        <el-button type="primary" @click="handleSubmit">确定</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted, computed } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { notifyError } from '@/api/request'
import { Plus } from '@element-plus/icons-vue'
import { getProjects, createProject, createProjectFromTemplate, updateProject, deleteProject } from '@/api/project'
import { getRevision } from '@/api/revision'
import { useUserStore } from '@/stores/user'
import { formatDateTime } from '@/utils/common'
import Pagination from '@/components/Pagination.vue'

const router = useRouter()
const userStore = useUserStore()
const projects = ref([])
const revisionInfo = ref({})
// 新建项目的团队下拉：只列有 project:write 的团队
const writableTeams = computed(() => userStore.teamsWith('project:write'))
const teamName = (id) => userStore.teams.find(t => t.id === id)?.name || `#${id}`
const loading = ref(false)
const showCreateDialog = ref(false)
const editingProject = ref(null)
const formRef = ref(null)
const total = ref(0)
const currentPage = ref(1)
const pageSize = ref(10)

const projectForm = reactive({
  name: '',
  description: '',
  team_id: null,
  source_mode: 'git',
  git_url: '',
  git_ref: 'main',
  package: '',
  spider_name: '',
  start_url: '',
  publish: true
})

// 模板参数（与后端 project_template 的校验一致；服务端仍会校验）
const IDENT_RE = /^[a-z][a-z0-9_]*$/
const URL_RE = /^https?:\/\/[^\s'"\\]+$/i
const templateRule = (check) => [{
  trigger: 'blur',
  validator: (rule, value, callback) => {
    if (editingProject.value || projectForm.source_mode !== 'template') return callback()
    const msg = check((value || '').trim())
    return msg ? callback(new Error(msg)) : callback()
  }
}]

const rules = {
  package: templateRule((v) => {
    if (!v) return '请输入包名'
    if (!IDENT_RE.test(v)) return '包名应以小写字母开头，只能包含小写字母、数字和下划线'
    if (/\d$/.test(v)) return '包名不应以数字结尾'
    return ''
  }),
  spider_name: templateRule((v) => {
    if (!v) return '请输入示例爬虫名'
    return IDENT_RE.test(v) ? '' : '爬虫名应以小写字母开头，只能包含小写字母、数字和下划线'
  }),
  start_url: templateRule((v) => {
    if (!v) return '请输入起始 URL'
    return URL_RE.test(v) ? '' : '请输入 http:// 或 https:// 开头的完整地址'
  }),
  name: [{ required: true, message: '请输入项目名称', trigger: 'blur' }],
  team_id: [{ required: true, message: '请选择团队', trigger: 'change' }],
  git_url: [{
    trigger: 'blur',
    validator: (rule, value, callback) => {
      if (editingProject.value) return callback()
      if (projectForm.source_mode !== 'git') return callback()
      const v = (value || '').trim()
      if (!v) return callback(new Error('请输入 Git 仓库地址'))
      if (!/^(https?:\/\/|git@|ssh:\/\/)/i.test(v)) {
        return callback(new Error('请输入 HTTP(S) 或 SSH（git@host:path）格式的 Git 地址'))
      }
      callback()
    }
  }]
}

onMounted(() => {
  loadProjects()
})

const defaultTeamId = () => {
  const current = userStore.currentTeamId
  if (current && writableTeams.value.some(t => t.id === current)) return current
  return writableTeams.value[0]?.id ?? null
}

const openCreate = () => {
  editingProject.value = null
  resetProjectForm()
  showCreateDialog.value = true
}

const loadProjects = async ({ page, size } = {}) => {
  try {
    loading.value = true
    const currentPageNum = page || currentPage.value
    const pageSizeNum = size || pageSize.value
    const skip = (currentPageNum - 1) * pageSizeNum
    
    const params = { skip, limit: pageSizeNum }
    if (userStore.currentTeamId) params.team_id = userStore.currentTeamId   // 按当前团队过滤
    const response = await getProjects(params)
    projects.value = response.items || []
    total.value = response.total || 0
    loadRevisionInfo(projects.value)
    
    // 更新当前页码和每页数量
    currentPage.value = currentPageNum
    pageSize.value = pageSizeNum
  } catch (error) {
    notifyError(error, '加载项目列表失败')
  } finally {
    loading.value = false
  }
}

const loadRevisionInfo = async (rows) => {
  const next = {}
  const tasks = (rows || [])
    .filter((p) => p.current_revision_id)
    .map(async (p) => {
      try {
        const rev = await getRevision(p.id, p.current_revision_id, { silent: true })
        next[p.id] = {
          seq: rev.seq,
          digest_short: rev.digest_short || (rev.digest || '').slice(0, 12),
          digest_full: rev.digest_full || rev.digest || ''
        }
      } catch (e) {
        // 获取当前版本摘要失败不影响列表展示
      }
    })
  await Promise.all(tasks)
  revisionInfo.value = next
}

const handleSubmit = async () => {
  try {
    await formRef.value.validate()
    
    if (editingProject.value) {
      const { name, description } = projectForm
      await updateProject(editingProject.value.id, { name, description: description || null })
      ElMessage.success('更新成功')
    } else {
      const payload = {
        name: projectForm.name,
        description: projectForm.description || null,
        team_id: projectForm.team_id
      }
      if (projectForm.source_mode === 'template') {
        const res = await createProjectFromTemplate({
          ...payload,
          package: projectForm.package.trim(),
          spider_name: projectForm.spider_name.trim(),
          start_url: projectForm.start_url.trim(),
          publish: projectForm.publish
        })
        ElMessage.success(res.published
          ? `已从模板创建并发布（示例爬虫：${(res.spiders || []).join('、') || '无'}）`
          : '已从模板创建（版本 #1 未发布）')
        showCreateDialog.value = false
        resetProjectForm()
        loadProjects()
        return
      }
      if (projectForm.source_mode === 'git') {
        payload.source_type = 'git'
        payload.git_url = projectForm.git_url.trim()
        payload.git_ref = projectForm.git_ref.trim() || 'main'
      } else {
        // 上传 / 先建空项目：代码源记为 upload，之后在项目工作台上传或改为 Git
        payload.source_type = 'upload'
      }
      await createProject(payload)
      ElMessage.success('创建成功')
    }
    
    showCreateDialog.value = false
    resetProjectForm()
    loadProjects()
  } catch (error) {
    notifyError(error, '操作失败')
  }
}

const handleEdit = (row) => {
  editingProject.value = row
  Object.assign(projectForm, {
    name: row.name || '',
    description: row.description || '',
    team_id: row.team_id,
    source_mode: row.source_type === 'git' ? 'git' : 'upload',
    git_url: row.git_url || '',
    git_ref: row.git_ref || 'main'
  })
  showCreateDialog.value = true
}

const viewProject = (row) => {
  router.push(`/projects/${row.id}`)
}

const handleDelete = async (row) => {
  try {
    await ElMessageBox.confirm('确定要删除该项目吗？', '提示', {
      type: 'warning'
    })
    await deleteProject(row.id)
    ElMessage.success('删除成功')
    loadProjects()
  } catch (error) {
    if (error !== 'cancel') {
      notifyError(error, '删除失败')
    }
  }
}

const resetProjectForm = () => {
  Object.assign(projectForm, {
    name: '',
    description: '',
    team_id: defaultTeamId(),
    source_mode: 'git',
    git_url: '',
    git_ref: 'main',
    package: '',
    spider_name: '',
    start_url: '',
    publish: true
  })
}
</script>

<style scoped>
.mono {
  font-family: 'SF Mono', Menlo, Consolas, monospace;
  font-size: 12px;
}
.muted {
  color: var(--cp-text-secondary, #909399);
}
code {
  background: var(--cp-page-bg, #f5f7fa);
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 12px;
}
</style>
