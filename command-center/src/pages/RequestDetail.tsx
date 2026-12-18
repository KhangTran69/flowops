import { useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { Play } from 'lucide-react'
import { usePoll } from '../hooks/usePoll'
import { api, fmtDate, mutate, progressOf } from '../lib/api'
import { useSession } from '../lib/session'
import { DataState } from '../components/DataState'
import { BackLink, JsonView, PageHeader, ProgressBar } from '../components/Basics'
import { RecordTable } from '../components/RecordTable'
import { StatusBadge } from '../components/StatusBadge'
import { Confirm } from '../components/Confirm'

import type { ActionExecution, ChecklistItem, DefinitionMigration, OnboardingRequest, WorkflowRun } from '../lib/contracts'


function MigrationPanel({ request, reload }: { request: OnboardingRequest; reload: () => void }) {
  const { role, configured } = useSession()
  const [target, setTarget] = useState('')
  const [preview, setPreview] = useState<DefinitionMigration | null>(null)
  const [busy, setBusy] = useState(false)
  const [open, setOpen] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const errorRef = useRef<HTMLParagraphElement>(null)
  const resultRef = useRef<HTMLHeadingElement>(null)
  const noticeRef = useRef<HTMLParagraphElement>(null)
  useEffect(() => { if (error && !open) errorRef.current?.focus() }, [error, open])
  useEffect(() => { if (notice && !open) noticeRef.current?.focus() }, [notice, open])
  const version = Number(target)
  const current = request.definition_version
  const allowed = configured && (role === 'admin' || role === 'operator')
  const valid = current !== null && Number.isSafeInteger(version) && version > 0 && version !== current
  const visiblePreview = allowed && valid && preview?.from_version === current && preview?.to_version === version && preview.dry_run ? preview : null
  const ready = visiblePreview !== null
  useEffect(() => { if (visiblePreview) resultRef.current?.focus() }, [visiblePreview])
  useEffect(() => {
    if (preview && !visiblePreview) {
      setPreview(null); setOpen(false)
      if (allowed) setError('Pinned definition version changed. Preview the migration again.')
    }
  }, [allowed, preview, visiblePreview])
  const path = `/onboarding-requests/${request.id}/definition`
  async function inspect() {
    if (!allowed || !valid || busy) return
    setBusy(true); setError(''); setNotice(''); setPreview(null)
    try {
      const r = await api<DefinitionMigration>('POST', path, { body: { version, dry_run: true, expected_from_version: current } })
      if (!r.ok || !r.data || !r.data.dry_run || r.data.from_version !== current || r.data.to_version !== version) {
        setError(r.error || 'The preview did not match the requested migration. Refresh and try again.')
        reload()
        return
      }
      setPreview(r.data)
    } finally { setBusy(false) }
  }
  async function apply() {
    if (!ready || busy) return
    setBusy(true); setError(''); setNotice('')
    try {
      const r = await api<DefinitionMigration>('POST', path, { body: { version, dry_run: false, expected_from_version: current } })
      if (r.ok && r.data && !r.data.dry_run && r.data.from_version === current && r.data.to_version === version) {
        setNotice(`Migration applied to version ${version}.`)
      } else {
        setError(r.error || 'Migration outcome could not be confirmed. Refresh and preview again before retrying.')
      }
      setPreview(null); setOpen(false); reload()
    } finally { setBusy(false) }
  }
  if (!request.definition_key) return null
  return <section className="card mt-5 p-4" aria-label="Workflow definition migration" aria-busy={busy}>
    <h2 className="mb-2 font-semibold">Workflow definition migration</h2>
    <p className="mb-3">Pinned definition: {request.definition_key} · Version {current ?? 'unknown'}</p>
    {allowed && current !== null && <>
      <p className="muted mb-3 text-sm">Preview a target version before applying. FlowOps checks whether the version is published and whether the migration is permitted when you apply it.</p>
      <div className="flex flex-wrap items-end gap-2">
        <label><span className="label">Target version</span><input className="input" type="number" min={1} step={1} value={target} disabled={busy} onChange={e => { setTarget(e.target.value); setPreview(null); setError(''); setNotice('') }} /></label>
        <button className="btn" onClick={inspect} disabled={!valid || busy}>Preview migration</button>
      </div>
      {visiblePreview && <div className="mt-4">
        <h3 ref={resultRef} tabIndex={-1} className="font-medium">Migration preview: v{visiblePreview.from_version} to v{visiblePreview.to_version}</h3>
        <dl className="mt-2 grid gap-3 sm:grid-cols-3">
          {([['Added', visiblePreview.added], ['Removed', visiblePreview.removed], ['Changed', visiblePreview.changed]] as const).map(([label, items]) => <div key={label}><dt className="label">{label}</dt><dd className="break-words">{items.join(', ') || 'None'}</dd></div>)}
        </dl>
        <h4 className="mt-3 font-medium">Current step statuses</h4>
        <ul className="mt-1 text-sm">{Object.entries(visiblePreview.statuses).map(([key, status]) => <li key={key} className="break-words">{key}: {status}</li>)}</ul>
        <button className="btn btn-primary mt-4" disabled={!ready || busy} onClick={() => setOpen(true)}>Apply migration</button>
      </div>}
      {error && <p ref={errorRef} tabIndex={-1} role="alert" className="mt-3 break-words text-sm">{error}</p>}
      {notice && <p ref={noticeRef} tabIndex={-1} role="status" className="mt-3 text-sm">{notice}</p>}
      <Confirm open={open} onOpenChange={setOpen} title="Apply workflow migration?" description={`Move this request from version ${current} to ${version}. Existing execution safeguards still apply.`} confirmLabel="Apply migration" busy={busy} confirmDisabled={!ready} onConfirm={apply} />
    </>}
  </section>
}

function RequestChecklist({ request, canApprove, reload }: { request: OnboardingRequest; canApprove: boolean; reload: () => void }) {
  const [target, setTarget] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const errorRef = useRef<HTMLParagraphElement>(null)
  const noticeRef = useRef<HTMLParagraphElement>(null)
  const selected = request.checklist.find(step => step.id === target)
  const eligible = canApprove && selected?.requires_approval === true && selected.status === 'pending'
  useEffect(() => { if (target !== null && !eligible && !busy) setTarget(null) }, [target, eligible, busy])
  useEffect(() => { if (error && target === null) errorRef.current?.focus() }, [error, target])
  useEffect(() => { if (notice && target === null) noticeRef.current?.focus() }, [notice, target])
  async function approve() {
    if (!eligible || !selected || busy) return
    setBusy(true); setError(''); setNotice('')
    try {
      const result = await api<OnboardingRequest>('POST', `/onboarding-requests/${request.id}/items/${selected.id}/approve`)
      if (result.ok && result.data?.id === request.id && result.data.checklist.some(step => step.id === selected.id && step.status === 'approved')) {
        setNotice('Checklist approval recorded.')
      } else {
        setError(result.error || 'Approval outcome could not be confirmed. Review the refreshed checklist before retrying.')
      }
      setTarget(null); reload()
    } finally { setBusy(false) }
  }
  return <section className="mt-5" aria-label="Request checklist" aria-busy={busy}>
    <h2 className="mb-3 font-semibold">Request checklist</h2>
    <p className="muted mb-3 text-sm">Review dependencies and recorded outputs before starting a run. Once a run exists, use its approval and recovery controls.</p>
    <RecordTable<ChecklistItem> rows={request.checklist} columns={[
      {key:'step',header:'Step',render: step => <div><div className="font-medium">{step.step}</div><div className="muted text-xs">{step.step_key}</div></div>},
      {key:'queue',header:'Queue'},
      {key:'depends_on',header:'Prerequisites',render: step => <div className="break-words">{step.depends_on.length ? `${step.join_mode ?? 'all'}: ${step.depends_on.join(', ')}` : 'None'}{!!step.when?.length && <div className="muted text-xs">Conditions: {step.when.join(', ')}</div>}</div>},
      {key:'requires_approval',header:'Approval',render: step => step.requires_approval ? 'Required' : 'Not required'},
      {key:'status',header:'Status',render: step => <StatusBadge status={step.status}/>},
      {key:'sla',header:'SLA',render: step => step.overdue ? <StatusBadge status="overdue"/> : fmtDate(step.sla_due_at)},
      {key:'output',header:'Output',mobileStack:true,render: step => step.output ? <details><summary>Step output</summary><JsonView label="Output" value={step.output}/></details> : '—'},
      {key:'actions',header:'Actions',render: step => canApprove && step.requires_approval && step.status === 'pending' ? <button className="btn" disabled={busy} onClick={() => { setError(''); setNotice(''); setTarget(step.id) }}>Approve {step.step}</button> : '—'},
    ]}/>
    {error && <p ref={errorRef} tabIndex={-1} role="alert" className="mt-3 break-words text-sm">{error}</p>}
    {notice && <p ref={noticeRef} tabIndex={-1} role="status" className="mt-3 text-sm">{notice}</p>}
    <Confirm open={target !== null && (eligible || busy)} onOpenChange={open => !open && setTarget(null)} title="Approve checklist step?" description={selected?.step} confirmLabel="Record approval" busy={busy} onConfirm={approve}/>
  </section>
}
function RequestAttempts({ id }: { id: number }) {
  const attempts = usePoll<ActionExecution[]>(`/onboarding-requests/${id}/action-executions`)
  return <section className="mt-5" aria-label="Request action attempts">
    <h2 className="mb-3 font-semibold">Action attempts</h2>
    <DataState loading={attempts.loading} error={attempts.error} status={attempts.status} onRetry={attempts.reload}>
      <RecordTable<ActionExecution> rows={attempts.data ?? []} empty="No action attempts recorded." columns={[
        {key:'action',header:'Action'}, {key:'checklist_item_id',header:'Checklist item'}, {key:'attempt',header:'Attempt'},
        {key:'status',header:'Status',render: row => <StatusBadge status={row.status}/>}, {key:'adapter',header:'Adapter'},
        {key:'started_at',header:'Started',render: row => fmtDate(row.started_at)}, {key:'completed_at',header:'Completed',render: row => fmtDate(row.completed_at)},
        {key:'error_category',header:'Error category'}, {key:'correlation_id',header:'Correlation ID'},
        {key:'detail',header:'Detail',mobileStack:true,render: row => <details><summary>Attempt detail</summary><JsonView label="Recorded attempt" value={{ error:row.error_detail, external_reference:row.external_reference, actor:row.actor_subject, duration_ms:row.duration_ms }}/></details>},
      ]}/>
    </DataState>
  </section>
}

export default function RequestDetail() {
  const { id } = useParams()
  const { configured, role, email } = useSession()
  const canOperate = configured && (role === 'admin' || role === 'operator')
  const request = usePoll<OnboardingRequest>(`/onboarding-requests/${id}`)
  const run = usePoll<WorkflowRun>(`/onboarding-requests/${id}/run`)
  const [open, setOpen] = useState(false); const [busy, setBusy] = useState(false)
  const noRun = run.status === 404
  useEffect(() => { setOpen(false) }, [id, canOperate, email])
  async function start() {
    if (!canOperate || busy || !noRun || String(request.data?.id) !== id) return
    setBusy(true); const r = await mutate('POST', `/onboarding-requests/${id}/run`, {}, 'Workflow run started.'); setBusy(false)
    if (r.ok) { setOpen(false); run.reload() }
  }
  return <>
    <BackLink to="/requests">Requests</BackLink>
    <PageHeader title={request.data?.employee_name || `Request #${id}`} description={`${request.data?.request_type || 'workflow'} · ${request.data?.department || ''}`} actions={<StatusBadge status={request.data?.status} />} />
    <DataState loading={request.loading} error={request.error} status={request.status} onRetry={request.reload}>
      <div className="grid gap-5 lg:grid-cols-3">
        <section className="card p-4 lg:col-span-2"><h2 className="mb-3 font-semibold">Request</h2><dl className="grid gap-3 sm:grid-cols-2">
          {[['Employee', request.data?.employee_name], ['Email', request.data?.employee_email], ['Department', request.data?.department], ['Type', request.data?.request_type], ['Effective date', request.data?.start_date]].map(([k, v]) => <div key={String(k)}><dt className="label">{k}</dt><dd>{v || '—'}</dd></div>)}
        </dl></section>
        <section className="card p-4"><h2 className="mb-3 font-semibold">Workflow run</h2>
          {noRun ? <><p className="muted mb-3">No run has been started for this request.</p>{canOperate && String(request.data?.id) === id && <button className="btn btn-primary" onClick={() => setOpen(true)}><Play size={14} /> Start run</button>}</> :
            <DataState loading={run.loading} error={run.error} status={run.status} onRetry={run.reload}>
              {run.data && <><div className="mb-2 flex items-center justify-between"><Link className="font-medium underline" to={`/runs/${run.data.id}`}>Run #{run.data.id}</Link><StatusBadge status={run.data.status} /></div><ProgressBar value={progressOf(run.data)} /><div className="muted mt-2 text-sm">{Math.round(progressOf(run.data))}% complete</div><Link className="btn mt-3" to={`/runs/${run.data.id}`}>Open run</Link></>}
            </DataState>}
        </section>
      </div>
      {request.data && String(request.data.id) === id && !request.error && <><RequestChecklist key={`${id}:${role}:${email}`} request={request.data} canApprove={canOperate && noRun && !run.loading} reload={() => {request.reload();run.reload()}}/><RequestAttempts key={`${id}:${email}`} id={request.data.id}/></>}
      {request.data && String(request.data.id) === id && !request.error && <MigrationPanel key={`${request.data.id}:${configured}:${role}:${email}`} request={request.data} reload={request.reload} />}
    </DataState>
    <Confirm open={open && canOperate && noRun && String(request.data?.id) === id} onOpenChange={setOpen} title="Start workflow run?" description="The DAG scheduler will run ready steps and stop at approval gates." confirmLabel="Start run" busy={busy} onConfirm={start} />
  </>
}
