import type { JobCreate, JobDetail, JobUpdate } from '@/api/types'

/** The job fields the form edits; satisfied by both `JobSummary` and `JobDetail`. */
export type EditableJob = Pick<
  JobDetail,
  'id' | 'company' | 'title' | 'url' | 'location' | 'salary_text' | 'description' | 'notes'
>

export interface JobFormValues {
  company: string
  title: string
  url: string
  location: string
  salary_text: string
  description: string
  notes: string
}

export type JobFormField = keyof JobFormValues
export type JobFormErrors = Partial<Record<JobFormField, string>>

export const EMPTY_JOB_FORM: JobFormValues = {
  company: '',
  title: '',
  url: '',
  location: '',
  salary_text: '',
  description: '',
  notes: '',
}

const OPTIONAL_FIELDS = ['url', 'location', 'salary_text', 'notes'] as const

export function valuesFromJob(job: EditableJob): JobFormValues {
  return {
    company: job.company,
    title: job.title,
    url: job.url ?? '',
    location: job.location ?? '',
    salary_text: job.salary_text ?? '',
    description: job.description,
    notes: job.notes ?? '',
  }
}

/**
 * Mirrors the backend's rules (company, title and description are required; the
 * URL must be http(s) without credentials) so mistakes are caught before a
 * request is sent. The server remains the source of truth.
 */
export function validateJobForm(values: JobFormValues): JobFormErrors {
  const errors: JobFormErrors = {}
  if (!values.company.trim()) errors.company = 'Company is required.'
  if (!values.title.trim()) errors.title = 'Job title is required.'
  if (!values.description.trim()) errors.description = 'Description is required.'

  const url = values.url.trim()
  if (url) {
    try {
      const parsed = new URL(url.includes('://') ? url : `https://${url}`)
      if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
        errors.url = 'The URL must start with http:// or https://.'
      } else if (parsed.username || parsed.password) {
        errors.url = 'The URL must not contain a username or password.'
      }
    } catch {
      errors.url = 'Enter a valid URL, for example https://example.com/jobs/123.'
    }
  }
  return errors
}

/** Blank optional fields become `null` so the API stores "no value". */
const blankToNull = (value: string) => value.trim() || null

export function toJobCreate(values: JobFormValues): JobCreate {
  return {
    company: values.company.trim(),
    title: values.title.trim(),
    url: blankToNull(values.url),
    location: blankToNull(values.location),
    salary_text: blankToNull(values.salary_text),
    description: values.description.trim(),
    notes: blankToNull(values.notes),
  }
}

/**
 * Only changed fields are sent. The API treats an omitted field as "leave alone"
 * and `null` as "clear", so this never overwrites data the user didn't touch.
 */
export function toJobUpdate(values: JobFormValues, original: EditableJob): JobUpdate {
  const update: JobUpdate = {}
  if (values.company.trim() !== original.company) update.company = values.company.trim()
  if (values.title.trim() !== original.title) update.title = values.title.trim()
  if (values.description.trim() !== original.description) {
    update.description = values.description.trim()
  }
  for (const field of OPTIONAL_FIELDS) {
    const next = blankToNull(values[field])
    if (next !== (original[field] ?? null)) update[field] = next
  }
  return update
}
