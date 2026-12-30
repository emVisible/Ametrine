import { execFileSync } from 'node:child_process'
import { existsSync, readFileSync, readdirSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig } from 'vite'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import basicSSL from '@vitejs/plugin-basic-ssl'

// 侧边栏那个版本角标以前是 `const APP_VERSION = "0.1.0"` 写死的：
// 版本号在 src/version.py、pyproject、package.json、tag 四处都会动，唯独它不动，
// 于是发布之后界面还在告诉用户上一个版本。现在从 package.json 读一次，
// 编译期注入 —— 而 `scripts/doctor.py` 已经会检查 package.json 与后端版本号是否一致，
// 所以「界面说的版本」和「部署的版本」之间不再有第二个事实源。
const pkgVersion: string = JSON.parse(
  readFileSync(new URL('./package.json', import.meta.url), 'utf8'),
).version

// localhost 本身就是安全上下文，语音输入所需的 getUserMedia 在纯 HTTP 下也能用；
// 自签证书只会让浏览器与内嵌 WebView 直接拒绝加载。需要局域网访问（非 localhost 的安全上下文）
// 时才用 `VITE_DEV_HTTPS=true pnpm dev --host` 打开 TLS。
const useHttps = process.env.VITE_DEV_HTTPS === 'true'

const REPO_ROOT = fileURLToPath(new URL('../../', import.meta.url))

function collectPyFiles(dir: string): string[] {
  if (!existsSync(dir)) return []
  const files: string[] = []
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) {
      if (entry.name === '__pycache__') continue
      files.push(...collectPyFiles(path))
    } else if (entry.isFile() && entry.name.endsWith('.py')) {
      files.push(path)
    }
  }
  return files
}

/** 与 apps/backend/src/version.py 的指纹算法一致：git rev + 后端源码最大 mtime 秒 + 文件数。 */
function backendBuildFingerprint(): string {
  const override = process.env.AMETRINE_BUILD_FINGERPRINT?.trim()
  if (override) return override
  let rev: string
  try {
    rev =
      execFileSync('git', ['-C', REPO_ROOT, 'rev-parse', '--short=12', 'HEAD'], {
        encoding: 'utf8',
        stdio: ['ignore', 'pipe', 'ignore'],
      }).trim() || 'nogit'
  } catch {
    rev = 'nogit'
  }
  const files = [
    join(REPO_ROOT, 'apps/backend/main.py'),
    ...collectPyFiles(join(REPO_ROOT, 'apps/backend/src')),
    ...collectPyFiles(join(REPO_ROOT, 'apps/backend/alembic/versions')),
  ]
  let maxSeconds = 0
  let count = 0
  for (const file of files) {
    if (!existsSync(file)) continue
    try {
      const stat = statSync(file, { bigint: true })
      const seconds = Number(stat.mtimeNs / 1_000_000_000n)
      if (seconds > maxSeconds) maxSeconds = seconds
      count += 1
    } catch {
      /* 忽略瞬时缺失文件，指纹至少包含剩余文件 */
    }
  }
  return `${rev}:${maxSeconds}:${count}`
}

function backendBuildFingerprintPlugin() {
  return {
    name: 'ametrine-backend-build-fingerprint',
    configureServer(server: { middlewares: { use: (path: string, fn: (req: unknown, res: { setHeader: (k: string, v: string) => void; end: (body: string) => void }) => void) => void } }) {
      server.middlewares.use('/__ametrine_build', (_req, res) => {
        res.setHeader('Content-Type', 'application/json; charset=utf-8')
        res.setHeader('Cache-Control', 'no-store')
        res.end(JSON.stringify({ fingerprint: backendBuildFingerprint() }))
      })
    },
  }
}

export default defineConfig({
  define: {
    // 走 `import.meta.env.VITE_*` 而不是自定义全局量：`__APP_VERSION__` 这种裸标识符
    // 在 `pnpm build` 里会被替换，但在 dev server 转换出来的模块里**原样留着**
    // （实测：`/src/components/AppLayout.tsx` 里仍是 `APP_VERSION = __APP_VERSION__`），
    // 于是开发服务器上直接 ReferenceError —— 构建能跑、开发会崩的那种分叉。
    'import.meta.env.VITE_APP_VERSION': JSON.stringify(pkgVersion),
    'import.meta.env.VITE_BACKEND_BUILD': JSON.stringify(
      process.env.VITE_BACKEND_BUILD?.trim() || backendBuildFingerprint(),
    ),
  },
  plugins: [
    react(),
    tailwindcss(),
    backendBuildFingerprintPlugin(),
    ...(useHttps ? [basicSSL()] : []),
  ],
  server: {
    proxy: {
      '/api': {
        // dev.sh 通过 AMETRINE_BACKEND_PORT 传入端口；不在 dev.sh 下启动时仍默认 3000
        target: `http://127.0.0.1:${process.env.AMETRINE_BACKEND_PORT ?? '3000'}`,
        changeOrigin: true,
      },
    },
  },
})
