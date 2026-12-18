/**
 * 回环控制桥：只在 127.0.0.1 上监听，认证用每进程随机 token。
 * 请求体形如 {"method":"pluginManager.listBundles","args":[{}]}。
 * 只暴露白名单方法；不把整个 ctx 序列化出去。
 */
import http from 'node:http'
import fs from 'node:fs'

export const name = 'ametrine-control'
export const inject = ['pluginManager']

const ALLOWED = new Map([
  ['pluginManager', new Set([
    'listPlugins', 'listBundles', 'readBundleDetail', 'listVersionExemptions',
    'setVersionExemption', 'setPluginEnabled', 'setBundleEnabled', 'installBundle',
    'removeBundle', 'updateBundle', 'listVersions', 'waitForInstall', 'cancelInstall',
  ])],
  ['pluginMarket', new Set(['listIndexes', 'search', 'entry', 'readEntryDetail'])],
  ['web', new Set(['listProviders'])],
])

function errorPayload(error) {
  return {
    message: error && error.message ? String(error.message) : String(error),
    code: error && error.code ? String(error.code) : undefined,
    detail: error && error.details !== undefined ? error.details : undefined,
  }
}

function readBody(req, limit = 16 * 1024 * 1024) {
  return new Promise((resolve, reject) => {
    const chunks = []
    let size = 0
    req.on('data', (chunk) => {
      size += chunk.length
      if (size > limit) {
        reject(new Error('request body too large'))
        req.destroy()
        return
      }
      chunks.push(chunk)
    })
    req.on('end', () => resolve(Buffer.concat(chunks).toString('utf8')))
    req.on('error', reject)
  })
}

export function apply(ctx) {
  const infoPath = process.env.AMETRINE_CONTROL_INFO
  const token = process.env.AMETRINE_CONTROL_TOKEN
  if (!infoPath || !token) return

  const server = http.createServer(async (req, res) => {
    const send = (status, payload) => {
      const raw = JSON.stringify(payload)
      res.writeHead(status, { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(raw) })
      res.end(raw)
    }
    const remote = req.socket.remoteAddress || ''
    if (remote !== '127.0.0.1' && remote !== '::1' && remote !== '::ffff:127.0.0.1') {
      send(403, { ok: false, error: { message: 'loopback only' } })
      return
    }
    if (req.method !== 'POST' || req.url !== '/call') {
      send(404, { ok: false, error: { message: 'not found' } })
      return
    }
    if ((req.headers.authorization || '') !== `Bearer ${token}`) {
      send(401, { ok: false, error: { message: 'unauthorized' } })
      return
    }
    try {
      const body = JSON.parse(await readBody(req))
      const [serviceName, method] = String(body.method || '').split('.')
      const args = Array.isArray(body.args) ? body.args : []
      if (!ALLOWED.has(serviceName) || !ALLOWED.get(serviceName).has(method)) {
        send(400, { ok: false, error: { message: `method not allowed: ${body.method}` } })
        return
      }
      const service = typeof ctx.get === 'function' ? ctx.get(serviceName) : undefined
      if (!service || typeof service[method] !== 'function') {
        send(503, { ok: false, error: { message: `service unavailable: ${serviceName}` } })
        return
      }
      const result = await service[method](...args)
      send(200, { ok: true, result })
    } catch (error) {
      send(500, { ok: false, error: errorPayload(error) })
    }
  })

  ctx.effect(() => {
    server.listen(0, '127.0.0.1', () => {
      const address = server.address()
      const payload = JSON.stringify({ port: address.port, pid: process.pid })
      try {
        fs.writeFileSync(infoPath, payload + '\n', { mode: 0o600 })
      } catch (error) {
        ctx.logger?.warn?.(`ametrine control: cannot write info file: ${String(error)}`)
      }
    })
    return () => {
      server.close()
      try {
        fs.unlinkSync(infoPath)
      } catch {
        // already gone
      }
    }
  })
}
