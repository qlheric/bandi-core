import { readdirSync, readFileSync, statSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { brotliCompressSync, constants, gzipSync } from 'node:zlib'
import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'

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

const apiTarget = process.env.VITE_API_TARGET || 'http://127.0.0.1:18086'

export default defineConfig({
  base: '/fde/',
  plugins: [react(), precompressAssetsPlugin('dist')],
  build: {
    target: 'es2022',
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (id.includes('node_modules/react') || id.includes('node_modules/scheduler')) {
            return 'react-vendor'
          }
          return undefined
        },
      },
    },
  },
  server: {
    port: 5174,
    proxy: {
      '/api': apiTarget,
    },
  },
})
