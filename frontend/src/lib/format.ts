const integer = new Intl.NumberFormat('en-US')

export const formatCount = (value: number) => integer.format(value)

/** Scores are 1–10 with one decimal, as calculated by the backend. */
export const formatScore = (score: number) => score.toFixed(1)

const dateFormat = new Intl.DateTimeFormat('en-US', {
  year: 'numeric',
  month: 'short',
  day: 'numeric',
})
const dateTimeFormat = new Intl.DateTimeFormat('en-US', {
  year: 'numeric',
  month: 'short',
  day: 'numeric',
  hour: 'numeric',
  minute: '2-digit',
})

/** An ISO timestamp (e.g. `created_at`) as a local calendar date. */
export function formatDate(iso: string): string {
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? iso : dateFormat.format(date)
}

export function formatDateTime(iso: string): string {
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? iso : dateTimeFormat.format(date)
}

/** A `YYYY-MM-DD` date (e.g. `application_date`), shown without timezone shifts. */
export function formatCalendarDate(value: string): string {
  const [year, month, day] = value.split('-').map(Number)
  if (!year || !month || !day) return value
  return dateFormat.format(new Date(year, month - 1, day))
}

/** Returns the URL only if it is a safe http(s) link, otherwise null. */
export function safeHttpUrl(value: string | null | undefined): string | null {
  if (!value) return null
  try {
    const url = new URL(value.includes('://') ? value : `https://${value}`)
    return url.protocol === 'http:' || url.protocol === 'https:' ? url.href : null
  } catch {
    return null
  }
}
