import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { DiscoveryHealthResponse, DiscoveryRunResponse } from '@/api/types'
import { DiscoveredBadge } from '@/components/jobs/DiscoveredBadge'
import { DiscoverJobsDialog } from '@/components/jobs/DiscoverJobsDialog'
import { buildDiscoveryRequest, sourceLabel } from '@/lib/discovery'

const counts = {
  boards_attempted: 1,
  boards_succeeded: 1,
  jobs_listed: 3,
  filtered_out: 1,
  duplicates_skipped: 1,
  jobs_added: 1,
  errors: 0,
  status: 'success',
  configured: true,
  retrieved: 3,
  valid: 3,
  malformed: 0,
  started_at: '2026-12-02T10:00:00+00:00',
  finished_at: '2026-12-02T10:00:05+00:00',
  error_summary: null,
}

function health(over: Partial<DiscoveryHealthResponse> = {}): DiscoveryHealthResponse {
  const never = { last_attempt_at: null, last_success_at: null, last_status: null, last_retrieved: null, last_error: null, boards: [] }
  const caps = { published: 'p', updated: 'u', closed: 'not exposed' }
  return {
    config_error: null,
    sources: [
      { source: 'greenhouse', configured: true, ...caps, ...never, boards: [{ board: 'gh', ...never }] },
      { source: 'lever', configured: false, ...caps, ...never },
      { source: 'ashby', configured: false, ...caps, ...never },
    ],
    ...over,
  } as DiscoveryHealthResponse
}

function response(over: Partial<DiscoveryRunResponse> = {}): DiscoveryRunResponse {
  return {
    dry_run: true,
    status: 'success',
    started_at: '2026-12-02T10:00:00+00:00',
    finished_at: '2026-12-02T10:00:05+00:00',
    per_board: [],
    boards: ['greenhouse:gh', 'lever:acme'],
    sources: ['greenhouse', 'lever'],
    per_source: { greenhouse: counts, lever: { ...counts, jobs_listed: 7, retrieved: 8, valid: 7, malformed: 1, jobs_added: 2 } },
    boards_attempted: 2,
    boards_succeeded: 2,
    jobs_listed: 10,
    malformed_listings: 0,
    prefiltered_out: 1,
    prefilter_reasons: {},
    duplicates_skipped: 2,
    details_fetched: 4,
    detail_failures: 0,
    filtered_after_details: 0,
    salary_filtered: 0,
    skipped_no_description: 0,
    jobs_added: 3,
    added: [
      { job_id: null, company: 'Globex', title: 'Software Engineer', url: null, review_flags: [], source: 'lever' },
      { job_id: null, company: 'Initech', title: 'Backend Engineer', url: null, review_flags: [], source: 'greenhouse' },
    ],
    errors: [],
    warnings: [],
    ...over,
  }
}

describe('buildDiscoveryRequest', () => {
  const base = { board: ' figma ', site: ' acme ', dryRun: true, confirmedSave: false }

  it('sends the board only to Greenhouse and the site only to Lever', () => {
    expect(buildDiscoveryRequest({ ...base, source: 'greenhouse' })).toEqual({ dry_run: true, source: 'greenhouse', board: 'figma', site: null })
    expect(buildDiscoveryRequest({ ...base, source: 'lever' })).toEqual({ dry_run: true, source: 'lever', board: null, site: 'acme' })
    expect(buildDiscoveryRequest({ ...base, source: 'ashby' })).toEqual({ dry_run: true, source: 'ashby', board: 'figma', site: null })
    expect(buildDiscoveryRequest({ ...base, source: 'all' })).toEqual({ dry_run: true, source: 'all', board: null, site: null })
    expect(buildDiscoveryRequest({ ...base, source: 'lever', site: '  ' }).site).toBeNull()
  })

  it('saves only with the dry run off and an explicit confirmation, whatever the source', () => {
    for (const source of ['greenhouse', 'lever', 'ashby', 'all'] as const) {
      expect(buildDiscoveryRequest({ ...base, source, dryRun: false, confirmedSave: false }).dry_run).toBe(true)
      expect(buildDiscoveryRequest({ ...base, source, dryRun: true, confirmedSave: true }).dry_run).toBe(true)
      expect(buildDiscoveryRequest({ ...base, source, dryRun: false, confirmedSave: true }).dry_run).toBe(false)
    }
  })

  it('names sources for people and shows an unknown one as the server named it', () => {
    expect(sourceLabel('lever')).toBe('Lever')
    expect(sourceLabel('greenhouse')).toBe('Greenhouse')
    expect(sourceLabel('ashby')).toBe('Ashby')
    expect(sourceLabel('workday')).toBe('workday')
    expect(sourceLabel(null)).toBeNull()
  })
})

