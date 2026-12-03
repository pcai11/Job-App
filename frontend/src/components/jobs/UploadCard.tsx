import { FileUp, ShieldAlert } from 'lucide-react'
import { useEffect, useState } from 'react'
import {
  useApplicationAnswers,
  useApplicationWorkflow,
  useUploadPlan,
  useUploadResume,
} from '@/api/queries'
import type { ApplicationInspection, ResumeInfo, UploadFieldInfo, UploadResult } from '@/api/types'
import { ConfirmDialog } from '@/components/common/ConfirmDialog'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { TONE_CLASSES } from '@/lib/domain'
import {
  documentLabel,
  formatBytes,
  outcomeLabel,
  resumeTypeName,
  uploadAvailability,
} from '@/lib/uploads'

const CLOCK_TICK_MS = 30_000

/** A pending upload: which field, and whether the user is agreeing to replace an attachment. */
interface Pending {
  field: UploadFieldInfo
  replace: boolean
  /** The resume was already attached earlier in this application: this is a second upload, not a replacement. */
  again?: boolean
}

function ResultNotice({ result }: { result: UploadResult }) {
  const tone =
    result.status === 'uploaded'
      ? TONE_CLASSES.success
      : result.status === 'unconfirmed'
        ? TONE_CLASSES.warning
        : TONE_CLASSES.neutral
  return (
    <div className="space-y-1" data-testid="upload-result">
      <Badge variant="outline" className={tone}>
        {outcomeLabel(result)}
      </Badge>
      {result.status === 'uploaded' && (
        <p className="text-sm break-words">
          {result.file_name} ({formatBytes(result.file_size)}) was attached to this field
          {result.replaced ? ', replacing the file that was there' : ''}. The application has NOT
          been submitted.
        </p>
      )}
      {result.reason && (
        <p className="text-sm break-words text-muted-foreground">{result.reason}</p>
      )}
    </div>
  )
}

function FieldRow({
  field,
  result,
  availability,
  busy,
  alreadyUploaded,
  onUpload,
}: {
  field: UploadFieldInfo
  result: UploadResult | undefined
  availability: { enabled: boolean; reason: string | null }
  busy: boolean
  /** The resume was already attached somewhere in this application (the server will not repeat it unasked). */
  alreadyUploaded: boolean
  onUpload: (pending: Pending) => void
}) {
  return (
    <li className="space-y-2 py-3 first:pt-0 last:pb-0" data-testid="upload-field">
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium break-words">{field.label}</span>
        <Badge variant="outline" className={field.required ? TONE_CLASSES.warning : TONE_CLASSES.neutral}>
          {field.required ? 'Required' : 'Optional'}
        </Badge>
        <Badge variant="outline">{documentLabel(field)}</Badge>
        {field.multiple && <Badge variant="outline">Accepts several files</Badge>}
        {field.accept && <Badge variant="outline">Accepts {field.accept}</Badge>}
      </div>
      {field.eligible ? (
        <div className="space-y-1">
          {(!result || result.status === 'skipped') && !(result?.can_replace) && (
            <Button
              size="sm"
              variant="outline"
              disabled={!availability.enabled || busy}
              onClick={() =>
                onUpload(
                  alreadyUploaded
                    ? { field, replace: true, again: true }
                    : { field, replace: false },
                )
              }
            >
              <FileUp data-icon="inline-start" />
              {alreadyUploaded ? 'Upload again…' : 'Upload resume…'}
            </Button>
          )}
          {!availability.enabled && !result && (
            <p className="text-sm text-muted-foreground">{availability.reason}</p>
          )}
        </div>
      ) : (
        <p className="text-sm break-words text-muted-foreground" data-testid="upload-skip-reason">
          Skipped: {field.reason}
        </p>
      )}
      {result && <ResultNotice result={result} />}
      {result?.can_replace && (
        <Button
          size="sm"
          variant="outline"
          disabled={!availability.enabled || busy}
          onClick={() => onUpload({ field, replace: true })}
        >
          Replace attachment…
        </Button>
      )}
    </li>
  )
}

function ResumeSummary({ resume }: { resume: ResumeInfo }) {
  return (
    <div className="rounded-md border p-3" data-testid="upload-resume">
      <p className="text-sm text-muted-foreground">Your resume (from your profile)</p>
      <p className="font-medium break-words">{resume.name}</p>
      <p className="text-sm text-muted-foreground">
        {formatBytes(resume.size)} · {resumeTypeName(resume)}
      </p>
    </div>
  )
}

interface UploadCardProps {
  jobId: number
  /** The latest inspection of this job's application page from this visit, if any. */
  inspection: ApplicationInspection | undefined
  className?: string
}

/**
 * The explicit "Upload resume" step. Each upload is a separate action the user confirms for one named
 * field: approving an answer is never approval to upload. It attaches the resume from the user's
 * profile to a standard file input of the open application and stops: nothing is submitted, and the
 * user reviews the form themselves. No file path is ever shown.
 */
