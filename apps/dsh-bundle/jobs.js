/**
 * 后台 job 控制桥：在 session runtime 内长轮询 Ametrine 后端的命令端点，
 * 用 dsh 自己的 ctx.jobs 结束后台任务。不新开入站端口，保持沙箱网络边界不变；
 * 生命周期的 job/registered 与 job/settled 事件由 dsh 自己写入 session.event。
 */
export const name = 'ametrine-jobs'
export const inject = ['jobs']

export function apply(ctx) {
  const url = process.env.AMETRINE_JOBS_CONTROL_URL
  const token = process.env.AMETRINE_BUILD_TOKEN
  if (!url || !token) return

  let stopped = false
  let controller = null
  let wakeSleep = null

  const sleep = (ms) =>
    new Promise((resolve) => {
      const timer = setTimeout(() => {
        wakeSleep = null
        resolve()
      }, ms)
      wakeSleep = () => {
        clearTimeout(timer)
        wakeSleep = null
        resolve()
      }
    })

  const loop = async () => {
    while (!stopped) {
      controller = new AbortController()
      let timeout = null
      try {
        timeout = setTimeout(() => controller?.abort(), 30000)
        const response = await fetch(url, {
          headers: { Authorization: `Bearer ${token}`, Accept: 'application/json' },
          signal: controller.signal,
        })
        clearTimeout(timeout)
        timeout = null
        if (!response.ok) {
          await sleep(1000)
          continue
        }
        const body = await response.json()
        const command = body && body.command
        if (command && command.action === 'kill' && typeof command.jobId === 'string') {
          const owner = typeof command.owner === 'string' ? command.owner : undefined
          const reason = typeof command.reason === 'string' ? command.reason : undefined
          try {
            ctx.jobs.kill(command.jobId, owner, reason)
          } catch (error) {
            ctx.logger?.warn?.(
              `ametrine jobs: kill ${command.jobId} failed: ${String(error)}`,
            )
          }
        }
      } catch (error) {
        if (timeout !== null) clearTimeout(timeout)
        if (stopped) return
        if (error && error.name === 'AbortError') continue
        await sleep(1000)
      }
    }
  }

  ctx.effect(() => {
    loop()
    return () => {
      stopped = true
      controller?.abort()
      wakeSleep?.()
    }
  })
}
