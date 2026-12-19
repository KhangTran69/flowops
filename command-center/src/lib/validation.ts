import { z } from 'zod'

// Validate the fields the console actually consumes. Extra backend fields remain
// available, so additive FastAPI response changes do not break older clients.
const text = z.string()
const integer = z.number().int()
const nullableText = text.nullable()
const ticket = z.object({ ticket_id: text, requester_id: integer, title: text, status: z.enum(['open', 'closed']), priority: text, category: nullableText, queue: nullableText }).passthrough()
const history = z.object({ id: integer, action: text, status: text, actor_subject: nullableText, detail: nullableText, created_at: text }).passthrough()
const ticketDetail = ticket.extend({ description: nullableText, requester_email: nullableText, created_at: nullableText, updated_at: nullableText, closed_at: nullableText, resolution_note: nullableText, history: z.array(history) })
const checklist = z.object({ id: integer, step: text, step_key: nullableText, queue: text, requires_approval: z.boolean(), status: text, depends_on: z.array(text), overdue: z.boolean(), sla_due_at: nullableText, output: z.record(text, z.unknown()).nullable(), action: nullableText.optional(), join_mode: z.enum(['all', 'any']).optional(), when: z.array(text).optional(), sla_remaining_minutes: integer.nullable().optional() }).passthrough()
const attempt = z.object({ id: integer, checklist_item_id: integer, attempt: integer, status: text, error: nullableText, output: z.record(text, z.unknown()).nullable(), scheduled_at: text, started_at: nullableText, completed_at: nullableText }).passthrough()
const event = z.object({ id: integer, event_type: text, created_at: text, payload: z.record(text, z.unknown()).nullable() }).passthrough()
const run = z.object({ id: integer, request_id: integer, status: text, definition_key: nullableText, employee_name: nullableText, created_at: text, started_at: nullableText, completed_at: nullableText, checklist: z.array(checklist), steps: z.array(attempt), events: z.array(event) }).passthrough()
const request = z.object({ id: integer, request_type: text, employee_name: text, employee_email: text, department: text, requester_id: integer, start_date: nullableText, status: text, definition_key: nullableText, definition_version: integer.nullable(), tenant_key: nullableText, checklist: z.array(checklist) }).passthrough()
const definitionStep = z.object({ key: text, step: text, queue: text, requires_approval: z.boolean(), action: text, depends_on: z.array(text).optional(), join: text.optional(), when: z.array(text).optional(), sla_minutes: integer.nullable().optional(), escalation_queue: text.nullable().optional() }).passthrough()
const definition = z.object({ key: text, name: text, request_type: text, status: text, current_version: integer.nullable(), versions: z.array(z.object({ version: integer, checksum: text, steps: z.array(definitionStep), created_by: nullableText, created_at: text, published_at: nullableText }).passthrough()) }).passthrough()
const diff = z.object({ from_version: integer, to_version: integer, added: z.array(text), removed: z.array(text), changed: z.array(text) })
const migration = diff.extend({ from_version: integer.positive().nullable(), to_version: integer.positive(), dry_run: z.boolean(), statuses: z.record(text, text) })
  .refine(({ added, removed, changed, statuses }) => {
    const keys = [...added, ...removed, ...changed]
    const hasStatus = (key: string) => Object.prototype.hasOwnProperty.call(statuses, key)
    return keys.every(key => key.length > 0) && new Set(keys).size === keys.length
      && added.every(key => !hasStatus(key)) && [...removed, ...changed].every(hasStatus)
  }, { message: 'Migration changes must be unique and consistent with existing step statuses.' })
