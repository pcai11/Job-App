import { describe, expect, it } from 'vitest'
import type { ApplicationInspection } from '@/api/types'
import { INSPECTION_MAX_AGE_MS } from '@/lib/autofill'
import {
  documentLabel,
  formatBytes,
  outcomeLabel,
  resumeTypeName,
  uploadAvailability,
} from '@/lib/uploads'

const NOW = Date.parse('2026-11-20T12:00:00Z')

function inspection(overrides: Partial<ApplicationInspection> = {}): ApplicationInspection {
  return {
    read_only: true,
    url: 'https://example.test/job',
    page_url: 'https://example.test/job',
    ats: 'unknown',
    opened_new_tab: false,
    form_found: true,
    fields: [],
    notes: [],
    inspected_at: new Date(NOW - 60_000).toISOString(),
    ...overrides,
  }
}

describe('formatBytes', () => {
  it('shows bytes, kilobytes and megabytes', () => {
    expect(formatBytes(512)).toBe('512 B')
    expect(formatBytes(69899)).toBe('68.3 KB')
    expect(formatBytes(1024 * 1024)).toBe('1.0 MB')
    expect(formatBytes(10 * 1024 * 1024 + 1)).toBe('10.0 MB')
  })
})

describe('uploadAvailability', () => {
  it('needs an inspection of this visit that found a form', () => {
    expect(uploadAvailability(undefined, NOW).enabled).toBe(false)
    expect(uploadAvailability(inspection({ form_found: false }), NOW).enabled).toBe(false)
    expect(uploadAvailability(inspection(), NOW)).toEqual({ enabled: true, reason: null })
  })

  it('refuses an inspection older than the shared limit, and an unreadable timestamp', () => {
    const old = inspection({ inspected_at: new Date(NOW - INSPECTION_MAX_AGE_MS - 1).toISOString() })
    expect(uploadAvailability(old, NOW).reason).toMatch(/more than 30 minutes old/)
    expect(uploadAvailability(inspection({ inspected_at: 'garbage' }), NOW).enabled).toBe(false)
    expect(uploadAvailability(inspection({ inspected_at: new Date(NOW - INSPECTION_MAX_AGE_MS).toISOString() }), NOW).enabled).toBe(true)
  })
})

describe('labels', () => {
  it('names the kinds of document, the file types and the outcomes', () => {
    expect(documentLabel({ document: 'resume' })).toBe('Resume field')
    expect(documentLabel({ document: 'cover_letter' })).toBe('Cover letter field')
    expect(documentLabel({ document: 'other' })).toBe('Other document')
    expect(resumeTypeName({ mime_type: 'application/pdf' })).toBe('PDF')
    expect(resumeTypeName({ mime_type: 'application/x-unknown' })).toBe('application/x-unknown')
    expect(outcomeLabel({ status: 'uploaded' })).toBe('Uploaded')
    expect(outcomeLabel({ status: 'unconfirmed' })).toBe('Sent, not confirmed')
    expect(outcomeLabel({ status: 'skipped' })).toBe('Not uploaded')
  })
})
