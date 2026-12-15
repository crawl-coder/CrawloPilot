<template>
  <el-card class="profile-card cp-animate-in" shadow="never">
    <template #header>
      <div class="panel-header">
        <div class="panel-title">
          <span class="panel-icon icon-key"><el-icon><User /></el-icon></span>
          <h3>资料与密码</h3>
        </div>
      </div>
    </template>

    <el-row :gutter="24">
      <el-col :xs="24" :md="12">
        <div class="section-title">编辑资料</div>
        <el-form :model="profile" label-width="70px" size="default">
          <el-form-item label="姓名">
            <el-input v-model="profile.full_name" maxlength="128" />
          </el-form-item>
          <el-form-item label="邮箱">
            <el-input v-model="profile.email" placeholder="可选" />
          </el-form-item>
          <el-form-item>
            <el-button type="primary" :loading="savingProfile" @click="saveProfile">保存资料</el-button>
          </el-form-item>
        </el-form>
      </el-col>
      <el-col :xs="24" :md="12">
        <div class="section-title">修改密码</div>
        <el-form ref="pwdRef" :model="pwd" :rules="pwdRules" label-width="90px">
          <el-form-item label="当前密码" prop="old_password">
            <el-input v-model="pwd.old_password" type="password" show-password autocomplete="current-password" />
          </el-form-item>
          <el-form-item label="新密码" prop="new_password">
            <el-input v-model="pwd.new_password" type="password" show-password autocomplete="new-password" />
          </el-form-item>
          <el-form-item label="确认新密码" prop="confirm">
            <el-input v-model="pwd.confirm" type="password" show-password autocomplete="new-password" />
          </el-form-item>
          <el-form-item>
            <el-button type="primary" :loading="savingPwd" @click="savePassword">修改密码</el-button>
            <span class="hint">修改后其他设备上的登录会失效</span>
          </el-form-item>
        </el-form>
      </el-col>
    </el-row>
  </el-card>
</template>

<script setup>
import { reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { User } from '@element-plus/icons-vue'
import { changePassword, updateProfile } from '@/api/auth'
import { useUserStore } from '@/stores/user'

const userStore = useUserStore()
const profile = reactive({ full_name: '', email: '' })
const savingProfile = ref(false)
const savingPwd = ref(false)
const pwdRef = ref()
const pwd = reactive({ old_password: '', new_password: '', confirm: '' })
const pwdRules = {
  old_password: [{ required: true, message: '请输入当前密码', trigger: 'blur' }],
  new_password: [
    { required: true, message: '请输入新密码', trigger: 'blur' },
    { min: 8, message: '密码长度至少 8 位', trigger: 'blur' }
  ],
  confirm: [{
    validator: (_r, v, cb) => (v === pwd.new_password ? cb() : cb(new Error('两次输入的密码不一致'))),
    trigger: 'blur'
  }]
}

watch(() => userStore.user, (u) => {
  profile.full_name = u?.full_name || ''
  profile.email = u?.email || ''
}, { immediate: true })

async function saveProfile() {
  savingProfile.value = true
  try {
    userStore.user = await updateProfile({ full_name: profile.full_name, email: profile.email?.trim() || null })
    ElMessage.success('资料已保存')
  } catch (e) {
    // 错误提示由请求拦截器统一给出
  } finally {
    savingProfile.value = false
  }
}

async function savePassword() {
  try {
    await pwdRef.value.validate()
  } catch {
    return
  }
  savingPwd.value = true
  try {
    const res = await changePassword(pwd.old_password, pwd.new_password)
    userStore.setToken(res.access_token)
    Object.assign(pwd, { old_password: '', new_password: '', confirm: '' })
    ElMessage.success('密码已修改')
  } catch (e) {
    // 错误提示由请求拦截器统一给出
  } finally {
    savingPwd.value = false
  }
}
</script>

<style scoped>
@import './profile-shared.css';

.section-title {
  font-weight: 600;
  margin-bottom: 12px;
  color: var(--cp-text-primary);
}

.hint {
  margin-left: 12px;
  font-size: 12px;
  color: var(--cp-text-secondary);
}
</style>
