import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { FieldValidation, ReadinessReport, UploadPlan, WorkflowStatus } from '@/api/types'
import { FinalReviewCard } from '@/components/jobs/FinalReviewCard'
import { step, workflow } from '@/test/workflowFixtures'

const NOW = new Date('2026-11-20T12:05:00Z')
const CHECKED_AT = '2026-11-20T12:03:00Z'
const COUNTS = { verified: 0, missing: 0, mismatch: 0, skipped: 0, unsupported: 0, needs_review: 0, invalid: 0 }

function field(label: string, status: FieldValidation['status'], over: Partial<FieldValidation> = {}): FieldValidation {
  return {
    field_key: `${label}|${status}`,
    label,
    field_type: 'text',
    required: true,
    status,
    explanation: `${label}: ${status} explanation.`,
    ...over,
  }
}

function report(fields: FieldValidation[], over: Partial<ReadinessReport> = {}): ReadinessReport {
  const counts = { ...COUNTS }
  for (const f of fields) counts[f.status] += 1
  const attention = fields.some((f) => ['missing', 'mismatch', 'invalid'].includes(f.status))
  return {
    job_id: 1,
    status: attention ? 'needs_attention' : 'ready_for_review',
    reason: null,
    message: attention ? 'Needs attention: fix them in the browser.' : 'Ready for your review. Every field this app could check looks right.',
    reinspection_required: false,
    validated_at: CHECKED_AT,
    step_index: 1,
    step_label: 'Your details',
    counts,
    fields,
    page_errors: 0,
    required_unverified: fields.filter((f) => f.required && f.status !== 'verified').length,
    notes: [],
    read_only: true,
    submitted: false,
    submission_supported: false,
    manual_review_required: true,
    ...over,
  }
}

const PLAN: UploadPlan = {
  resume: { name: 'Alex Rivera Resume.pdf', size: 69899, mime_type: 'application/pdf', sha256: 'a'.repeat(64) },
  resume_problem: null,
  max_resume_bytes: 10 * 1024 * 1024,
  allowed_extensions: ['.pdf'],
  fields: [],
  submitted: false,
}

let next: ReadinessReport
let flow: WorkflowStatus
let requests: string[]

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
  next = report([field('First Name', 'verified')])
  flow = workflow()
  requests = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = init?.method ?? 'GET'
      requests.push(`${method} ${url}`)
      let json: unknown = { detail: `unexpected ${method} ${url}` }
      let status = 404
      if (url.endsWith('/application-workflow') && method === 'GET') [json, status] = [flow, 200]
      else if (url.endsWith('/upload-plan') && method === 'GET') [json, status] = [PLAN, 200]
      else if (url.endsWith('/validate-application') && method === 'POST') [json, status] = [next, 200]
      return new Response(JSON.stringify(json), { status, headers: { 'Content-Type': 'application/json' } })
    }),
  )
})

afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

function renderCard(props: Partial<Parameters<typeof FinalReviewCard>[0]> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const handlers = { onInspect: vi.fn(), onOpen: vi.fn() }
  const view = render(
    <QueryClientProvider client={client}>
      <FinalReviewCard
        jobId={1}
        company="Example Co"
        title="Senior Engineer"
        url="https://boards.greenhouse.io/example/jobs/1"
        enabled
        inspecting={false}
        opening={false}
        {...handlers}
        {...props}
      />
    </QueryClientProvider>,
  )
  return { user: userEvent.setup({ advanceTimers: () => undefined }), client, view, ...handlers }
}

const run = () => screen.findByRole('button', { name: /^run validation( again)?$/i })
const headline = () => screen.getByTestId('final-review-headline')

async function validated(fields: FieldValidation[], over: Partial<ReadinessReport> = {}) {
  next = report(fields, over)
  const view = renderCard()
  await view.user.click(await run())
  await waitFor(() => expect(headline()).not.toHaveTextContent('Not validated yet'))
  return view
}

