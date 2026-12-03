import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { AdvanceResponse, ApplicationInspection, WorkflowStatus } from '@/api/types'
import { WorkflowCard } from '@/components/jobs/WorkflowCard'
import { step, workflow } from '@/test/workflowFixtures'

function inspection(): ApplicationInspection {
  return {
    read_only: true,
    url: 'https://boards.greenhouse.io/example/jobs/1',
    page_url: 'https://boards.greenhouse.io/example/jobs/1#questions',
    ats: 'greenhouse',
    opened_new_tab: false,
    form_found: true,
    fields: [],
    notes: [],
    inspected_at: '2026-11-20T12:01:00Z',
  }
}

let current: WorkflowStatus
let advanceHandler: (body: unknown) => { status?: number; json: unknown }
let posts: { url: string; body: unknown }[]

beforeEach(() => {
  current = workflow()
  posts = []
  advanceHandler = () => ({
    json: {
      advanced: true,
      message: 'Moved to step 2 and inspected it. Prepare its answers before filling.',
      workflow: workflow({ steps: [step({ state: 'skipped' }), step({ index: 2, label: 'Questions', fingerprint: 'bbbbbbbbbbbbbbbb' })] }),
      inspection: inspection(),
      submitted: false,
    } satisfies AdvanceResponse,
  })
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = init?.method ?? 'GET'
      let reply: { status?: number; json: unknown }
      if (url.endsWith('/application-workflow') && method === 'GET') {
        reply = { json: current }
      } else if (url.endsWith('/application-workflow/advance') && method === 'POST') {
        const body = JSON.parse(String(init?.body))
        posts.push({ url, body })
        reply = advanceHandler(body)
      } else {
        reply = { status: 404, json: { detail: `unexpected ${method} ${url}` } }
      }
      return new Response(JSON.stringify(reply.json), {
        status: reply.status ?? 200,
        headers: { 'Content-Type': 'application/json' },
      })
    }),
  )
})

afterEach(() => {
  vi.unstubAllGlobals()
})

function renderCard(props: Partial<React.ComponentProps<typeof WorkflowCard>> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const onInspect = vi.fn()
  const onAdvanced = vi.fn()
  const user = userEvent.setup()
  render(
    <QueryClientProvider client={client}>
      <WorkflowCard
        jobId={1}
        enabled
        inspecting={false}
        onInspect={onInspect}
        onAdvanced={onAdvanced}
        {...props}
      />
    </QueryClientProvider>,
  )
  return { user, onInspect, onAdvanced }
}

const nextButton = () => screen.findByRole('button', { name: /go to next step/i })

describe('WorkflowCard status', () => {
  it('shows nothing for a job with no application address', () => {
    renderCard({ enabled: false })
    expect(screen.queryByTestId('workflow-card')).not.toBeInTheDocument()
  })

  it('says it has not started and offers no way to move on', async () => {
    current = workflow({ status: 'not_started', current_step: null, steps: [], can_advance: false, advance_blockers: ['Inspect the application first.'], message: 'Open the application and inspect it to start.' })
    renderCard()

    expect(await screen.findByTestId('workflow-headline')).toHaveTextContent('Not started')
    expect(await nextButton()).toBeDisabled()
    expect(screen.getByTestId('workflow-advance-reason')).toHaveTextContent(/inspect it first/i)
  })

  it('always states that the application was not submitted', async () => {
    renderCard()

    expect(await screen.findByTestId('workflow-submitted')).toHaveTextContent(/submitted: no/i)
    expect(screen.getByText(/never submits/i, { selector: 'span, div' })).toBeInTheDocument()
    expect(screen.queryByText(/has been submitted|was submitted|submitted successfully/i)).not.toBeInTheDocument()
  })

  it('shows the current step, its inspection status, filled answers and the resume status', async () => {
    current = workflow({
      current_step: step({ answers_filled: 3, answers_skipped: 1, resume: 'uploaded' }),
      steps: [step({ answers_filled: 3, answers_skipped: 1, resume: 'uploaded' })],
    })
    renderCard()

    const box = await screen.findByTestId('workflow-current')
    expect(box).toHaveTextContent('Current step 1: Your details')
    expect(box).toHaveTextContent(/3 filled, 1 skipped/)
    expect(box).toHaveTextContent('Resume uploaded')
    expect(box).toHaveTextContent(/read/i)
  })

  it('lists earlier steps as completed, skipped or needing attention', async () => {
    current = workflow({
      current_step: step({ index: 3, fingerprint: 'cccccccccccccccc', label: 'Documents' }),
      steps: [
        step({ index: 1, state: 'completed', answers_filled: 2 }),
        step({ index: 2, label: 'Questions', fingerprint: 'bbbbbbbbbbbbbbbb', state: 'skipped', attention: ['2 required field(s) were not filled by this app.'] }),
        step({ index: 3, label: 'Documents', fingerprint: 'cccccccccccccccc' }),
      ],
    })
    renderCard()

    const rows = await screen.findAllByTestId('workflow-step')
    expect(rows).toHaveLength(3)
    expect(within(rows[0]).getByText('Step completed')).toBeInTheDocument()
    expect(within(rows[1]).getByText('Step skipped')).toBeInTheDocument()
    expect(within(rows[1]).getByText('Needs attention')).toBeInTheDocument()
    expect(within(rows[1]).getByText(/2 required field/)).toBeInTheDocument()
    expect(within(rows[2]).getByText('Current step')).toBeInTheDocument()
    expect(screen.getByTestId('workflow-summary')).toHaveTextContent('1 completed · 1 skipped · 1 needs attention')
  })

  it('shows the final review state with the page address and a clear NOT submitted', async () => {
    current = workflow({
      status: 'awaiting_review',
      can_advance: false,
      message: 'This looks like the final review page.',
      current_url: 'https://boards.greenhouse.io/example/jobs/1#review',
      final_review: { confidence: 'likely', signals: ['a heading calls the page a review'] },
      steps: [step({ state: 'completed' }), step({ index: 2, state: 'final_review', fingerprint: 'dddddddddddddddd' })],
      current_step: step({ index: 2, state: 'final_review', fingerprint: 'dddddddddddddddd' }),
    })
    renderCard()

    const notice = await screen.findByTestId('workflow-final-review')
    expect(notice).toHaveTextContent('Ready for your review')
    expect(notice).toHaveTextContent('NOT submitted')
    expect(notice).toHaveTextContent(/NOT submitted your application/)
    expect(within(notice).getByRole('link')).toHaveAttribute('href', 'https://boards.greenhouse.io/example/jobs/1#review')
    expect(notice).toHaveTextContent('1 step completed, 0 skipped')
    expect(screen.getByTestId('workflow-headline')).toHaveTextContent('Final review reached')
    expect(await nextButton()).toBeDisabled()
  })

  it('says when manual intervention is required and does not offer to continue', async () => {
    current = workflow({
      status: 'manual_intervention',
      reason: 'captcha',
      can_advance: false,
      message: 'The page is showing a CAPTCHA or bot check.',
      advance_blockers: ['The page is showing a CAPTCHA or bot check.'],
    })
    renderCard()

    expect(await screen.findByTestId('workflow-manual')).toHaveTextContent(/CAPTCHA/)
    expect(screen.getByTestId('workflow-headline')).toHaveTextContent('Manual intervention required')
    expect(await nextButton()).toBeDisabled()
  })
})

