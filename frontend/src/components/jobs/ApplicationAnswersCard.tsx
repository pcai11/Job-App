import {
  Ban,
  Check,
  ClipboardCheck,
  LoaderCircle,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  Trash2,
  Undo2,
  X,
} from 'lucide-react'
import { useState } from 'react'
import {
  useApplicationAnswers,
  useClearApplicationAnswers,
  useGenerateApplicationAnswer,
  useHealth,
  usePrepareApplicationAnswers,
  useUpdateApplicationAnswer,
} from '@/api/queries'
import type {
  AnswerSource,
  AnswerStatus,
  ApplicationAnswer,
  ApplicationInspection,
} from '@/api/types'
import { ConfirmDialog } from '@/components/common/ConfirmDialog'
import { LoadingState } from '@/components/common/LoadingState'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { TONE_CLASSES } from '@/lib/domain'
import type { Tone } from '@/lib/domain'

// `Record<…>` makes the compiler fail if the backend adds a status or source and these
// tables are not updated (after `npm run gen:api`).
const STATUS_META: Record<AnswerStatus, { label: string; tone: Tone }> = {
  pending: { label: 'Not approved', tone: 'warning' },
  approved: { label: 'Approved', tone: 'success' },
  rejected: { label: 'Rejected', tone: 'serious' },
  excluded: { label: 'Excluded', tone: 'neutral' },
}

const SOURCE_META: Record<AnswerSource, { label: string; tone: Tone }> = {
  profile: { label: 'Direct profile match', tone: 'success' },
  generated: { label: 'AI-generated draft', tone: 'info' },
  manual: { label: 'Written by you', tone: 'neutral' },
  none: { label: 'Unmatched', tone: 'neutral' },
}

const SELECT_CLASS =
  'h-8 w-full min-w-0 rounded-lg border border-input bg-transparent px-2 py-1 text-sm outline-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-input/30'

/** Why this field has no answer box at all, if it has none. */
function notAnswerable(answer: ApplicationAnswer): string | null {
  const { field } = answer
  if (field.type === 'file') return 'File uploads (resume, cover letter) are not handled in this step.'
  if (field.type === 'checkbox' && field.options.length === 0)
    return 'Confirmation checkboxes are never answered automatically.'
  return null
}

function canSuggest(answer: ApplicationAnswer): boolean {
  return (
    (answer.field.type === 'text' || answer.field.type === 'textarea') &&
    answer.field.category === 'custom' && // the employer's own questions, not name/email/etc.
    !answer.eeo &&
    !answer.sensitive &&
    answer.status !== 'approved' &&
    answer.status !== 'excluded' &&
    (answer.answer === '' || answer.source === 'generated')
  )
}

function AnswerInput({
  answer,
  value,
  onChange,
  disabled,
  id,
}: {
  answer: ApplicationAnswer
  value: string
  onChange: (value: string) => void
  disabled: boolean
  id: string
}) {
  const { field } = answer
  const label = `Answer for ${field.label}`
  if (field.options.length > 0 && !field.multiple) {
    const known = field.options.some((option) => option.label === value)
    return (
      <select
        id={id}
        aria-label={label}
        className={SELECT_CLASS}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        disabled={disabled}
      >
        <option value="">— no answer —</option>
        {!known && value !== '' && <option value={value}>{value}</option>}
        {field.options.map((option, index) => (
          <option key={`${index}-${option.label}`} value={option.label}>
            {option.label}
          </option>
        ))}
      </select>
    )
  }
  if (field.type === 'textarea') {
    return (
      <Textarea
        id={id}
        aria-label={label}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        disabled={disabled}
        rows={4}
      />
    )
  }
  return (
    <>
      <Input
        id={id}
        aria-label={label}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        disabled={disabled}
      />
      {field.options.length > 0 && (
        <p className="text-xs text-muted-foreground">
          Separate choices with “;”. Choices: {field.options.map((option) => option.label).join(', ')}
        </p>
      )}
    </>
  )
}

