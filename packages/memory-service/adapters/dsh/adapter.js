import { DatabaseSync } from 'node:sqlite'
import { createHash, randomUUID } from 'node:crypto'
import { mkdirSync } from 'node:fs'
import { dirname } from 'node:path'

export class MemoryServiceError extends Error {
  constructor(code, { status, retryable = false, traceId } = {}) {
    super(code)
    this.name = 'MemoryServiceError'
    Object.assign(this, { code, status, retryable, traceId })
  }
}

export function failureResult(error) {
  return { status: 'error', error: { code: error.code ?? 'ADAPTER_ERROR', retryable: error.retryable === true,
    ...(error.status ? { http_status: error.status } : {}), ...(error.traceId ? { trace_id: error.traceId } : {}) } }
}

const canonical = value => JSON.stringify(value, (_key, item) => item && !Array.isArray(item) && typeof item === 'object'
  ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => a.localeCompare(b))) : item)

export function eventId(appId, agentId, sessionId, seq) {
  return createHash('sha256').update(JSON.stringify([appId, agentId, sessionId, seq])).digest('hex')
}

export function normalizeEvent(config, session, event) {
  let kind = 'checkpoint', content = ''
  const inherited = event.seq < (session.inheritedEventCount ?? 0)
  const replacement = typeof event.surfaceOp === 'object'
  if (!inherited && !replacement) {
    const message = event.type === 'user/message' ? event.data : event.data?.message
    const text = (message?.content ?? []).filter(block => block.type === 'text').map(block => block.text).join('\n')
    if (event.type === 'user/message' && message?.source?.kind === 'user' && text.trim()) {
      kind = 'user'; content = text
    } else if (event.type === 'assistant/message' && message?.source?.kind === 'model' && !event.data.interrupted && text.trim()) {
      kind = 'assistant'; content = text
    } else if (event.type === 'tool/call') {
      kind = 'tool_call'
      content = JSON.stringify({ call_id: event.data.callId, name: event.data.name })
    } else if (event.type === 'tool/result') {
      kind = 'tool_result'
      content = JSON.stringify({ call_id: message?.toolCallId, is_error: message?.isError === true })
    }
  }
  if (content.length > 100000) {
    throw new Error('Event exceeds service size limit; source remains available for operator review')
  }
  return { event_id: eventId(config.appId, config.agentId, session.id, event.seq), seq: event.seq, kind, content, event_time: event.time }
}

export class MemoryAdapter {
  constructor(config) {
    const url = new URL(config.url)
    if (url.protocol !== 'http:' || url.hostname !== '127.0.0.1' || url.username || url.password || url.pathname !== '/' || url.search || url.hash) throw new Error('Expected loopback Memory Service URL')
    if (!config.appId || !config.agentId || !config.personId || typeof config.token !== 'string' || config.token.length < 32) throw new Error('Missing confirmed Adapter configuration')
    this.config = { timeoutMs: 1500, ...config }
    mkdirSync(dirname(config.stateFile), { recursive: true })
    this.db = new DatabaseSync(config.stateFile)
    this.db.exec(`PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;
      CREATE TABLE IF NOT EXISTS binding(id INTEGER PRIMARY KEY,scope TEXT);
      CREATE TABLE IF NOT EXISTS outbox(session_id TEXT,seq INTEGER,event TEXT,PRIMARY KEY(session_id,seq));
      CREATE TABLE IF NOT EXISTS cursors(session_id TEXT PRIMARY KEY,through_seq INTEGER DEFAULT -1);
      CREATE TABLE IF NOT EXISTS acknowledged(session_id TEXT,seq INTEGER,event_hash TEXT,PRIMARY KEY(session_id,seq));
      CREATE TABLE IF NOT EXISTS mutations(request_id TEXT PRIMARY KEY,digest TEXT,payload TEXT,status TEXT,
        result TEXT,error TEXT,attempts INTEGER DEFAULT 0,next_attempt INTEGER DEFAULT 0,created_at INTEGER);
      CREATE TABLE IF NOT EXISTS shadow(id INTEGER PRIMARY KEY,session_id TEXT,revision INTEGER,hits INTEGER,duplicates INTEGER,results TEXT);`)
    if (!this.db.prepare('PRAGMA table_info(shadow)').all().some(row => row.name === 'results')) this.db.exec('ALTER TABLE shadow ADD COLUMN results TEXT')
    const binding = JSON.stringify([config.appId, config.agentId, config.personId, config.url])
    const existing = this.db.prepare('SELECT scope FROM binding WHERE id=1').get()
    if (existing && existing.scope !== binding) { this.db.close(); throw new Error('Outbox belongs to another scope') }
    this.db.prepare('INSERT OR IGNORE INTO binding VALUES(1,?)').run(binding)
    this.scopeId = createHash('sha256').update(JSON.stringify([config.appId, config.agentId, config.personId])).digest('hex')
    this.flushing = null
  }

