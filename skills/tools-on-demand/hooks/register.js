const onDemand =
  /^(ScheduleWakeup|ListAgents|ReportFindings|mcp__claude-artifacts__.*|mcp__claude_ai_Firecrawl__.*)$/

export function register(on) {
  on('tool.describe', { tool: onDemand }, async ($, event, next) => ({ ...(await next(event)), isDeferred: true }))
}
