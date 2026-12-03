import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type {
  ApplicationAnswer,
  ApplicationInspection,
  UploadFieldInfo,
  UploadPlan,
  UploadResult,
} from '@/api/types'
import { UploadCard } from '@/components/jobs/UploadCard'
import { workflow } from '@/test/workflowFixtures'

const NOW = new Date('2026-11-20T12:00:00Z')
const SHA = 'a'.repeat(64)

function fileAnswer(overrides: Partial<ApplicationAnswer> = {}): ApplicationAnswer {
  return {
    id: 7,
    job_id: 1,
    field_key: 'resume|resume/cv',
    field: { label: 'Resume/CV', type: 'file', required: true, category: 'standard', options: [], options_unavailable: false, multiple: false },
    answer: '',
    proposed_answer: '',
    source: 'none',
    source_detail: null,
    reason: null,
    status: 'pending',
    edited: false,
    eeo: false,
    sensitive: false,
    on_form: true,
    created_at: '2026-11-20T10:00:00Z',
    updated_at: '2026-11-20T10:00:00Z',
    approved_at: null,
    eligible_for_autofill: false,
    ...overrides,
  }
}

function fieldInfo(overrides: Partial<UploadFieldInfo> = {}): UploadFieldInfo {
  return {
    answer_id: 7,
    field_key: 'resume|resume/cv',
    label: 'Resume/CV',
    document: 'resume',
    required: true,
    multiple: false,
    accept: '.pdf, .doc, .docx',
    eligible: true,
    code: null,
    reason: null,
    ...overrides,
  }
}

function planWith(fields: UploadFieldInfo[], overrides: Partial<UploadPlan> = {}): UploadPlan {
  return {
    resume: { name: 'Alex Rivera Resume.pdf', size: 69899, mime_type: 'application/pdf', sha256: SHA },
    resume_problem: null,
    max_resume_bytes: 10 * 1024 * 1024,
    allowed_extensions: ['.doc', '.docx', '.pdf', '.rtf', '.txt'],
    fields,
    submitted: false,
    ...overrides,
  }
}

