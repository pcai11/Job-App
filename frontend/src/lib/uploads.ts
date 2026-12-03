import type { ApplicationInspection, ResumeInfo, UploadFieldInfo, UploadResult } from '@/api/types'
import { INSPECTION_MAX_AGE_MS } from '@/lib/autofill'

/** A file size the way a person reads it: `68.3 KB`, `1.2 MB`. */
export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

const TYPE_NAMES: Record<string, string> = {
  'application/pdf': 'PDF',
  'application/msword': 'Word (.doc)',
  'application/vnd.openxmlformats-officedocument.wordprocessingml.document': 'Word (.docx)',
  'application/rtf': 'RTF',
  'text/plain': 'Text',
}

/** The file's type in words, falling back to its MIME type. */
export function resumeTypeName(resume: Pick<ResumeInfo, 'mime_type'>): string {
  return TYPE_NAMES[resume.mime_type] ?? resume.mime_type
}

export interface UploadAvailability {
  enabled: boolean
  /** Why uploading is disabled, in words. Null when it is enabled. */
  reason: string | null
}

/**
 * Whether an upload button may be used. The server re-checks everything against the live page and
 * refuses an inspection older than 30 minutes; this only avoids a pointless click and says why.
 */
export function uploadAvailability(
  inspection: ApplicationInspection | undefined,
  now: number,
): UploadAvailability {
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

/** What kind of document a field asks for, for a badge. */
export function documentLabel(field: Pick<UploadFieldInfo, 'document'>): string {
  if (field.document === 'resume') return 'Resume field'
  if (field.document === 'cover_letter') return 'Cover letter field'
  return 'Other document'
}

/** One result in words, for the heading above its details. */
export function outcomeLabel(result: Pick<UploadResult, 'status'>): string {
  if (result.status === 'uploaded') return 'Uploaded'
  if (result.status === 'unconfirmed') return 'Sent, not confirmed'
  return 'Not uploaded'
}