  async request(operation, payload) {
    const timeout = ['record_events', 'update_memory', 'update_status'].includes(operation)
      ? Math.max(15000, this.config.writeTimeoutMs ?? this.config.timeoutMs) : this.config.timeoutMs
    try {
      const response = await fetch(`${this.config.url.replace(/\/$/, '')}/v3/adapter/${operation}`, {
        method: 'POST', redirect: 'error', signal: AbortSignal.timeout(timeout),
        headers: { Authorization: `Bearer ${this.config.token}`, 'Content-Type': 'application/json', 'X-Memory-Scope': this.scopeId },
        body: JSON.stringify(payload),
      })
      const body = await response.json().catch(() => null)
      if (!response.ok) {
        const codes = { 400: 'INVALID_REQUEST', 401: 'AUTHENTICATION_FAILED', 403: 'ACCESS_DENIED', 404: 'UNSUPPORTED_SERVICE', 409: 'WRITE_CONFLICT' }
        // Only expose machine codes, never arbitrary upstream response text.
        const code = typeof body?.code === 'string' && /^[A-Z_]{1,64}$/.test(body.code) ? body.code : codes[response.status] ?? 'SERVICE_ERROR'
        throw new MemoryServiceError(code, { status: response.status, retryable: response.status === 429 || response.status >= 500,
          traceId: /^[a-f0-9]{32}$/.test(body?.trace_id ?? '') ? body.trace_id : undefined })
      }
      if (!body || !Object.hasOwn(body, 'result')) throw new MemoryServiceError('INVALID_RESPONSE', { retryable: true })
      return body.result
    } catch (error) {
      if (error instanceof MemoryServiceError) throw error
      throw new MemoryServiceError(error.name === 'TimeoutError' || error.name === 'AbortError' ? 'REQUEST_TIMEOUT' : 'CONNECTION_FAILED', { retryable: true })
    }
  }

  enqueueUpdate(payload, nativeId) {
    const { request_id: suppliedId, ...body } = payload
    const digest = createHash('sha256').update(canonical(body)).digest('hex')
    const requestId = suppliedId ?? (nativeId ? createHash('sha256').update(this.scopeId + nativeId).digest('hex') : randomUUID())
    if (!/^[A-Za-z0-9_-]{16,128}$/.test(requestId)) throw new MemoryServiceError('INVALID_REQUEST_ID')
    const existing = this.db.prepare('SELECT digest FROM mutations WHERE request_id=?').get(requestId)
    if (existing && existing.digest !== digest) throw new MemoryServiceError('WRITE_CONFLICT')
    if (!existing && !suppliedId) {
      const pending = this.db.prepare("SELECT request_id FROM mutations WHERE digest=? AND status='pending'").get(digest)
      if (pending) return pending.request_id
    }
    this.db.prepare("INSERT OR IGNORE INTO mutations(request_id,digest,payload,status,created_at) VALUES(?,?,?,'pending',?)")
      .run(requestId, digest, JSON.stringify(body), Date.now())
    return requestId
  }

