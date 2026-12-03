import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { BuiltInImport } from '@/components/jobs/BuiltInImport'
import { DiscoveredBadge } from '@/components/jobs/DiscoveredBadge'
import { builtInUrlProblem, sourceLabel } from '@/lib/discovery'
import { isDiscovered, isImported } from '@/lib/jobs'

const URL = 'https://builtin.com/job/software-engineer/1234567'

let calls: { url: string; body: unknown }[]
let checkReply: { status: number; json: unknown }
let importReply: { status: number; json: unknown }

beforeEach(() => {
  calls = []
  checkReply = { status: 200, json: { url: URL, duplicate: null } }
  importReply = { status: 201, json: { id: 42, company: 'Acme Robotics', title: 'Software Engineer', source: 'builtin' } }
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      calls.push({ url, body: init?.body ? JSON.parse(String(init.body)) : undefined })
      const reply = url.endsWith('/import/builtin/check') ? checkReply : importReply
      return new Response(JSON.stringify(reply.json), { status: reply.status, headers: { 'Content-Type': 'application/json' } })
    }),
  )
})
afterEach(() => vi.unstubAllGlobals())

function renderImport() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <BuiltInImport onNavigate={() => undefined} />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return userEvent.setup()
}

async function toDetails(user: ReturnType<typeof userEvent.setup>) {
  await user.type(screen.getByLabelText('Job posting address'), URL)
  await user.click(screen.getByRole('button', { name: 'Check address' }))
  await screen.findByLabelText('Company')
}

describe('builtInUrlProblem', () => {
  it.each([URL, 'https://www.builtin.com/job/x/1', ' https://builtin.com/job/x/1#apply '])('accepts %s', (value) => {
    expect(builtInUrlProblem(value)).toBeNull()
  })

  it.each([
    ['', /Paste/],
    ['not a url', /valid web address/],
    ['http://builtin.com/job/x/1', /https/],
    ['https://example.com/job/x/1', /builtin\.com/],
    ['https://builtin.com.evil.test/job/x/1', /builtin\.com/],
    ['https://user@builtin.com/job/x/1', /builtin\.com/],
    ['https://builtin.com/jobs/boston', /not a job posting/],
    ['https://builtin.com/', /not a job posting/],
  ])('rejects %j', (value, message) => {
    expect(builtInUrlProblem(value)).toMatch(message)
  })
})

describe('source identification', () => {
  it('shows a Built In job as imported by hand, not as an automatic discovery', () => {
    expect(isImported({ source: 'builtin' })).toBe(true)
    expect(isDiscovered({ source: 'builtin' })).toBe(false)
    expect(isDiscovered({ source: 'greenhouse' })).toBe(true)
    expect(isImported({ source: 'lever' })).toBe(false)
    expect(sourceLabel('builtin')).toBe('Built In')
    render(<DiscoveredBadge source="builtin" />)
    expect(screen.getByText(/Imported · Built In/)).toBeInTheDocument()
    expect(screen.queryByText('Discovered')).not.toBeInTheDocument()
  })
})

