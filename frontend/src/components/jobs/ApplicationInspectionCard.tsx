import { FileSearch, ShieldCheck } from 'lucide-react'
import type { ApplicationInspection, FieldType, FormField } from '@/api/types'
import { EmptyState } from '@/components/common/EmptyState'
import { LoadingState } from '@/components/common/LoadingState'
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { TONE_CLASSES } from '@/lib/domain'
import { safeHttpUrl } from '@/lib/format'
import { cn } from '@/lib/utils'

// `Record<FieldType, …>` makes the compiler fail if the backend adds a field type and this
// table is not updated (after `npm run gen:api`).
const TYPE_LABELS: Record<FieldType, string> = {
  text: 'Text',
  email: 'Email',
  phone: 'Phone',
  url: 'URL',
  number: 'Number',
  date: 'Date',
  textarea: 'Long text',
  select: 'Dropdown',
  radio: 'Single choice',
  checkbox: 'Checkbox',
  file: 'File upload',
  other: 'Other',
}

const ATS_LABELS: Record<ApplicationInspection['ats'], string> = {
  greenhouse: 'Greenhouse',
  unknown: 'Unrecognised form',
}

function typeLabel(field: FormField): string {
  if (field.type === 'checkbox' && field.options.length > 0) return 'Checkboxes (pick several)'
  if (field.type === 'select' && field.multiple) return 'Dropdown (pick several)'
  if (field.type === 'select' && field.custom) return `Custom dropdown (${field.custom})`
  return TYPE_LABELS[field.type]
}

function FieldRow({ field }: { field: FormField }) {
  const identifier = field.name ?? field.id
  return (
    <li className="space-y-1.5 py-3 first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="font-medium break-words">{field.label}</span>
        {field.required ? (
          <Badge variant="outline" className={TONE_CLASSES.warning}>
            Required
          </Badge>
        ) : (
          <Badge variant="outline" className={TONE_CLASSES.neutral}>
            Optional
          </Badge>
        )}
        <Badge variant="outline">{typeLabel(field)}</Badge>
        {field.category === 'custom' && (
          <Badge variant="outline" className={TONE_CLASSES.info}>
            Custom question
          </Badge>
        )}
        {field.category === 'eeo' && (
          <Badge variant="outline" className={TONE_CLASSES.serious}>
            Voluntary self-identification
          </Badge>
        )}
      </div>

      {field.description && <p className="text-sm text-muted-foreground">{field.description}</p>}
      {field.accept && (
        <p className="text-sm text-muted-foreground">
          Accepts: <code>{field.accept}</code>
        </p>
      )}

      {field.options.length > 0 && (
        <details className="text-sm">
          <summary className="cursor-pointer text-muted-foreground">
            {field.options.length} {field.options.length === 1 ? 'choice' : 'choices'}
          </summary>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {field.options.map((option, index) => (
              <li key={`${index}-${option.value ?? option.label}`} className="break-words">
                {option.label}
              </li>
            ))}
          </ul>
        </details>
      )}
      {field.options_unavailable && !field.custom && (
        <p className="text-sm text-muted-foreground" data-testid="custom-unsupported">
          The choices appear only when the dropdown is opened, so they weren’t read. This kind of
          dropdown can’t be filled automatically (it needs an explicit combobox or listbox role and an
          id): choose it yourself.
        </p>
      )}
      {field.options_unavailable && field.custom && (
        <p className="text-sm text-muted-foreground" data-testid="custom-supported">
          The choices appear only when the dropdown is opened, so they weren’t read. Autofill can open
          it and pick an approved option that matches exactly; it never replaces an existing selection.
        </p>
      )}
      {field.custom === 'listbox' && (
        <p className="text-sm text-muted-foreground" data-testid="custom-listbox">
          A list of choices that is always visible: autofill clicks the one approved option and checks it.
        </p>
      )}

      {identifier && (
        <p className="text-xs break-all text-muted-foreground">
          Field <code>{identifier}</code>
        </p>
      )}
    </li>
  )
}

function Summary({ inspection }: { inspection: ApplicationInspection }) {
  const required = inspection.fields.filter((field) => field.required).length
  const link = safeHttpUrl(inspection.page_url)
  return (
    <div className="space-y-1 text-sm">
      <p>
        <span className="font-medium">{ATS_LABELS[inspection.ats]}</span>
        {inspection.form_found && (
          <>
            {' · '}
            {inspection.fields.length} {inspection.fields.length === 1 ? 'field' : 'fields'},{' '}
            {required} required
          </>
        )}
      </p>
      <p className="text-muted-foreground break-words">
        {inspection.opened_new_tab
          ? 'The page was opened in a new tab for this inspection.'
          : 'Read from the tab that was already open for this job.'}{' '}
        {link ? (
          <a href={link} target="_blank" rel="noopener noreferrer" className="text-primary hover:underline">
            {inspection.page_title || inspection.page_url}
          </a>
        ) : (
          (inspection.page_title ?? inspection.page_url)
        )}
      </p>
    </div>
  )
}

interface ApplicationInspectionCardProps {
  isPending: boolean
  error: Error | null
  data: ApplicationInspection | undefined
  className?: string
}

/**
 * The result of reading a job's application form. Strictly informational: nothing here
 * fills in, uploads, or submits anything, and the card says so.
 */
export function ApplicationInspectionCard({
  isPending,
  error,
  data,
  className,
}: ApplicationInspectionCardProps) {
  return (
    <Card className={className} aria-live="polite">
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          Application form
          <Badge variant="outline" className={TONE_CLASSES.success}>
            <ShieldCheck aria-hidden />
            Read-only inspection
          </Badge>
        </CardTitle>
        <CardDescription>
          What the application page asks for. Nothing was filled in, uploaded, or submitted.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        {isPending && (
          <>
            <LoadingState label="Reading the application form" rows={3} />
            <p className="text-sm text-muted-foreground">
              Opening the page if needed and reading its form. This can take several seconds.
            </p>
          </>
        )}

        {!isPending && error && (
          <Alert variant="destructive">
            <AlertTitle>Couldn’t inspect the application</AlertTitle>
            <AlertDescription>{error.message}</AlertDescription>
          </Alert>
        )}

        {!isPending && !error && data && (
          <>
            <Summary inspection={data} />
            {data.notes.length > 0 && (
              <Alert>
                <AlertTitle>Worth knowing</AlertTitle>
                <AlertDescription>
                  <ul className="list-disc space-y-1 pl-4">
                    {data.notes.map((note) => (
                      <li key={note}>{note}</li>
                    ))}
                  </ul>
                </AlertDescription>
              </Alert>
            )}
            {data.form_found ? (
              <ol className={cn('divide-y')}>
                {data.fields.map((field, index) => (
                  <FieldRow key={`${index}-${field.id ?? field.name ?? field.label}`} field={field} />
                ))}
              </ol>
            ) : (
              <EmptyState
                icon={FileSearch}
                className="py-8"
                title="No application form found"
                description="The page has no form fields to read. Check the browser window (you may need to sign in or click Apply), then inspect again."
              />
            )}
          </>
        )}
      </CardContent>
    </Card>
  )
}
