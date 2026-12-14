<template>
  <!-- 中文 locale：组件按需引入后不再通过 app.use(ElementPlus, { locale }) 设置 -->
  <el-config-provider :locale="zhCn">
    <RouteProgress />
    <router-view />
  </el-config-provider>
</template>

<script setup>
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import RouteProgress from '@/components/RouteProgress.vue'
import { useThemeStore } from '@/stores/theme'

// 应用启动时初始化主题（html.dark class），确保登录页等非布局页面也生效
useThemeStore()
</script>

<style>
/* 全局样式已迁移至 styles/global.css 与 styles/tokens.css */
</style>