export function UploadCard({ jobId, inspection, className }: UploadCardProps) {
  const review = useApplicationAnswers(jobId)
  const hasFileFields = (review.data?.answers ?? []).some((a) => a.field.type === 'file')
  const plan = useUploadPlan(jobId, hasFileFields)
  const upload = useUploadResume(jobId)
  const workflow = useApplicationWorkflow(jobId, hasFileFields)
  const alreadyUploaded = workflow.data?.resume_uploaded ?? false
  const [pending, setPending] = useState<Pending | null>(null)
  const [results, setResults] = useState<Record<string, UploadResult>>({})
  const [now, setNow] = useState(() => Date.now())

  // The inspection ages while the page stays open, so the buttons' state follows the clock.
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), CLOCK_TICK_MS)
    return () => clearInterval(timer)
  }, [])

  if (!hasFileFields) return null

  const availability = uploadAvailability(inspection, now)
  const resume = plan.data?.resume ?? null
  const busy = upload.isPending

  const confirm = () => {
    if (!pending || !resume) return
    const { field, replace } = pending
    upload.mutate(
      {
        confirm: true,
        field_key: field.field_key,
        file_name: resume.name,
        file_size: resume.size,
        file_sha256: resume.sha256,
        replace_existing: replace,
      },
      {
        onSuccess: (next) => {
          setResults((previous) => ({ ...previous, [field.field_key]: next }))
          setPending(null)
        },
      },
    )
  }

  const target = pending?.field
  return (
    <Card className={className} aria-live="polite">
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          Upload resume
          <Badge variant="outline" className={TONE_CLASSES.warning}>
            <ShieldAlert aria-hidden />
            Never submits
          </Badge>
        </CardTitle>
        <CardDescription>
          Attaches the resume from your profile to a standard file input of the application open in
          the job-agent browser window. Every upload needs its own confirmation: approving an answer
          is not permission to upload a file. Attaching a file is not submitting the application.
          Only resume fields are filled; custom upload buttons and drop zones are not supported.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {plan.isPending && <p className="text-sm text-muted-foreground">Checking your resume…</p>}
        {plan.isError && (
          <Alert variant="destructive">
            <AlertTitle>The upload options could not be loaded</AlertTitle>
            <AlertDescription>{plan.error.message}</AlertDescription>
          </Alert>
        )}
        {plan.data?.resume_problem && (
          <Alert variant="destructive" data-testid="upload-resume-problem">
            <AlertTitle>Your resume cannot be uploaded</AlertTitle>
            <AlertDescription>{plan.data.resume_problem.message}</AlertDescription>
          </Alert>
        )}
        {resume && <ResumeSummary resume={resume} />}
        {plan.data && (
          <ul className="divide-y" aria-label="Upload fields">
            {plan.data.fields.map((field) => (
              <FieldRow
                key={field.field_key}
                field={field}
                result={results[field.field_key]}
                availability={availability}
                busy={busy}
                alreadyUploaded={alreadyUploaded}
                onUpload={(next) => {
                  upload.reset()
                  setPending(next)
                }}
              />
            ))}
          </ul>
        )}
        {upload.isError && !pending && (
          <Alert variant="destructive">
            <AlertTitle>Nothing was uploaded</AlertTitle>
            <AlertDescription>{upload.error.message}</AlertDescription>
          </Alert>
        )}
      </CardContent>

      <ConfirmDialog
        open={pending !== null && !pending.replace}
        onOpenChange={(open) => !open && setPending(null)}
        title={`Upload your resume to “${target?.label ?? ''}”?`}
        description={
          resume ? (
            <>
              <strong className="break-words">{resume.name}</strong> ({formatBytes(resume.size)},{' '}
              {resumeTypeName(resume)}) will be attached to the field “{target?.label}” (
              {target?.required ? 'required' : 'optional'}) of the application open in the
              job-agent browser window. If the form already shows a file for this field, check it
              afterwards. Nothing is submitted; you review and submit the form yourself.
            </>
          ) : null
        }
        confirmLabel="Upload resume"
        confirmVariant="default"
        onConfirm={confirm}
        pending={busy}
        error={upload.isError ? upload.error.message : null}
      />
      <ConfirmDialog
        open={pending !== null && pending.replace}
        onOpenChange={(open) => !open && setPending(null)}
        title={pending?.again ? 'Upload your resume again?' : 'Replace the existing attachment?'}
        description={
          resume ? (
            pending?.again ? (
              <>
                Your resume was already attached earlier in this application. Attach{' '}
                <strong className="break-words">{resume.name}</strong> ({formatBytes(resume.size)})
                to “{target?.label}” as well? A file already in that field is replaced. Nothing is
                submitted.
              </>
            ) : (
              <>
                “{target?.label}” already has a file attached. Replace it with{' '}
                <strong className="break-words">{resume.name}</strong> ({formatBytes(resume.size)})?
                The file that is there now will be removed from this field. Nothing is submitted.
              </>
            )
          ) : null
        }
        confirmLabel={pending?.again ? 'Upload again' : 'Replace attachment'}
        confirmVariant="default"
        onConfirm={confirm}
        pending={busy}
        error={upload.isError ? upload.error.message : null}
      />
    </Card>
  )
}
