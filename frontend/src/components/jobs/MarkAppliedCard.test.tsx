import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useJob } from '@/api/queries'
import type { JobDetail, JobSummary } from '@/api/types'
import { JobsTable } from '@/components/jobs/JobsTable'
import { CONFIRMATION_STATEMENT, MarkAppliedCard } from '@/components/jobs/MarkAppliedCard'
import { hasApplied } from '@/lib/jobs'

function job(over: Partial<JobDetail> = {}): JobDetail {
  return {
    id: 1,
    company: 'Example Co',
    title: 'Senior Engineer',
    url: 'https://boards.greenhouse.io/example/jobs/1',
    description: 'Python role.',
    status: 'READY_TO_APPLY',
    application_date: null,
    created_at: '2026-11-01T10:00:00Z',
    updated_at: '2026-11-01T10:00:00Z',
    latest_match: null,
    ...over,
  } as JobDetail
}

let server: JobDetail
let requests: { method: string; url: string; body: unknown }[]
let markReply: { status: number; json: unknown } | null

beforeEach(() => {
  server = job()
  requests = []
  markReply = null
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = init?.method ?? 'GET'
      requests.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : undefined })
      let reply = { status: 404, json: { detail: `unexpected ${method} ${url}` } as unknown }
      if (url.endsWith('/jobs/1') && method === 'GET') reply = { status: 200, json: server }
      if (url.endsWith('/jobs/1/mark-applied') && method === 'POST') {
        if (markReply) reply = markReply
        else {
          server = { ...server, status: 'APPLIED', application_date: '2026-11-20' }
          reply = { status: 200, json: server }
        }
      }
      return new Response(JSON.stringify(reply.json), { status: reply.status, headers: { 'Content-Type': 'application/json' } })
    }),
  )
})

afterEach(() => vi.unstubAllGlobals())

/** The card as the page uses it: the job comes from the server, the dialog is opened by the page. */
function Harness() {
  const query = useJob(1)
  const [open, setOpen] = useState(false)
  if (!query.data) return null
  return <MarkAppliedCard jobId={1} job={query.data} open={open} onOpenChange={setOpen} />
}

function renderCard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <Harness />
    </QueryClientProvider>,
  )
  return userEvent.setup()
}

const posts = () => requests.filter((r) => r.method === 'POST')

describe('MarkAppliedCard confirmation', () => {
  it('offers Mark as Applied, sends nothing until the user confirms, and shows no applied state yet', async () => {
    renderCard()
    expect(await screen.findByRole('button', { name: 'Mark as Applied' })).toBeEnabled()
    expect(screen.queryByTestId('mark-applied-badge')).not.toBeInTheDocument()
    expect(screen.getByText(/does not count\s+as submitting/i)).toBeInTheDocument()
    expect(posts()).toEqual([])
  })

  it('needs the explicit statement to be ticked, and cancelling changes nothing', async () => {
    const user = renderCard()
    await user.click(await screen.findByRole('button', { name: 'Mark as Applied' }))

    const dialog = await screen.findByRole('alertdialog')
    expect(within(dialog).getByText(CONFIRMATION_STATEMENT)).toBeInTheDocument()
    const confirm = within(dialog).getByRole('button', { name: 'Mark as Applied' })
    expect(confirm).toBeDisabled()
    await user.click(confirm)
    expect(posts()).toEqual([])

    await user.click(within(dialog).getByRole('button', { name: /cancel/i }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    expect(posts()).toEqual([])
    expect(screen.queryByTestId('mark-applied-badge')).not.toBeInTheDocument()
    expect(server.status).toBe('READY_TO_APPLY')
  })

  it('records the application after confirmation and then shows Applied with the date, not the action', async () => {
    const user = renderCard()
    await user.click(await screen.findByRole('button', { name: 'Mark as Applied' }))
    const dialog = await screen.findByRole('alertdialog')
    await user.click(within(dialog).getByRole('checkbox', { name: CONFIRMATION_STATEMENT }))
    await user.click(within(dialog).getByRole('button', { name: 'Mark as Applied' }))

    expect(await screen.findByTestId('mark-applied-badge')).toHaveTextContent('Applied')
    expect(posts()).toEqual([{ method: 'POST', url: '/api/jobs/1/mark-applied', body: { confirm: true } }])
    expect(screen.getByTestId('mark-applied-status')).toHaveTextContent(/Applied on .*2026/)
    expect(screen.getByRole('button', { name: 'Already marked as applied' })).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'Mark as Applied' })).not.toBeInTheDocument()
    expect(requests.some((r) => /application|browser|inspect|upload/.test(r.url))).toBe(false) // no browser involved
  })

  it('shows a refusal from the server in the dialog and does not show the job as applied', async () => {
    markReply = { status: 409, json: { detail: 'This job is already marked as applied on 2025-01-02. Nothing was changed.' } }
    const user = renderCard()
    await user.click(await screen.findByRole('button', { name: 'Mark as Applied' }))
    const dialog = await screen.findByRole('alertdialog')
    await user.click(within(dialog).getByRole('checkbox'))
    await user.click(within(dialog).getByRole('button', { name: 'Mark as Applied' }))

    expect(await within(dialog).findByText(/already marked as applied on 2025-01-02/)).toBeInTheDocument()
    expect(screen.queryByTestId('mark-applied-badge')).not.toBeInTheDocument()
  })
})

