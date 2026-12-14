import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 开发代理目标：默认本机 Bandi 控制台；可用环境变量 VITE_API_TARGET 覆盖
const apiTarget = process.env.VITE_API_TARGET || 'http://127.0.0.1:18086'

export default defineConfig({
  // 由 Bandi 控制台的 /portal/ 静态入口提供（见 v2/portal/http_api.py serve_static）
  base: '/portal/',
  plugins: [react()],
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
  },
  server: {
    port: 5175,
    proxy: {
      '/api': apiTarget,
    },
  },
})
