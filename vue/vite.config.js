import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import tailwindcss from '@tailwindcss/vite'
import { fileURLToPath, URL } from 'node:url'

export default defineConfig({
  plugins: [vue(), tailwindcss()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    host: '0.0.0.0',
    port: 90,
    proxy: {
      '/wms': {
        target: 'http://localhost:8000',
        changeOrigin: true,
        // 前端页面路由也是 /wms/xxx：浏览器直接访问/刷新时走 SPA 回退，
        // 只有 axios 的 JSON 请求才代理到后端，避免页面地址被代理成 404。
        bypass(req) {
          const accept = req.headers?.accept || ''
          if (accept.includes('text/html')) return req.url
        },
      },
      // 认证接口（FastAPI 路由前缀 /auth，与后端 routers/auth.py 对齐）
      '/auth': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
      // Agent 多智能体接口（FastAPI 路由前缀 /agent，与后端 routers/agent.py 对齐）
      '/agent': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
      // 阶段 3/4 SpringBoot 业务真相源（共享 JWT，去掉 /springboot 前缀后转发）
      '/springboot': {
        target: 'http://localhost:8080',
        changeOrigin: true,
        rewrite: (p) => p.replace(/^\/springboot/, ''),
      },
    },
  },
})