const summary = z.object({ open_tickets: integer.nonnegative(), urgent_tickets: integer.nonnegative(), pending_approvals: integer.nonnegative(), active_runs: integer.nonnegative(), overdue_steps: integer.nonnegative(), recorded_closed_today: integer.nonnegative() })
const delivery = z.object({ id: integer, url: text, ticket_id: nullableText, status: text, attempts: integer.nonnegative(), last_error: nullableText, created_at: text }).passthrough()
const job = z.object({ id: integer, job_type: text, status: text, attempts: integer.nonnegative(), max_attempts: integer.nonnegative(), available_at: text, last_error: nullableText, resource_type: nullableText, resource_id: nullableText, label: nullableText, created_at: text, updated_at: text, completed_at: nullableText, payload: z.record(text, z.unknown()).nullable(), result: z.record(text, z.unknown()).nullable(), lease_owner_token: nullableText, lease_expires_at: nullableText }).passthrough()
const actionExecution = z.object({ id: integer, request_id: integer, checklist_item_id: integer, action: text, actor_subject: nullableText, adapter: text, correlation_id: text, attempt: integer, status: text, error_category: nullableText, error_detail: nullableText, external_reference: nullableText, started_at: text, completed_at: nullableText, duration_ms: integer.nullable() }).passthrough()
const triage = z.object({ ticket_id: text, summary: z.object({ text, urgency_signals: z.array(text) }).passthrough(), recommendations: z.array(z.object({ id: text, kind: text, title: text, current: nullableText, suggested: nullableText, rationale: text, confidence: integer, applicable: z.boolean() }).passthrough()), knowledge_base: z.array(z.object({ score: integer, article: z.object({ id: text, title: text, summary: text, category: text }).passthrough() }).passthrough()), adapter: text, generated_at: text }).passthrough()

const count = integer.nonnegative()
const duration = z.number().nonnegative().nullable()
const rate = z.number().min(0).max(1).nullable()
const analyticsCounts = z.object({ total: count, by_status: z.record(text, count) })
const analyticsSummary = z.object({
  window: z.object({ days: integer.positive(), tenant_key: nullableText }),
  runs: analyticsCounts.extend({ completion_rate: rate, failure_rate: rate, active: count, oldest_active_seconds: duration, median_duration_seconds: duration, p95_duration_seconds: duration }),
  approvals: analyticsCounts,
  sla: analyticsCounts.extend({ breached: count, overdue_pending: count, breach_rate: rate, median_overrun_seconds: duration }),
  by_definition: z.array(z.object({ definition_key: text, request_type: text, runs: count, completed: count, failed: count, median_seconds: duration, p95_seconds: duration })),
  by_tenant: z.array(z.object({ tenant_key: text, requests: count })),
})
const analyticsStep = z.object({ step: text, succeeded: count, failed: count, attempts: count, failure_rate: rate, median_seconds: duration, p95_seconds: duration, sample: count, ranked: z.boolean() })
const analyticsHealth = z.object({
  threshold_minutes: integer.positive(), tenant_key: nullableText, stuck_count: count,
  stuck_runs: z.array(z.object({ run_id: integer, request_id: integer, tenant_key: nullableText, definition_key: text, heartbeat_at: text, age_seconds: z.number().nonnegative(), reason: text })),
})

const connectorStatus = z.object({ id: integer.positive(), name: text, connector_type: text, kind: text, tenant_key: nullableText, enabled: z.boolean(), incremental: z.boolean(), failures: count, last_batch: count, last_polled_at: nullableText, watermark: nullableText, window_end: nullableText, continuation_pending: z.boolean(), checkpoint_valid: z.boolean() }).strict()
const eventSource = z.object({ key: text, name: text, active: z.boolean(), created_at: text, tenant_key: nullableText, global_scope: z.boolean(), secret_generated: z.boolean() })
const trigger = z.object({ key: text, name: text, source_key: text, event_type: text, target_type: text, definition_key: nullableText, mapping_json: z.record(text, z.unknown()), schedule_kind: text, interval_seconds: integer.nullable(), daily_at_utc: nullableText, active: z.boolean(), last_fired_at: nullableText, created_at: text, updated_at: text })
const triggerDelivery = z.object({ id: integer, trigger_key: text, event_id: text, status: text, request_id: nullableText, received_at: text, processed_at: nullableText })
const triggerPreview = z.object({ trigger_key: text, target_type: text, mapped_payload: z.record(text, z.unknown()) })
const knowledgeArticle = z.object({ id: text, title: text, category: text, keywords: z.array(text), steps: z.array(text), summary: text })

