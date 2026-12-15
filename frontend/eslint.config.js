// ESLint flat config（ESLint 9）
// - @eslint/js recommended：未使用变量、未定义变量、重复 key 等真实问题按 error 处理
// - eslint-plugin-vue flat/recommended：Vue 3 规则（含 <script setup> 编译宏 defineProps / defineModel 等）
// - 纯排版类规则（属性换行、单行元素换行等）项目一直未统一，设为 off，避免一次性大面积改格式；
//   需要时可交给格式化工具统一处理
import js from '@eslint/js'
import pluginVue from 'eslint-plugin-vue'
import globals from 'globals'

export default [
  {
    ignores: ['dist/**', 'node_modules/**', 'coverage/**']
  },
  js.configs.recommended,
  ...pluginVue.configs['flat/recommended'],
  {
    files: ['**/*.{js,mjs,vue}'],
    languageOptions: {
      ecmaVersion: 'latest',
      sourceType: 'module',
      globals: {
        ...globals.browser
      }
    },
    rules: {
      // 以下划线开头的参数 / 变量视为有意忽略（如 (_, i) => ...）；
      // 解构剔除字段（const { confirm_password, ...data } = form）也视为有意忽略
      'no-unused-vars': ['error', {
        argsIgnorePattern: '^_',
        varsIgnorePattern: '^_',
        caughtErrors: 'none',
        ignoreRestSiblings: true
      }],
      // 空 catch 在本项目用于"失败静默（如轮询 / 可选数据）"，允许但要求写注释说明
      'no-empty': ['error', { allowEmptyCatch: true }],

      // ---- 风格类：按项目现状关闭 ----
      'vue/max-attributes-per-line': 'off',
      'vue/singleline-html-element-content-newline': 'off',
      'vue/multiline-html-element-content-newline': 'off',
      'vue/html-self-closing': 'off',
      'vue/html-indent': 'off',
      'vue/html-closing-bracket-newline': 'off',
      'vue/first-attribute-linebreak': 'off',
      'vue/attributes-order': 'off',
      'vue/attribute-hyphenation': 'off',
      'vue/v-on-event-hyphenation': 'off',
      // 页面组件名为单个单词（Dashboard.vue、Login.vue 等），由路由引用，不改名
      'vue/multi-word-component-names': 'off'
    }
  },
  {
    // Node 环境的配置文件与测试
    files: ['vite.config.js', 'vitest.config.js', 'eslint.config.js'],
    languageOptions: {
      globals: { ...globals.node }
    }
  },
  {
    files: ['tests/**/*.{js,mjs}', 'src/**/*.{spec,test}.js', 'e2e/**/*.js'],
    languageOptions: {
      globals: { ...globals.node }
    }
  }
]
