import type { ApplicationStatus } from '@/api/types'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { STATUS_META, STATUS_ORDER } from '@/lib/domain'

interface StatusSelectProps {
  value: ApplicationStatus
  onChange: (status: ApplicationStatus) => void
  disabled?: boolean
  className?: string
}

/** Application status picker over every status the backend allows. */
export function StatusSelect({ value, onChange, disabled, className }: StatusSelectProps) {
  return (
    <Select
      value={value}
      onValueChange={(next) => onChange(next as ApplicationStatus)}
      disabled={disabled}
    >
      <SelectTrigger className={className} aria-label="Application status">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {STATUS_ORDER.map((status) => (
          <SelectItem key={status} value={status}>
            {STATUS_META[status].label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}
