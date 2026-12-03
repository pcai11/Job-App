import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type {
  ApplicationAnswer,
  ApplicationInspection,
  AutofillFieldResult,
  AutofillResult,
} from '@/api/types'
import { AutofillCard } from '@/components/jobs/AutofillCard'

const NOW = new Date('2026-11-20T12:00:00Z')

function answer(overrides: Partial<ApplicationAnswer> = {}): ApplicationAnswer {
  return {
    id: 1,
    job_id: 1,
    field_key: 'email|email',
    field: { label: 'Email', type: 'email', required: true, category: 'standard', options: [], options_unavailable: false, multiple: false },
    answer: 'private-answer@example.test',
    proposed_answer: 'private-answer@example.test',
    source: 'profile',
    source_detail: 'personal.email',
    reason: null,
    status: 'approved',
    edited: false,
    eeo: false,
    sensitive: false,
    on_form: true,
    created_at: '2026-11-20T10:00:00Z',
    updated_at: '2026-11-20T10:00:00Z',
    approved_at: '2026-11-20T10:05:00Z',
    eligible_for_autofill: true,
    ...overrides,
  }
}

function inspection(minutesAgo = 1): ApplicationInspection {
  return {
    read_only: true,
    url: 'https://boards.greenhouse.io/example/jobs/1',
    page_url: 'https://boards.greenhouse.io/example/jobs/1',
    ats: 'greenhouse',
    opened_new_tab: false,
    form_found: true,
    fields: [],
    notes: [],
    inspected_at: new Date(NOW.getTime() - minutesAgo * 60_000).toISOString(),
  }
}

function fieldResult(overrides: Partial<AutofillFieldResult>): AutofillFieldResult {
  return {
    answer_id: 1,
    field_key: 'email|email',
    label: 'Email',
    field_type: 'email',
    status: 'filled',
    code: null,
    reason: null,
    sensitive: false,
    can_replace: false,
    ...overrides,
  }
}

function result(fields: AutofillFieldResult[]): AutofillResult {
  const filled = fields.filter((f) => f.status === 'filled').length
  return {
    considered: fields.length,
    filled,
    skipped: fields.length - filled,
    fields,
    manual_review_required: true,
    submitted: false,
  }
}

type Handler = (body: unknown) => { status?: number; json: unknown }

