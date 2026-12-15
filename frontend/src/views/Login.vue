<template>
  <div class="login-container">
    <el-card class="login-card">
      <template #header>
        <div class="login-header">
          <img src="@/assets/crawlopilot-logo.png" class="login-logo" alt="CrawloPilot" />
          <h2>CrawloPilot 登录</h2>
        </div>
      </template>
      
      <el-form :model="loginForm" :rules="rules" ref="loginFormRef" @submit.prevent="handleLogin">
        <el-form-item prop="username">
          <el-input
            v-model="loginForm.username"
            placeholder="用户名或手机号"
            :prefix-icon="User"
            size="large"
          />
        </el-form-item>
        
        <el-form-item prop="password">
          <el-input
            v-model="loginForm.password"
            type="password"
            placeholder="密码"
            :prefix-icon="Lock"
            size="large"
            show-password
          />
        </el-form-item>
        
        <el-form-item>
          <el-button 
            type="primary" 
            size="large" 
            @click="handleLogin"
            :loading="loading"
            style="width: 100%"
          >
            登录
          </el-button>
        </el-form-item>
        
        <el-form-item v-if="allowRegister">
          <el-button 
            size="large" 
            @click="showRegister = true"
            style="width: 100%"
          >
            注册新账号
          </el-button>
        </el-form-item>
      </el-form>
    </el-card>
    
    <!-- 注册对话框 -->
    <el-dialog v-model="showRegister" title="注册" width="500px">
      <el-form :model="registerForm" :rules="registerRules" ref="registerFormRef"
               label-position="left" label-width="80px">
        <el-form-item prop="username" label="用户名">
          <el-input v-model="registerForm.username" placeholder="用户名或手机号" />
        </el-form-item>

        <el-form-item prop="email" label="邮箱">
          <el-input v-model="registerForm.email" type="email" placeholder="可选" />
        </el-form-item>

        <el-form-item prop="password" label="密码">
          <el-input v-model="registerForm.password" type="password" show-password />
        </el-form-item>
        
        <el-form-item prop="confirm_password" label="确认密码">
          <el-input v-model="registerForm.confirm_password" type="password" show-password />
        </el-form-item>
      </el-form>
      
      <template #footer>
        <el-button @click="showRegister = false">取消</el-button>
        <el-button type="primary" @click="handleRegister">注册</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup>
import { ref, reactive, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { login, register, getAuthConfig } from '@/api/auth'
import { User, Lock } from '@element-plus/icons-vue'
import { useUserStore } from '@/stores/user'

const route = useRoute()
const router = useRouter()
const userStore = useUserStore()
const loginFormRef = ref(null)
const registerFormRef = ref(null)
const loading = ref(false)
const showRegister = ref(false)
// 是否显示注册入口：按后端 GET /auth/config 的 allow_register；取不到时按关闭处理
const allowRegister = ref(false)

onMounted(async () => {
  try {
    const cfg = await getAuthConfig()
    allowRegister.value = !!cfg?.allow_register
  } catch (e) {
    allowRegister.value = false
  }
})

const loginForm = reactive({
  username: '',
  password: ''
})

const rules = {
  username: [{ required: true, message: '请输入用户名', trigger: 'blur' }],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }]
}

const registerForm = reactive({
  username: '',
  email: '',
  password: '',
  confirm_password: ''
})

const validateConfirmPassword = (rule, value, callback) => {
  if (value !== registerForm.password) {
    callback(new Error('两次密码不一致'))
  } else {
    callback()
  }
}

// 用户名：普通用户名（字母/数字/下划线/中划线，3-64 位）或 11 位手机号
const USERNAME_PATTERN = /^[a-zA-Z0-9_-]{3,64}$/
const PHONE_PATTERN = /^1[3-9]\d{9}$/
const validateUsername = (rule, value, callback) => {
  if (!value) {
    callback(new Error('请输入用户名'))
  } else if (USERNAME_PATTERN.test(value) || PHONE_PATTERN.test(value)) {
    callback()
  } else {
    callback(new Error('请输入 3-64 位字母/数字/下划线，或 11 位手机号'))
  }
}

const registerRules = {
  username: [{ validator: validateUsername, trigger: 'blur' }],
  email: [
    // 可选，但填写则需为合法邮箱
    { type: 'email', message: '请输入有效的邮箱地址', trigger: 'blur' }
  ],
  password: [{ required: true, message: '请输入密码', trigger: 'blur' }],
  confirm_password: [
    { required: true, message: '请确认密码', trigger: 'blur' },
    { validator: validateConfirmPassword, trigger: 'blur' }
  ]
}

const handleLogin = async () => {
  // 先做表单校验（用户名 / 密码必填）：此前未校验，空表单也会发请求、得到含糊的接口错误
  try {
    await loginFormRef.value?.validate()
  } catch {
    return
  }
  try {
    loading.value = true
    const res = await login(loginForm)
    userStore.setToken(res.access_token)
    userStore.user = null   // 换了账号：重新拉取 /auth/me（权限、团队）
    ElMessage.success('登录成功')
    const redirect = typeof route.query.redirect === 'string' && route.query.redirect.startsWith('/')
      ? route.query.redirect
      : '/'
    if (res.must_change_password) {
      router.push({ path: '/change-password', query: { redirect } })
      return
    }
    router.push(redirect)
  } catch (error) {
    /* 错误提示由请求拦截器统一给出（登录接口 401 → "用户名或密码错误"） */
  } finally {
    loading.value = false
  }
}

const handleRegister = async () => {
  try {
    await registerFormRef.value.validate()
    const { confirm_password, ...data } = registerForm
    data.email = data.email?.trim() || null  // 邮箱可选：空串转 null，避免后端格式校验 422
    const created = await register(data)
    if (created?.status === 'pending') {
      ElMessage.success('注册成功，账号待管理员审批，审批通过后即可登录')
    } else {
      ElMessage.success('注册成功，请登录')
    }
    showRegister.value = false
  } catch (error) {
    // 表单校验失败由 element 提示；接口错误由请求拦截器统一提示
    if (error === false || error?.fields) return
  }
}
</script>

<style scoped>
.login-container {
  display: flex;
  justify-content: center;
  align-items: center;
  min-height: 100vh;
  background: var(--cp-login-gradient);
  position: relative;
  overflow: hidden;
}

/* 背景装饰光斑 */
.login-container::before,
.login-container::after {
  content: '';
  position: absolute;
  border-radius: 50%;
  filter: blur(80px);
  opacity: 0.35;
}
.login-container::before {
  width: 420px;
  height: 420px;
  background: #6ea8ff;
  top: -120px;
  right: -80px;
}
.login-container::after {
  width: 360px;
  height: 360px;
  background: #3b7cff;
  bottom: -100px;
  left: -60px;
}

.login-card {
  width: 400px;
  position: relative;
  z-index: 1;
  border: none;
  border-radius: var(--cp-radius-lg);
  box-shadow: var(--cp-shadow-3);
  background: rgba(255, 255, 255, 0.92);
  backdrop-filter: blur(12px);
  animation: cp-fade-up 0.5s var(--cp-ease-out) both;
}

.login-card :deep(.el-card__header) {
  text-align: center;
  border-bottom: none;
  padding-bottom: 0;
}

.login-card :deep(.el-card__body) {
  padding-top: 8px;
}

.login-header {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}

.login-header h2 {
  font-weight: 600;
  letter-spacing: 1px;
  color: var(--cp-text-primary);
}

.login-logo {
  width: 72px;
  height: 72px;
  object-fit: contain;
  filter: drop-shadow(0 4px 12px rgba(47, 102, 224, 0.25));
}
</style>