describe('DiscoveredBadge', () => {
  it('says which source found the job', () => {
    render(<DiscoveredBadge source="lever" />)
    expect(screen.getByText('Discovered')).toBeInTheDocument()
    expect(screen.getByTitle('Found by automated job discovery (Lever)')).toBeInTheDocument()
  })
})

describe('DiscoverJobsDialog with sources', () => {
  let posts: unknown[]
  let healthReply: DiscoveryHealthResponse
  let runReply: DiscoveryRunResponse

  beforeEach(() => {
    posts = []
    healthReply = health()
    runReply = response()
    vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} }) // the checkbox measures itself
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
        const json = { 'Content-Type': 'application/json' }
        if (String(url).endsWith('/discovery/health')) return new Response(JSON.stringify(healthReply), { status: 200, headers: json })
        posts.push(JSON.parse(String(init?.body)))
        return new Response(JSON.stringify(runReply), { status: 200, headers: json })
      }),
    )
  })
  afterEach(() => vi.unstubAllGlobals())

  function renderDialog() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <DiscoverJobsDialog open onOpenChange={() => undefined} />
        </MemoryRouter>
      </QueryClientProvider>,
    )
    return userEvent.setup()
  }

  it('starts on Greenhouse as a dry run and offers Lever and all sources', async () => {
    renderDialog()

    expect(await screen.findByRole('radio', { name: 'Greenhouse' })).toBeChecked()
    expect(screen.getByRole('radio', { name: 'Lever' })).not.toBeChecked()
    expect(screen.getByRole('radio', { name: 'Ashby' })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'All configured sources' })).toBeInTheDocument()
    expect(screen.getByText(/Dry run: nothing will be saved/)).toBeInTheDocument()
    expect(screen.getByLabelText(/Board token/)).toBeInTheDocument()
  })

  it('previews a Lever site as a dry run, then shows each source and which source found each job', async () => {
    const user = renderDialog()
    await user.click(await screen.findByRole('radio', { name: 'Lever' }))
    expect(screen.queryByLabelText(/Board token/)).not.toBeInTheDocument()
    await user.type(screen.getByLabelText(/Lever site name/), 'acme')
    await user.click(screen.getByRole('button', { name: 'Run dry run' }))

    expect(await screen.findByText('Dry run results')).toBeInTheDocument()
    expect(posts).toEqual([{ dry_run: true, source: 'lever', board: null, site: 'acme' }])
    const rows = screen.getAllByTestId('source-row')
    expect(rows.map((row) => within(row).getByRole('rowheader').textContent)).toEqual(['Greenhouse', 'Lever'])
    expect(within(rows[1]).getAllByRole('cell').map((cell) => cell.textContent)).toEqual(['Success', '8', '7', '1', '1', '1', '2'])
    expect(screen.getByText('Globex · Lever')).toBeInTheDocument()
    expect(screen.getByText('Initech · Greenhouse')).toBeInTheDocument()
  })

  it('previews an Ashby board as a dry run with the board name in the request', async () => {
    const user = renderDialog()
    await user.click(await screen.findByRole('radio', { name: 'Ashby' }))
    expect(screen.queryByLabelText(/Lever site name/)).not.toBeInTheDocument()
    await user.type(screen.getByLabelText(/Ashby board name/), 'acme')
    await user.click(screen.getByRole('button', { name: 'Run dry run' }))

    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts).toEqual([{ dry_run: true, source: 'ashby', board: 'acme', site: null }])
  })

  it('shows each source as configured or not, with its last real run, before anything is run', async () => {
    healthReply = health({
      sources: [
        {
          ...health().sources[0],
          last_attempt_at: '2026-12-02T09:00:00+00:00',
          last_success_at: '2026-12-01T09:00:00+00:00',
          last_status: 'partial_success',
          last_retrieved: 12,
          last_error: "Board 'gh': Unexpected HTTP 500",
        },
        { ...health().sources[1], configured: true, last_attempt_at: '2026-12-02T09:00:00+00:00', last_success_at: '2026-12-02T09:00:00+00:00', last_status: 'success', last_retrieved: 0 },
        health().sources[2],
      ],
    })
    renderDialog()

    const rows = await screen.findAllByTestId('source-health-row')
    expect(rows).toHaveLength(3)
    expect(within(rows[0]).getByText('Configured (1)')).toBeInTheDocument()
    expect(within(rows[0]).getByText('Last run: Partial success')).toBeInTheDocument()
    expect(within(rows[0]).getByText('12 postings')).toBeInTheDocument()
    expect(within(rows[0]).getByText(/Unexpected HTTP 500/)).toBeInTheDocument()
    expect(within(rows[1]).getByText('Last run: Success')).toBeInTheDocument()
    expect(within(rows[1]).getByText(/0 postings \(the source answered with none\)/)).toBeInTheDocument() // success with none is not a failure
    expect(within(rows[2]).getByText('Not configured')).toBeInTheDocument()
    expect(within(rows[2]).queryByText(/Last run/)).not.toBeInTheDocument()
    expect(screen.getByText(/Only real runs are recorded here/)).toBeInTheDocument()
  })

  it('says a configured source has never been run', async () => {
    renderDialog()

    const rows = await screen.findAllByTestId('source-health-row')
    expect(within(rows[0]).getByText('Never run')).toBeInTheDocument()
  })

  it('shows a partial run: its status, that it was a dry run, the failed board and the failed source', async () => {
    runReply = response({
      status: 'partial_success',
      per_source: {
        greenhouse: { ...counts, status: 'partial_success', boards_succeeded: 0 },
        lever: { ...counts, status: 'failed', retrieved: 0, valid: 0, error_summary: 'Lever failed unexpectedly (RuntimeError)' },
        ashby: { ...counts, status: 'skipped', configured: false },
      },
      per_board: [
        { source: 'greenhouse', board: 'gh', status: 'partial_success', started_at: 'x', finished_at: 'y', retrieved: 3, valid: 3, malformed: 0, filtered_out: 0, added: 1, deduplicated: 0, error_summary: '1 job(s) could not be read' },
        { source: 'lever', board: 'acme', status: 'failed', started_at: 'x', finished_at: 'y', retrieved: 0, valid: 0, malformed: 0, filtered_out: 0, added: 0, deduplicated: 0, error_summary: 'Not found (HTTP 404)' },
      ],
    })
    const user = renderDialog()
    await user.click(await screen.findByRole('button', { name: 'Run dry run' }))

    const summary = await screen.findByTestId('run-summary')
    expect(summary).toHaveTextContent('Run: Partial success')
    expect(summary).toHaveTextContent('Dry run (nothing saved or recorded)')
    const badges = screen.getAllByTestId('source-row').map((row) => within(row).getAllByRole('cell')[0].textContent)
    expect(badges).toEqual(['Partial success', 'Failed', 'Not configured'])
    const problems = within(screen.getByTestId('board-problems'))
    expect(problems.getByText(/Lever \/ acme: Failed – Not found \(HTTP 404\) \(no postings retrieved\)/)).toBeInTheDocument()
    expect(problems.getByText(/Greenhouse \/ gh: Partial success – 1 job\(s\) could not be read/)).toBeInTheDocument()
  })

  it('shows a real run as a real run, and a successful run with zero postings as a success', async () => {
    runReply = response({ dry_run: false, jobs_added: 0, added: [], per_source: { greenhouse: { ...counts, jobs_listed: 0, retrieved: 0, valid: 0, jobs_added: 0 } } })
    const user = renderDialog()
    await user.click(await screen.findByRole('radio', { name: 'Greenhouse' }))
    await user.click(screen.getByRole('checkbox', { name: /Dry run/ }))
    await user.click(screen.getByRole('button', { name: /Review and save/ }))
    await user.click(screen.getByRole('button', { name: 'Save discovered jobs' }))

    const summary = await screen.findByTestId('run-summary')
    expect(summary).toHaveTextContent('Run: Success')
    expect(summary).toHaveTextContent('Real run')
    expect(screen.queryByTestId('board-problems')).not.toBeInTheDocument()
  })

  it('asks for a separate confirmation before saving a run of every source', async () => {
    const user = renderDialog()
    await user.click(await screen.findByRole('radio', { name: 'All configured sources' }))
    await user.click(screen.getByRole('checkbox', { name: /Dry run/ }))
    await user.click(screen.getByRole('button', { name: /Review and save/ }))

    expect(posts).toEqual([]) // nothing is sent until the user confirms
    expect(screen.getByText(/every configured Greenhouse board, Lever site and Ashby board/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Save discovered jobs' }))

    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts).toEqual([{ dry_run: false, source: 'all', board: null, site: null }])
  })
})
