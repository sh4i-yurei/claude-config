import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
const plugin = new URL('../', import.meta.url)
const read = (path) => JSON.parse(readFileSync(new URL(path, plugin)))
const hooks = []
const { modules } = read('hooks/hooks.json')
for (const path of modules) {
  const module = await import(new URL(path, new URL('hooks/', plugin)))
  module.register((event, matcher, hook) => hooks.push({ event, matcher, hook }))
}
const matches = (m, tool) => (typeof m.tool === 'string' ? m.tool === tool : m.tool.test(tool))
async function describe(tool, below = { description: 'text' }) {
  let next = async () => below
  for (const { event, matcher, hook } of hooks) {
    if (event !== 'tool.describe' || !matches(matcher, tool)) continue
    const inner = next
    next = (e) => hook({}, e, inner)
  }
  return next({ tool, description: 'text' })
}
for (const tool of ['ScheduleWakeup', 'ListAgents', 'ReportFindings', 'mcp__claude-artifacts__guide', 'mcp__claude_ai_Firecrawl__firecrawl_scrape', 'mcp__claude_ai_Firecrawl__new_tool'])
  test(`${tool} on demand`, async () => assert.deepEqual(await describe(tool, { description: 'below' }), { description: 'below', isDeferred: true }))
for (const tool of ['Bash', 'Read', 'Edit', 'Write', 'Skill', 'ToolSearch', 'Agent', 'mcp__other__ListAgents', 'ListAgentsNow', 'mcp__claude-in-chrome__computer', 'mcp__x__mcp__claude-artifacts__guide'])
  test(`${tool} stays`, async () => assert.deepEqual(await describe(tool), { description: 'text' }))
test('off by default', () => assert.equal(read('.claude-plugin/plugin.json').defaultEnabled, false))
test('only tool.describe is hooked', () => assert.deepEqual([...new Set(hooks.map((h) => h.event))], ['tool.describe']))