const wfDashboard = z.object({ pending_approvals: count, in_progress: count, completed: count, overdue_tasks: count, available_assets: count, assigned_assets: count, failed_automation_deliveries: count, missing_automation_callbacks: count })
const wfEmployee = z.object({ id: integer, employee_number: text, full_name: text, work_email: text, department: text, job_title: text, start_date: text, manager_subject: text, status: text })
const wfRequest = z.object({ id: integer, employee_id: integer, employee_name: text, employee_email: text, department: text, start_date: text, manager_subject: text, status: text, created_by: text, submitted_at: nullableText, completed_at: nullableText, rejection_reason: nullableText })
const wfTask = z.object({ id: integer, request_id: integer, task_key: text, title: text, description: text, assignee_subject: nullableText, due_at: nullableText, required: z.boolean(), status: text, completion_notes: nullableText, completed_at: nullableText })
const wfRequestDetail = wfRequest.extend({ tasks: z.array(wfTask), approval: z.object({ decision: text, actor_subject: text, comment: nullableText, decided_at: text }).nullable() })
const wfAsset = z.object({ id: integer, asset_tag: text, serial_number: nullableText, category: text, brand_model: text, condition: text, status: text, employee_id: integer.nullable() })
const wfAssignment = z.object({ id: integer, employee_id: integer, assigned_by: text, assigned_at: text, returned_at: nullableText, return_notes: nullableText })
const wfEvent = z.object({ event_id: text, event_type: text, request_id: integer, delivery_status: text, workflow_status: text, attempts: count, next_attempt_at: nullableText, last_error: nullableText, created_at: text, delivered_at: nullableText, callback_overdue: z.boolean() })
const wfReminder = z.object({ event_id: text, task_id: integer, outcome: text, detail: nullableText, created_at: text })
const wfAudit = z.object({ id: integer, actor_subject: text, action: text, entity_type: text, entity_id: text, detail: nullableText, created_at: text })
export type Triage = z.infer<typeof triage>

