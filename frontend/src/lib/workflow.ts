import type { WorkflowStatus, WorkflowStep } from '@/api/types'
import type { Tone } from '@/lib/domain'

/**
 * Always shown beside the workflow. Submitting is not something this app does, so "submitted" is never a
 * state the dashboard can report as a success.
 */
export const SUBMITTED_NOTICE =
  'Application submitted: No. This app never submits an application. You review it and submit it yourself in the browser window.'

/** The state of the application as a whole, for the headline badge. */
export function workflowHeadline(workflow: WorkflowStatus): { label: string; tone: Tone } {
  switch (workflow.status) {
    case 'not_started':
      return { label: 'Not started', tone: 'neutral' }
    case 'in_progress':
      return {
        label: workflow.current_step ? `Step ${workflow.current_step.index} in progress` : 'In progress',
        tone: 'info',
      }
    case 'inspect_needed':
      return { label: 'Inspect again', tone: 'warning' }
    case 'awaiting_review':
      return { label: 'Final review reached', tone: 'info' }
    case 'manual_intervention':
      return { label: 'Manual intervention required', tone: 'serious' }
  }
}

/** The state of one step, for its badge. Skipped and completed are different things. */
export function stepState(step: WorkflowStep): { label: string; tone: Tone } {
  switch (step.state) {
    case 'completed':
      return { label: 'Step completed', tone: 'success' }
    case 'skipped':
      return { label: 'Step skipped', tone: 'neutral' }
    case 'final_review':
      return { label: 'Final review reached', tone: 'info' }
    case 'current':
      return { label: 'Current step', tone: 'info' }
  }
}

export function resumeLabel(resume: WorkflowStep['resume']): string {
  switch (resume) {
    case 'uploaded':
      return 'Resume uploaded'
    case 'unconfirmed':
      return 'Resume sent, not confirmed'
    case 'already_attached':
      return 'Resume was already attached'
    case 'none':
      return 'No resume uploaded on this step'
  }
}

export function stepNeedsAttention(step: WorkflowStep): boolean {
  return step.attention.length > 0
}

export interface WorkflowSummary {
  completed: number
  skipped: number
  needsAttention: number
}

/** Counts for the summary line: how many steps were completed, skipped, or need attention. */
export function summarizeSteps(steps: readonly WorkflowStep[]): WorkflowSummary {
  return {
    completed: steps.filter((s) => s.state === 'completed').length,
    skipped: steps.filter((s) => s.state === 'skipped').length,
    needsAttention: steps.filter(stepNeedsAttention).length,
  }
}

/** What a person must still decide before the step can be left: filling, uploading, or skipping them. */
export function isStepProcessed(step: WorkflowStep): boolean {
  return step.answers_filled + step.answers_skipped > 0 || step.resume !== 'none'
}

/** True when leaving the step means deliberately skipping something, so the dialog asks for that explicitly. */
export function needsSkipConfirmation(workflow: WorkflowStatus): boolean {
  const step = workflow.current_step
  if (!step) return false
  return (
    workflow.pending_answers.length > 0 ||
    workflow.pending_uploads.length > 0 ||
    !isStepProcessed(step)
  )
}

export interface AdvanceAvailability {
  enabled: boolean
  /** Why moving on is not possible right now, in words. Null when it is. */
  reason: string | null
}

/**
 * Whether the "next step" button may be used. The server re-checks everything against the live page and
 * refuses anything that is not safe; this only avoids a pointless click and says why.
 */
export function advanceAvailability(workflow: WorkflowStatus | undefined): AdvanceAvailability {
  if (!workflow || workflow.status === 'not_started') {
    return { enabled: false, reason: 'Open the application and inspect it first.' }
  }
  if (workflow.status === 'awaiting_review') {
    return {
      enabled: false,
      reason:
        'This looks like the final review page. The app stops here: the application has NOT been submitted, and this app never submits it.',
    }
  }
  if (!workflow.can_advance) {
    return {
      enabled: false,
      reason: workflow.advance_blockers[0] ?? 'The next step cannot be identified. Advance in the browser yourself.',
    }
  }
  return { enabled: true, reason: null }
}

/** Whether the shown inspection is the current one for the step, in words, for the status line. */
export function inspectionStatus(workflow: WorkflowStatus): string {
  if (workflow.status === 'not_started') return 'Not inspected yet'
  if (workflow.current_inspected) return 'Inspected: the page was read after the last change'
  return 'Needs a new inspection before anything is filled or uploaded'
}