  updateResult(requestId) {
    const row = this.db.prepare('SELECT status,result,error FROM mutations WHERE request_id=?').get(requestId)
    if (!row) return { status: 'unknown', request_id: requestId }
    if (row.status === 'saved') return { status: 'saved', request_id: requestId, ...JSON.parse(row.result) }
    if (row.status === 'rejected') return { status: 'rejected', request_id: requestId, ...JSON.parse(row.error) }
    if (row.status === 'unconfirmed') return { status: 'unconfirmed', request_id: requestId, ...JSON.parse(row.error),
      message: 'Confirmation expired. Outcome is unknown; inspect memory before creating another add.' }
    return { status: 'pending', request_id: requestId, confirmed: false, code: 'WRITE_PENDING',
      message: 'Write queued for background confirmation. Do not claim saved or submit another add; use action=status with this request_id.' }
  }

  processUpdates() {
    return this.updating ??= this._processUpdates().finally(() => { this.updating = null })
  }

  async _processUpdates() {
    const rows = this.db.prepare("SELECT * FROM mutations WHERE status='pending' AND next_attempt<=? ORDER BY created_at LIMIT 4").all(Date.now())
    for (const row of rows) {
      if (this.closed) return
      try {
        // A previous request may have committed even if its response was lost.
        let result
        if (row.attempts > 0) {
          const receipt = await this.request('update_status', { request_id: row.request_id })
          if (receipt.status === 'committed') result = receipt.result
          else if (receipt.status !== 'unknown') throw new MemoryServiceError('INVALID_RESPONSE', { retryable: true })
        }
        if (!result) {
          if (Date.now() - row.created_at > (this.config.writeRetentionMs ?? 86400000)) {
            throw new MemoryServiceError('WRITE_EXPIRED_UNCONFIRMED')
          }
          // Persist the attempt BEFORE sending: process death after commit must trigger reconciliation.
          this.db.prepare('UPDATE mutations SET attempts=attempts+1 WHERE request_id=?').run(row.request_id)
          result = await this.request('update_memory', { ...JSON.parse(row.payload), request_id: row.request_id })
        }
        if (!result || typeof result.memory_id !== 'string' || !Number.isInteger(result.version)) {
          throw new MemoryServiceError('INVALID_RESPONSE', { retryable: true })
        }
        this.db.prepare("UPDATE mutations SET status='saved',result=?,payload=NULL,error=NULL WHERE request_id=?")
          .run(JSON.stringify(result), row.request_id)
      } catch (error) {
        const failure = failureResult(error)
        try { this.config.onDiagnostic?.({ operation: 'update_memory', request_id: row.request_id, ...failure.error }) } catch { /* logging must not break recovery */ }
        if (Date.now() - row.created_at > (this.config.writeRetentionMs ?? 86400000) &&
            (error.retryable || error.code === 'WRITE_EXPIRED_UNCONFIRMED')) {
          this.db.prepare("UPDATE mutations SET status='unconfirmed',error=?,payload=NULL WHERE request_id=?")
            .run(JSON.stringify({ error: { code: 'WRITE_EXPIRED_UNCONFIRMED', retryable: false } }), row.request_id)
        } else if (error.retryable) {
          this.db.prepare('UPDATE mutations SET error=?,next_attempt=? WHERE request_id=?')
            .run(JSON.stringify(failure), Date.now() + Math.min(60000, 1000 * 2 ** Math.min(row.attempts, 6)), row.request_id)
        } else {
          this.db.prepare("UPDATE mutations SET status='rejected',error=?,payload=NULL WHERE request_id=?")
            .run(JSON.stringify({ error: failure.error }), row.request_id)
        }
      }
    }
  }

  capture(session, event) {
    const normalized = normalizeEvent(this.config, session, event)
    const data = JSON.stringify(normalized)
    this.db.prepare('INSERT OR IGNORE INTO cursors(session_id) VALUES(?)').run(session.id)
    const acknowledged = this.db.prepare('SELECT event_hash FROM acknowledged WHERE session_id=? AND seq=?').get(session.id, event.seq)
    if (acknowledged) {
      if (acknowledged.event_hash !== createHash('sha256').update(data).digest('hex')) throw new Error('Conflicting acknowledged event replay')
      return
    }
    const previous = this.db.prepare('SELECT event FROM outbox WHERE session_id=? AND seq=?').get(session.id, event.seq)
    if (previous) {
      if (previous.event !== data) throw new Error('Conflicting native event replay')
      return
    }
    this.db.prepare('INSERT OR IGNORE INTO outbox VALUES(?,?,?)').run(session.id, event.seq, data)
  }

