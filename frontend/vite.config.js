import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import Components from 'unplugin-vue-components/vite'
import { ElementPlusResolver } from 'unplugin-vue-components/resolvers'
import { resolve } from 'path'

export default defineConfig({
  plugins: [
    vue(),
    // Element Plus 按需引入组件、指令（v-loading）及其样式（V3 P5：不再全量引入 index.css）。
    // ElMessage / ElMessageBox 等函数式调用不经过模板，样式在 main.js 里单独引入
    Components({
      resolvers: [ElementPlusResolver({ importStyle: 'css' })],
      dts: false
    })
  ],
  build: {
    // 框架运行时拆成独立 vendor chunk（版本不变时浏览器缓存可复用）。
    // Element Plus 不整体合并：合成一个 chunk 会在首屏一次性加载所有页面用到的组件（实测约 900 KB），
    // 交给 Rollup 按页面自然拆分（el-table / el-select 等成为共享 chunk）；highlight.js 只在代码浏览页懒加载
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return undefined
          if (/[\\/]node_modules[\\/](vue|@vue|vue-router|pinia|vue-demi)[\\/]/.test(id)) return 'vendor-vue'
          if (/[\\/]node_modules[\\/]axios[\\/]/.test(id)) return 'vendor-axios'
          return undefined
        }
      }
    }
  },
  resolve: {
    alias: {
      '@': resolve(__dirname, 'src')
    }
  },
  server: {
    // E2E 等场景可用环境变量改端口与后端地址（默认不变：3000 → 127.0.0.1:18000）
    port: Number(process.env.VITE_PORT) || 3000,
    strictPort: true,
    proxy: {
      '/api': {
        target: process.env.VITE_PROXY_TARGET || 'http://127.0.0.1:18000',
        changeOrigin: true
      }
      // 实时日志改走 SSE（/api/v1/... 事件流，V3 P2），不再有 /ws WebSocket
    }
  }
})
