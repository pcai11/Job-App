import { describe, expect, it } from 'vitest'
import type { WorkflowStatus } from '@/api/types'
import {
  SUBMITTED_NOTICE,
  advanceAvailability,
  isStepProcessed,
  needsSkipConfirmation,
  resumeLabel,
  stepState,
  summarizeSteps,
  workflowHeadline,
} from '@/lib/workflow'
import { step, workflow } from '@/test/workflowFixtures'

describe('workflowHeadline', () => {
  it('names each state of the application distinctly', () => {
    expect(workflowHeadline(workflow({ status: 'not_started', current_step: null })).label).toBe('Not started')
    expect(workflowHeadline(workflow()).label).toBe('Step 1 in progress')
    expect(workflowHeadline(workflow({ status: 'inspect_needed' })).label).toBe('Inspect again')
    expect(workflowHeadline(workflow({ status: 'awaiting_review' })).label).toBe('Final review reached')
    expect(workflowHeadline(workflow({ status: 'manual_intervention' })).label).toBe(
      'Manual intervention required',
    )
  })

  it('never calls anything submitted or successful', () => {
    const statuses: WorkflowStatus['status'][] = [
      'not_started',
      'in_progress',
      'inspect_needed',
      'awaiting_review',
      'manual_intervention',
    ]
    for (const status of statuses) {
      const { label, tone } = workflowHeadline(workflow({ status }))
      expect(label.toLowerCase()).not.toContain('submitted')
      expect(tone).not.toBe('success') // reaching the review page is not a success: nothing was submitted
    }
  })
})

describe('stepState', () => {
  it('tells completed, skipped, current and final-review steps apart', () => {
    expect(stepState(step({ state: 'completed' }))).toEqual({ label: 'Step completed', tone: 'success' })
    expect(stepState(step({ state: 'skipped' }))).toEqual({ label: 'Step skipped', tone: 'neutral' })
    expect(stepState(step({ state: 'current' })).label).toBe('Current step')
    expect(stepState(step({ state: 'final_review' })).label).toBe('Final review reached')
  })
})

describe('resumeLabel', () => {
  it('says what happened to the resume on a step', () => {
    expect(resumeLabel('none')).toMatch(/no resume/i)
    expect(resumeLabel('uploaded')).toBe('Resume uploaded')
    expect(resumeLabel('unconfirmed')).toMatch(/not confirmed/i)
    expect(resumeLabel('already_attached')).toMatch(/already attached/i)
  })
})

describe('summarizeSteps', () => {
  it('counts completed, skipped and attention steps', () => {
    const steps = [
      step({ index: 1, state: 'completed' }),
      step({ index: 2, state: 'skipped', attention: ['2 required field(s) were not filled by this app.'] }),
      step({ index: 3, state: 'final_review' }),
    ]
    expect(summarizeSteps(steps)).toEqual({ completed: 1, skipped: 1, needsAttention: 1 })
  })
})

describe('needsSkipConfirmation', () => {
  it('asks for an explicit skip when the step has not been dealt with', () => {
    expect(needsSkipConfirmation(workflow())).toBe(true)
  })

  it('does not ask when answers were filled and nothing is waiting', () => {
    const done = step({ answers_filled: 2 })
    expect(isStepProcessed(done)).toBe(true)
    expect(needsSkipConfirmation(workflow({ current_step: done, steps: [done] }))).toBe(false)
  })

  it('asks when approved answers or an upload are still waiting', () => {
    const done = step({ answers_filled: 2 })
    expect(needsSkipConfirmation(workflow({ current_step: done, pending_answers: ['Email'] }))).toBe(true)
    expect(needsSkipConfirmation(workflow({ current_step: done, pending_uploads: ['Resume/CV'] }))).toBe(true)
  })

  it('counts an uploaded resume as dealing with the step', () => {
    expect(isStepProcessed(step({ resume: 'uploaded' }))).toBe(true)
  })
})

describe('advanceAvailability', () => {
  it('is available only for a step with a verified next button', () => {
    expect(advanceAvailability(workflow())).toEqual({ enabled: true, reason: null })
  })

  it('explains why it is not available', () => {
    expect(advanceAvailability(undefined).enabled).toBe(false)
    expect(advanceAvailability(workflow({ status: 'not_started' })).reason).toMatch(/inspect/i)
    const blocked = advanceAvailability(
      workflow({ can_advance: false, advance_blockers: ['The page has both a Next button and a submit-style button.'] }),
    )
    expect(blocked).toEqual({ enabled: false, reason: 'The page has both a Next button and a submit-style button.' })
  })

  it('never offers to move on from a final review page and says nothing was submitted', () => {
    const review = advanceAvailability(workflow({ status: 'awaiting_review', can_advance: true }))
    expect(review.enabled).toBe(false)
    expect(review.reason).toContain('NOT been submitted')
  })
})

describe('the submitted notice', () => {
  it('always says no', () => {
    expect(SUBMITTED_NOTICE).toMatch(/submitted: no/i)
    expect(SUBMITTED_NOTICE).toMatch(/never submits/i)
  })
})
