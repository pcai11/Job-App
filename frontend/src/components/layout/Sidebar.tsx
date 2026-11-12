import { BriefcaseBusiness } from 'lucide-react'
import { NavLink } from 'react-router-dom'
import { cn } from '@/lib/utils'
import { NAV_ITEMS } from './nav'

interface SidebarProps {
  /** Called after a link is chosen (used to close the mobile drawer). */
  onNavigate?: () => void
}

/** Sidebar body, shared by the fixed desktop sidebar and the mobile drawer. */
export function Sidebar({ onNavigate }: SidebarProps) {
  return (
    <div className="flex h-full flex-col gap-6 p-4">
      <div className="flex items-center gap-3 px-2 pt-1">
        <div className="grid size-9 place-items-center rounded-lg bg-primary text-primary-foreground">
          <BriefcaseBusiness className="size-5" aria-hidden />
        </div>
        <div>
          <p className="text-sm leading-none font-semibold">Job Agent</p>
          <p className="mt-1 text-xs text-muted-foreground">Local workspace</p>
        </div>
      </div>

      <nav aria-label="Main" className="flex flex-1 flex-col gap-1">
        {NAV_ITEMS.map(({ to, label, icon: Icon, end }) => (
          <NavLink
            key={to}
            to={to}
            end={end}
            onClick={onNavigate}
            className={({ isActive }) =>
              cn(
                'flex items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium transition-colors',
                'outline-none focus-visible:ring-2 focus-visible:ring-ring',
                isActive
                  ? 'bg-sidebar-accent text-sidebar-accent-foreground'
                  : 'text-muted-foreground hover:bg-sidebar-accent/60 hover:text-sidebar-accent-foreground',
              )
            }
          >
            <Icon className="size-4" aria-hidden />
            {label}
          </NavLink>
        ))}
      </nav>

      <p className="px-2 text-xs text-muted-foreground">
        Your data stays on this computer, except job text sent to OpenAI when you run a match.
      </p>
    </div>
  )
}