describe('BuiltInImport', () => {
  it('links to Built In Boston in a new tab and says nothing is fetched', () => {
    renderImport()

    const link = screen.getByRole('link', { name: /Open Built In Boston/ })
    expect(link).toHaveAttribute('href', 'https://builtin.com/jobs/boston')
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', expect.stringContaining('noopener'))
    expect(screen.getByText(/never reads its pages/)).toBeInTheDocument()
  })

  it.each([['https://example.com/job/x/1', /builtin\.com/], ['http://builtin.com/job/x/1', /https/], ['hello', /valid web address/]])(
    'rejects %s without sending anything',
    async (value, message) => {
      const user = renderImport()
      await user.type(screen.getByLabelText('Job posting address'), value)
      await user.click(screen.getByRole('button', { name: 'Check address' }))

      expect(await screen.findByRole('alert')).toHaveTextContent(message)
      expect(calls).toEqual([])
    },
  )

  it('needs the company and title, lets everything else stay blank, and asks for review before saving', async () => {
    const user = renderImport()
    await toDetails(user)
    expect(calls).toEqual([{ url: '/api/import/builtin/check', body: { url: URL } }])

    const review = screen.getByRole('button', { name: 'Review' })
    expect(review).toBeDisabled()
    await user.type(screen.getByLabelText('Company'), 'Acme Robotics')
    expect(review).toBeDisabled()
    await user.type(screen.getByLabelText('Job title'), 'Software Engineer')
    expect(review).toBeEnabled()
    expect(screen.getByText(/Date discovered:/)).toBeInTheDocument()
    await user.click(review)

    const summary = within(screen.getByTestId('builtin-review'))
    expect(summary.getByText('Acme Robotics')).toBeInTheDocument()
    expect(summary.getAllByText('Not entered')).toHaveLength(6) // location, workplace, employment, salary, description, notes
    expect(summary.getByText(URL)).toBeInTheDocument()
    expect(calls).toHaveLength(1) // nothing is saved until the user confirms
  })

  it('saves only what was entered, confirms, and links to the new job', async () => {
    const user = renderImport()
    await toDetails(user)
    await user.type(screen.getByLabelText('Company'), ' Acme Robotics ')
    await user.type(screen.getByLabelText('Job title'), 'Software Engineer')
    await user.type(screen.getByLabelText('Location'), 'Boston, MA')
    await user.selectOptions(screen.getByLabelText('Workplace type'), 'hybrid')
    await user.click(screen.getByRole('button', { name: 'Review' }))
    await user.click(screen.getByRole('button', { name: 'Import job' }))

    expect(await screen.findByTestId('builtin-done')).toHaveTextContent('Job imported')
    expect(calls[1]).toEqual({
      url: '/api/import/builtin',
      body: { url: URL, company: 'Acme Robotics', title: 'Software Engineer', location: 'Boston, MA', workplace_type: 'hybrid', employment_type: null, salary_text: null, description: null, notes: null },
    })
    expect(screen.getByRole('link', { name: /Software Engineer at Acme Robotics/ })).toHaveAttribute('href', '/jobs/42')
    expect(calls.every((call) => call.url.startsWith('/api/'))).toBe(true) // never a request to Built In
  })

  it('shows the existing job for a duplicate and offers no way to import it', async () => {
    checkReply = { status: 200, json: { url: URL, duplicate: { id: 7, company: 'Acme', title: 'My title', status: 'SHORTLISTED' } } }
    const user = renderImport()
    await user.type(screen.getByLabelText('Job posting address'), URL)
    await user.click(screen.getByRole('button', { name: 'Check address' }))

    const duplicate = await screen.findByTestId('builtin-duplicate')
    expect(duplicate).toHaveTextContent('already saved')
    expect(duplicate).toHaveTextContent('status shortlisted')
    expect(within(duplicate).getByRole('link', { name: /My title at Acme/ })).toHaveAttribute('href', '/jobs/7')
    expect(screen.queryByLabelText('Company')).not.toBeInTheDocument()
    expect(calls).toHaveLength(1)
  })

  it('shows a refusal from the server and does not claim success', async () => {
    importReply = { status: 409, json: { detail: 'This Built In job is already saved (job #3). Nothing was changed.' } }
    const user = renderImport()
    await toDetails(user)
    await user.type(screen.getByLabelText('Company'), 'A')
    await user.type(screen.getByLabelText('Job title'), 'B')
    await user.click(screen.getByRole('button', { name: 'Review' }))
    await user.click(screen.getByRole('button', { name: 'Import job' }))

    expect(await screen.findByText(/already saved \(job #3\)/)).toBeInTheDocument()
    expect(screen.queryByTestId('builtin-done')).not.toBeInTheDocument()
  })
})