describe('MarkAppliedCard when already applied', () => {
  it.each(['APPLIED', 'INTERVIEW'] as const)('shows the existing date and offers no way to record it again (%s)', async (status) => {
    server = job({ status, application_date: '2025-03-01' })
    renderCard()

    expect(await screen.findByTestId('mark-applied-badge')).toBeInTheDocument()
    expect(screen.getByTestId('mark-applied-status')).toHaveTextContent(/Applied on .*2025/)
    expect(screen.getByTestId('mark-applied-status')).toHaveTextContent(/cannot be recorded again/)
    expect(screen.getByRole('button', { name: 'Already marked as applied' })).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'Mark as Applied' })).not.toBeInTheDocument()
    expect(posts()).toEqual([])
  })

  it('does not claim the employer received or accepted the application', async () => {
    server = job({ status: 'APPLIED', application_date: '2025-03-01' })
    renderCard()
    await screen.findByTestId('mark-applied-badge')

    const text = screen.getByTestId('mark-applied-card').textContent ?? ''
    expect(text).toMatch(/cannot see whether the employer received or accepted/i)
    expect(text).not.toMatch(/successfully submitted|submitted successfully|employer has received/i)
  })
})

describe('applied status elsewhere', () => {
  it('hasApplied matches the server rule: applied or later, or any application date', () => {
    expect(hasApplied({ status: 'APPLIED' })).toBe(true)
    expect(hasApplied({ status: 'OFFER' })).toBe(true)
    expect(hasApplied({ status: 'WITHDRAWN', application_date: '2025-01-01' })).toBe(true)
    expect(hasApplied({ status: 'READY_TO_APPLY', application_date: null })).toBe(false)
    expect(hasApplied({ status: 'REJECTED' })).toBe(false)
  })

  it('the Jobs page table shows an applied job as Applied with the existing status display', () => {
    const summary = { ...job({ status: 'APPLIED', application_date: '2026-11-20' }), latest_score: null, latest_recommendation: null } as unknown as JobSummary
    render(
      <MemoryRouter>
        <JobsTable jobs={[summary]} sort={{ key: 'created', direction: 'desc' }} onSortChange={() => undefined} onEdit={() => undefined} onDelete={() => undefined} />
      </MemoryRouter>,
    )

    expect(screen.getAllByText('Applied').length).toBeGreaterThan(0)
  })
})