describe('FinalReviewCard header and missing validation', () => {
  it('names the application and says plainly that nothing has been validated yet', async () => {
    renderCard()
    await run()

    const header = screen.getByTestId('final-review-header')
    expect(within(header).getByText('Example Co')).toBeInTheDocument()
    expect(within(header).getByText('Senior Engineer')).toBeInTheDocument()
    expect(within(header).getByRole('link', { name: /boards\.greenhouse\.io/ })).toHaveAttribute('href', 'https://boards.greenhouse.io/example/jobs/1')
    await waitFor(() => expect(screen.getByTestId('final-review-step')).toHaveTextContent('Step 1: Your details'))
    expect(screen.getByTestId('final-review-validated')).toHaveTextContent('Never')
    expect(headline()).toHaveTextContent('Not validated yet')
    expect(screen.getByTestId('final-review-freshness')).toHaveTextContent(/Nothing is shown as verified/)
    expect(screen.queryByTestId('final-review-summary')).not.toBeInTheDocument()
  })

  it('opens the application only when asked, through the existing open action, and does nothing else', async () => {
    const { user, onOpen } = renderCard()
    await run()
    expect(onOpen).not.toHaveBeenCalled()

    await user.click(screen.getByRole('button', { name: /open application for final review/i }))

    expect(onOpen).toHaveBeenCalledTimes(1)
    expect(requests.every((r) => r.startsWith('GET'))).toBe(true) // no request of its own: opening is the page's action
  })

  it('has no way to submit: no submit control and no wording that says it was submitted or is ready to submit', async () => {
    await validated([field('First Name', 'verified')])

    const text = document.body.textContent ?? ''
    expect(screen.queryByRole('button', { name: /submit|apply now|send application/i })).not.toBeInTheDocument()
    expect(text).not.toMatch(/ready to submit|automatically ready|successfully submitted|application complete/i)
    expect(screen.getByTestId('final-review-submitted')).toHaveTextContent('Application submitted: No')
  })
})

describe('FinalReviewCard readiness', () => {
  it('says "Ready for your review" only for a current ready check, and shows the counts without a percentage', async () => {
    await validated([field('First Name', 'verified'), field('Nickname', 'skipped', { required: false })])

    expect(headline()).toHaveTextContent('Ready for your review')
    expect(screen.getByTestId('final-review-validated')).not.toHaveTextContent('Never')
    const summary = within(screen.getByTestId('final-review-summary'))
    for (const label of ['Verified: 1', 'Missing: 0', 'Mismatch: 0', 'Invalid: 0', 'Unsupported: 0', 'Skipped: 1', 'Needs review: 0']) {
      expect(summary.getByText(label)).toBeInTheDocument()
    }
    expect(document.body.textContent).not.toMatch(/\d+\s*%/)
  })

  it('never shows needs_attention as ready, and shows each status with what to do', async () => {
    const { user } = await validated([
      field('Email', 'verified'),
      field('Country', 'missing'),
      field('Phone', 'mismatch'),
      field('ZIP', 'invalid'),
      field('Website', 'needs_review', { required: false }),
      field('School', 'unsupported'),
      field('Nickname', 'skipped', { required: false }),
    ])

    expect(headline()).toHaveTextContent('Needs attention')
    expect(headline()).not.toHaveTextContent('Ready for your review')
    await user.click(screen.getByRole('button', { name: /other fields/i })) // the all-skipped section starts collapsed
    const rows = screen.getAllByTestId('final-review-field')
    const byLabel = (label: string) => rows.find((row) => within(row).queryByText(label))!
    expect(within(byLabel('Country')).getByText('Missing')).toBeInTheDocument()
    expect(within(byLabel('Phone')).getByText('Mismatch')).toBeInTheDocument()
    expect(within(byLabel('ZIP')).getByText('Invalid')).toBeInTheDocument()
    expect(within(byLabel('Website')).getByText('Needs review')).toBeInTheDocument()
    expect(within(byLabel('School')).getByText('Unsupported')).toBeInTheDocument()
    expect(within(byLabel('Country')).getByTestId('final-review-action')).toHaveTextContent('Action needed: Fix this in the browser window.')
    expect(within(byLabel('Website')).getByTestId('final-review-action')).toHaveTextContent('Action needed: Check this yourself')
    expect(within(byLabel('Nickname')).getByTestId('final-review-action')).toHaveTextContent('Nothing to do.')
  })

  it('keeps unsupported required fields visible as manual-review items and says they are not verified', async () => {
    await validated([field('School', 'unsupported'), field('Hobby', 'unsupported', { required: false }), field('Email', 'verified')])

    const manual = within(screen.getByTestId('final-review-manual'))
    const rows = manual.getAllByTestId('final-review-field')
    expect(rows.map((row) => within(row).getByText(/^(School|Hobby)$/).textContent)).toEqual(['School', 'Hobby']) // required first
    expect(manual.getByText(/Required, and this app cannot read it: check it yourself\./)).toBeInTheDocument()
    expect(screen.getByTestId('final-review-required-unverified')).toHaveTextContent('1 required field is not verified')
    expect(headline()).toHaveTextContent('Needs attention') // an unreadable required field is never shown as ready
    expect(headline()).not.toHaveTextContent('Ready for your review')
  })
})

