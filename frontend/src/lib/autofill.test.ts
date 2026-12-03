import { describe, expect, it } from 'vitest'
import type { ApplicationAnswer, ApplicationInspection, AutofillResult } from '@/api/types'
import {
  INSPECTION_MAX_AGE_MS,
  approvedAnswers,
  autofillAvailability,
  choiceKindLabel,
  needsManualAction,
  isChoiceField,
  keptLabel,
  mergeReplacement,
} from '@/lib/autofill'

const NOW = Date.parse('2026-11-20T12:00:00Z')

function answer(overrides: Partial<ApplicationAnswer> = {}): ApplicationAnswer {
  return {
    id: 1,
    job_id: 1,
    field_key: 'email|email',
    field: { label: 'Email', type: 'email', required: true, category: 'standard', options: [], options_unavailable: false, multiple: false },
    answer: 'alex@example.test',
    proposed_answer: 'alex@example.test',
    source: 'profile',
    source_detail: 'personal.email',
    reason: null,
    status: 'approved',
    edited: false,
    eeo: false,
    sensitive: false,
    on_form: true,
    created_at: '2026-11-20T10:00:00Z',
    updated_at: '2026-11-20T10:00:00Z',
    approved_at: '2026-11-20T10:05:00Z',
    eligible_for_autofill: true,
    ...overrides,
  }
}

function inspection(overrides: Partial<ApplicationInspection> = {}): ApplicationInspection {
  return {
    read_only: true,
    url: 'https://boards.greenhouse.io/example/jobs/1',
    page_url: 'https://boards.greenhouse.io/example/jobs/1',
    ats: 'greenhouse',
    opened_new_tab: false,
    form_found: true,
    fields: [],
    notes: [],
    inspected_at: new Date(NOW - 60_000).toISOString(),
    ...overrides,
  }
}

describe('autofillAvailability', () => {
  it('is enabled with an approved answer and a fresh inspection', () => {
    expect(autofillAvailability([answer()], inspection(), NOW)).toEqual({ enabled: true, reason: null })
  })

  it('is disabled, with the reason, when nothing is approved', () => {
    const none = autofillAvailability([], inspection(), NOW)
    expect(none.enabled).toBe(false)
    expect(none.reason).toMatch(/approve at least one answer/i)
  })

  it('does not count pending, rejected, revoked or off-form answers', () => {
    const answers = [
      answer({ id: 1, status: 'pending', eligible_for_autofill: false }),
      answer({ id: 2, status: 'rejected', eligible_for_autofill: false }),
      answer({ id: 3, on_form: false, eligible_for_autofill: false }),
    ]
    expect(approvedAnswers(answers)).toEqual([])
    expect(autofillAvailability(answers, inspection(), NOW).enabled).toBe(false)
  })

  it('is disabled without an inspection from this visit', () => {
    const state = autofillAvailability([answer()], undefined, NOW)
    expect(state.enabled).toBe(false)
    expect(state.reason).toMatch(/inspect the application first/i)
  })

  it('is disabled when the inspection found no form', () => {
    expect(autofillAvailability([answer()], inspection({ form_found: false }), NOW).enabled).toBe(false)
  })

  it('is disabled once the inspection is stale, and enabled right up to the limit', () => {
    const justFresh = inspection({ inspected_at: new Date(NOW - INSPECTION_MAX_AGE_MS).toISOString() })
    const stale = inspection({ inspected_at: new Date(NOW - INSPECTION_MAX_AGE_MS - 1000).toISOString() })
    expect(autofillAvailability([answer()], justFresh, NOW).enabled).toBe(true)
    const state = autofillAvailability([answer()], stale, NOW)
    expect(state.enabled).toBe(false)
    expect(state.reason).toMatch(/more than 30 minutes old/i)
  })

  it('treats an unreadable inspection time as stale', () => {
    expect(autofillAvailability([answer()], inspection({ inspected_at: 'yesterday-ish' }), NOW).enabled).toBe(false)
  })
})

