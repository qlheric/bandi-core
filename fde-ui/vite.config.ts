import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const apiTarget = process.env.VITE_API_TARGET || 'http://127.0.0.1:18086'

export default defineConfig({
  base: '/fde/',
  plugins: [react()],
  server: {
    port: 5174,
    proxy: {
      '/api': apiTarget,
    },
  },
})