let answers: ApplicationAnswer[]
let autofillHandler: Handler
let posts: { url: string; body: unknown }[]

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] }) // only the clock: timers and promises keep running
  vi.setSystemTime(NOW)
  answers = [answer()]
  posts = []
  autofillHandler = () => ({ json: result([fieldResult({})]) })
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = init?.method ?? 'GET'
      let reply: { status?: number; json: unknown }
      if (url.endsWith('/application-answers') && method === 'GET') {
        reply = { json: { job_id: 1, answers } }
      } else if (url.endsWith('/autofill-application') && method === 'POST') {
        const body = JSON.parse(String(init?.body))
        posts.push({ url, body })
        reply = autofillHandler(body)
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
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

function renderCard(insp: ApplicationInspection | null = inspection()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const user = userEvent.setup({ advanceTimers: () => undefined })
  render(
    <QueryClientProvider client={client}>
      <AutofillCard jobId={1} inspection={insp ?? undefined} />
    </QueryClientProvider>,
  )
  return user
}

const fillButton = () => screen.findByRole('button', { name: /fill approved answers/i })

describe('AutofillCard button state', () => {
  it('shows nothing until answers have been prepared', async () => {
    answers = []
    renderCard()
    await waitFor(() => expect(fetch).toHaveBeenCalled())
    expect(screen.queryByRole('button', { name: /fill approved answers/i })).not.toBeInTheDocument()
  })

  it('is disabled, with a reason, when no answer is approved', async () => {
    answers = [answer({ status: 'pending', eligible_for_autofill: false, approved_at: null })]
    renderCard()
    expect(await fillButton()).toBeDisabled()
    expect(screen.getByTestId('autofill-disabled-reason')).toHaveTextContent(/approve at least one answer/i)
  })

  it('does not count rejected, revoked or off-form answers as approved', async () => {
    answers = [
      answer({ id: 1, status: 'rejected', eligible_for_autofill: false }),
      answer({ id: 2, on_form: false, eligible_for_autofill: false }),
    ]
    renderCard()
    expect(await fillButton()).toBeDisabled()
  })

  it('is disabled without an inspection from this visit', async () => {
    renderCard(null)
    expect(await fillButton()).toBeDisabled()
    expect(screen.getByTestId('autofill-disabled-reason')).toHaveTextContent(/inspect the application first/i)
  })

  it('is disabled when the inspection is stale', async () => {
    renderCard(inspection(31))
    expect(await fillButton()).toBeDisabled()
    expect(screen.getByTestId('autofill-disabled-reason')).toHaveTextContent(/more than 30 minutes old/i)
  })

  it('is enabled with an approved answer and a fresh inspection, and fills nothing by itself', async () => {
    renderCard()
    expect(await fillButton()).toBeEnabled()
    expect(screen.queryByTestId('autofill-disabled-reason')).not.toBeInTheDocument()
    expect(posts).toEqual([])
  })
})

describe('AutofillCard confirmation and results', () => {
  it('asks for confirmation first, and cancelling fills nothing', async () => {
    const user = renderCard()
    await user.click(await fillButton())

    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent(/1 approved answer will be entered into the application page open in the job-agent browser window/i)
    expect(dialog).toHaveTextContent(/nothing is submitted or uploaded/i)

    await user.click(within(dialog).getByRole('button', { name: /cancel/i }))
    expect(posts).toEqual([])
  })

  it('fills after confirmation and shows filled and skipped fields with their reasons', async () => {
    answers = [answer(), answer({ id: 2, field_key: 'phone|phone', field: { ...answer().field, label: 'Phone', type: 'phone' } })]
    autofillHandler = () => ({
      json: result([
        fieldResult({}),
        fieldResult({ answer_id: 2, field_key: 'country|country', label: 'Country', status: 'skipped', code: 'unsupported_type', reason: 'Autofill only fills text, email, phone, URL and long-text fields, not “select” fields.' }),
      ]),
    })
    const user = renderCard()
    await user.click(await fillButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /fill approved answers/i }))

    const panel = await screen.findByTestId('autofill-result')
    expect(posts).toEqual([{ url: '/api/jobs/1/autofill-application', body: { confirm: true, overwrite_keys: [] } }])
    expect(panel).toHaveTextContent(/The application has NOT been submitted/)
    expect(panel).toHaveTextContent(/Considered 2 approved answers: 1 filled, 1 skipped\./)
    const [filled, skipped] = [within(panel).getByLabelText('Filled fields'), within(panel).getByLabelText('Skipped fields')]
    expect(filled).toHaveTextContent('Email')
    expect(skipped).toHaveTextContent('Country')
    expect(skipped).toHaveTextContent(/not “select” fields/)
  })

  it('never shows the answers that were typed', async () => {
    const user = renderCard()
    await user.click(await fillButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /fill approved answers/i }))

    const panel = await screen.findByTestId('autofill-result')
    expect(document.body).not.toHaveTextContent('private-answer@example.test')
    expect(panel).toBeInTheDocument()
  })

  it('flags a filled legal / work-authorization answer', async () => {
    autofillHandler = () => ({ json: result([fieldResult({ label: 'Authorized to work?', sensitive: true })]) })
    const user = renderCard()
    await user.click(await fillButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /fill approved answers/i }))

    expect(await screen.findByText('Legal / work authorization')).toBeInTheDocument()
  })

  it('shows the server’s reason and no results when nothing could be filled', async () => {
    autofillHandler = () => ({
      status: 409,
      json: { detail: 'The application form has changed since it was inspected (1 field(s) added, 0 removed or renamed), so nothing was filled.' },
    })
    const user = renderCard()
    await user.click(await fillButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /fill approved answers/i }))

    expect(await screen.findByText(/changed since it was inspected/)).toBeInTheDocument()
    expect(screen.queryByTestId('autofill-result')).not.toBeInTheDocument()
  })

  it('offers to replace existing text only on request, with its own confirmation, and merges the outcome', async () => {
    autofillHandler = (body) =>
      (body as { only_keys?: string[] }).only_keys
        ? { json: result([fieldResult({ status: 'filled' })]) }
        : { json: result([fieldResult({ status: 'skipped', code: 'existing_value', can_replace: true, reason: 'The field already contains text, so it was left as it is.' })]) }
    const user = renderCard()
    await user.click(await fillButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /fill approved answers/i }))
    const panel = await screen.findByTestId('autofill-result')
    expect(panel).toHaveTextContent(/already contains text/)
    expect(posts).toHaveLength(1)  // nothing was overwritten by the first run

    await user.click(within(panel).getByRole('button', { name: /replace with approved answer/i }))
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent(/already contains text\. Replace it with your approved answer/)
    await user.click(within(dialog).getByRole('button', { name: /replace text/i }))

    await waitFor(() => expect(posts).toHaveLength(2))
    expect(posts[1].body).toEqual({ confirm: true, only_keys: ['email|email'], overwrite_keys: ['email|email'] })
    await waitFor(() => expect(screen.getByTestId('autofill-result')).toHaveTextContent(/1 filled, 0 skipped/))
    expect(screen.queryByRole('button', { name: /replace with approved answer/i })).not.toBeInTheDocument()
  })

  it('does not replace anything when the replace confirmation is cancelled', async () => {
    autofillHandler = () => ({ json: result([fieldResult({ status: 'skipped', code: 'existing_value', can_replace: true, reason: 'x' })]) })
    const user = renderCard()
    await user.click(await fillButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /fill approved answers/i }))
    await user.click(await screen.findByRole('button', { name: /replace with approved answer/i }))
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /cancel/i }))

    expect(posts).toHaveLength(1)
  })

  it('shows filled dropdowns and radio groups with their kind, and no answers', async () => {
    answers = [
      answer({ id: 2, field_key: 'country|country', field: { ...answer().field, label: 'Country', type: 'select' }, answer: 'Private Country' }),
      answer({ id: 3, field_key: 'relocate|relocate', field: { ...answer().field, label: 'Willing to relocate?', type: 'radio' }, answer: 'Private Choice' }),
    ]
    autofillHandler = () => ({
      json: result([
        fieldResult({ answer_id: 2, field_key: 'country|country', label: 'Country', field_type: 'select' }),
        fieldResult({ answer_id: 3, field_key: 'relocate|relocate', label: 'Willing to relocate?', field_type: 'radio' }),
      ]),
    })
    const user = renderCard()
    await user.click(await fillButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /fill approved answers/i }))

    const panel = await screen.findByTestId('autofill-result')
    const filled = within(panel).getByLabelText('Filled fields')
    expect(filled).toHaveTextContent('Country')
    expect(filled).toHaveTextContent('Dropdown')
    expect(filled).toHaveTextContent('Willing to relocate?')
    expect(filled).toHaveTextContent('Radio buttons')
    expect(panel).toHaveTextContent(/2 filled, 0 skipped/)
    expect(document.body).not.toHaveTextContent('Private Country')
    expect(document.body).not.toHaveTextContent('Private Choice')
  })

  it('shows skipped dropdown and radio fields with a clear reason', async () => {
    autofillHandler = () => ({
      json: result([
        fieldResult({ field_key: 'a', label: 'Country', field_type: 'select', status: 'skipped', code: 'no_matching_option', reason: 'No choice in this dropdown is exactly the approved answer (nothing is matched by similar wording), so it was left as it is.' }),
        fieldResult({ field_key: 'b', label: 'Relocate?', field_type: 'radio', status: 'skipped', code: 'ambiguous_option', reason: 'More than one choice in this radio group could match the approved answer, so none was picked.' }),
        fieldResult({ field_key: 'c', label: 'Source', field_type: 'select', status: 'skipped', code: 'changed', reason: 'The dropdown’s choices are not the same as when the answer was prepared.' }),
      ]),
    })
    const user = renderCard()
    await user.click(await fillButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /fill approved answers/i }))

    const skipped = within(await screen.findByTestId('autofill-result')).getByLabelText('Skipped fields')
    expect(skipped).toHaveTextContent(/nothing is matched by similar wording/)
    expect(skipped).toHaveTextContent(/More than one choice in this radio group/)
    expect(skipped).toHaveTextContent(/choices are not the same as when the answer was prepared/)
    expect(within(skipped).queryByRole('button', { name: /replace/i })).not.toBeInTheDocument()
  })

  it('says an existing dropdown or radio selection was kept, and offers replacement only where allowed', async () => {
    autofillHandler = () => ({
      json: result([
        fieldResult({ field_key: 'a', label: 'Country', field_type: 'select', status: 'skipped', code: 'existing_selection', can_replace: true, reason: 'This dropdown already has a choice selected, so it was left as it is.' }),
        fieldResult({ field_key: 'b', label: 'Relocate?', field_type: 'radio', status: 'skipped', code: 'existing_selection', can_replace: false, reason: 'This radio group is already set to the approved answer. Nothing was changed.' }),
      ]),
    })
    const user = renderCard()
    await user.click(await fillButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /fill approved answers/i }))

    const rows = await screen.findAllByTestId('autofill-row')
    expect(rows).toHaveLength(2)
    expect(within(rows[0]).getByText('Existing selection kept')).toBeInTheDocument()
    expect(within(rows[0]).getByRole('button', { name: /replace with approved answer/i })).toBeInTheDocument()
    expect(within(rows[1]).getByText('Existing selection kept')).toBeInTheDocument()
    expect(within(rows[1]).queryByRole('button', { name: /replace/i })).not.toBeInTheDocument()
  })

  it('replaces an existing selection only after a field-specific confirmation, for that field alone', async () => {
    autofillHandler = (body) =>
      (body as { only_keys?: string[] }).only_keys
        ? { json: result([fieldResult({ field_key: 'a', label: 'Country', field_type: 'select', status: 'filled' })]) }
        : {
            json: result([
              fieldResult({ field_key: 'a', label: 'Country', field_type: 'select', status: 'skipped', code: 'existing_selection', can_replace: true, reason: 'This dropdown already has a choice selected, so it was left as it is.' }),
              fieldResult({ field_key: 'b', label: 'Relocate?', field_type: 'radio', status: 'skipped', code: 'existing_selection', can_replace: true, reason: 'This radio group already has a choice selected, so it was left as it is.' }),
            ]),
          }
    const user = renderCard()
    await user.click(await fillButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /fill approved answers/i }))
    const rows = await screen.findAllByTestId('autofill-row')
    expect(posts[0].body).toEqual({ confirm: true, overwrite_keys: [] }) // nothing is replaced by default

    await user.click(within(rows[0]).getByRole('button', { name: /replace with approved answer/i }))
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent(/Replace the existing selection\?/)
    expect(dialog).toHaveTextContent(/“Country” already has a choice selected\. Replace it with your approved answer\? The current selection will be lost\./)
    await user.click(within(dialog).getByRole('button', { name: /replace selection/i }))

    await waitFor(() => expect(posts).toHaveLength(2))
    expect(posts[1].body).toEqual({ confirm: true, only_keys: ['a'], overwrite_keys: ['a'] })
    await waitFor(() => expect(screen.getByTestId('autofill-result')).toHaveTextContent(/1 filled, 1 skipped/))
    const after = screen.getAllByTestId('autofill-row')
    expect(within(after[0]).queryByText('Existing selection kept')).not.toBeInTheDocument()
    expect(within(after[1]).getByText('Existing selection kept')).toBeInTheDocument() // the other group was left alone
  })

  it('does not replace a selection when the replacement dialog is cancelled', async () => {
    autofillHandler = () => ({
      json: result([fieldResult({ label: 'Relocate?', field_type: 'radio', status: 'skipped', code: 'existing_selection', can_replace: true, reason: 'x' })]),
    })
    const user = renderCard()
    await user.click(await fillButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /fill approved answers/i }))
    await user.click(await screen.findByRole('button', { name: /replace with approved answer/i }))
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /cancel/i }))

    expect(posts).toHaveLength(1)
  })

  it('describes dropdown and radio support and the safety limits in the card and the confirmation', async () => {
    const user = renderCard()
    expect(await screen.findByText(/standard dropdowns and radio-button groups are filled/i)).toBeInTheDocument()
    expect(screen.getByText(/checkboxes are ticked only for the options you approved by name/i)).toBeInTheDocument()
    expect(screen.getByText(/legal, consent and demographic checkboxes are never touched/i)).toBeInTheDocument()
    await user.click(await fillButton())
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent(/already contain text or a selected choice are left alone/i)
    expect(dialog).toHaveTextContent(/not exactly one of the available choices are skipped/i)
    expect(dialog).toHaveTextContent(/nothing is ever unticked/i)
    expect(dialog).toHaveTextContent(/legal \/ consent \/ certification checkboxes and dropdowns \(do those yourself\)/i)
    expect(dialog).toHaveTextContent(/nothing is submitted/i)
  })

  it('shows custom dropdown outcomes: chosen, kept, and the ones the user must handle', async () => {
    autofillHandler = () => ({
      json: result([
        fieldResult({ field_key: 'a', label: 'Country', field_type: 'select', custom: 'combobox' }),
        fieldResult({ field_key: 'b', label: 'School', field_type: 'select', custom: 'combobox', status: 'skipped', code: 'existing_selection', reason: 'This dropdown already has a different choice selected. Autofill never replaces or clears it.' }),
        fieldResult({ field_key: 'c', label: 'Team', field_type: 'select', custom: 'combobox', status: 'skipped', code: 'unsupported_type', reason: 'Its choices have no unique ids, so a single choice cannot be identified safely.' }),
        fieldResult({ field_key: 'd', label: 'Level', field_type: 'select', custom: 'listbox', status: 'skipped', code: 'failed', reason: 'The choice was clicked but the page does not confirm it is selected.' }),
        fieldResult({ field_key: 'e', label: 'Plain', field_type: 'select', status: 'skipped', code: 'no_matching_option', reason: 'No choice matches.' }),
      ]),
    })
    const user = renderCard()
    await user.click(await fillButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /fill approved answers/i }))

    const rows = await screen.findAllByTestId('autofill-row')
    const row = (label: string) => rows.find((r) => within(r).queryByText(label))!
    expect(within(row('Country')).getByText('Custom dropdown')).toBeInTheDocument()
    expect(within(row('Country')).queryByTestId('manual-action')).not.toBeInTheDocument()
    expect(within(row('School')).getByText('Existing selection kept')).toBeInTheDocument()
    expect(within(row('School')).queryByTestId('manual-action')).not.toBeInTheDocument()
    expect(within(row('Team')).getByTestId('manual-action')).toBeInTheDocument()
    expect(within(row('Team')).getByText(/no unique ids/)).toBeInTheDocument()
    expect(within(row('Level')).getByTestId('manual-action')).toBeInTheDocument()
    expect(within(row('Plain')).getByText('Dropdown')).toBeInTheDocument() // a native dropdown keeps its own label
    expect(screen.queryByRole('button', { name: /replace with approved answer/i })).not.toBeInTheDocument()
  })

  it('shows checkbox outcomes: ticked, already selected, kept, and legal ones left for the user', async () => {
    autofillHandler = () => ({
      json: result([
        fieldResult({ field_key: 'a', label: 'Languages', field_type: 'checkbox', reason: 'Ticked 2 checkbox(es).' }),
        fieldResult({ field_key: 'b', label: 'Tools', field_type: 'checkbox', status: 'skipped', code: 'already_selected', reason: 'The approved box(es) are already ticked. Nothing was changed.' }),
        fieldResult({ field_key: 'c', label: 'Skills', field_type: 'checkbox', status: 'skipped', code: 'existing_selection', reason: 'Other boxes are already ticked than the approved answer. Autofill never unticks anything.' }),
        fieldResult({ field_key: 'd', label: 'I agree to the terms', field_type: 'checkbox', status: 'skipped', code: 'consent', reason: 'Legal, consent, certification and similar checkboxes are never ticked by autofill. Read it and tick it yourself.' }),
        fieldResult({ field_key: 'e', label: 'Veteran status', field_type: 'checkbox', status: 'skipped', code: 'self_identification', reason: 'Self-identification questions are never answered by autofill.' }),
      ]),
    })
    const user = renderCard()
    await user.click(await fillButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /fill approved answers/i }))

    const rows = await screen.findAllByTestId('autofill-row')
    const row = (label: string) => rows.find((r) => within(r).queryByText(label))!
    expect(within(row('Languages')).getByText('Checkboxes')).toBeInTheDocument()
    expect(within(row('Tools')).getByText('Already selected')).toBeInTheDocument()
    expect(within(row('Skills')).getByText('Existing selection kept')).toBeInTheDocument()
    expect(within(row('Skills')).getByText(/never unticks anything/)).toBeInTheDocument()
    expect(within(row('I agree to the terms')).getByTestId('manual-action')).toHaveTextContent('Do this yourself')
    expect(within(row('Veteran status')).getByTestId('manual-action')).toBeInTheDocument()
    expect(within(row('Languages')).queryByTestId('manual-action')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /replace with approved answer/i })).not.toBeInTheDocument() // checkboxes are never replaced
  })

  it('stays out of the way of the "never submits" promise', async () => {
    renderCard()
    expect(await screen.findByText('Never submits')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /submit/i })).not.toBeInTheDocument()
  })
})
