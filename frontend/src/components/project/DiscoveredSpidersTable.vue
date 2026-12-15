<template>
  <el-table :data="spiders" size="small" border :empty-text="emptyText">
    <el-table-column prop="name" label="爬虫名称" min-width="140" />
    <el-table-column prop="class" label="类名" min-width="130">
      <template #default="{ row }">{{ row.class || row.class_name || '-' }}</template>
    </el-table-column>
    <el-table-column prop="module" label="模块" min-width="200" />
    <el-table-column label="域名" min-width="180">
      <template #default="{ row }">{{ (row.allowed_domains || []).join(', ') || '-' }}</template>
    </el-table-column>
  </el-table>
</template>

<script setup>
// 静态发现结果中的爬虫表格（版本发现结果 / 立即发现结果两个对话框共用）
defineProps({
  spiders: { type: Array, default: () => [] },
  emptyText: { type: String, default: '未发现爬虫' }
})
</script>
