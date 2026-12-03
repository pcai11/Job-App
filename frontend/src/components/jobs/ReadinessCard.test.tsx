import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { ApplicationInspection, ReadinessReport } from '@/api/types'
import { ReadinessCard } from '@/components/jobs/ReadinessCard'

const COUNTS = { verified: 0, missing: 0, mismatch: 0, skipped: 0, unsupported: 0, needs_review: 0, invalid: 0 }

function report(overrides: Partial<ReadinessReport> = {}): ReadinessReport {
  return {
    job_id: 1,
    status: 'ready_for_review',
    reason: null,
    message: 'Ready for your review. Every field this app could check looks right.',
    reinspection_required: false,
    validated_at: '2026-11-20T12:00:00Z',
    step_index: 1,
    step_label: 'Your details',
    counts: { ...COUNTS, verified: 2 },
    fields: [
      { field_key: 'a', label: 'First Name', field_type: 'text', required: true, status: 'verified', explanation: 'The page shows the approved answer.' },
      { field_key: 'b', label: 'Resume/CV', field_type: 'file', required: true, status: 'verified', explanation: 'The page holds your resume in this field.' },
    ],
    page_errors: 0,
    required_unverified: 0,
    notes: ['Only the step that is on screen now was checked.'],
    read_only: true,
    submitted: false,
    submission_supported: false,
    manual_review_required: true,
    ...overrides,
  }
}

function inspection(): ApplicationInspection {
  return {
    read_only: true,
    url: 'https://boards.greenhouse.io/example/jobs/1',
    page_url: 'https://boards.greenhouse.io/example/jobs/1',
    ats: 'greenhouse',
    opened_new_tab: false,
    form_found: true,
    fields: [],
    notes: [],
    inspected_at: '2026-11-20T12:00:00Z',
  }
}

let next: { status?: number; json: unknown }
let requests: string[]

beforeEach(() => {
  next = { json: report() }
  requests = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      requests.push(`${init?.method ?? 'GET'} ${String(input)}`)
      return new Response(JSON.stringify(next.json), {
        status: next.status ?? 200,
        headers: { 'Content-Type': 'application/json' },
      })
    }),
  )
})

afterEach(() => vi.unstubAllGlobals())

function renderCard(props: Partial<Parameters<typeof ReadinessCard>[0]> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const onInspect = vi.fn()
  const ui = (insp?: ApplicationInspection) => (
    <QueryClientProvider client={client}>
      <ReadinessCard jobId={1} enabled inspection={insp} inspecting={false} onInspect={onInspect} {...props} />
    </QueryClientProvider>
  )
  const view = render(ui())
  return { user: userEvent.setup(), onInspect, rerenderWith: (insp: ApplicationInspection) => view.rerender(ui(insp)) }
}

const run = () => screen.findByRole('button', { name: /run validation/i })

describe('ReadinessCard', () => {
  it('shows nothing and sends nothing until the user runs the validation', async () => {
    renderCard()
    expect(await run()).toBeEnabled()
    expect(screen.queryByTestId('readiness-result')).not.toBeInTheDocument()
    expect(requests).toEqual([])
  })

  it('is not shown when the job has no application to open', () => {
    renderCard({ enabled: false })
    expect(screen.queryByTestId('readiness-card')).not.toBeInTheDocument()
  })

  it('says "Ready for your review" when everything passes, never that it is ready to submit', async () => {
    const { user } = renderCard()
    await user.click(await run())

    expect(await screen.findByTestId('readiness-headline')).toHaveTextContent('Ready for your review')
    expect(requests).toEqual(['POST /api/jobs/1/validate-application'])
    const counts = within(screen.getByTestId('readiness-counts'))
    expect(counts.getByText('Verified: 2')).toBeInTheDocument()
    expect(counts.getByText('Missing: 0')).toBeInTheDocument()
    expect(screen.getByTestId('readiness-notice')).toHaveTextContent(/submit it yourself/i)
    expect(document.body.textContent).not.toMatch(/ready to submit|automatically ready/i)
    expect(screen.getByRole('button', { name: /run validation again/i })).toBeEnabled()
  })

  it('lists problems first with their explanations, and shows the counts by status', async () => {
    next = {
      json: report({
        status: 'needs_attention',
        message: 'Needs attention: 1 field(s) are missing, different from the approved answer, or invalid.',
        counts: { ...COUNTS, verified: 1, missing: 1, needs_review: 1 },
        page_errors: 1,
        fields: [
          { field_key: 'a', label: 'First Name', field_type: 'text', required: true, status: 'verified', explanation: 'The page shows the approved answer.' },
          { field_key: 'c', label: 'Phone', field_type: 'phone', required: false, status: 'needs_review', explanation: 'Check it yourself.' },
          { field_key: 'b', label: 'Country', field_type: 'select', required: true, status: 'missing', explanation: 'This required dropdown is still on its placeholder choice.' },
        ],
      }),
    }
    const { user } = renderCard()
    await user.click(await run())

    expect(await screen.findByTestId('readiness-headline')).toHaveTextContent('Needs attention')
    const rows = screen.getAllByTestId('readiness-field')
    expect(rows.map((row) => within(row).getByText(/First Name|Phone|Country/).textContent)).toEqual(['Country', 'Phone', 'First Name'])
    expect(within(rows[0]).getByText('Missing')).toBeInTheDocument()
    expect(within(rows[0]).getByText(/placeholder choice/)).toBeInTheDocument()
    expect(screen.getByTestId('readiness-page-errors')).toHaveTextContent('1 error message')
  })

  it('asks for a new inspection when the page cannot be checked, and offers to inspect', async () => {
    next = {
      json: report({
        status: 'cannot_validate',
        reason: 'stale',
        message: 'The inspection is more than 30 minutes old. Inspect the application again.',
        reinspection_required: true,
        validated_at: null,
        counts: COUNTS,
        fields: [],
        notes: [],
      }),
    }
    const { user, onInspect } = renderCard()
    await user.click(await run())

    expect(await screen.findByTestId('readiness-headline')).toHaveTextContent('Cannot validate')
    const alert = screen.getByTestId('readiness-reinspect')
    expect(screen.queryByTestId('readiness-counts')).not.toBeInTheDocument()
    await user.click(within(alert).getByRole('button', { name: /inspect current step/i }))
    expect(onInspect).toHaveBeenCalledTimes(1)
  })

  it('clears an earlier result when the page is inspected again, so it is never read as current', async () => {
    const { user, rerenderWith } = renderCard()
    await user.click(await run())
    expect(await screen.findByTestId('readiness-result')).toBeInTheDocument()

    rerenderWith(inspection())

    expect(await screen.findByRole('button', { name: /^run validation$/i })).toBeInTheDocument()
    expect(screen.queryByTestId('readiness-result')).not.toBeInTheDocument()
  })

  it('shows a failed request as an error, not as a result', async () => {
    next = { status: 404, json: { detail: 'Job not found.' } }
    const { user } = renderCard()
    await user.click(await run())

    expect(await screen.findByText('The check could not be run')).toBeInTheDocument()
    expect(screen.queryByTestId('readiness-result')).not.toBeInTheDocument()
  })
})
