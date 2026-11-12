import { Menu } from 'lucide-react'
import { useLocation } from 'react-router-dom'
import { Button } from '@/components/ui/button'
import { ConnectionStatus } from './ConnectionStatus'
import { NAV_ITEMS } from './nav'

interface HeaderProps {
  onMenuClick: () => void
}

export function Header({ onMenuClick }: HeaderProps) {
  const { pathname } = useLocation()
  const section = NAV_ITEMS.find(({ to, end }) =>
    end ? pathname === to : pathname === to || pathname.startsWith(`${to}/`),
  )

  return (
    <header className="sticky top-0 z-30 flex h-14 items-center gap-3 border-b bg-background/80 px-4 backdrop-blur sm:px-6 lg:px-8">
      <Button
        variant="ghost"
        size="icon"
        className="lg:hidden"
        aria-label="Open navigation"
        onClick={onMenuClick}
      >
        <Menu />
      </Button>
      <span className="text-sm font-semibold lg:hidden">Job Agent</span>
      <span className="hidden text-sm text-muted-foreground lg:block">
        {section?.label ?? 'Not found'}
      </span>
      <div className="ml-auto">
        <ConnectionStatus />
      </div>
    </header>
  )
}
