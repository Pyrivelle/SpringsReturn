import test from 'node:test'
import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { mkdtempSync, rmSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { pathToFileURL, fileURLToPath } from 'node:url'
import { createInterface } from 'node:readline'
import { once } from 'node:events'
import { MemoryAdapter, MemoryServiceError, eventId, normalizeEvent } from '../adapter.js'
import { createServer } from 'node:http'
import { apply } from '../index.js'

const root = process.env.DSH_ROOT ?? fileURLToPath(new URL('../../../../../../deepseek-harness/', import.meta.url))
const load = path => import(pathToFileURL(join(root, path)).href)
const { Session } = await load('packages/core/session/lib/index.js')
const { default: SessionStore } = await load('packages/core/session/lib/index.js')
const { Context } = await load('vendor/cordis/lib/index.js')
const JsonlPersistence = await load('packages/session/session-persistence-jsonl/lib/index.js')
const { createUserMessage, createMessage, createToolResultMessage } = await load('packages/llm/llm/lib/index.js')
const python = process.env.MEMORY_TEST_PYTHON ?? fileURLToPath(new URL(
  process.platform === 'win32' ? '../../../../../SenseVoice/.venv/Scripts/python.exe' : '../../../../../SenseVoice/.venv/bin/python',
  import.meta.url,
))
const configBase = { appId: 'dsh-acceptance', agentId: 'dsh-test-agent', personId: 'confirmed-test-person' }

test('two native DSH sessions: sharing, evidence, coverage, compaction, durable replay and updates', async t => {
  assert.equal(JSON.parse(readFileSync(join(root, 'packages/core/session/package.json'))).version, '0.2.1-rc.3')
  const directory = mkdtempSync(join(tmpdir(), 'dsh-memory-adapter-'))
  const child = spawn(python, [fileURLToPath(new URL('./service_fixture.py', import.meta.url))], { stdio: ['pipe', 'pipe', 'inherit'], windowsHide: true })
  const lines = createInterface({ input: child.stdout })
  const nextLine = () => once(lines, 'line').then(([line]) => line)
  const service = JSON.parse(await nextLine())
  let adapter = new MemoryAdapter({ ...configBase, ...service, stateFile: join(directory, 'outbox.sqlite3') })
  const native = new Context()
  await native.plugin(SessionStore)
  await native.plugin(JsonlPersistence, { root: join(directory, 'native-sessions'), compression: 'none' })
  t.after(async () => {
    adapter.close()
    child.stdin.end('quit\n')
    await once(child, 'exit')
    await native.fiber.dispose()
    rmSync(directory, { recursive: true, force: true })
  })
  const a = native.sessions.create('memory-window-a')
  const b = native.sessions.create('memory-window-b')
  const writerA = await native.get('sessionPersistence').create(a.header)
  const writerB = await native.get('sessionPersistence').create(b.header)
  t.after(async () => { await writerA.close(); await writerB.close() })
  a.append('turn/start', { turn: 1 })
  a.append('step/start', { turn: 1, step: 1 })
  // Native Session append and surface placement are exercised, not hand-made event fixtures.
  const user = a.append('user/message', createUserMessage({ content: [{ type: 'text', text: '我的港口项目使用蓝色标记' }], source: { kind: 'user' } }), { surfaceOp: 'append' })
  const assistant = a.append('assistant/message', { turn: 1, step: 1, stream: [], message: createMessage({ role: 'assistant', content: [{ type: 'text', text: '已理解港口标记偏好' }, { type: 'tool-call', id: 'test-call', name: 'test_tool', arguments: '{}' }], source: { kind: 'model', provider: 'test', model: 'test' } }) }, { surfaceOp: 'append' })
  const injected = a.append('user/message', createUserMessage({ content: [{ type: 'text', text: '不要把插件注入记为事实' }], source: { kind: 'memory' } }), { surfaceOp: 'append' })
  a.append('tool/call', { turn: 1, step: 1, callId: 'test-call', name: 'test_tool', arguments: '{}' })
  const tool = a.append('tool/result', { turn: 1, step: 1, message: createToolResultMessage({ callId: 'test-call', content: [{ type: 'text', text: '不得上传的工具日志' }], isError: false }) }, { surfaceOp: 'append' })
  assert.deepEqual(JSON.parse(normalizeEvent(configBase, a, tool).content), { call_id: 'test-call', is_error: false })
  assert.equal(normalizeEvent(configBase, a, injected).kind, 'checkpoint')
  assert.equal(normalizeEvent(configBase, a, { ...assistant, data: { ...assistant.data, interrupted: true } }).kind, 'checkpoint')
  const reasoning = { ...assistant, data: { ...assistant.data, message: { ...assistant.data.message, content: [{ type: 'reasoning', text: 'secret thought' }] } } }
  assert.equal(normalizeEvent(configBase, a, reasoning).kind, 'checkpoint')
  await native.sessions.flush(a)
  const persistence = native.get('sessionPersistence')
  await adapter.backfill(persistence, a.id)
  await adapter.flush()
  const before = await adapter.request('sync_status', { session_id: a.id })
  await adapter.backfill(persistence, a.id)
  await adapter.flush()
  assert.deepEqual(await adapter.request('sync_status', { session_id: a.id }), before)
  child.stdin.write('index\n')
  assert.equal(await nextLine(), 'indexed')
  const search = await adapter.request('search_memory', { query: '港口' })
  assert(search.results.some(item => item.content.includes('蓝色标记')))
  const id = eventId(configBase.appId, configBase.agentId, a.id, user.seq)
  const toolEvidence = await adapter.request('read_evidence', { event_id: eventId(configBase.appId, configBase.agentId, a.id, tool.seq) })
  assert.deepEqual(JSON.parse(toolEvidence.event.content), { call_id: 'test-call', is_error: false })
  assert(!JSON.stringify(search).includes('不得上传的工具日志'))
  assert.equal((await adapter.request('read_evidence', { event_id: id })).event.content, '我的港口项目使用蓝色标记')
  const unlinked = await adapter.request('update_memory', { action: 'add', type: 'fact', content: '不带原话的显式测试事实' })
  const unlinkedRead = await adapter.request('read_evidence', { memory_id: unlinked.memory_id })
  assert.equal(unlinkedRead.memory.source_kind, 'unlinked')
  assert.deepEqual(unlinkedRead.sources, [])
  await adapter.request('update_memory', { action: 'delete', memory_id: unlinked.memory_id, expected_version: 1 })
  assert((await adapter.getContext(b, '蓝色标记')).results.length > 0)
  const local = await adapter.getContext(a, '港口')
  assert(local.duplicates > 0)
  assert.equal(local.results.length, 0)
  const originalCount = a.snapshotEvents().length
  const replacement = a.append('user/message', createUserMessage({ content: [{ type: 'text', text: '压缩后的摘要' }], source: { kind: 'user' } }), { surfaceOp: { op: 'replace', startSeq: user.seq, endSeq: user.seq }, sourceEventSeqs: [user.seq] })
  adapter.capture(a, replacement)
  assert.equal(normalizeEvent(configBase, a, replacement).kind, 'checkpoint')
  assert((await adapter.getContext(a, '蓝色标记')).results.some(item => item.content.includes('蓝色标记')))
  assert.equal(a.snapshotEvents().length, originalCount + 1)
  const update = await adapter.request('update_memory', { action: 'add', source_event_id: id, content: '港口使用蓝色标记' })
  assert.equal((await adapter.request('read_evidence', { memory_id: update.memory_id })).sources[0].event_id, id)
  await adapter.request('update_memory', { action: 'invalidate', source_event_id: id, memory_id: update.memory_id, expected_version: 1 })
  assert(!(await adapter.request('search_memory', { query: '港口' })).results.some(item => item.memory_id === update.memory_id))
  const denied = new MemoryAdapter({ ...configBase, ...service, token: 'wrong-' + 'z'.repeat(40), stateFile: join(directory, 'denied.sqlite3') })
  await assert.rejects(denied.request('search_memory', { query: '港口' }))
  denied.close()
  const wrongPerson = new MemoryAdapter({ ...configBase, ...service, personId: 'wrong-person', stateFile: join(directory, 'wrong-person.sqlite3') })
  await assert.rejects(wrongPerson.request('search_memory', { query: '港口' }))
  wrongPerson.close()
  assert.throws(() => new MemoryAdapter({ ...configBase, ...service, personId: 'another-user', stateFile: join(directory, 'outbox.sqlite3') }), /another scope/)
  const offline = b.append('user/message', createUserMessage({ content: [{ type: 'text', text: '离线补录的海风记录' }], source: { kind: 'user' } }), { surfaceOp: 'append' })
  for (const event of b.snapshotEvents()) adapter.capture(b, event)
  adapter.config.url = 'http://127.0.0.1:1'
  await assert.rejects(adapter.flush())
  assert(adapter.pending() > 0)
  adapter.close()
  adapter = new MemoryAdapter({ ...configBase, ...service, stateFile: join(directory, 'outbox.sqlite3') })
  await adapter.flush()
  assert.equal(adapter.pending(), 0)
  const recovered = await adapter.request('read_evidence', { event_id: eventId(configBase.appId, configBase.agentId, b.id, offline.seq) })
  assert.equal(recovered.event.content, '离线补录的海风记录')
})

test('plugin registers tools and shadow pre-step preserves decision identity and native history', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'dsh-memory-hooks-'))
  const callbacks = new Map(), tools = new Map()
  const old = process.env.TEST_MEMORY_TOKEN
  process.env.TEST_MEMORY_TOKEN = 'test-'.repeat(10)
  let dispose
  const ctx = { effect: factory => { dispose = factory() }, on: (name, callback) => callbacks.set(name, callback), get: () => null, logger: { warn() {} }, tools: { register: tool => tools.set(tool.name, tool) } }
  try {
    apply(ctx, { enabled: true, ...configBase, url: 'http://127.0.0.1:1', tokenEnv: 'TEST_MEMORY_TOKEN', stateFile: join(directory, 'outbox.sqlite3') })
    assert.deepEqual([...tools.keys()], ['memory_search', 'memory_read', 'memory_update'])
    assert.deepEqual(tools.get('memory_update').parameters.required, ['action'])
    const session = Session.create('shadow-test')
    const decision = { kind: 'continue', messages: [] }
    assert.equal(await callbacks.get('agent/pre-step')({ agent: { session }, messages: [] }, async () => decision), decision)
    assert.equal((await tools.get('memory_search').execute({ query: 'test' })).error.code, 'CONNECTION_FAILED')
    await dispose()
  } finally {
    if (old === undefined) delete process.env.TEST_MEMORY_TOKEN
    else process.env.TEST_MEMORY_TOKEN = old
    rmSync(directory, { recursive: true, force: true })
  }
})

