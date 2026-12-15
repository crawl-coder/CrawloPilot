import request from './request'

export function login(data) {
  const formData = new URLSearchParams()
  formData.append('username', data.username)
  formData.append('password', data.password)

  return request.post('/auth/login', formData, {
    headers: {
      'Content-Type': 'application/x-www-form-urlencoded'
    }
  })
}

// 公开配置（无需登录）：{ allow_register: bool }
export function getAuthConfig() {
  return request.get('/auth/config', { silent: true })
}

// 注册：开放注册时得到"待审批"账号，管理员审批后才能登录
export function register(data) {
  return request.post('/auth/register', data)
}

// 当前用户：{ is_superuser, must_change_password, teams: [{ id, name, role, permissions }], platform_permissions }
export function getCurrentUser() {
  return request.get('/auth/me')
}

// 修改本人资料（姓名、邮箱）
export function updateProfile(data) {
  return request.patch('/auth/me', data)
}

// 修改本人密码（需要旧密码）；成功后旧 token 失效，响应里带新的 access_token
export function changePassword(oldPassword, newPassword) {
  return request.put('/auth/me/password', { old_password: oldPassword, new_password: newPassword })
}

// 登出：使本账号所有已签发的登录 token 失效
export function logout() {
  return request.post('/auth/logout', null, { silent: true })
}

// ---- API Token ----
export function getMyTokens() {
  return request.get('/auth/me/tokens')
}

// { name, team_id?, scopes: [], expires_in_days? } → 含明文 token（只返回一次）
export function createMyToken(data) {
  return request.post('/auth/me/tokens', data)
}

export function revokeMyToken(id) {
  return request.delete(`/auth/me/tokens/${id}`)
}

// 权限码与团队角色预设
export function getPermissionCatalog() {
  return request.get('/auth/permissions')
}

// 获取个人 Git 凭据（脱敏）
export function getMyGitCredentials() {
  return request.get('/auth/me/git-credentials')
}

// 保存个人 Git 凭据（秘密字段留空=保留原值）
export function saveMyGitCredentials(data) {
  return request.put('/auth/me/git-credentials', data)
}

// 清除个人 Git 凭据
export function deleteMyGitCredentials() {
  return request.delete('/auth/me/git-credentials')
}

// 登录日志（admin 看全部，普通用户看自己）
export function getLoginLogs(params) {
  return request.get('/auth/login-logs', { params })
}