function AnswerRow({ jobId, answer }: { jobId: number; answer: ApplicationAnswer }) {
  const [draft, setDraft] = useState(answer.answer)
  const update = useUpdateApplicationAnswer(jobId)
  const generate = useGenerateApplicationAnswer(jobId)
  const health = useHealth()

  const { field } = answer
  const status = STATUS_META[answer.status]
  const source = SOURCE_META[answer.source]
  const dirty = draft.trim() !== answer.answer
  const busy = update.isPending || generate.isPending
  const blocked = notAnswerable(answer)
  const excluded = answer.status === 'excluded'
  const inputId = `answer-${answer.id}`
  const error = update.error ?? generate.error

  const send = (body: { answer?: string; status?: AnswerStatus }) => {
    generate.reset()
    update.mutate({ answerId: answer.id, update: body })
  }

  return (
    <li className="space-y-2 py-4 first:pt-0 last:pb-0" data-testid="answer-row">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <label htmlFor={inputId} className="font-medium break-words">
          {field.label}
        </label>
        <Badge variant="outline" className={TONE_CLASSES[status.tone]}>
          {status.label}
        </Badge>
        <Badge variant="outline" className={TONE_CLASSES[source.tone]}>
          {source.label}
        </Badge>
        {answer.edited && answer.source !== 'manual' && <Badge variant="outline">Edited by you</Badge>}
        <Badge variant="outline" className={field.required ? TONE_CLASSES.warning : TONE_CLASSES.neutral}>
          {field.required ? 'Required' : 'Optional'}
        </Badge>
        {answer.eeo && (
          <Badge variant="outline" className={TONE_CLASSES.serious}>
            Voluntary self-identification
          </Badge>
        )}
        {answer.sensitive && (
          <Badge variant="outline" className={TONE_CLASSES.serious}>
            Legal / work authorization
          </Badge>
        )}
        {!answer.on_form && (
          <Badge variant="outline" className={TONE_CLASSES.neutral}>
            Not on the last inspected form
          </Badge>
        )}
      </div>

      {answer.source_detail && answer.source === 'profile' && (
        <p className="text-xs text-muted-foreground">
          Source: <code>{answer.source_detail}</code> in your profile
        </p>
      )}
      {answer.source_detail && answer.source === 'generated' && (
        <p className="text-xs break-words text-muted-foreground">{answer.source_detail}</p>
      )}

      {blocked ? (
        <p className="text-sm text-muted-foreground">{blocked}</p>
      ) : excluded ? (
        <div className="flex flex-wrap items-center gap-3">
          <p className="text-sm text-muted-foreground">
            Excluded: this question is never answered automatically.
          </p>
          <Button size="sm" variant="outline" disabled={busy} onClick={() => send({ status: 'pending' })}>
            Include it to answer it myself
          </Button>
        </div>
      ) : (
        <>
          <AnswerInput
            answer={answer}
            id={inputId}
            value={draft}
            onChange={setDraft}
            disabled={busy}
          />
          <div className="flex flex-wrap items-center gap-2">
            {answer.status !== 'approved' && (
              <Button
                size="sm"
                disabled={busy || draft.trim() === ''}
                onClick={() => send({ ...(dirty ? { answer: draft } : {}), status: 'approved' })}
              >
                {update.isPending ? (
                  <LoaderCircle className="animate-spin" data-icon="inline-start" />
                ) : (
                  <Check data-icon="inline-start" />
                )}
                Approve{dirty ? ' this text' : ''}
              </Button>
            )}
            {dirty && (
              <Button size="sm" variant="outline" disabled={busy} onClick={() => send({ answer: draft })}>
                Save changes
                {answer.status === 'approved' ? ' (revokes approval)' : ''}
              </Button>
            )}
            {answer.status === 'approved' && (
              <Button size="sm" variant="outline" disabled={busy} onClick={() => send({ status: 'pending' })}>
                <Undo2 data-icon="inline-start" />
                Revoke approval
              </Button>
            )}
            {answer.status === 'rejected' ? (
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => send({ status: 'pending' })}>
                <Undo2 data-icon="inline-start" />
                Undo rejection
              </Button>
            ) : (
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => send({ status: 'rejected' })}>
                <X data-icon="inline-start" />
                Reject
              </Button>
            )}
            {answer.edited && answer.proposed_answer !== '' && draft !== answer.proposed_answer && (
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => setDraft(answer.proposed_answer)}>
                <RotateCcw data-icon="inline-start" />
                Use the suggestion
              </Button>
            )}
            {canSuggest(answer) && (
              <Button
                size="sm"
                variant="outline"
                disabled={busy || health.data?.openai_configured === false}
                title={
                  health.data?.openai_configured === false
                    ? 'The server has no OpenAI API key (OPENAI_API_KEY).'
                    : 'Draft an answer from your profile only. It stays unapproved until you approve it.'
                }
                onClick={() => {
                  update.reset()
                  generate.mutate(answer.id)
                }}
              >
                {generate.isPending ? (
                  <LoaderCircle className="animate-spin" data-icon="inline-start" />
                ) : (
                  <Sparkles data-icon="inline-start" />
                )}
                {answer.source === 'generated' ? 'Regenerate with AI' : 'Suggest with AI'}
              </Button>
            )}
            {answer.eeo && answer.status === 'pending' && (
              <Button size="sm" variant="ghost" disabled={busy} onClick={() => send({ status: 'excluded' })}>
                <Ban data-icon="inline-start" />
                Exclude again
              </Button>
            )}
          </div>
        </>
      )}

      {answer.reason && !blocked && (
        <p
          className={
            answer.source === 'generated'
              ? 'text-sm break-words text-warning'
              : 'text-sm break-words text-muted-foreground'
          }
        >
          {answer.reason}
        </p>
      )}
      {error && (
        <Alert variant="destructive">
          <AlertTitle>That didn’t work</AlertTitle>
          <AlertDescription>{error.message}</AlertDescription>
        </Alert>
      )}
    </li>
  )
}

