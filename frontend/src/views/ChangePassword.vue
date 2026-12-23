<template>
  <div class="change-password-page">
    <el-card class="change-password-card" shadow="always">
      <template #header>
        <div class="card-title">修改密码</div>
        <div class="card-sub" v-if="userStore.mustChangePassword">
          首次登录或密码被管理员重置后，需要先设置新密码才能继续使用。
        </div>
      </template>
      <el-form ref="formRef" :model="form" :rules="rules" label-position="top" @submit.prevent>
        <el-form-item label="当前密码" prop="old_password">
          <el-input v-model="form.old_password" type="password" show-password autocomplete="current-password" />
        </el-form-item>
        <el-form-item label="新密码" prop="new_password">
          <el-input v-model="form.new_password" type="password" show-password autocomplete="new-password"
                    placeholder="至少 8 位" />
        </el-form-item>
        <el-form-item label="确认新密码" prop="confirm">
          <el-input v-model="form.confirm" type="password" show-password autocomplete="new-password" />
        </el-form-item>
        <div class="actions">
          <el-button @click="handleLogout">退出登录</el-button>
          <el-button type="primary" :loading="saving" @click="submit">保存</el-button>
        </div>
      </el-form>
    </el-card>
  </div>
</template>

<script setup>
import { reactive, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { changePassword, logout as apiLogout } from '@/api/auth'
import { useUserStore } from '@/stores/user'

const router = useRouter()
const route = useRoute()
const userStore = useUserStore()
const formRef = ref()
const saving = ref(false)
const form = reactive({ old_password: '', new_password: '', confirm: '' })

const rules = {
  old_password: [{ required: true, message: '请输入当前密码', trigger: 'blur' }],
  new_password: [
    { required: true, message: '请输入新密码', trigger: 'blur' },
    { min: 8, message: '密码长度至少 8 位', trigger: 'blur' }
  ],
  confirm: [{
    validator: (_rule, value, cb) => (value === form.new_password ? cb() : cb(new Error('两次输入的密码不一致'))),
    trigger: 'blur'
  }]
}

async function submit() {
  try {
    await formRef.value.validate()
  } catch {
    return
  }
  saving.value = true
  try {
    const res = await changePassword(form.old_password, form.new_password)
    // 改密后旧 token 失效，换成响应里的新 token
    userStore.setToken(res.access_token)
    await userStore.fetchUser()
    ElMessage.success('密码已修改')
    const redirect = typeof route.query.redirect === 'string' && route.query.redirect.startsWith('/')
      && route.query.redirect !== '/change-password' ? route.query.redirect : '/'
    router.push(redirect)
  } catch (e) {
    // 错误提示由请求拦截器统一给出
  } finally {
    saving.value = false
  }
}

async function handleLogout() {
  // 与顶栏"退出登录"一致：先让服务端吊销本账号的登录 token（失败也照常退出），再清本地状态
  try { await apiLogout() } catch (e) { /* 忽略 */ }
  userStore.logout()
  router.push('/login')
}
</script>

<style scoped>
.change-password-page {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--cp-page-bg);
  padding: var(--cp-space-lg);
}

.change-password-card {
  width: 420px;
  max-width: 100%;
}

.card-title {
  font-size: 18px;
  font-weight: 600;
}

.card-sub {
  margin-top: 6px;
  font-size: 13px;
  color: var(--cp-text-secondary);
}

.actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--cp-space-sm, 8px);
}
</style>