test('installed Cordis, ToolsService and SessionStore accept the actual plugin', async () => {
  const { default: ToolsService } = await load('packages/core/tools/lib/index.js')
  const { default: SystemPrompt } = await load('packages/core/system-prompt/lib/index.js')
  const plugin = await import('../index.js')
  const directory = mkdtempSync(join(tmpdir(), 'dsh-memory-composition-'))
  const ctx = new Context()
  const old = process.env.TEST_MEMORY_TOKEN
  process.env.TEST_MEMORY_TOKEN = 'test-'.repeat(10)
  try {
    await ctx.plugin(SessionStore)
    await ctx.plugin(SystemPrompt)
    await ctx.plugin(ToolsService)
    await ctx.plugin(plugin, { enabled: true, ...configBase, url: 'http://127.0.0.1:1', tokenEnv: 'TEST_MEMORY_TOKEN', stateFile: join(directory, 'outbox.sqlite3') })
    assert.deepEqual(ctx.tools.definitions().map(tool => tool.name).sort(), ['memory_read', 'memory_search', 'memory_update'])
    const session = ctx.sessions.create('composition-window')
    session.append('user/message', createUserMessage({ content: [{ type: 'text', text: '离线会话仍可继续' }], source: { kind: 'user' } }), { surfaceOp: 'append' })
    assert.equal(session.deriveMessages().at(-1).content[0].text, '离线会话仍可继续')
  } finally {
    await ctx.fiber.dispose()
    if (old === undefined) delete process.env.TEST_MEMORY_TOKEN
    else process.env.TEST_MEMORY_TOKEN = old
    rmSync(directory, { recursive: true, force: true })
  }
})

