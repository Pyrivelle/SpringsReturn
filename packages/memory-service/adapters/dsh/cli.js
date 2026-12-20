import { readFileSync } from 'node:fs'
import { MemoryAdapter } from './adapter.js'

const [configFile, command, ...args] = process.argv.slice(2)
if (!configFile || !command) throw new Error('Usage: node cli.js config.json flush|status|search|read [argument]')
const config = JSON.parse(readFileSync(configFile, 'utf8'))
const token = config.tokenFile ? readFileSync(config.tokenFile, 'utf8').trim() : process.env[config.tokenEnv ?? 'DSH_MEMORY_ADAPTER_TOKEN']
const adapter = new MemoryAdapter({ ...config, token })
try {
  let result
  if (command === 'flush') { await adapter.flush(); result = { pending: adapter.pending() } }
  else if (command === 'status') result = await adapter.request('sync_status', { session_id: args[0] })
  else if (command === 'search') result = await adapter.request('search_memory', { query: args.join(' ') })
  else if (command === 'read') result = await adapter.request('read_evidence', { event_id: args[0] })
  else throw new Error('Unknown command')
  process.stdout.write(JSON.stringify(result, null, 2) + '\n')
} finally { adapter.close() }
