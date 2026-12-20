import { MemoryAdapter, failureResult } from './adapter.js'
import { readFileSync } from 'node:fs'

export const name = 'spring-memory-adapter'
export const inject = ['tools', 'sessions']
const object = (properties, required = []) => ({ type: 'object', properties, required, additionalProperties: false })
const string = { type: 'string' }

export function apply(ctx, config) {
  if (!config?.enabled) return
  const token = config.tokenFile ? readFileSync(config.tokenFile, 'utf8').trim() : process.env[config.tokenEnv ?? 'DSH_MEMORY_ADAPTER_TOKEN']
  const diagnostic = fields => ctx.logger?.warn?.(`Memory Adapter ${JSON.stringify(fields)}`)
  const adapter = new MemoryAdapter({ ...config, token, onDiagnostic: diagnostic })
  let disposed = false
  const active = new Set()
  const warn = error => diagnostic({ operation: 'background_sync', ...failureResult(error ?? {}).error })
  const defer = operation => {
    if (disposed) return Promise.resolve()
    const task = Promise.resolve().then(operation).catch(warn).finally(() => active.delete(task))
    active.add(task)
    return task
  }
  ctx.on('session/event', (session, event) => {
    try { adapter.capture(session, event) } catch { warn() }
    void defer(() => adapter.flush())
  })
  const backfill = async sessionId => {
    const persistence = ctx.get('sessionPersistence')
    if (persistence) await adapter.backfill(persistence, sessionId)
  }
  ctx.on('session/created', session => { void defer(async () => { await backfill(session.id); await adapter.flush() }) })
  ctx.on('agent/pre-step', async (payload, next) => {
    const decision = await next()
    if (decision.kind === 'reject') return decision
    void defer(async () => {
      const session = payload.agent.session
      const texts = payload.messages.filter(message => message.source?.kind === 'user')
        .flatMap(message => message.content.filter(block => block.type === 'text').map(block => block.text))
      const query = texts.join('\n').slice(-2048)
      if (query.trim()) await adapter.getContext(session, query)
    })
    return decision
  })
  const definitions = [
    ['memory_search', 'Search authorized diaries, facts, events or conversation evidence. Use type to select a source.', object({ query: string, type: { type: 'string', enum: ['all','conversation','diary','fact','event'] }, limit: { type: 'integer', minimum: 1, maximum: 20 } }, ['query']), 'search_memory'],
    ['memory_read', 'Read original evidence by event_id or memory_id returned by memory_search.', object({ event_id: string, memory_id: string, diary_id: string }), 'read_evidence'],
    ['memory_update', 'Only on an explicit user request: add, correct, progress, invalidate or delete a memory. Source IDs are optional. Existing updates require expected_version. Writes are durably queued: status=pending is NOT saved; do not submit a second add. Query action=status with request_id to confirm. Errors have specific codes; only status=saved confirms a write.', object({ action: { type: 'string', enum: ['add', 'correct', 'progress', 'invalidate', 'delete', 'status'] }, request_id: string, source_event_id: string, type: { type: 'string', enum: ['fact','event'] }, event_state: { type: 'string', enum: ['unspecified','ongoing','completed','cancelled','outdated'] }, source_event_ids: { type: 'array', items: string }, reason: string, occurred_at: string, content: string, memory_id: string, expected_version: { type: 'integer' } }, ['action']), 'update_memory'],
  ]
  for (const [name, description, parameters, operation] of definitions) {
    ctx.tools.register({ name, description, parameters,
      output: { schema: { type: 'object', additionalProperties: true }, render: (_args, value) => [{ type: 'text', text: JSON.stringify(value) }] },
      execute: async (args, exec) => {
        try {
          if (exec?.signal?.aborted) return { status: 'error', error: { code: 'CALL_CANCELLED', retryable: false } }
          if (operation !== 'update_memory') return await adapter.request(operation, args)
          const nativeId = exec?.callId ? JSON.stringify([exec.agent?.session?.id, exec.callId]) : undefined
          const requestId = args.action === 'status' ? args.request_id : adapter.enqueueUpdate(args, nativeId)
          if (!requestId || !/^[A-Za-z0-9_-]{16,128}$/.test(requestId)) return { status: 'error', error: { code: 'INVALID_REQUEST_ID', retryable: false } }
          // The plugin owns this durable job, independently of the model call's wait budget.
          const task = defer(() => adapter.processUpdates())
          let timer, onAbort
          try {
            await Promise.race([task, new Promise(resolve => {
              timer = setTimeout(resolve, config.updateWaitMs ?? Math.min(3000, config.timeoutMs ?? 1500))
              if (exec?.signal) {
                onAbort = resolve
                exec.signal.addEventListener('abort', onAbort, { once: true })
                if (exec.signal.aborted) resolve()
              }
            })])
          } finally { clearTimeout(timer); if (onAbort) exec.signal.removeEventListener('abort', onAbort) }
          return adapter.updateResult(requestId)
        } catch (error) {
          const result = failureResult(error)
          diagnostic({ operation, ...result.error })
          return result
        }
      },
    })
  }
  ctx.logger?.info?.('spring-memory-adapter 0.1.1: memory_search, memory_read, memory_update ready; writes=durable-background; context=shadow')
  let replay = null
  const tick = () => replay ??= defer(async () => {
    for (const id of new Set([...(config.sessionIds ?? []), ...adapter.sessions()])) {
      try { await backfill(id) } catch { warn() }
    }
    await adapter.flush()
  }).finally(() => { replay = null })
  const timer = setInterval(() => {
    if (!disposed) { void defer(() => adapter.processUpdates()); void tick() }
  }, config.retryMs ?? 5000)
  timer.unref()
  void tick()
  void defer(() => adapter.processUpdates())
  const dispose = async () => {
    disposed = true
    clearInterval(timer)
    await Promise.all([...active])
    await adapter.flushing?.catch(() => {})
    adapter.close()
  }
  ctx.effect(() => dispose)
}