describe('FinalReviewCard sections', () => {
  it('puts problems first, groups fields, and lets a verified section be collapsed and reopened', async () => {
    const { user } = await validated([
      field('First Name', 'verified'),
      field('Email', 'verified'),
      field('School', 'missing'),
      field('Why do you want this job?', 'verified', { field_type: 'textarea' }),
    ])

    const sections = screen.getByTestId('final-review-sections')
    const order = Array.from(sections.querySelectorAll('[data-testid^="final-review-section-"]')).map((s) => s.getAttribute('data-testid'))
    expect(order).toEqual(['final-review-section-education', 'final-review-section-personal', 'final-review-section-contact', 'final-review-section-questions'])
    expect(within(screen.getByTestId('final-review-section-education')).getByText('School')).toBeInTheDocument() // has a problem: open
    const personal = screen.getByTestId('final-review-section-personal')
    expect(within(personal).queryByText('First Name')).not.toBeInTheDocument() // all verified: collapsed
    expect(within(personal).getByText('Nothing to do')).toBeInTheDocument()

    await user.click(within(personal).getByRole('button', { name: /personal information/i }))
    expect(within(personal).getByText('First Name')).toBeInTheDocument()
    await user.click(within(personal).getByRole('button', { name: /personal information/i }))
    expect(within(personal).queryByText('First Name')).not.toBeInTheDocument()
  })

  it('reports the resume, its uncertainty and unsupported documents without a path or a claim of submission', async () => {
    await validated([
      field('Resume/CV', 'verified', { field_type: 'file', explanation: 'The page holds your resume in this field (its name and size match).' }),
      field('Cover Letter', 'needs_review', { field_type: 'file', required: false, explanation: 'A file is attached. Check it yourself.' }),
      field('Portfolio', 'unsupported', { field_type: 'file', required: true, explanation: 'The file input is hidden.' }),
    ])

    const docs = within(screen.getByTestId('final-review-documents'))
    expect(await docs.findByTestId('final-review-resume-name')).toHaveTextContent('Alex Rivera Resume.pdf')
    const items = docs.getAllByTestId('final-review-document')
    expect(items[0]).toHaveTextContent('Resume/CV')
    expect(items[0]).toHaveTextContent(/appears to be attached.*nothing has been submitted/i)
    expect(items[1]).toHaveTextContent('Needs review')
    expect(items[2]).toHaveTextContent(/cannot check this upload/i)
    expect(screen.getByTestId('final-review-documents').textContent).not.toMatch(/[A-Z]:\\|\\\\|\/Users\//)
  })

  it('says when an application has no file fields and when the resume is not attached', async () => {
    await validated([field('First Name', 'verified')])
    expect(screen.getByTestId('final-review-documents')).toHaveTextContent('No file upload fields were found')
    expect(requests.some((r) => r.endsWith('/upload-plan'))).toBe(false)
  })
})

describe('FinalReviewCard stale validation', () => {
  it('treats a check older than 30 minutes as out of date and shows nothing from it as verified', async () => {
    const { user } = await validated([field('First Name', 'verified')])
    expect(headline()).toHaveTextContent('Ready for your review')

    vi.setSystemTime(new Date(NOW.getTime() + 31 * 60_000))
    await user.click(screen.getAllByRole('checkbox')[0]) // any re-render at the later time
    await waitFor(() => expect(headline()).toHaveTextContent('Check out of date'))
    expect(screen.queryByTestId('final-review-summary')).not.toBeInTheDocument()
    expect(screen.queryByTestId('final-review-sections')).not.toBeInTheDocument()
    expect(screen.getByTestId('final-review-validated')).toHaveTextContent('(out of date)')
  })

  it.each([
    ['the page was inspected after the check', () => workflow({ inspected_at: '2026-11-20T12:04:00Z' }), /inspected again after the last check/],
    ['the application moved to another step', () => workflow({ current_step: step({ index: 2, label: 'Questions' }) }), /different step/],
    ['the page needs inspecting', () => workflow({ status: 'inspect_needed', current_inspected: false }), /needs to be inspected again/],
  ])('is stale when %s', async (_name, makeFlow, reason) => {
    flow = makeFlow()
    await validated([field('First Name', 'verified')])

    await waitFor(() => expect(headline()).toHaveTextContent('Check out of date'))
    expect(screen.getByTestId('final-review-freshness')).toHaveTextContent(reason)
    expect(screen.queryByTestId('final-review-summary')).not.toBeInTheDocument()
  })

  it('treats a check that could not run as out of date and offers to inspect', async () => {
    const { user, onInspect } = await validated([], {
      status: 'cannot_validate',
      reason: 'stale',
      message: 'The inspection is more than 30 minutes old.',
      reinspection_required: true,
      validated_at: null,
    })

    expect(headline()).toHaveTextContent('Check out of date')
    await user.click(within(screen.getByTestId('final-review-freshness')).getByRole('button', { name: /inspect current step/i }))
    expect(onInspect).toHaveBeenCalledTimes(1)
  })

  it('is cleared when the readiness check is cleared (the page was inspected again) and can be rerun', async () => {
    const { user, client } = await validated([field('First Name', 'missing')])
    expect(headline()).toHaveTextContent('Needs attention')

    client.setQueryData(['jobs', 'readiness', 1], null)
    await waitFor(() => expect(headline()).toHaveTextContent('Not validated yet'))

    next = report([field('First Name', 'verified')])
    await user.click(await run())
    await waitFor(() => expect(headline()).toHaveTextContent('Ready for your review'))
    expect(requests.filter((r) => r.startsWith('POST') && r.endsWith('/validate-application'))).toHaveLength(2)
  })
})

describe('FinalReviewCard workflow', () => {
  it('distinguishes a detected final review page from a submission', async () => {
    const final = step({ index: 3, label: 'Review', state: 'final_review' })
    flow = workflow({
      status: 'awaiting_review',
      current_step: final,
      steps: [step({ index: 1, state: 'completed' }), step({ index: 2, label: 'Questions', state: 'skipped' }), final],
      final_review: { confidence: 'likely', signals: ['A review heading'] },
    })
    await validated([field('First Name', 'verified')], { step_index: 3 })

    const section = within(screen.getByTestId('final-review-workflow'))
    expect(section.getByText(/1 step completed, 1 skipped/)).toBeInTheDocument()
    expect(screen.getByTestId('final-review-detected')).toHaveTextContent(/final review page was detected\. That is not a submission/)
    expect(section.getByTestId('final-review-submitted')).toHaveTextContent('Application submitted: No')
    expect(section.queryByText(/more steps may follow/i)).not.toBeInTheDocument()
  })

  it('says more steps may follow while no final review page was reached', async () => {
    await validated([field('First Name', 'verified')])

    const section = within(screen.getByTestId('final-review-workflow'))
    expect(section.getByText(/more steps may follow/i)).toBeInTheDocument()
    expect(screen.getByTestId('final-review-detected')).toHaveTextContent('No final review page has been detected yet.')
  })
})

describe('FinalReviewCard manual checklist', () => {
  it('starts empty even when everything passed, is ticked only by the user, and changes nothing', async () => {
    const { user } = await validated([field('First Name', 'verified')])
    const list = within(screen.getByTestId('final-review-checklist'))
    const boxes = list.getAllByRole('checkbox')
    expect(boxes).toHaveLength(6)
    expect(boxes.every((box) => !(box as HTMLInputElement).checked)).toBe(true)
    expect(list.getByText(/your own confirmation/i)).toBeInTheDocument()
    expect(screen.getByTestId('final-review-confirmed')).toHaveTextContent('You have confirmed 0 of 6.')
    const before = requests.length

    await user.click(list.getByRole('checkbox', { name: /personal information is correct/i }))
    await user.click(list.getByRole('checkbox', { name: /declarations have been reviewed/i }))

    expect(screen.getByTestId('final-review-confirmed')).toHaveTextContent('You have confirmed 2 of 6.')
    expect(headline()).toHaveTextContent('Ready for your review') // unchanged: the checklist is not a verification
    expect(requests.length).toBe(before) // nothing was sent anywhere

    await user.click(list.getByRole('button', { name: /clear my ticks/i }))
    expect(screen.getByTestId('final-review-confirmed')).toHaveTextContent('You have confirmed 0 of 6.')
  })
})

describe('FinalReviewCard visibility', () => {
  it('is not shown when the job has no application address', () => {
    renderCard({ enabled: false })
    expect(screen.queryByTestId('final-review-card')).not.toBeInTheDocument()
  })
})