export function responseSchema(method: string, path: string): z.ZodType | undefined {
  if (path === '/ready') return z.object({ status: text, database: text })
  if (path === '/command-center/summary') return summary
  if (path === '/analytics/summary') return analyticsSummary
  if (path === '/analytics/steps') return z.array(analyticsStep)
  if (path === '/analytics/health') return analyticsHealth
  if (path === '/connectors/status') return z.array(connectorStatus)
  if (/^\/connectors\/\d+\/recover-window$/.test(path)) return connectorStatus
  if (path === '/event-sources') return z.array(eventSource)
  if (path === '/triggers') return method === 'GET' ? z.array(trigger) : trigger
  if (/^\/triggers\/[^/]+\/deliveries$/.test(path)) return z.array(triggerDelivery)
  if (/^\/triggers\/[^/]+\/test$/.test(path)) return triggerPreview
  if (/^\/triggers\/[^/]+$/.test(path)) return trigger
  if (path === '/knowledge-base') return z.array(knowledgeArticle)
  if (path === '/workforce/dashboard') return wfDashboard
  if (path === '/workforce/employees') return method === 'GET' ? z.array(wfEmployee) : wfEmployee
  if (path === '/workforce/onboarding-requests') return method === 'GET' ? z.array(wfRequest) : wfRequest
  if (/^\/workforce\/onboarding-requests\/\d+$/.test(path)) return method === 'PATCH' ? wfRequest : wfRequestDetail
  if (/^\/workforce\/onboarding-requests\/\d+\/(submit|approve|reject|copy-rejected)$/.test(path)) return wfRequest
  if (/^\/workforce\/onboarding-requests\/\d+\/cancel$/.test(path)) return z.object({ id: integer, status: text })
  if (/^\/workforce\/employees\/\d+$/.test(path)) return wfEmployee
  if (/^\/workforce\/employees\/\d+\/status$/.test(path)) return z.object({ id: integer, status: text })
  if (/^\/workforce\/tasks\/\d+$/.test(path)) return wfTask
  if (/^\/workforce\/assets\/\d+\/status$/.test(path)) return wfAsset
  if (path === '/workforce/tasks') return z.array(wfTask)
  if (path === '/workforce/assets') return method === 'GET' ? z.array(wfAsset) : wfAsset
  if (/^\/workforce\/assets\/\d+\/history$/.test(path)) return z.array(wfAssignment)
  if (/^\/workforce\/assets\/\d+\/assign$/.test(path)) return z.object({ assignment_id: integer, asset_id: integer, employee_id: integer, assigned_at: text })
  if (/^\/workforce\/assets\/\d+\/return$/.test(path)) return wfAsset
  if (path === '/workforce/automation/events') return z.array(wfEvent)
  if (/^\/workforce\/automation\/events\/[^/]+\/retry-simulated$/.test(path)) return z.object({ event_id: text, delivery_status: z.literal('PENDING') })
  if (path === '/workforce/automation/reminders') return z.array(wfReminder)
  if (path === '/workforce/audit') return z.array(wfAudit)
  if (/^\/workforce\/automation\/events\/[^/]+\/simulate$/.test(path)) return z.object({ eventId: text, workflowStatus: text, simulated: z.boolean().optional(), duplicate: z.boolean().optional() })
  if (path === '/command-center/deliveries') return z.array(z.object({ id: integer, ticket_id: nullableText, status: z.enum(['pending', 'failed']), attempts: integer.nonnegative(), created_at: text }))
  if (path === '/tickets') return method === 'GET' ? z.array(ticket) : ticket
  if (path === '/tickets/manual') return ticket
  if (/^\/tickets\/[^/]+\/ai-triage$/.test(path)) return triage
  if (/^\/tickets\/[^/]+\/ai-recommendations\/apply$/.test(path)) return z.object({ ticket, applied: z.array(text) })
  if (/^\/tickets\/[^/]+$/.test(path)) return ticketDetail
  if (path === '/onboarding-requests') return method === 'GET' ? z.array(request) : request
  if (method === 'GET' && /^\/onboarding-requests\/\d+\/action-executions$/.test(path)) return z.array(actionExecution)
  if (method === 'POST' && /^\/onboarding-requests\/\d+\/items\/\d+\/approve$/.test(path)) return request
  if (method === 'POST' && /^\/onboarding-requests\/\d+\/definition$/.test(path)) return migration
  if (/^\/onboarding-requests\/[^/]+\/run$/.test(path)) return run
  if (/^\/onboarding-requests\/[^/]+$/.test(path)) return request
  if (path === '/workflow-runs') return z.array(run)
  if (path.startsWith('/workflow-runs/')) return run
  if (path === '/workflow-definitions') return method === 'GET' ? z.array(definition) : definition
  if (path.endsWith('/diff') && path.startsWith('/workflow-definitions/')) return diff
  if (path === '/workflow-definitions/validate') return z.object({ steps: z.array(definitionStep), checksum: text })
  if (path.startsWith('/workflow-definitions/')) return definition
  if (path === '/notifications/pending' || path === '/notifications/failed') return z.array(delivery)
  if (path === '/notifications/retry') return z.array(delivery)
  if (/^\/notifications\/[^/]+\/requeue$/.test(path)) return delivery
  if (path === '/workflow-jobs') return z.array(job)
  if (/^\/workflow-jobs\/[^/]+\/history$/.test(path)) return z.array(actionExecution)
  if (path.startsWith('/workflow-jobs/')) return job
  if (path === '/audit' || path === '/execution-logs') return z.array(history)
  return undefined
}
