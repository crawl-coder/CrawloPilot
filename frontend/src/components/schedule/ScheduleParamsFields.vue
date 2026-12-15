<template>
  <el-form-item :label="labels.settings">
    <KeyValueTable v-model="settings" key-placeholder="如 LOG_LEVEL" value-placeholder="如 DEBUG（留空用默认）" add-label="设置（-s）" />
  </el-form-item>
  <el-form-item :label="labels.spiderArgs">
    <KeyValueTable v-model="spiderArgs" key-placeholder="如 start_date" value-placeholder="如 2026-12-01（留空用默认）" add-label="参数（-a）" />
  </el-form-item>
  <el-form-item :label="labels.env">
    <KeyValueTable v-model="env" key-placeholder="如 API_REGION" value-placeholder="值，或 secret:<名称>" add-label="环境变量" />
    <div class="hint">留空则用项目 / 爬虫默认值；env 值可写 <code>secret:&lt;名称&gt;</code> 引用密钥。</div>
  </el-form-item>

  <el-form-item :label="labels.args">
    <el-input v-model="args" placeholder="兼容旧用法：如 -a start_date=2026-08-01（追加到启动命令末尾）" />
  </el-form-item>
</template>

<script setup>
// 调度运行参数表单项（-s 设置 / -a 参数 / 环境变量 / 附加命令行参数），
// 调度对话框（ScheduleFormDialog）与爬虫表单的调度区（SpiderFormDialog）共用；放在 el-form 内使用
import KeyValueTable from '@/components/KeyValueTable.vue'

defineProps({
  // 表单项标题（两处表单的措辞不同，由调用方传入）
  labels: {
    type: Object,
    default: () => ({ settings: 'Crawlo 设置', spiderArgs: '爬虫参数', env: '环境变量', args: '命令行参数' })
  }
})

const settings = defineModel('settings', { type: Array, default: () => [] })
const spiderArgs = defineModel('spiderArgs', { type: Array, default: () => [] })
const env = defineModel('env', { type: Array, default: () => [] })
const args = defineModel('args', { type: String, default: '' })
</script>

<style scoped>
.hint {
  font-size: 12px;
  color: var(--el-text-color-secondary);
  line-height: 1.6;
  margin-top: 4px;
}
.hint code {
  background: var(--cp-page-bg, #f5f7fa);
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 12px;
}
</style>
