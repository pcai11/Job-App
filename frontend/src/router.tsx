import { Settings, UserRound } from 'lucide-react'
import { createBrowserRouter } from 'react-router-dom'
import { AppShell } from '@/components/layout/AppShell'
import ComingSoonPage from '@/pages/ComingSoonPage'
import JobDetailPage from '@/pages/JobDetailPage'
import JobsPage from '@/pages/JobsPage'
import NotFoundPage from '@/pages/NotFoundPage'
import OverviewPage from '@/pages/OverviewPage'

export const router = createBrowserRouter([
  {
    element: <AppShell />,
    children: [
      { index: true, element: <OverviewPage /> },
      { path: 'jobs', element: <JobsPage /> },
      { path: 'jobs/:id', element: <JobDetailPage /> },
      {
        path: 'profile',
        element: (
          <ComingSoonPage
            icon={UserRound}
            title="Profile"
            description="Your candidate profile used for job matching."
            detail="Viewing and editing the profile from the UI is not built yet. Edit config/profile.json for now."
          />
        ),
      },
      {
        path: 'settings',
        element: (
          <ComingSoonPage
            icon={Settings}
            title="Settings"
            description="Job preferences and scoring configuration."
            detail="Editing preferences and scoring weights from the UI is not built yet. Edit config/preferences.json for now."
          />
        ),
      },
      { path: '*', element: <NotFoundPage /> },
    ],
  },
])
