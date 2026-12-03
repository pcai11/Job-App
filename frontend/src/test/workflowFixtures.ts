import type { WorkflowStatus, WorkflowStep } from '@/api/types'

export function step(overrides: Partial<WorkflowStep> = {}): WorkflowStep {
  return {
    index: 1,
    fingerprint: 'aaaaaaaaaaaaaaaa',
    label: 'Your details',
    page_url: 'https://boards.greenhouse.io/example/jobs/1',
    state: 'current',
    field_count: 4,
    required_count: 3,
    answers_filled: 0,
    answers_skipped: 0,
    resume: 'none',
    required_unfilled: 0,
    entered: 'start',
    attention: [],
    ...overrides,
  }
}

export function workflow(overrides: Partial<WorkflowStatus> = {}): WorkflowStatus {
  const current = step()
  return {
    job_id: 1,
    application_url: 'https://boards.greenhouse.io/example/jobs/1',
    status: 'in_progress',
    reason: null,
    message: 'Step 1 is inspected.',
    current_url: 'https://boards.greenhouse.io/example/jobs/1',
    current_step: current,
    steps: [current],
    current_inspected: true,
    inspected_at: '2026-11-20T12:00:00Z',
    final_review: null,
    next_control: { status: 'verified', label: 'Next', reason: null },
    can_advance: true,
    advance_blockers: [],
    pending_answers: [],
    pending_uploads: [],
    resume_uploaded: false,
    notes: [],
    submitted: false,
    submission_supported: false,
    manual_review_required: true,
    ...overrides,
  }
}
