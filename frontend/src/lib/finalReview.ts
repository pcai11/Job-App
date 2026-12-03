import type { FieldValidation, ReadinessReport, UploadPlan, WorkflowStatus } from '@/api/types'
import type { Tone } from '@/lib/domain'
import { FIELD_STATUS_ORDER, READY_TITLE, sortedFields } from '@/lib/readiness'

/** A readiness check older than this describes a page whose inspection has expired (the server's rule). */
export const VALIDATION_MAX_AGE_MS = 30 * 60_000

// ----------------------------------------------------------------------------- is the check still current?

export type Freshness =
  | { state: 'current' }
  | { state: 'missing'; reason: string }
  | { state: 'stale'; reason: string }

/**
 * Whether the latest readiness check can still be shown as the state of the application. A check is never
 * assumed to be current: it is missing until one is run, and stale once the page was inspected again, the
 * application moved to another step, the inspection expired, or the check itself could not run.
 */
export function validationFreshness(
  report: ReadinessReport | null | undefined,
  workflow: WorkflowStatus | null | undefined,
  now: number = Date.now(),
): Freshness {
  if (!report) {
    return { state: 'missing', reason: 'No readiness check has been run for this application yet.' }
  }
  if (report.status === 'cannot_validate' || !report.validated_at) {
    return { state: 'stale', reason: `The last check could not run. ${report.message}` }
  }
  const checkedAt = Date.parse(report.validated_at)
  if (Number.isNaN(checkedAt) || now - checkedAt > VALIDATION_MAX_AGE_MS) {
    return { state: 'stale', reason: 'The last check is more than 30 minutes old, so the page may have changed.' }
  }
  if (workflow) {
    if (workflow.status === 'inspect_needed' || workflow.status === 'not_started' || !workflow.current_inspected) {
      return { state: 'stale', reason: 'The application page needs to be inspected again before it can be checked.' }
    }
    const inspectedAt = workflow.inspected_at ? Date.parse(workflow.inspected_at) : Number.NaN
    if (!Number.isNaN(inspectedAt) && inspectedAt > checkedAt) {
      return { state: 'stale', reason: 'The page was inspected again after the last check.' }
    }
    if (report.step_index != null && workflow.current_step && workflow.current_step.index !== report.step_index) {
      return { state: 'stale', reason: 'The application moved to a different step after the last check.' }
    }
  }
  return { state: 'current' }
}

/**
 * The headline for the whole review. Only a current `ready_for_review` check says "Ready for your review", and
 * never "ready to submit": the user reads the employer's page and submits it themselves.
 */
export function reviewHeadline(report: ReadinessReport | null | undefined, freshness: Freshness): { label: string; tone: Tone } {
  if (freshness.state === 'missing') return { label: 'Not validated yet', tone: 'neutral' }
  if (freshness.state === 'stale' || !report) return { label: 'Check out of date', tone: 'warning' }
  // An unreadable required field is never "ready", whatever the report says.
  const unreadableRequired = report.fields.some((f) => f.required && f.status === 'unsupported')
  return report.status === 'ready_for_review' && !unreadableRequired
    ? { label: READY_TITLE, tone: 'success' }
    : { label: 'Needs attention', tone: 'warning' }
}

// ----------------------------------------------------------------------------- fields

export type GroupId = 'personal' | 'contact' | 'education' | 'employment' | 'questions' | 'documents' | 'other'

export const GROUPS: { id: GroupId; title: string }[] = [
  { id: 'personal', title: 'Personal information' },
  { id: 'contact', title: 'Contact information' },
  { id: 'education', title: 'Education' },
  { id: 'employment', title: 'Employment' },
  { id: 'questions', title: 'Application questions' },
  { id: 'documents', title: 'Documents' },
  { id: 'other', title: 'Other fields' },
]

const EDUCATION = /\b(school|university|college|degree|education|gpa|graduat\w*|major|discipline|field of study)\b/i
const EMPLOYMENT = /\b(employer|company|job title|current title|work experience|employment|years of experience|current role)\b/i
const CONTACT = /\b(e-?mail|phone|mobile|telephone|address|city|state|zip|postal|country|location|linkedin|website|url|github|portfolio)\b/i
const PERSONAL = /\bname\b|\bpronouns?\b|\bpreferred\b/i
const QUESTION_TYPES = new Set(['radio', 'select', 'textarea', 'checkbox'])

/** Which section of the review a field belongs in: from its type and label only (a best-effort grouping). */
export function groupOf(field: FieldValidation): GroupId {
  if (field.field_type === 'file') return 'documents'
  if (EDUCATION.test(field.label)) return 'education'
  if (EMPLOYMENT.test(field.label)) return 'employment'
  if (CONTACT.test(field.label)) return 'contact'
  if (PERSONAL.test(field.label)) return 'personal'
  return QUESTION_TYPES.has(field.field_type) ? 'questions' : 'other'
}