test('live messages precede checkpoint backlog and acknowledged gaps do not replay', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'dsh-memory-priority-'))
  const adapter = new MemoryAdapter({ ...configBase, token: 'test-'.repeat(10), url: 'http://127.0.0.1:1', stateFile: join(directory, 'outbox.sqlite3') })
  const session = { id: 'priority-session' }
  const events = Array.from({ length: 80 }, (_, seq) => ({ type: 'step/start', seq, time: seq, data: {} }))
  events.push({ type: 'user/message', seq: 80, time: 80, data: createUserMessage({ content: [{ type: 'text', text: 'new live message' }], source: { kind: 'user' } }) })
  const batches = []
  adapter.request = async (_operation, payload) => { batches.push(payload.events); return { through_seq: -1 } }
  try {
    for (const event of events) adapter.capture(session, event)
    await adapter.flush()
    assert.equal(batches[0][0].seq, 80)
    for (const event of events) adapter.capture(session, event)
    assert.equal(adapter.pending(), 0)
  } finally { adapter.close(); rmSync(directory, { recursive: true, force: true }) }
})

test('committed write with lost response reconciles after adapter restart without a second add', async t => {
  const directory = mkdtempSync(join(tmpdir(), 'dsh-memory-receipt-'))
  const child = spawn(python, [fileURLToPath(new URL('./service_fixture.py', import.meta.url))], { stdio: ['pipe', 'pipe', 'inherit'], windowsHide: true })
  const lines = createInterface({ input: child.stdout })
  const service = JSON.parse((await once(lines, 'line'))[0])
  const config = { ...configBase, ...service, stateFile: join(directory, 'outbox.sqlite3') }
  let adapter = new MemoryAdapter(config)
  t.after(async () => {
    adapter.close(); child.stdin.end('quit\n'); await once(child, 'exit')
    rmSync(directory, { recursive: true, force: true })
  })
  const args = { action: 'add', type: 'fact', content: '用于验证丢失响应的独立测试事实' }
  const requestId = adapter.enqueueUpdate(args, 'native-session-and-call')
  const original = adapter.request.bind(adapter)
  let added
  adapter.request = async (operation, payload) => {
    const result = await original(operation, payload)
    if (operation === 'update_memory') {
      added = result
      throw new MemoryServiceError('REQUEST_TIMEOUT', { retryable: true })
    }
    return result
  }
  await adapter.processUpdates()
  assert.equal(adapter.updateResult(requestId).status, 'pending')
  assert(added.memory_id)
  adapter.close()
  adapter = new MemoryAdapter(config)
  adapter.db.prepare('UPDATE mutations SET next_attempt=0').run()
  const calls = [], recoveredRequest = adapter.request.bind(adapter)
  adapter.request = async (operation, payload) => { calls.push(operation); return recoveredRequest(operation, payload) }
  await adapter.processUpdates()
  assert.deepEqual(calls, ['update_status'])
  assert.equal(adapter.updateResult(requestId).status, 'saved')
  assert.equal(adapter.updateResult(requestId).memory_id, added.memory_id)
  assert.equal(adapter.db.prepare('SELECT payload FROM mutations').get().payload, null)
  assert.equal(adapter.enqueueUpdate(args, 'native-session-and-call'), requestId)
  const replayed = await adapter.request('update_memory', { ...args, request_id: requestId })
  assert.deepEqual(replayed, added)
  await assert.rejects(adapter.request('update_memory', { ...args, content: 'different', request_id: requestId }), e => e.code === 'WRITE_CONFLICT' && e.status === 409)
  const found = await adapter.request('search_memory', { query: '丢失响应', type: 'fact' })
  assert.equal(found.results.filter(row => row.memory_id === added.memory_id).length, 1)
})