function Summary({ answers }: { answers: ApplicationAnswer[] }) {
  const count = (test: (a: ApplicationAnswer) => boolean) => answers.filter(test).length
  const parts = [
    `${count((a) => a.status === 'approved')} approved`,
    `${count((a) => a.status === 'pending' && a.answer !== '')} suggested, not approved`,
    `${count((a) => a.status === 'pending' && a.answer === '' && a.field.type !== 'file')} unmatched or blank`,
    `${count((a) => a.status === 'rejected')} rejected`,
    `${count((a) => a.status === 'excluded')} excluded`,
  ]
  return <p className="text-sm text-muted-foreground">{parts.join(' · ')}</p>
}

interface ApplicationAnswersCardProps {
  jobId: number
  /** The latest inspection of this job's application page, if one was run in this visit. */
  inspection: ApplicationInspection | undefined
  className?: string
}

/**
 * Review and approval of the answers proposed for a job's application form. This only records
 * decisions: nothing is typed into the application, uploaded, or submitted, and only answers
 * the user approves become eligible for a later autofill step.
 */
export function ApplicationAnswersCard({ jobId, inspection, className }: ApplicationAnswersCardProps) {
  const review = useApplicationAnswers(jobId)
  const prepare = usePrepareApplicationAnswers(jobId)
  const clear = useClearApplicationAnswers(jobId)
  const [clearOpen, setClearOpen] = useState(false)

  const answers = review.data?.answers ?? []
  const inspectable = inspection !== undefined && inspection.fields.length > 0
  if (!review.isPending && answers.length === 0 && !inspectable && !review.isError) return null

  return (
    <Card className={className}>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          Answers for review
          <Badge variant="outline" className={TONE_CLASSES.success}>
            <ShieldCheck aria-hidden />
            Approving fills nothing
          </Badge>
        </CardTitle>
        <CardDescription>
          Suggested answers from your profile. Approving only records your decision: nothing is typed
          into the application, uploaded, or submitted here. Only answers you approve can be typed in
          by “Fill approved answers” below, and editing an approved answer revokes its approval.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="flex flex-wrap items-center gap-2">
          {inspectable && (
            <Button
              size="sm"
              variant={answers.length === 0 ? 'default' : 'outline'}
              disabled={prepare.isPending}
              onClick={() => prepare.mutate(inspection)}
            >
              {prepare.isPending ? (
                <LoaderCircle className="animate-spin" data-icon="inline-start" />
              ) : (
                <ClipboardCheck data-icon="inline-start" />
              )}
              {answers.length === 0 ? 'Prepare answers from my profile' : 'Refresh from this inspection'}
            </Button>
          )}
          {answers.length > 0 && (
            <Button
              size="sm"
              variant="ghost"
              className="text-destructive hover:text-destructive"
              onClick={() => {
                clear.reset()
                setClearOpen(true)
              }}
            >
              <Trash2 data-icon="inline-start" />
              Clear all
            </Button>
          )}
        </div>

        {prepare.isError && (
          <Alert variant="destructive">
            <AlertTitle>Couldn’t prepare the answers</AlertTitle>
            <AlertDescription>{prepare.error.message}</AlertDescription>
          </Alert>
        )}
        {review.isPending && <LoadingState label="Loading saved answers" rows={2} />}
        {review.isError && (
          <Alert variant="destructive">
            <AlertTitle>Couldn’t load the saved answers</AlertTitle>
            <AlertDescription>{review.error.message}</AlertDescription>
          </Alert>
        )}

        {answers.length > 0 && (
          <>
            <Summary answers={answers} />
            <ol className="divide-y">
              {answers.map((answer) => (
                // Remount after each saved change so the draft box shows what is stored.
                <AnswerRow key={`${answer.id}-${answer.updated_at}`} jobId={jobId} answer={answer} />
              ))}
            </ol>
          </>
        )}
        {!review.isPending && answers.length === 0 && inspectable && (
          <p className="text-sm text-muted-foreground">
            No answers prepared yet. Preparing matches the {inspection.fields.length} inspected fields
            to your profile; it saves the suggestions here and approves none of them.
          </p>
        )}
      </CardContent>

      <ConfirmDialog
        open={clearOpen}
        onOpenChange={setClearOpen}
        title="Clear all prepared answers?"
        description="This deletes the suggestions, your edits and your approvals for this job. Your profile is not changed."
        confirmLabel="Clear answers"
        onConfirm={() => clear.mutate(undefined, { onSuccess: () => setClearOpen(false) })}
        pending={clear.isPending}
        error={clear.error?.message}
      />
    </Card>
  )
}