export type Action = { level: 'fix' | 'check' | 'none'; text: string }

/** Whether the user has to do something about a field, and what. Verified and deliberately skipped fields need nothing. */
export function actionFor(field: FieldValidation): Action {
  switch (field.status) {
    case 'missing':
    case 'mismatch':
    case 'invalid':
      return { level: 'fix', text: 'Fix this in the browser window.' }
    case 'needs_review':
      return { level: 'check', text: 'Check this yourself in the browser window.' }
    case 'unsupported':
      return {
        level: 'check',
        text: field.required
          ? 'Required, and this app cannot read it: check it yourself.'
          : 'This app cannot read it: check it yourself if it matters.',
      }
    case 'skipped':
    case 'verified':
      return { level: 'none', text: 'Nothing to do.' }
  }
}

export interface FieldGroup {
  id: GroupId
  title: string
  fields: FieldValidation[]
  /** Fields in this section that need the user to fix or check something. */
  attention: number
}

/** Sections with something to do come first; inside a section, problems come before verified fields. */
export function groupFields(fields: FieldValidation[]): FieldGroup[] {
  const groups = GROUPS.map(({ id, title }) => {
    const members = sortedFields(fields.filter((field) => groupOf(field) === id))
    return { id, title, fields: members, attention: members.filter((f) => actionFor(f).level !== 'none').length }
  }).filter((group) => group.fields.length > 0)
  return groups.sort((a, b) => Number(b.attention > 0) - Number(a.attention > 0)) // stable: ties keep the section order
}

/** Fields only the user can confirm: populated-but-unverifiable and unreadable ones, required first. */
export function manualReviewItems(report: ReadinessReport): FieldValidation[] {
  return report.fields
    .filter((f) => f.status === 'needs_review' || f.status === 'unsupported')
    .sort((a, b) => Number(b.required) - Number(a.required) || FIELD_STATUS_ORDER.indexOf(a.status) - FIELD_STATUS_ORDER.indexOf(b.status))
}

// ----------------------------------------------------------------------------- documents

export interface DocumentItem {
  field: FieldValidation
  isResume: boolean
  /** What this means for the user, never claiming anything was submitted. */
  summary: string
}

const RESUME = /\b(resume|résumé|cv|curriculum vitae)\b/i

export function documentItems(report: ReadinessReport): DocumentItem[] {
  return report.fields
    .filter((f) => f.field_type === 'file')
    .map((field) => {
      const isResume = RESUME.test(field.label) && !/cover\s*letter/i.test(field.label)
      let summary = field.explanation
      if (isResume && field.status === 'verified') {
        summary = 'Your resume appears to be attached to the form (its name and size match). It is attached in the browser only: nothing has been submitted.'
      } else if (isResume && field.status === 'missing') {
        summary = 'No resume is attached to this field.'
      } else if (field.status === 'unsupported') {
        summary = `This app cannot check this upload: ${field.explanation}`
      }
      return { field, isResume, summary }
    })
    .sort((a, b) => Number(b.isResume) - Number(a.isResume))
}

/** The resume's file name for display, only when the profile's resume could be read. Never a path. */
export function resumeName(plan: UploadPlan | null | undefined): string | null {
  return plan?.resume?.name ?? null
}

// ----------------------------------------------------------------------------- workflow

export interface WorkflowReview {
  completed: number
  skipped: number
  currentLabel: string | null
  finalReviewDetected: boolean
  moreStepsMayRemain: boolean
  needsReinspection: boolean
}

export function workflowReview(workflow: WorkflowStatus | null | undefined): WorkflowReview {
  const steps = workflow?.steps ?? []
  const finalReviewDetected = workflow?.status === 'awaiting_review'
  return {
    completed: steps.filter((s) => s.state === 'completed').length,
    skipped: steps.filter((s) => s.state === 'skipped').length,
    currentLabel: workflow?.current_step ? `Step ${workflow.current_step.index}: ${workflow.current_step.label}` : null,
    finalReviewDetected,
    moreStepsMayRemain: workflow?.status === 'in_progress' && !finalReviewDetected,
    needsReinspection: !workflow || workflow.status === 'inspect_needed' || workflow.status === 'not_started' || !workflow.current_inspected,
  }
}

// ----------------------------------------------------------------------------- the user's own checklist

/** The final manual inspection. Ticking is the user's own confirmation: the app verifies none of it. */
export const CHECKLIST_ITEMS: { id: string; label: string }[] = [
  { id: 'personal', label: 'Personal information is correct.' },
  { id: 'history', label: 'Work experience and education are correct.' },
  { id: 'questions', label: 'Application questions are answered accurately.' },
  { id: 'choices', label: 'Required dropdowns and checkboxes are correct.' },
  { id: 'documents', label: 'Resume and other required documents are attached.' },
  { id: 'declarations', label: 'Any employer-specific declarations have been reviewed.' },
]