test('tool returns pending promptly, confirms in background, preserves native call identity and classifies errors', async t => {
  const directory = mkdtempSync(join(tmpdir(), 'dsh-memory-async-'))
  const diagnostics = [], tools = new Map()
  let dispose, posts = 0
  const server = createServer(async (req, res) => {
    const chunks = []; for await (const chunk of req) chunks.push(chunk)
    const payload = JSON.parse(Buffer.concat(chunks))
    res.setHeader('Content-Type', 'application/json')
    if (req.url.endsWith('update_memory')) {
      posts++
      if (payload.content === 'deny') { res.writeHead(403); res.end(JSON.stringify({ code: 'ACCESS_DENIED', error: 'private upstream text' })); return }
      await new Promise(resolve => setTimeout(resolve, 120))
      res.end(JSON.stringify({ result: { memory_id: 'test-memory', version: 1, revision: 1 } }))
    } else { res.writeHead(409); res.end(JSON.stringify({ code: 'WRITE_CONFLICT', error: 'private upstream text' })) }
  })
  server.listen(0, '127.0.0.1'); await once(server, 'listening')
  const old = process.env.TEST_MEMORY_TOKEN; process.env.TEST_MEMORY_TOKEN = 'test-'.repeat(10)
  const ctx = { effect: factory => { dispose = factory() }, on() {}, get() { return null },
    logger: { info() {}, warn: line => diagnostics.push(line) }, tools: { register: tool => tools.set(tool.name, tool) } }
  t.after(async () => {
    await dispose?.(); await new Promise(resolve => server.close(resolve))
    if (old === undefined) delete process.env.TEST_MEMORY_TOKEN; else process.env.TEST_MEMORY_TOKEN = old
    rmSync(directory, { recursive: true, force: true })
  })
  apply(ctx, { enabled: true, ...configBase, url: `http://127.0.0.1:${server.address().port}`, tokenEnv: 'TEST_MEMORY_TOKEN',
    stateFile: join(directory, 'outbox.sqlite3'), updateWaitMs: 10 })
  const write = tools.get('memory_update').execute
  const exec = { callId: 'native-call-id', agent: { session: { id: 'native-session' } } }
  const pending = await write({ action: 'add', content: 'test-content' }, exec)
  assert.equal(pending.status, 'pending'); assert.equal(pending.confirmed, false)
  await new Promise(resolve => setTimeout(resolve, 180))
  const confirmed = await write({ action: 'status', request_id: pending.request_id })
  assert.equal(confirmed.status, 'saved')
  assert.equal((await write({ action: 'add', content: 'test-content' }, exec)).status, 'saved')
  assert.equal(posts, 1)
  assert.equal((await write({ action: 'add', content: 'changed-content' }, exec)).error.code, 'WRITE_CONFLICT')
  const denied = await write({ action: 'add', content: 'deny' }, { ...exec, callId: 'denied-call' })
  assert.equal(denied.status, 'rejected'); assert.equal(denied.error.code, 'ACCESS_DENIED')
  const read = await tools.get('memory_read').execute({ memory_id: 'unknown' })
  assert.equal(read.error.code, 'WRITE_CONFLICT'); assert.equal(read.error.retryable, false)
  assert(!JSON.stringify([read, diagnostics]).includes('private upstream text'))
  assert(!diagnostics.join('\n').includes('test-content'))
})

