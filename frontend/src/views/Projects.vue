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
import { getProjects, createProject, updateProject, deleteProject } from '@/api/project'
import { useUserStore } from '@/stores/user'
import { formatDateTime } from '@/utils/common'
import Pagination from '@/components/Pagination.vue'

const router = useRouter()
const userStore = useUserStore()
const projects = ref([])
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
  team_id: null
})

const rules = {
  name: [{ required: true, message: '请输入项目名称', trigger: 'blur' }],
  team_id: [{ required: true, message: '请选择团队', trigger: 'change' }]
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
    
    // 更新当前页码和每页数量
    currentPage.value = currentPageNum
    pageSize.value = pageSizeNum
  } catch (error) {
    notifyError(error, '加载项目列表失败')
  } finally {
    loading.value = false
  }
}

const handleSubmit = async () => {
  try {
    await formRef.value.validate()
    
    if (editingProject.value) {
      const { name, description } = projectForm
      await updateProject(editingProject.value.id, { name, description })
      ElMessage.success('更新成功')
    } else {
      await createProject(projectForm)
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
  Object.assign(projectForm, row)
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
    team_id: defaultTeamId()
  })
}
</script>

<style scoped>
</style>
