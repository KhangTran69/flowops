import assert from 'node:assert/strict'
import { test } from 'node:test'
import { responseSchema } from '../src/lib/validation.ts'

test('core response schemas reject drift and permit additive fields', () => {
  const valid = { ticket_id: '42', requester_id: 7, title: 'VPN issue', status: 'open', priority: 'normal', category: null, queue: 'it-network' }
  const tickets = responseSchema('GET', '/tickets')
  assert(tickets.safeParse([{ ...valid, new_field: 'safe addition' }]).success)
  assert(!tickets.safeParse([{ ...valid, requester_id: '7' }]).success)
  assert(!tickets.safeParse([{ ...valid, status: 'unknown' }]).success)
  assert(!tickets.safeParse([{ ...valid, title: undefined }]).success)
  assert(!responseSchema('GET', '/workflow-runs/1').safeParse({ id: 1, status: 'running', steps: [] }).success)
  assert(!responseSchema('GET', '/command-center/summary').safeParse({ open_tickets: 1 }).success)
  assert(responseSchema('GET', '/workflow-definitions/test/diff').safeParse({ from_version: 1, to_version: 2, added: [], removed: [], changed: ['step'] }).success)
})


test('request migration schema rejects malformed previews', () => {
  const schema = responseSchema('POST', '/onboarding-requests/7/definition')
  const preview = { from_version: 1, to_version: 2, added: [], removed: [], changed: ['step'], dry_run: true, statuses: { step: 'pending' } }
  assert(schema.safeParse(preview).success)
  assert(schema.safeParse({ ...preview, dry_run: false }).success)
  assert(!schema.safeParse({ ...preview, dry_run: 'true' }).success)
  assert(!schema.safeParse({ ...preview, to_version: 0 }).success)
  assert(!schema.safeParse({ ...preview, statuses: [] }).success)
  assert(!schema.safeParse({ ...preview, changed: ['step', 'step'] }).success)
  assert(!schema.safeParse({ ...preview, removed: ['step'] }).success)
  assert(!schema.safeParse({ ...preview, added: ['step'] }).success)
  assert(!schema.safeParse({ ...preview, statuses: {} }).success)
  assert(schema.safeParse({ ...preview, added: ['new-step'], removed: ['old-step'], statuses: { step: 'pending', 'old-step': 'pending' } }).success)
})

test('analytics schemas preserve unknown durations and reject incompatible data', () => {
  const counts = { total: 0, by_status: {} }
  const summary = {
    window: { days: 30, tenant_key: null },
    runs: { ...counts, completion_rate: null, failure_rate: null, active: 0, oldest_active_seconds: null, median_duration_seconds: null, p95_duration_seconds: null },
    approvals: counts, sla: { ...counts, breached: 0, overdue_pending: 0, breach_rate: null, median_overrun_seconds: null },
    by_definition: [], by_tenant: [],
  }
  const schema = responseSchema('GET', '/analytics/summary')
  assert(schema.safeParse(summary).success)
  assert(!schema.safeParse({ ...summary, runs: { ...summary.runs, total: -1 } }).success)
  assert(!schema.safeParse({ ...summary, runs: { ...summary.runs, completion_rate: 'unknown' } }).success)
  const health = responseSchema('GET', '/analytics/health')
  assert(health.safeParse({ threshold_minutes: 30, tenant_key: null, stuck_count: 0, stuck_runs: [] }).success)
  assert(!health.safeParse({ threshold_minutes: 30, tenant_key: null, stuck_count: 1, stuck_runs: [{}] }).success)
  const steps = responseSchema('GET', '/analytics/steps')
  assert(steps.safeParse([{ step: 'Manual', succeeded: 0, failed: 1, attempts: 1, failure_rate: 1, median_seconds: null, p95_seconds: null, sample: 0, ranked: false }]).success)
  assert(!steps.safeParse([{ step: 'Manual', median_seconds: -1 }]).success)
})

test('trigger and knowledge base contracts reject malformed rows', () => {
  const kb = responseSchema('GET', '/knowledge-base')
  assert(kb.safeParse([{id:'kb', title:'VPN', category:'network', keywords:['vpn'], steps:['Check status'], summary:'Guide'}]).success)
  assert(!kb.safeParse([{id:'kb', title:'VPN', steps:'not a list'}]).success)
  const preview = responseSchema('POST', '/triggers/example/test')
  assert(preview.safeParse({trigger_key:'example', target_type:'ticket', mapped_payload:{title:'Sample'}}).success)
  assert(!preview.safeParse({trigger_key:'example', target_type:'ticket', mapped_payload:[]}).success)
  assert(!responseSchema('GET', '/triggers').safeParse([{key:'example', active:'yes'}]).success)
})

test('workforce contracts fail closed on malformed scope and counts', () => {
  const dashboard = responseSchema('GET','/workforce/dashboard')
  const counts = {pending_approvals:0,in_progress:0,completed:0,overdue_tasks:0,available_assets:0,assigned_assets:0,failed_automation_deliveries:0,missing_automation_callbacks:0}
  assert(dashboard.safeParse(counts).success)
  assert(!dashboard.safeParse({...counts, pending_approvals:-1}).success)
  assert(!responseSchema('GET','/workforce/employees').safeParse([{id:1,full_name:'Synthetic'}]).success)
  assert(!responseSchema('GET','/workforce/onboarding-requests/1').safeParse({id:1,tasks:[]}).success)
})

test('simulated workforce recovery receipt is validated', () => {
  const schema = responseSchema('POST', '/workforce/automation/events/test/retry-simulated')
  assert(schema.safeParse({event_id:'test',delivery_status:'PENDING'}).success)
  assert(!schema.safeParse({event_id:'test',delivery_status:'DELIVERED'}).success)
  assert(!schema.safeParse({delivery_status:'PENDING'}).success)
})

test('connector checkpoint contract rejects secrets and malformed counts', () => {
  const row = {id:1,name:'Synthetic',connector_type:'jira',kind:'polling',tenant_key:null,enabled:false,incremental:true,failures:1,last_batch:0,last_polled_at:null,watermark:null,window_end:null,continuation_pending:true,checkpoint_valid:true}
  const list = responseSchema('GET','/connectors/status')
  assert(list.safeParse([row]).success)
  assert(!list.safeParse([{...row, cursor:'private-token'}]).success)
  assert(!list.safeParse([{...row, failures:-1}]).success)
  assert(responseSchema('POST','/connectors/1/recover-window').safeParse(row).success)
})