function resultFor(overrides: Partial<UploadResult> = {}): UploadResult {
  return {
    field_key: 'resume|resume/cv',
    label: 'Resume/CV',
    status: 'uploaded',
    code: null,
    reason: null,
    file_name: 'Alex Rivera Resume.pdf',
    file_size: 69899,
    replaced: false,
    can_replace: false,
    manual_review_required: true,
    submitted: false,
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

type Handler = (body: unknown) => { status?: number; json: unknown }

let answers: ApplicationAnswer[]
let plan: UploadPlan
let uploadHandler: Handler
let posts: { url: string; body: unknown }[]
let requests: string[]
let resumeUploaded: boolean

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
  answers = [fileAnswer()]
  plan = planWith([fieldInfo()])
  posts = []
  requests = []
  resumeUploaded = false
  uploadHandler = () => ({ json: resultFor() })
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = init?.method ?? 'GET'
      requests.push(`${method} ${url}`)
      let reply: { status?: number; json: unknown }
      if (url.endsWith('/application-answers') && method === 'GET') {
        reply = { json: { job_id: 1, answers } }
      } else if (url.endsWith('/upload-plan') && method === 'GET') {
        reply = { json: plan }
      } else if (url.endsWith('/application-workflow') && method === 'GET') {
        reply = { json: workflow({ resume_uploaded: resumeUploaded }) }
      } else if (url.endsWith('/upload-resume') && method === 'POST') {
        const body = JSON.parse(String(init?.body))
        posts.push({ url, body })
        reply = uploadHandler(body)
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
      <UploadCard jobId={1} inspection={insp ?? undefined} />
    </QueryClientProvider>,
  )
  return user
}

const uploadButton = () => screen.findByRole('button', { name: /upload resume…/i })

describe('UploadCard display', () => {
  it('shows nothing until the inspected form has a file field', async () => {
    answers = [fileAnswer({ field: { ...fileAnswer().field, type: 'text' } })]
    renderCard()
    await waitFor(() => expect(fetch).toHaveBeenCalled())
    expect(screen.queryByText('Upload resume')).not.toBeInTheDocument()
    expect(requests.some((r) => r.includes('upload-plan'))).toBe(false)
  })

  it('identifies the resume by file name, size and type, and never shows a path', async () => {
    renderCard()

    const summary = await screen.findByTestId('upload-resume')
    expect(summary).toHaveTextContent('Alex Rivera Resume.pdf')
    expect(summary).toHaveTextContent('68.3 KB')
    expect(summary).toHaveTextContent('PDF')
    expect(document.body.textContent).not.toMatch(/[A-Za-z]:\\|\/Users\/|\\resume\\|documents/i)
  })

  it('lists each file field with what it is, whether it is required, and why a field is skipped', async () => {
    plan = planWith([
      fieldInfo(),
      fieldInfo({ answer_id: 8, field_key: 'cover', label: 'Cover Letter', document: 'cover_letter', required: false, accept: null, eligible: false, code: 'not_resume_field', reason: 'This looks like a cover-letter field. Only your resume can be uploaded, so it is skipped.' }),
      fieldInfo({ answer_id: 9, field_key: 'docx', label: 'Resume (Word only)', accept: '.docx', eligible: false, code: 'accept_mismatch', reason: 'This field accepts only .docx, which does not include your resume (PDF).' }),
      fieldInfo({ answer_id: 10, field_key: 'folio', label: 'Portfolio', document: 'other', required: false, multiple: true, accept: null, eligible: false, code: 'not_resume_field', reason: 'This field does not clearly ask for a resume.' }),
    ])
    renderCard()

    const rows = await screen.findAllByTestId('upload-field')
    expect(rows).toHaveLength(4)
    expect(rows[0]).toHaveTextContent('Required')
    expect(rows[0]).toHaveTextContent('Resume field')
    expect(rows[0]).toHaveTextContent('Accepts .pdf, .doc, .docx')
    expect(within(rows[0]).getByRole('button', { name: /upload resume…/i })).toBeEnabled()
    expect(rows[1]).toHaveTextContent('Optional')
    expect(rows[1]).toHaveTextContent('Cover letter field')
    expect(rows[1]).toHaveTextContent(/Skipped: This looks like a cover-letter field/)
    expect(rows[2]).toHaveTextContent(/Skipped: This field accepts only \.docx/)
    expect(rows[3]).toHaveTextContent('Other document')
    expect(rows[3]).toHaveTextContent('Accepts several files')
    for (const row of rows.slice(1)) expect(within(row).queryByRole('button')).not.toBeInTheDocument()
  })

  it('explains an unusable resume and offers no upload', async () => {
    plan = planWith([fieldInfo({ eligible: false, code: 'resume_unavailable', reason: 'The resume file was not found in the approved resume folder.' })], {
      resume: null,
      resume_problem: { code: 'not_found', message: 'The resume file was not found in the approved resume folder.' },
    })
    renderCard()

    expect(await screen.findByTestId('upload-resume-problem')).toHaveTextContent(/not found in the approved resume folder/)
    expect(screen.queryByTestId('upload-resume')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /upload resume…/i })).not.toBeInTheDocument()
  })

  it('is disabled, with the reason, without a fresh inspection', async () => {
    renderCard(null)
    expect(await uploadButton()).toBeDisabled()
    expect(screen.getByText(/inspect the application first/i)).toBeInTheDocument()
  })

  it('is disabled when the inspection is stale', async () => {
    renderCard(inspection(31))
    expect(await uploadButton()).toBeDisabled()
    expect(screen.getByText(/more than 30 minutes old/i)).toBeInTheDocument()
  })

  it('says plainly that uploading is not submitting and that approving an answer is not permission', async () => {
    renderCard()
    expect(await screen.findByText('Never submits')).toBeInTheDocument()
    expect(screen.getByText(/approving an answer is not permission to upload a file/i)).toBeInTheDocument()
    expect(screen.getByText(/attaching a file is not submitting the application/i)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /submit/i })).not.toBeInTheDocument()
  })

  it('uploads nothing by itself', async () => {
    renderCard()
    await uploadButton()
    expect(posts).toEqual([])
  })
})

