import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import Components from 'unplugin-vue-components/vite'
import { ElementPlusResolver } from 'unplugin-vue-components/resolvers'
import { resolve } from 'path'

export default defineConfig({
  plugins: [
    vue(),
    // Element Plus 按需引入组件与指令（v-loading）。样式仍在 main.js 全量引入一份 CSS，
    // 避免 ElMessage / ElMessageBox 等函数式调用缺样式
    Components({
      resolvers: [ElementPlusResolver({ importStyle: false })],
      dts: false
    })
  ],
  resolve: {
    alias: {
      '@': resolve(__dirname, 'src')
    }
  },
  server: {
    port: 3000,
    strictPort: true,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:18000',
        changeOrigin: true
      },
      // 任务实时日志 WebSocket
      '/ws': {
        target: 'ws://127.0.0.1:18000',
        ws: true,
        changeOrigin: true
      }
    }
  }
})