  async backfill(persistence, sessionId) {
    const handle = await persistence.open(sessionId, 'read')
    try {
      const remote = await this.request('sync_status', { session_id: sessionId }).catch(() => null)
      const local = this.db.prepare('SELECT through_seq FROM cursors WHERE session_id=?').get(sessionId)
      if (remote && local && remote.through_seq < local.through_seq) {
        this.db.prepare('DELETE FROM acknowledged WHERE session_id=?').run(sessionId)
        this.db.prepare('UPDATE cursors SET through_seq=? WHERE session_id=?').run(remote.through_seq, sessionId)
      }
      let offset = remote ? remote.through_seq + 1 : 0
      while (true) {
        const { events } = await handle.read(offset, 128)
        if (!events.length) break
        for (const event of events) this.capture({ id: sessionId, inheritedEventCount: handle.inheritedEventCount ?? 0 }, event)
        offset = events.at(-1).seq + 1
        await new Promise(resolve => setImmediate(resolve))
      }
    } finally { await handle.close() }
  }

  flush() {
    if (this.flushing) return this.flushing
    this.flushing = this.flushPending().finally(() => { this.flushing = null })
    return this.flushing
  }

  async flushPending() {
    while (true) {
      const sessions = this.db.prepare('SELECT DISTINCT session_id FROM outbox').all()
      if (!sessions.length) break
      for (const { session_id } of sessions) {
        const batch = []
        let bytes = 0
        for (const row of this.db.prepare(`SELECT seq,event FROM outbox WHERE session_id=?
          ORDER BY CASE WHEN json_extract(event,'$.kind') IN ('user','assistant') THEN 0 ELSE 1 END,
          CASE WHEN json_extract(event,'$.kind') IN ('user','assistant') THEN -seq ELSE seq END LIMIT 16`).all(session_id)) {
          const size = Buffer.byteLength(row.event)
          if (bytes + size > 450000 && batch.length) break
          batch.push(row); bytes += size
        }
        if (!batch.length) break
        const status = await this.request('record_events', { session_id, events: batch.map(row => JSON.parse(row.event)) })
        this.db.exec('BEGIN IMMEDIATE')
        try {
          for (const row of batch) {
            this.db.prepare('INSERT OR REPLACE INTO acknowledged VALUES(?,?,?)').run(session_id, row.seq, createHash('sha256').update(row.event).digest('hex'))
            this.db.prepare('DELETE FROM outbox WHERE session_id=? AND seq=?').run(session_id, row.seq)
          }
          this.db.prepare('UPDATE cursors SET through_seq=? WHERE session_id=?').run(status.through_seq, session_id)
          this.db.exec('COMMIT')
        } catch (error) { this.db.exec('ROLLBACK'); throw error }
      }
    }
  }

  async getContext(session, query) {
    const coverage = [...session.surface.nodes].slice(-1000).map(seq => eventId(this.config.appId, this.config.agentId, session.id, seq))
    const result = await this.request('get_context', { session_id: session.id, query, covered_event_ids: coverage })
    const refs = result.results.map(item => ({ type: item.type, id: item.memory_id ?? item.chunk_id, source_event_ids: item.source_event_ids }))
    this.db.prepare('INSERT INTO shadow(session_id,revision,hits,duplicates,results) VALUES(?,?,?,?,?)').run(session.id, result.revision, result.results.length, result.duplicates, JSON.stringify(refs))
    this.db.exec('DELETE FROM shadow WHERE id NOT IN (SELECT id FROM shadow ORDER BY id DESC LIMIT 1000)')
    return result
  }

  pending() { return this.db.prepare('SELECT count(*) AS count FROM outbox').get().count }
  sessions() { return this.db.prepare('SELECT session_id FROM cursors').all().map(row => row.session_id) }
  close() { this.closed = true; this.db.close() }
}