describe('UploadCard confirmation and results', () => {
  it('names the file, its size and the field in the confirmation, and cancelling uploads nothing', async () => {
    const user = renderCard()
    await user.click(await uploadButton())

    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('Upload your resume to “Resume/CV”?')
    expect(dialog).toHaveTextContent('Alex Rivera Resume.pdf')
    expect(dialog).toHaveTextContent('68.3 KB')
    expect(dialog).toHaveTextContent(/the field “Resume\/CV” \(required\)/)
    expect(dialog).toHaveTextContent(/nothing is submitted/i)

    await user.click(within(dialog).getByRole('button', { name: /cancel/i }))
    expect(posts).toEqual([])
  })

  it('uploads after confirmation, sending the reviewed file details and no path, and shows success', async () => {
    const user = renderCard()
    await user.click(await uploadButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /^upload resume$/i }))

    const result = await screen.findByTestId('upload-result')
    expect(posts).toEqual([
      {
        url: '/api/jobs/1/upload-resume',
        body: {
          confirm: true,
          field_key: 'resume|resume/cv',
          file_name: 'Alex Rivera Resume.pdf',
          file_size: 69899,
          file_sha256: SHA,
          replace_existing: false,
        },
      },
    ])
    expect(result).toHaveTextContent('Uploaded')
    expect(result).toHaveTextContent(/was attached to this field/)
    expect(result).toHaveTextContent(/The application has NOT been submitted/)
    expect(screen.queryByRole('button', { name: /upload resume…/i })).not.toBeInTheDocument()
  })

  it('asks separately for each field', async () => {
    plan = planWith([fieldInfo(), fieldInfo({ answer_id: 8, field_key: 'alt', label: 'Resume (alternate)' })])
    answers = [fileAnswer(), fileAnswer({ id: 8, field_key: 'alt' })]
    uploadHandler = (body) => ({ json: resultFor({ field_key: (body as { field_key: string }).field_key }) })
    const user = renderCard()
    const buttons = await screen.findAllByRole('button', { name: /upload resume…/i })
    expect(buttons).toHaveLength(2)

    await user.click(buttons[1])
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('Resume (alternate)')
    await user.click(within(dialog).getByRole('button', { name: /^upload resume$/i }))

    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0].body).toMatchObject({ field_key: 'alt', replace_existing: false })
    expect(await screen.findAllByRole('button', { name: /upload resume…/i })).toHaveLength(1) // the other field still needs its own confirmation
  })

  it('shows the server’s reason when an upload is refused, and uploads nothing', async () => {
    uploadHandler = () => ({ status: 409, json: { detail: 'The application form has changed since it was inspected (1 field(s) added, 0 removed or renamed), so nothing was uploaded.' } })
    const user = renderCard()
    await user.click(await uploadButton())
    const dialog = await screen.findByRole('alertdialog')
    await user.click(within(dialog).getByRole('button', { name: /^upload resume$/i }))

    expect(await within(dialog).findByText(/changed since it was inspected/)).toBeInTheDocument()
    expect(screen.queryByTestId('upload-result')).not.toBeInTheDocument()
  })

  it('reports a file the page did not keep as not confirmed, not as uploaded', async () => {
    uploadHandler = () => ({ json: resultFor({ status: 'unconfirmed', code: 'unconfirmed', reason: 'The file was given to the page, but the page cleared the file input afterwards.' }) })
    const user = renderCard()
    await user.click(await uploadButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /^upload resume$/i }))

    const result = await screen.findByTestId('upload-result')
    expect(result).toHaveTextContent('Sent, not confirmed')
    expect(result).toHaveTextContent(/cleared the file input/)
    expect(result).not.toHaveTextContent(/was attached to this field/)
  })

  it('shows a skipped field with its reason', async () => {
    uploadHandler = () => ({ json: resultFor({ status: 'skipped', code: 'accept_mismatch', reason: 'This field does not accept the resume’s file type.' }) })
    const user = renderCard()
    await user.click(await uploadButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /^upload resume$/i }))

    const result = await screen.findByTestId('upload-result')
    expect(result).toHaveTextContent('Not uploaded')
    expect(result).toHaveTextContent(/does not accept the resume’s file type/)
  })

  it('keeps an existing attachment and replaces it only after its own, separate confirmation', async () => {
    uploadHandler = (body) =>
      (body as { replace_existing: boolean }).replace_existing
        ? { json: resultFor({ replaced: true }) }
        : { json: resultFor({ status: 'skipped', code: 'existing_attachment', can_replace: true, reason: 'This field already has a file attached, so it was left as it is.' }) }
    const user = renderCard()
    await user.click(await uploadButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /^upload resume$/i }))
    const kept = await screen.findByTestId('upload-result')
    expect(kept).toHaveTextContent(/already has a file attached/)
    expect(posts).toHaveLength(1)
    expect(posts[0].body).toMatchObject({ replace_existing: false })

    await user.click(screen.getByRole('button', { name: /replace attachment…/i }))
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('Replace the existing attachment?')
    expect(dialog).toHaveTextContent(/“Resume\/CV” already has a file attached\. Replace it with Alex Rivera Resume\.pdf \(68\.3 KB\)\?/)
    expect(posts).toHaveLength(1) // nothing was sent by opening the dialog
    await user.click(within(dialog).getByRole('button', { name: /^replace attachment$/i }))

    await waitFor(() => expect(posts).toHaveLength(2))
    expect(posts[1].body).toMatchObject({ field_key: 'resume|resume/cv', replace_existing: true })
    await waitFor(() => expect(screen.getByTestId('upload-result')).toHaveTextContent(/replacing the file that was there/))
  })

  it('does not replace anything when the replacement dialog is cancelled', async () => {
    uploadHandler = () => ({ json: resultFor({ status: 'skipped', code: 'existing_attachment', can_replace: true, reason: 'x' }) })
    const user = renderCard()
    await user.click(await uploadButton())
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /^upload resume$/i }))
    await user.click(await screen.findByRole('button', { name: /replace attachment…/i }))
    await user.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: /cancel/i }))

    expect(posts).toHaveLength(1)
  })
})

describe('UploadCard when the resume was already attached in this application', () => {
  it('asks again as a second upload, with an explicit confirmation that replaces, never silently', async () => {
    resumeUploaded = true
    const user = renderCard()

    await user.click(await screen.findByRole('button', { name: /upload again…/i }))
    const dialog = await screen.findByRole('alertdialog')
    expect(dialog).toHaveTextContent('Upload your resume again?')
    expect(dialog).toHaveTextContent(/already attached earlier in this application/)
    expect(posts).toHaveLength(0) // opening the dialog sends nothing
    await user.click(within(dialog).getByRole('button', { name: /^upload again$/i }))

    await waitFor(() => expect(posts).toHaveLength(1))
    expect(posts[0].body).toMatchObject({ confirm: true, field_key: 'resume|resume/cv', replace_existing: true })
  })

  it('offers the ordinary upload when nothing was attached yet', async () => {
    renderCard()

    expect(await uploadButton()).toBeEnabled()
    expect(screen.queryByRole('button', { name: /upload again/i })).not.toBeInTheDocument()
  })
})
