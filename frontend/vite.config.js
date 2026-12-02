import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const API = process.env.SF_DEV_API || 'http://127.0.0.1:8300'

// Site version, written at build time: "v2026.12.03-1a2b3c4". The commit comes from
// SF_BUILD_COMMIT (the Docker build has no .git) or from git; without either only the date
// is shown. BUILD_ID also changes when the same commit is built again, so an open page
// notices every new bundle, not only a new commit.
function buildCommit() {
  const fromEnv = (process.env.SF_BUILD_COMMIT || '').trim()
  if (fromEnv) return fromEnv.replace(/[^0-9a-zA-Z]/g, '').slice(0, 12)
  try {
    return execFileSync('git', ['rev-parse', '--short', 'HEAD'], {
      cwd: fileURLToPath(new URL('.', import.meta.url)), stdio: ['ignore', 'pipe', 'ignore'],
    }).toString().trim()
  } catch {
    return ''
  }
}
const builtAt = new Date()
const day = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Tashkent', year: 'numeric', month: '2-digit', day: '2-digit' })
  .format(builtAt).replaceAll('-', '.')
const commit = buildCommit()
const VERSION = commit ? `v${day}-${commit}` : `v${day}`
const BUILD_ID = `${VERSION}+${builtAt.getTime().toString(36)}`

// /version.json: what the server is serving now. Open pages poll it (components/UpdateBanner.jsx).
function versionFile() {
  const body = JSON.stringify({ version: VERSION, build: BUILD_ID })
  return {
    name: 'site-version',
    generateBundle() {
      this.emitFile({ type: 'asset', fileName: 'version.json', source: body + '\n' })
    },
    configureServer(server) {
      server.middlewares.use('/version.json', (_req, res) => {
        res.setHeader('Content-Type', 'application/json')
        res.setHeader('Cache-Control', 'no-store')
        res.end(body)
      })
    },
  }
}

// Dev: the backend runs on 127.0.0.1:8300 (SF_COOKIE_SECURE=0).
export default defineConfig({
  plugins: [react(), versionFile()],
  define: {
    __SITE_VERSION__: JSON.stringify(VERSION),
    __SITE_BUILD__: JSON.stringify(BUILD_ID),
  },
  server: {
    port: 5173,
    proxy: {
      // ws: the admin panel VNC (/portal/admin/vnc/ws) runs over WebSocket
      '/portal': { target: API, ws: true },
      '/v1': API,
    },
  },
  build: { outDir: 'dist', sourcemap: false, chunkSizeWarningLimit: 600 },
})
