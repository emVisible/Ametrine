/**
 * Ametrine 知识库只读/显式导入工具。全部走 runtime 短期 token 鉴权的后端端点，
 * 权限/租户/去重/审计都在后端执行；插件本身不直接碰数据库。
 */
export const name = 'ametrine-kb'
export const inject = ['tools']

async function callBackend(path, token, payload) {
  const base = process.env.AMETRINE_TOOLS_URL
  if (!base || !token) return { ok: false, error: 'ametrine tools are not configured' }
  const response = await fetch(`${String(base).replace(/\/$/, '')}${path}`, {
    method: 'POST',
    headers: {
      Authorization: `Bearer ${token}`,
      'Content-Type': 'application/json',
      Accept: 'application/json',
    },
    body: JSON.stringify(payload ?? {}),
  })
  const text = await response.text()
  let parsed = null
  try {
    parsed = JSON.parse(text)
  } catch {
    parsed = null
  }
  const envelope = parsed && typeof parsed === 'object' ? parsed : null
  const data =
    envelope && typeof envelope === 'object' && 'data' in envelope ? envelope.data : envelope
  if (!response.ok) {
    const detail =
      (data && (data.detail || data.message)) ||
      (envelope && (envelope.detail || envelope.message)) ||
      text.slice(0, 300)
    return { ok: false, status: response.status, error: String(detail || 'request failed') }
  }
  return { ok: true, data }
}

import { bundleToolsDisabled } from './policy.js'

export function apply(ctx) {
  if (bundleToolsDisabled()) return
  ctx.tools.register({
    name: 'ametrine_kb_list',
    description:
      'List readable Ametrine knowledge bases, collections and documents. Use when the user explicitly asks about their knowledge base or wants to find a document to search. Permission checks run on the Ametrine server.',
    parameters: {
      type: 'object',
      properties: {
        database_name: { type: 'string', description: 'Optional knowledge base name.' },
        collection_name: { type: 'string', description: 'Optional collection name.' },
      },
      additionalProperties: false,
    },
    output: {
      schema: { type: 'string' },
      render: (_args, value) => [{ type: 'text', text: String(value) }],
    },
    async execute(args) {
      const token = process.env.AMETRINE_BUILD_TOKEN
      const result = await callBackend('/kb_list', token, {
        database_name: args?.database_name || null,
        collection_name: args?.collection_name || null,
      })
      return JSON.stringify(result.ok ? result.data : { error: result.error, status: result.status })
    },
  })

  ctx.tools.register({
    name: 'ametrine_kb_search',
    description:
      'Search one readable Ametrine knowledge base collection and return matching chunks with document/chunk source ids. Only read sources the current user can access.',
    parameters: {
      type: 'object',
      properties: {
        database_name: { type: 'string', description: 'Knowledge base name.' },
        collection_name: { type: 'string', description: 'Collection name.' },
        query: { type: 'string', description: 'Search query.' },
        limit: { type: 'integer', description: 'Max hits (1-20, default 5).' },
      },
      required: ['database_name', 'collection_name', 'query'],
      additionalProperties: false,
    },
    output: {
      schema: { type: 'string' },
      render: (_args, value) => [{ type: 'text', text: String(value) }],
    },
    async execute(args) {
      const token = process.env.AMETRINE_BUILD_TOKEN
      const result = await callBackend('/kb_search', token, {
        database_name: args?.database_name || '',
        collection_name: args?.collection_name || '',
        query: args?.query || '',
        limit: Number(args?.limit) || 5,
      })
      return JSON.stringify(result.ok ? result.data : { error: result.error, status: result.status })
    },
  })

  ctx.tools.register({
    name: 'ametrine_kb_import',
    description:
      'Explicitly import one workspace Build artifact into a writable Ametrine knowledge base. Requires confirm=true and the user tapping the import confirmation; the server enforces write permission, type/size limits, sha256 dedupe and writes an audit record. artifact_id must be the artifact UUID from the session artifact list, never a file name or path.',
    parameters: {
      type: 'object',
      properties: {
        artifact_id: { type: 'string', description: 'Build artifact UUID from the session artifact list (not a file name or path).' },
        database_name: { type: 'string', description: 'Target knowledge base name.' },
        collection_name: { type: 'string', description: 'Target collection name.' },
        confirm: { type: 'boolean', description: 'Must be true only after explicit user confirmation.' },
      },
      required: ['artifact_id', 'database_name', 'collection_name', 'confirm'],
      additionalProperties: false,
    },
    output: {
      schema: { type: 'string' },
      render: (_args, value) => [{ type: 'text', text: String(value) }],
    },
    async execute(args) {
      const token = process.env.AMETRINE_BUILD_TOKEN
      const result = await callBackend('/kb_import', token, {
        artifact_id: args?.artifact_id || '',
        database_name: args?.database_name || '',
        collection_name: args?.collection_name || '',
        confirm: args?.confirm === true,
      })
      return JSON.stringify(result.ok ? result.data : { error: result.error, status: result.status })
    },
  })
}
