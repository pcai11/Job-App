import { useHealth } from '@/api/queries'
import { cn } from '@/lib/utils'

/** Live backend status: a coloured dot plus text, so it is not colour-only. */
export function ConnectionStatus() {
  const { data, isPending, isError } = useHealth()

  let dot = 'bg-muted-foreground'
  let text = 'Checking API…'
  let detail: string | undefined
  if (isError) {
    dot = 'bg-serious'
    text = 'API unreachable'
  } else if (data) {
    dot = 'bg-success'
    text = 'API connected'
    detail = data.openai_configured ? 'OpenAI key set' : 'No OpenAI key — matching disabled'
  }

  return (
    <div
      role="status"
      className="flex items-center gap-2 text-xs text-muted-foreground"
      title={detail}
    >
      <span className={cn('size-2 rounded-full', dot, isPending && 'animate-pulse')} aria-hidden />
      <span>{text}</span>
      {detail && <span className="hidden text-muted-foreground/70 md:inline">· {detail}</span>}
    </div>
  )
}
