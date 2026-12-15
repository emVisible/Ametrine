/**
 * 把 dsh 的 token 级 assistant-stream 增量批量回传给 Ametrine。
 * 只回传文字/推理增量，不落库；最终内容仍以 assistant/message 事件为准。
 */
export const name = 'ametrine-stream'
export const inject = []

export function apply(ctx) {
  const url = process.env.AMETRINE_STREAM_URL
  const token = process.env.AMETRINE_BUILD_TOKEN
  if (!url || !token) return

  let sessionId = ''
  let runId = ''
  let text = ''
  let reasoning = ''
  let timer = null
  let flushing = Promise.resolve()

  const flush = () => {
    if (!sessionId || (!text && !reasoning)) return
    const payload = { session_id: sessionId, text, reasoning, run_id: runId || undefined }
    text = ''
    reasoning = ''
    flushing = flushing
      .then(() =>
        fetch(url, {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            Authorization: `Bearer ${token}`,
          },
          body: JSON.stringify(payload),
        }),
      )
      .catch(() => {
        // 流式显示是体验层；网络失败不改变 agent 的结果
      })
  }

  const schedule = () => {
    if (timer !== null) return
    timer = setTimeout(() => {
      timer = null
      flush()
    }, 80)
  }

  ctx.effect(() => {
    const off = ctx.on('agent/assistant-stream', ({ agent, frame }) => {
      if (frame.type === 'start') {
        sessionId = String(agent.session.id)
        return
      }
      if (frame.type === 'end') {
        if (timer !== null) {
          clearTimeout(timer)
          timer = null
        }
        flush()
        return
      }
      if (frame.type !== 'chunk') return
      if (!sessionId) sessionId = String(agent.session.id)
      const chunk = frame.chunk
      if (chunk?.type === 'text-delta' && typeof chunk.text === 'string') {
        text += chunk.text
        schedule()
      } else if (chunk?.type === 'reasoning-delta' && typeof chunk.text === 'string') {
        reasoning += chunk.text
        schedule()
      }
    })
    return () => {
      off?.()
      if (timer !== null) clearTimeout(timer)
      flush()
    }
  })
}
