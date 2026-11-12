import type { LucideIcon } from 'lucide-react'
import { Hammer } from 'lucide-react'
import type { ReactNode } from 'react'
import { EmptyState } from '@/components/common/EmptyState'
import { PageHeader } from '@/components/common/PageHeader'

interface ComingSoonPageProps {
  title: string
  description: string
  /** What the page will do, and what to use in the meantime. */
  detail: ReactNode
  icon?: LucideIcon
}

/** Honest placeholder for a route whose page is not built yet. */
export default function ComingSoonPage({
  title,
  description,
  detail,
  icon = Hammer,
}: ComingSoonPageProps) {
  return (
    <>
      <PageHeader title={title} description={description} />
      <EmptyState icon={icon} title="Not built yet" description={detail} />
    </>
  )
}