describe('WorkflowCard inspecting', () => {
  it('has a button to inspect the current step, which asks the page to do it', async () => {
    current = workflow({ current_inspected: false, status: 'inspect_needed', can_advance: false, advance_blockers: ['Inspect the current step first.'] })
    const { user, onInspect } = renderCard()

    await user.click(await screen.findByRole('button', { name: 'Inspect current step' }))

    expect(onInspect).toHaveBeenCalledTimes(1)
  })

  it('offers to reinspect a step that was already read', async () => {
    renderCard()

    expect(await screen.findByRole('button', { name: 'Reinspect current step' })).toBeEnabled()
  })

  it('is disabled while an inspection runs', async () => {
    renderCard({ inspecting: true })

    expect(await screen.findByRole('button', { name: /inspecting/i })).toBeDisabled()
  })
})

describe('WorkflowCard moving to the next step', () => {
  it('asks for confirmation first and sends nothing until it is given', async () => {
    current = workflow({ current_step: step({ answers_filled: 2 }), steps: [step({ answers_filled: 2 })] })
    const { user } = renderCard()

    await user.click(await nextButton())

    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('Go to the next step?')
    expect(dialog).toHaveTextContent(/will not submit anything/)
    expect(posts).toEqual([])

    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    expect(posts).toEqual([])
  })

  it('confirms with the step it showed and reports the result', async () => {
    current = workflow({ current_step: step({ answers_filled: 2 }), steps: [step({ answers_filled: 2 })] })
    const { user, onAdvanced } = renderCard()

    await user.click(await nextButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Go to next step' }))

    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0].body).toEqual({ confirm: true, step_fingerprint: 'aaaaaaaaaaaaaaaa', skip_unprocessed: false })
    await waitFor(() => expect(onAdvanced).toHaveBeenCalledWith(inspection()))
    expect(await screen.findByTestId('workflow-last-message')).toHaveTextContent(/Moved to step 2/)
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  })

  it('needs the user to agree to skip a step that was not filled', async () => {
    const { user } = renderCard() // nothing filled on this step
    await user.click(await nextButton())
    const dialog = await screen.findByRole('alertdialog')
    const confirm = within(dialog).getByRole('button', { name: 'Go to next step' })

    expect(confirm).toBeDisabled()
    await user.click(within(dialog).getByRole('checkbox'))
    expect(confirm).toBeEnabled()
    await user.click(confirm)

    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0].body).toEqual({ confirm: true, step_fingerprint: 'aaaaaaaaaaaaaaaa', skip_unprocessed: true })
  })

  it('lists approved answers and uploads that were not dealt with', async () => {
    current = workflow({ pending_answers: ['First Name', 'Email'], pending_uploads: ['Resume/CV'] })
    const { user } = renderCard()

    await user.click(await nextButton())

    expect(await screen.findByTestId('workflow-pending-answers')).toHaveTextContent('First Name, Email')
    expect(screen.getByTestId('workflow-pending-uploads')).toHaveTextContent('Resume/CV')
  })

  it('keeps the dialog open and shows the reason when the server refuses', async () => {
    current = workflow({ current_step: step({ answers_filled: 2 }) })
    advanceHandler = () => ({ status: 409, json: { detail: 'The page has both a Next button and a submit-style button. Nothing was clicked.' } })
    const { user, onAdvanced } = renderCard()

    await user.click(await nextButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: 'Go to next step' }))

    expect(await within(await screen.findByRole('alertdialog')).findByText(/Nothing was clicked/)).toBeInTheDocument()
    expect(onAdvanced).not.toHaveBeenCalled()
  })
})
