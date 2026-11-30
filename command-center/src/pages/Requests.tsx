import { useEffect, useRef, useState } from 'react'
import { Plus } from 'lucide-react'
import { z } from 'zod'
import { usePoll } from '../hooks/usePoll'
import { mutate } from '../lib/api'
import { DataState } from '../components/DataState'
import { FilterSelect, PageHeader } from '../components/Basics'
import { RecordTable } from '../components/RecordTable'
import { StatusBadge } from '../components/StatusBadge'
import { Confirm } from '../components/Confirm'

import type { OnboardingRequest } from '../lib/contracts'

const schema = z.object({ request_type: z.enum(['onboarding', 'offboarding']), employee_name: z.string().min(2), employee_email: z.string().email(), department: z.string().min(2), start_date: z.string().min(1), requester_id: z.coerce.number().int().positive().max(2147483647) })
type RequestForm = { request_type: 'onboarding' | 'offboarding'; employee_name: string; employee_email: string; department: string; start_date: string; requester_id: string }
const initialForm: RequestForm = { request_type: 'onboarding', employee_name: '', employee_email: '', department: '', start_date: '', requester_id: '' }
const requestFields = [
  ['employee_name', 'Employee name', 'text'], ['employee_email', 'Employee email', 'email'],
  ['department', 'Department', 'text'], ['start_date', 'Effective date (YYYY-MM-DD)', 'date'],
  ['requester_id', 'Requester ID', 'number'],
] as const
export default function Requests() {
  const [status, setStatus] = useState('')
  const { data, error, status: http, loading, reload } = usePoll<OnboardingRequest[]>('/onboarding-requests', status ? { status } : undefined)
  const rows = (data || []).filter((r) => !status || String(r.status) === status)
  const [open, setOpen] = useState(false); const [busy, setBusy] = useState(false)
  const [form, setForm] = useState<RequestForm>(initialForm)
  const [formError, setFormError] = useState('')
  const errorSummary = useRef<HTMLParagraphElement>(null)
  useEffect(() => { if (formError && open) errorSummary.current?.focus() }, [formError, open])
  const retry = useRef<{ payload: string; key: string } | null>(null)
  async function create() {
    if (busy) return
    setFormError('')
    const parsed = schema.safeParse(form)
    if (!parsed.success) {
      setFormError(parsed.error.issues.map(i => {
        const label = requestFields.find(([key]) => key === i.path[0])?.[1] ?? 'Request type'
        return `${label}: ${i.message}`
      }).join('. '))
      return
    }
    const payload = JSON.stringify(parsed.data)
    if (!retry.current || retry.current.payload !== payload) retry.current = { payload, key: crypto.randomUUID() }
    setBusy(true)
    try {
      const r = await mutate('POST', '/onboarding-requests', parsed.data, 'Request created.', retry.current.key)
      if (r.ok) { retry.current = null; setOpen(false); setForm(initialForm); reload() }
      else setFormError(r.error || 'Unable to create request. Review the fields and retry.')
    } finally { setBusy(false) }
  }
  return <>
    <PageHeader title="Onboarding & offboarding requests" description="Workflow requests and their operator run state." actions={<button className="btn btn-primary" onClick={() => { setFormError(''); setOpen(true) }}><Plus size={15} /> New request</button>} />
    <div className="card mb-4 p-3"><FilterSelect label="Status" value={status} onChange={setStatus} options={['in_progress', 'completed', 'cancelled', 'failed']} /></div>
    <DataState
      loading={loading}
      error={error}
      status={http}
      onRetry={reload}
      empty={!rows.length}
      emptyLabel={status ? `No ${status.replace(/_/g, ' ')} requests.` : 'No requests yet.'}
      emptyAction={{ label: 'New request', ariaLabel: 'Create a request', onClick: () => { setFormError(''); setOpen(true) } }}
    >
      <RecordTable rows={rows} rowHref={(r) => `/requests/${r.id}`} columns={[
        { key: 'employee', header: 'Employee', render: (r) => <div><div className="font-medium">{r.employee_name}</div><div className="muted text-xs">{r.employee_email}</div></div> },
        { key: 'type', header: 'Type', render: (r) => <StatusBadge status={r.request_type} /> },
        { key: 'department', header: 'Department', render: (r) => r.department || '—' },
        { key: 'status', header: 'Status', render: (r) => <StatusBadge status={r.status} /> },
        { key: 'effective', header: 'Effective date', render: (r) => r.start_date || '—' },
      ]} />
    </DataState>
    <Confirm open={open} onOpenChange={setOpen} title="Create workflow request" confirmLabel="Create" busy={busy} onConfirm={create}>
      <div className="space-y-3">
        <label><span id="workflow-request-type-label" className="label">Type</span><select aria-labelledby="workflow-request-type-label" className="input" value={form.request_type} onChange={(e) => setForm({ ...form, request_type: e.target.value === 'offboarding' ? 'offboarding' : 'onboarding' })}><option value="onboarding">Onboarding</option><option value="offboarding">Offboarding</option></select></label>
        {requestFields.map(([k, label, type]) => <label key={k}><span className="label">{label}</span><input className="input" type={type} value={form[k]} required min={type === 'number' ? 1 : undefined} max={type === 'number' ? 2147483647 : undefined} onChange={(e) => setForm({ ...form, [k]: e.target.value })} /></label>)}
        {formError && <p ref={errorSummary} tabIndex={-1} role="alert" className="break-words text-sm">{formError}</p>}
      </div>
    </Confirm>
  </>
}
