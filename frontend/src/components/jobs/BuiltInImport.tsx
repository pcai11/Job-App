import { CircleCheck, ExternalLink, LoaderCircle } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useCheckBuiltIn, useImportBuiltIn } from '@/api/queries'
import type { BuiltInImport as BuiltInJob, JobDetail } from '@/api/types'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { BUILT_IN_BOSTON_URL, builtInUrlProblem } from '@/lib/discovery'
import { formatDate } from '@/lib/format'

const WORKPLACE = { onsite: 'On-site', hybrid: 'Hybrid', remote: 'Remote' } as const
const EMPLOYMENT = {
  full_time: 'Full-time',
  part_time: 'Part-time',
  contract: 'Contract',
  temporary: 'Temporary',
  internship: 'Internship',
} as const

type Step = 'url' | 'details' | 'review' | 'done'
const EMPTY = { company: '', title: '', location: '', workplace_type: '', employment_type: '', salary_text: '', description: '', notes: '' }
const SELECT_CLASS = 'h-9 w-full rounded-md border bg-background px-3 text-sm'

/**
 * Manually assisted import of a Built In job. Built In has no public API and restricts automated access, so nothing is
 * fetched: the user opens Built In in their own browser, pastes the job's address and enters what they want saved.
 */
export function BuiltInImport({ onNavigate }: { onNavigate: () => void }) {
  const check = useCheckBuiltIn()
  const save = useImportBuiltIn()
  const [step, setStep] = useState<Step>('url')
  const [url, setUrl] = useState('')
  const [saved, setSaved] = useState<string | null>(null)
  const [touched, setTouched] = useState(false)
  const [form, setForm] = useState(EMPTY)
  const [job, setJob] = useState<JobDetail | null>(null)
  const set = (name: keyof typeof EMPTY) => (event: { target: { value: string } }) =>
    setForm((prev) => ({ ...prev, [name]: event.target.value }))

  const urlProblem = builtInUrlProblem(url)
  const missing = !form.company.trim() || !form.title.trim()
  const reset = () => {
    setStep('url')
    setUrl('')
    setSaved(null)
    setTouched(false)
    setForm(EMPTY)
    setJob(null)
    check.reset()
    save.reset()
  }

  const runCheck = () => {
    setTouched(true)
    if (urlProblem) return
    check.mutate(url, {
      onSuccess: (result) => {
        setSaved(result.url)
        if (!result.duplicate) setStep('details')
      },
    })
  }

  const request = (): BuiltInJob => ({
    url: saved ?? url,
    company: form.company.trim(),
    title: form.title.trim(),
    location: form.location.trim() || null,
    workplace_type: (form.workplace_type || null) as BuiltInJob['workplace_type'],
    employment_type: (form.employment_type || null) as BuiltInJob['employment_type'],
    salary_text: form.salary_text.trim() || null,
    description: form.description.trim() || null,
    notes: form.notes.trim() || null,
  })

  return (
    <section aria-label="Import from Built In" className="space-y-3 rounded-lg border p-3" data-testid="builtin-import">
      <div className="space-y-1">
        <h3 className="text-sm font-medium">Import a job from Built In Boston</h3>
        <p className="text-xs text-muted-foreground">
          Built In has no public job API and restricts automated access, so this app never reads its pages.{' '}
          <a
            href={BUILT_IN_BOSTON_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 text-primary hover:underline"
          >
            Open Built In Boston in your browser
            <ExternalLink className="size-3" aria-hidden />
          </a>
          , find a job, copy its address and paste it here, then enter the details yourself.
        </p>
      </div>

      {step === 'url' && (
        <div className="space-y-2">
          <Label htmlFor="builtin-url">Job posting address</Label>
          <Input
            id="builtin-url"
            value={url}
            onChange={(event) => setUrl(event.target.value)}
            placeholder="https://builtin.com/job/…"
            autoComplete="off"
            aria-invalid={touched && Boolean(urlProblem)}
          />
          {touched && urlProblem && (
            <p className="text-xs text-destructive" role="alert">
              {urlProblem}
            </p>
          )}
          {check.isError && (
            <p className="text-xs text-destructive" role="alert">
              {check.error.message}
            </p>
          )}
          {check.data?.duplicate && (
            <Alert data-testid="builtin-duplicate">
              <AlertTitle>This job is already saved</AlertTitle>
              <AlertDescription className="space-y-1">
                <p>
                  <Link to={`/jobs/${check.data.duplicate.id}`} onClick={onNavigate} className="font-medium hover:underline">
                    {check.data.duplicate.title} at {check.data.duplicate.company}
                  </Link>{' '}
                  (status {check.data.duplicate.status.toLowerCase().replace(/_/g, ' ')}). Nothing was changed.
                </p>
              </AlertDescription>
            </Alert>
          )}
          <Button type="button" onClick={runCheck} disabled={check.isPending}>
            {check.isPending && <LoaderCircle className="animate-spin" data-icon="inline-start" />}
            Check address
          </Button>
        </div>
      )}

      {step === 'details' && (
        <div className="space-y-3">
          <p className="text-xs break-all text-muted-foreground">Address: {saved}. Only the company and title are required.</p>
          <div className="grid gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="builtin-company">Company</Label>
              <Input id="builtin-company" value={form.company} onChange={set('company')} autoComplete="off" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="builtin-title">Job title</Label>
              <Input id="builtin-title" value={form.title} onChange={set('title')} autoComplete="off" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="builtin-location">Location</Label>
              <Input id="builtin-location" value={form.location} onChange={set('location')} autoComplete="off" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="builtin-salary">Salary range</Label>
              <Input id="builtin-salary" value={form.salary_text} onChange={set('salary_text')} placeholder="e.g. $120,000 - $150,000" autoComplete="off" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="builtin-workplace">Workplace type</Label>
              <select id="builtin-workplace" className={SELECT_CLASS} value={form.workplace_type} onChange={set('workplace_type')}>
                <option value="">Not entered</option>
                {Object.entries(WORKPLACE).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="builtin-employment">Employment type</Label>
              <select id="builtin-employment" className={SELECT_CLASS} value={form.employment_type} onChange={set('employment_type')}>
                <option value="">Not entered</option>
                {Object.entries(EMPLOYMENT).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="builtin-description">Description (optional)</Label>
            <Textarea id="builtin-description" rows={3} value={form.description} onChange={set('description')} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="builtin-notes">Notes (optional)</Label>
            <Textarea id="builtin-notes" rows={2} value={form.notes} onChange={set('notes')} />
          </div>
          <p className="text-xs text-muted-foreground">Date discovered: {formatDate(new Date().toISOString())} (when you save it).</p>
          <div className="flex gap-2">
            <Button type="button" variant="outline" onClick={reset}>
              Start over
            </Button>
            <Button type="button" onClick={() => setStep('review')} disabled={missing}>
              Review
            </Button>
          </div>
          {missing && <p className="text-xs text-muted-foreground">Enter the company and the job title to continue.</p>}
        </div>
      )}

      {step === 'review' && (
        <div className="space-y-3" data-testid="builtin-review">
          <p className="text-sm font-medium">Review before saving</p>
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
            {(
              [
                ['Company', form.company.trim()],
                ['Job title', form.title.trim()],
                ['Location', form.location.trim()],
                ['Workplace type', form.workplace_type ? WORKPLACE[form.workplace_type as keyof typeof WORKPLACE] : ''],
                ['Employment type', form.employment_type ? EMPLOYMENT[form.employment_type as keyof typeof EMPLOYMENT] : ''],
                ['Salary range', form.salary_text.trim()],
                ['Description', form.description.trim()],
                ['Notes', form.notes.trim()],
              ] as const
            ).map(([label, value]) => (
              <div key={label} className="contents">
                <dt className="text-muted-foreground">{label}</dt>
                <dd className="break-words whitespace-pre-wrap">{value || <span className="text-muted-foreground">Not entered</span>}</dd>
              </div>
            ))}
            <dt className="text-muted-foreground">Built In address</dt>
            <dd className="break-all">{saved}</dd>
          </dl>
          <p className="text-xs text-muted-foreground">
            Only what you entered is saved, as a job from Built In (imported by hand, not an automatic discovery). Nothing is
            fetched from Built In.
          </p>
          {save.isError && (
            <Alert variant="destructive">
              <AlertTitle>The job was not imported</AlertTitle>
              <AlertDescription>{save.error.message}</AlertDescription>
            </Alert>
          )}
          <div className="flex gap-2">
            <Button type="button" variant="outline" onClick={() => setStep('details')} disabled={save.isPending}>
              Back
            </Button>
            <Button
              type="button"
              disabled={save.isPending}
              onClick={() =>
                save.mutate(request(), {
                  onSuccess: (created) => {
                    setJob(created)
                    setStep('done')
                  },
                })
              }
            >
              {save.isPending && <LoaderCircle className="animate-spin" data-icon="inline-start" />}
              Import job
            </Button>
          </div>
        </div>
      )}

      {step === 'done' && job && (
        <div className="space-y-2" data-testid="builtin-done">
          <Alert>
            <CircleCheck aria-hidden />
            <AlertTitle>Job imported</AlertTitle>
            <AlertDescription>
              <Link to={`/jobs/${job.id}`} onClick={onNavigate} className="font-medium hover:underline">
                {job.title} at {job.company}
              </Link>{' '}
              was saved from Built In. You can return to the listing from the job&apos;s page.
            </AlertDescription>
          </Alert>
          <Button type="button" variant="outline" onClick={reset}>
            Import another
          </Button>
        </div>
      )}
    </section>
  )
}
