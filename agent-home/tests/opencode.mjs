import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdirSync, cpSync, mkdtempSync, realpathSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import adapter from '../bin/opencode-plugin.js'

const home = realpathSync(mkdtempSync(join(tmpdir(), 'demo-')))
try {
  process.env.HOME = home
  process.env.AGENT_HOME_DIR = join(home, 'private')
  execFileSync(fileURLToPath(new URL('../bin/agent-home', import.meta.url)), ['init', '--harness', 'opencode'])
  cpSync(new URL('../examples/demo/', import.meta.url), process.env.AGENT_HOME_DIR, { recursive: true })
  const directory = join(home, 'Projects/demo-site')
  mkdirSync(directory, { recursive: true })
  const skills = new Map()
  const transform = f => f({ get: id => skills.get(id), add: skill => skills.set(skill.id, skill) })
  await adapter.setup({ location: { directory: home }, skill: { transform } })
  assert.equal(skills.size, 0)
  await adapter.setup({ location: { directory }, skill: { transform } })
  assert.deepEqual([...skills.keys()], ['editorial:proofread'])
  const original = { id: 'editorial:proofread', content: 'local override' }
  skills.set(original.id, original)
  await adapter.setup({ location: { directory }, skill: { transform } })
  assert.equal(skills.get(original.id), original)
} finally {
  rmSync(home, { recursive: true, force: true })
}
