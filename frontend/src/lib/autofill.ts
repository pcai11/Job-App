import type {
  ApplicationAnswer,
  ApplicationInspection,
  AutofillFieldResult,
  AutofillResult,
} from '@/api/types'

/** An inspection older than this is not trusted to describe the form that is on screen now. */
export const INSPECTION_MAX_AGE_MS = 30 * 60 * 1000

export interface AutofillAvailability {
  enabled: boolean
  /** Why the button is disabled, in words. Null when it is enabled. */
  reason: string | null
}

/** The answers autofill may use: approved, non-blank, and on the current form. */
export function approvedAnswers(answers: readonly ApplicationAnswer[]): ApplicationAnswer[] {
  return answers.filter((answer) => answer.eligible_for_autofill)
}

/**
 * Whether the "Fill Approved Answers" button may be used. The server re-checks everything
 * against the live page; this only avoids a pointless click and says why.
 */
export function autofillAvailability(
  answers: readonly ApplicationAnswer[],
  inspection: ApplicationInspection | undefined,
  now: number,
): AutofillAvailability {
  if (approvedAnswers(answers).length === 0) {
    return { enabled: false, reason: 'Approve at least one answer first.' }
  }
  if (!inspection || !inspection.form_found) {
    return {
      enabled: false,
      reason:
        'Inspect the application first (Open Application, then Inspect Application) so the form can be checked.',
    }
  }
  const inspectedAt = Date.parse(inspection.inspected_at)
  if (Number.isNaN(inspectedAt) || now - inspectedAt > INSPECTION_MAX_AGE_MS) {
    return {
      enabled: false,
      reason: 'The inspection is more than 30 minutes old. Inspect the application again.',
    }
  }
  return { enabled: true, reason: null }
}

/** Replace one field's outcome in a result (after the user confirmed replacing its text). */
export function mergeReplacement(result: AutofillResult, replacement: AutofillResult): AutofillResult {
  const fields = result.fields.map(
    (field) => replacement.fields.find((next) => next.field_key === field.field_key) ?? field,
  )
  const filled = fields.filter((field) => field.status === 'filled').length
  return { ...result, fields, filled, skipped: fields.length - filled }
}

/** Dropdowns and radio-button groups are chosen from the page's own list, not typed. */
export function isChoiceField(field: Pick<AutofillFieldResult, 'field_type'>): boolean {
  return field.field_type === 'select' || field.field_type === 'radio'
}

/** The kind of field, in words, for the kinds that are chosen from a list. Null for typed fields. */
export function choiceKindLabel(field: Pick<AutofillFieldResult, 'field_type' | 'custom'>): string | null {
  if (field.field_type === 'select' && field.custom) return 'Custom dropdown'
  if (field.field_type === 'select') return 'Dropdown'
  if (field.field_type === 'radio') return 'Radio buttons'
  if (field.field_type === 'checkbox') return 'Checkboxes'
  return null
}

/**
 * Legal, consent, certification and self-identification fields are never filled, whatever was approved: the user has
 * to read and answer them in the browser window themselves.
 */
export function needsManualAction(field: Pick<AutofillFieldResult, 'status' | 'code' | 'custom'>): boolean {
  if (field.status !== 'skipped') return false
  if (field.code === 'consent' || field.code === 'self_identification') return true
  // a custom dropdown that could not be chosen safely (ambiguous, stale, unverifiable...) is left for the user; one that
  // already has a selection is simply kept
  return Boolean(field.custom) && field.code !== 'already_selected' && field.code !== 'existing_selection'
}

/** The badge that says an existing value or selection was kept, or null when nothing was kept. */
export function keptLabel(field: Pick<AutofillFieldResult, 'status' | 'code'>): string | null {
  if (field.status !== 'skipped') return null
  if (field.code === 'already_selected') return 'Already selected'
  if (field.code === 'existing_selection') return 'Existing selection kept'
  if (field.code === 'existing_value') return 'Existing text kept'
  return null
}
