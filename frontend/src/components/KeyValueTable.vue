<template>
  <div class="kv-table">
    <div v-for="(row, idx) in rows" :key="idx" class="kv-row">
      <el-input v-model="row.key" :placeholder="keyPlaceholder" size="small" class="kv-key" />
      <span class="kv-eq">=</span>
      <el-input v-model="row.value" :placeholder="valuePlaceholder" size="small" class="kv-value"
                :type="secret ? 'password' : 'text'" :show-password="secret" />
      <el-button size="small" text type="danger" @click="remove(idx)">删除</el-button>
    </div>
    <el-button size="small" text type="primary" @click="add">+ 添加{{ addLabel }}</el-button>
  </div>
</template>

<script setup>
// 键值表格：v-model 为 [{ key, value }] 数组；转对象用 utils/serverState.toObject
const rows = defineModel({ type: Array, default: () => [] })

defineProps({
  keyPlaceholder: { type: String, default: '键' },
  valuePlaceholder: { type: String, default: '值' },
  addLabel: { type: String, default: '' },
  secret: { type: Boolean, default: false }
})

const add = () => {
  rows.value = [...rows.value, { key: '', value: '' }]
}

const remove = (idx) => {
  rows.value = rows.value.filter((_, i) => i !== idx)
}
</script>

<style scoped>
.kv-table {
  width: 100%;
}
.kv-row {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 6px;
}
.kv-key {
  width: 40%;
}
.kv-value {
  flex: 1;
}
.kv-eq {
  color: var(--el-text-color-secondary);
}
</style>