test('offline writes recover durably, denial stops replay, and expired uncertainty is never called saved', async () => {
  const directory = mkdtempSync(join(tmpdir(), 'dsh-memory-offline-write-'))
  const config = { ...configBase, token: 'test-'.repeat(10), url: 'http://127.0.0.1:1', stateFile: join(directory, 'outbox.sqlite3') }
  let adapter = new MemoryAdapter(config)
  try {
    const key = adapter.enqueueUpdate({ action: 'add', content: 'offline-test' })
    await adapter.processUpdates()
    assert.equal(adapter.updateResult(key).status, 'pending')
    adapter.close(); adapter = new MemoryAdapter(config)
    adapter.db.prepare('UPDATE mutations SET next_attempt=0').run()
    const operations = []
    adapter.request = async (operation, payload) => {
      operations.push(operation)
      if (operation === 'update_status') return { status: 'unknown' }
      assert.equal(payload.request_id, key)
      return { memory_id: 'recovered-id', version: 1, revision: 1 }
    }
    await adapter.processUpdates()
    assert.deepEqual(operations, ['update_status', 'update_memory'])
    assert.equal(adapter.updateResult(key).status, 'saved')
    const denied = adapter.enqueueUpdate({ action: 'add', content: 'denied-test' })
    let deniedCalls = 0
    adapter.request = async () => { deniedCalls++; throw new MemoryServiceError('ACCESS_DENIED', { status: 403 }) }
    await adapter.processUpdates(); await adapter.processUpdates()
    assert.equal(deniedCalls, 1)
    assert.equal(adapter.updateResult(denied).status, 'rejected')
    assert.equal(adapter.db.prepare('SELECT payload FROM mutations WHERE request_id=?').get(denied).payload, null)
    const expired = adapter.enqueueUpdate({ action: 'add', content: 'expired-test' })
    adapter.db.prepare('UPDATE mutations SET created_at=0 WHERE request_id=?').run(expired)
    await adapter.processUpdates()
    assert.equal(adapter.updateResult(expired).status, 'unconfirmed')
    assert.equal(adapter.updateResult(expired).error.code, 'WRITE_EXPIRED_UNCONFIRMED')
  } finally { adapter.close(); rmSync(directory, { recursive: true, force: true }) }
})
