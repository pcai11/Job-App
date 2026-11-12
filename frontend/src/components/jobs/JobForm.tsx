import type { ReactNode } from 'react'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import type { JobFormErrors, JobFormField, JobFormValues } from './jobFormModel'

interface FieldProps {
  id: string
  label: string
  required?: boolean
  hint?: string
  error?: string
  children: ReactNode
}

function Field({ id, label, required, hint, error, children }: FieldProps) {
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>
        {label}
        {required && (
          <span aria-hidden className="text-destructive">
            {' '}
            *
          </span>
        )}
      </Label>
      {children}
      {hint && !error && (
        <p id={`${id}-hint`} className="text-xs text-muted-foreground">
          {hint}
        </p>
      )}
      {error && (
        <p id={`${id}-error`} className="text-xs text-destructive">
          {error}
        </p>
      )}
    </div>
  )
}

interface JobFormProps {
  /** Prefix that keeps element ids unique if two forms are ever on screen. */
  idPrefix: string
  values: JobFormValues
  errors: JobFormErrors
  disabled?: boolean
  onChange: (field: JobFormField, value: string) => void
}

/** Controlled fields shared by the "add job" and "edit job" dialogs. */
export function JobForm({ idPrefix, values, errors, disabled, onChange }: JobFormProps) {
  const props = (field: JobFormField) => {
    const id = `${idPrefix}-${field}`
    const described = errors[field] ? `${id}-error` : `${id}-hint`
    return {
      id,
      value: values[field],
      disabled,
      'aria-invalid': errors[field] ? true : undefined,
      'aria-describedby': described,
      onChange: (event: { target: { value: string } }) => onChange(field, event.target.value),
    }
  }

  return (
    <div className="grid gap-4 sm:grid-cols-2">
      <Field id={`${idPrefix}-company`} label="Company" required error={errors.company}>
        <Input {...props('company')} autoComplete="off" />
      </Field>
      <Field id={`${idPrefix}-title`} label="Job title" required error={errors.title}>
        <Input {...props('title')} autoComplete="off" />
      </Field>
      <div className="sm:col-span-2">
        <Field
          id={`${idPrefix}-url`}
          label="Job posting URL"
          hint="Optional. Duplicate URLs are rejected."
          error={errors.url}
        >
          <Input {...props('url')} type="text" inputMode="url" placeholder="https://" />
        </Field>
      </div>
      <Field id={`${idPrefix}-location`} label="Location" error={errors.location}>
        <Input {...props('location')} autoComplete="off" />
      </Field>
      <Field id={`${idPrefix}-salary_text`} label="Salary" error={errors.salary_text}>
        <Input {...props('salary_text')} autoComplete="off" placeholder="e.g. $120k–$150k" />
      </Field>
      <div className="sm:col-span-2">
        <Field
          id={`${idPrefix}-description`}
          label="Job description"
          required
          hint="Paste the full posting text; this is what the AI match reads."
          error={errors.description}
        >
          <Textarea {...props('description')} rows={8} />
        </Field>
      </div>
      <div className="sm:col-span-2">
        <Field id={`${idPrefix}-notes`} label="Private notes" error={errors.notes}>
          <Textarea {...props('notes')} rows={3} />
        </Field>
      </div>
    </div>
  )
}
