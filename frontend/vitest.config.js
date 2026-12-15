// Vitest：复用 vite.config.js（@ 别名、Vue 插件、Element Plus 按需引入），DOM 环境用 happy-dom
import { defineConfig, mergeConfig } from 'vitest/config'
import viteConfig from './vite.config.js'

export default mergeConfig(viteConfig, defineConfig({
  test: {
    environment: 'happy-dom',
    include: ['tests/**/*.spec.js'],
    setupFiles: ['tests/setup.js'],
    restoreMocks: true,
    server: {
      deps: {
        // Element Plus 按需引入会带上组件样式（.css），交给 Vite 处理而不是由 Node 直接加载
        inline: ['element-plus']
      }
    }
  }
}))
