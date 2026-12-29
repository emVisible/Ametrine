/**
 * PA 任务桥插件：只做 runtime token 鉴权的后端工具转发。
 * 任务归属由后端根据 token 绑定的 BuildSession.task_id 推导，插件不持数据库凭据。
 */
export const name = 'ametrine-pa-task'
export const inject = ['tools']

function baseUrl() {
  const explicit = process.env.AMETRINE_PA_URL
  if (explicit) return String(explicit).replace(/\/$/, '')
  const tools = process.env.AMETRINE_TOOLS_URL
  if (tools) return String(tools).replace(/\/tools\/?$/, '').replace(/\/build$/, '/pa')
  return ''
}

async function post(path, payload) {
  const base = baseUrl()
  const token = process.env.AMETRINE_BUILD_TOKEN
  if (!base || !token) return { ok: false, error: 'ametrine pa tools are not configured' }
  try {
    const response = await fetch(`${base}${path}`, {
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
    const data = parsed && typeof parsed === 'object' && 'data' in parsed ? parsed.data : parsed
    if (!response.ok) {
      const detail = (data && (data.detail || data.message)) || parsed?.detail || text.slice(0, 300)
      return { ok: false, status: response.status, error: String(detail || 'request failed') }
    }
    return { ok: true, data }
  } catch (error) {
    return { ok: false, error: String(error).slice(0, 300) }
  }
}

function textTool(name, description, properties, required, path) {
  return {
    name,
    description,
    parameters: {
      type: 'object',
      properties,
      required,
      additionalProperties: false,
    },
    output: {
      schema: { type: 'string' },
      render: (_args, value) => [{ type: 'text', text: String(value) }],
    },
    async execute(args) {
      const result = await post(path, args ?? {})
      return JSON.stringify(result.ok ? result.data : { error: result.error, status: result.status })
    },
  }
}

import { bundleToolsDisabled } from './policy.js'

export function apply(ctx) {
  if (bundleToolsDisabled()) return
  ctx.tools.register(
    textTool(
      'pa_task_report',
      'Submit a structured TaskReport for the current PA task. Use state=progress for milestones, waiting when the user must act, ready when the goal is complete, blocked/failed when stuck. Optional task_id targets a specific work item in the same session; omit to use the active one.',
      {
        task_id: { type: 'string', description: 'Optional PA task/work-item id in this session; omit for the active task.' },
        state: {
          type: 'string',
          enum: ['progress', 'waiting', 'ready', 'blocked', 'failed', 'dropped'],
          description: 'Report state.',
        },
        summary: { type: 'string', description: 'Concise outcome or progress summary.' },
        evidence: { type: 'object', description: 'Structured evidence (artifacts, diff_stat, tests, urls).' },
        attention_id: { type: 'string', description: 'Linked attention id for state=waiting.' },
        usage: { type: 'object', description: 'Token/model usage summary if known.' },
        next_action: { type: 'string', description: 'Suggested next action.' },
      },
      ['state', 'summary'],
      '/tools/task_report',
    ),
  )

  ctx.tools.register(
    textTool(
      'pa_task_attention',
      'Create a structured Attention item for the current PA task when the user must answer, approve, review, or unblock something. Provide a one-line human_action and structured details. Optional task_id targets a specific work item in the same session.',
      {
        task_id: { type: 'string', description: 'Optional PA task/work-item id in this session; omit for the active task.' },
        kind: {
          type: 'string',
          enum: ['question', 'approval', 'review', 'blocked', 'failed', 'proactive_candidate'],
          description: 'Attention kind.',
        },
        human_action: { type: 'string', description: 'One-line question for the user.' },
        details: { type: 'object', description: 'Structured details / real tool parameters.' },
        options: { type: 'array', description: 'Optional choices.' },
      },
      ['kind', 'human_action'],
      '/tools/attention',
    ),
  )

  ctx.tools.register(
    textTool(
      'pa_context_read',
      'Read the current PA task explicit ContextRef snapshot in pages. Returns text plus source refs/hashes and has_more. Optional task_id targets a specific work item in the same session.',
      {
        task_id: { type: 'string', description: 'Optional PA task/work-item id in this session; omit for the active task.' },
        offset: { type: 'integer', description: 'Character offset (default 0).' },
        limit: { type: 'integer', description: 'Characters per page (1-20000, default 4000).' },
      },
      [],
      '/tools/context_read',
    ),
  )

  ctx.tools.register(
    textTool(
      'pa_evidence_add',
      'Append structured evidence (artifact/diff/test/usage/note/url) to the current PA task. Store references, hashes and summaries only; never include secrets or full personal text. Optional task_id targets a specific work item in the same session.',
      {
        task_id: { type: 'string', description: 'Optional PA task/work-item id in this session; omit for the active task.' },
        kind: { type: 'string', description: 'Evidence kind (artifact/diff/test/usage/note/url).' },
        ref: { type: 'string', description: 'Path, URL or reference id.' },
        hash: { type: 'string', description: 'Optional sha256/hash.' },
        summary: { type: 'string', description: 'Short evidence summary.' },
        meta: { type: 'object', description: 'Structured metadata.' },
      },
      ['kind'],
      '/tools/evidence',
    ),
  )
}