describe('mergeReplacement', () => {
  const field = (key: string, status: 'filled' | 'skipped', extra = {}) => ({
    answer_id: 1,
    field_key: key,
    label: key,
    field_type: 'text' as const,
    status,
    code: status === 'skipped' ? ('existing_value' as const) : null,
    reason: null,
    sensitive: false,
    can_replace: status === 'skipped',
    ...extra,
  })
  const base = (fields: AutofillResult['fields']): AutofillResult => ({
    considered: fields.length,
    filled: fields.filter((f) => f.status === 'filled').length,
    skipped: fields.filter((f) => f.status === 'skipped').length,
    fields,
    manual_review_required: true,
    submitted: false,
  })

  it('replaces only the named field and recounts', () => {
    const before = base([field('a', 'filled'), field('b', 'skipped')])
    const after = mergeReplacement(before, base([field('b', 'filled', { can_replace: false })]))
    expect(after.fields.map((f) => [f.field_key, f.status])).toEqual([['a', 'filled'], ['b', 'filled']])
    expect([after.filled, after.skipped, after.considered]).toEqual([2, 0, 2])
    expect(after.submitted).toBe(false)
  })

  it('keeps a field the replacement run did not mention', () => {
    const before = base([field('a', 'skipped'), field('b', 'skipped')])
    const after = mergeReplacement(before, base([field('a', 'filled')]))
    expect(after.fields.map((f) => f.status)).toEqual(['filled', 'skipped'])
  })
})

describe('choice fields', () => {
  it('recognises dropdowns and radio groups and names them', () => {
    expect([isChoiceField({ field_type: 'select' }), isChoiceField({ field_type: 'radio' })]).toEqual([true, true])
    expect(
      (['text', 'email', 'phone', 'url', 'textarea', 'checkbox', 'file'] as const).some((field_type) =>
        isChoiceField({ field_type }),
      ),
    ).toBe(false)
    expect(choiceKindLabel({ field_type: 'select' })).toBe('Dropdown')
    expect(choiceKindLabel({ field_type: 'radio' })).toBe('Radio buttons')
    expect(choiceKindLabel({ field_type: 'checkbox' })).toBe('Checkboxes')
    expect(choiceKindLabel({ field_type: 'select', custom: 'combobox' })).toBe('Custom dropdown')
    expect(choiceKindLabel({ field_type: 'select', custom: null })).toBe('Dropdown')
    expect(choiceKindLabel({ field_type: 'text' })).toBeNull()
  })

  it('says when an existing selection or text was kept, and only for skipped fields', () => {
    expect(keptLabel({ status: 'skipped', code: 'existing_selection' })).toBe('Existing selection kept')
    expect(keptLabel({ status: 'skipped', code: 'already_selected' })).toBe('Already selected')
    expect(keptLabel({ status: 'skipped', code: 'existing_value' })).toBe('Existing text kept')
    expect(keptLabel({ status: 'skipped', code: 'no_matching_option' })).toBeNull()
    expect(keptLabel({ status: 'filled', code: null })).toBeNull()
  })
})

describe('needsManualAction', () => {
  it('flags the legal, consent and demographic fields that are never filled', () => {
    expect(needsManualAction({ status: 'skipped', code: 'consent' })).toBe(true)
    expect(needsManualAction({ status: 'skipped', code: 'self_identification' })).toBe(true)
    expect(needsManualAction({ status: 'skipped', code: 'no_matching_option' })).toBe(false)
    expect(needsManualAction({ status: 'filled', code: null })).toBe(false)
    // a custom dropdown that could not be chosen safely is left for the user; a kept selection is not a problem
    expect(needsManualAction({ status: 'skipped', code: 'failed', custom: 'combobox' })).toBe(true)
    expect(needsManualAction({ status: 'skipped', code: 'ambiguous_option', custom: 'listbox' })).toBe(true)
    expect(needsManualAction({ status: 'skipped', code: 'existing_selection', custom: 'combobox' })).toBe(false)
    expect(needsManualAction({ status: 'skipped', code: 'already_selected', custom: 'combobox' })).toBe(false)
    expect(needsManualAction({ status: 'skipped', code: 'failed', custom: null })).toBe(false)
  })
})
