import { readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { brotliCompressSync, constants, gzipSync } from 'node:zlib'
import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'

// 零外部依赖构建期预压缩插件（生成 .br / .gz，配合后端 static_assets.py 零 CPU 开销直出）
function precompressAssetsPlugin(outDirRel = 'dist'): Plugin {
  const compressible = /\.(?:js|mjs|css|html|svg|json)$/i
  return {
    name: 'bandi-precompress-assets',
    apply: 'build',
    closeBundle() {
      const root = resolve(process.cwd(), outDirRel)
      const walk = (dir: string) => {
        for (const entry of readdirSync(dir)) {
          const full = join(dir, entry)
          const st = statSync(full)
          if (st.isDirectory()) {
            walk(full)
            continue
          }
          if (!compressible.test(entry) || st.size < 1024) continue
          const raw = readFileSync(full)
          const gz = gzipSync(raw, { level: 9 })
          if (gz.length < raw.length) writeFileSync(`${full}.gz`, gz)
          const br = brotliCompressSync(raw, {
            params: { [constants.BROTLI_PARAM_QUALITY]: 9 },
          })
          if (br.length < raw.length) writeFileSync(`${full}.br`, br)
        }
      }
      walk(root)
    },
  }
}

// 开发代理目标：默认本机 Bandi 控制台；可用环境变量 VITE_API_TARGET 覆盖
const apiTarget = process.env.VITE_API_TARGET || 'http://127.0.0.1:18086'

export default defineConfig({
  // 由 Bandi 控制台的 /portal/ 静态入口提供（见 v2/portal/http_api.py serve_static）
  base: '/portal/',
  plugins: [react(), precompressAssetsPlugin('dist')],
  build: {
    target: 'es2022',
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
