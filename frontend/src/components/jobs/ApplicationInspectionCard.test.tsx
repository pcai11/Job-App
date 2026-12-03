import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { ApplicationInspection, FormField } from '@/api/types'
import { ApplicationInspectionCard } from '@/components/jobs/ApplicationInspectionCard'

function field(over: Partial<FormField>): FormField {
  return { label: 'Country', type: 'select', required: false, category: 'custom', options: [], options_unavailable: false, multiple: false, custom: null, ...over } as FormField
}

function inspection(fields: FormField[]): ApplicationInspection {
  return {
    read_only: true,
    url: 'https://boards.greenhouse.io/example/jobs/1',
    page_url: 'https://boards.greenhouse.io/example/jobs/1',
    ats: 'greenhouse',
    opened_new_tab: false,
    form_found: true,
    fields,
    notes: [],
    inspected_at: '2026-12-01T10:00:00Z',
  } as ApplicationInspection
}

describe('ApplicationInspectionCard custom dropdowns', () => {
  it('labels a recognised combobox and listbox, with the options of a listbox, and says what autofill will and will not do', () => {
    render(
      <ApplicationInspectionCard
        isPending={false}
        error={null}
        data={inspection([
          field({ label: 'Country', custom: 'combobox', options_unavailable: true }),
          field({ label: 'Level', custom: 'listbox', options: [{ label: 'Junior', value: null }, { label: 'Senior', value: null }] }),
        ])}
      />,
    )

    expect(screen.getByText('Custom dropdown (combobox)')).toBeInTheDocument()
    expect(screen.getByText('Custom dropdown (listbox)')).toBeInTheDocument()
    expect(screen.getByTestId('custom-supported')).toHaveTextContent(/never replaces an existing selection/)
    expect(screen.getByTestId('custom-listbox')).toHaveTextContent(/always visible/)
    expect(screen.getByText('2 choices')).toBeInTheDocument()
  })

  it('says an unrecognised custom dropdown cannot be filled automatically', () => {
    render(<ApplicationInspectionCard isPending={false} error={null} data={inspection([field({ label: 'School', options_unavailable: true })])} />)

    expect(screen.getByTestId('custom-unsupported')).toHaveTextContent(/can’t be filled automatically/)
    expect(screen.getByTestId('custom-unsupported')).toHaveTextContent(/choose it yourself/)
    expect(screen.queryByText(/Custom dropdown \(/)).not.toBeInTheDocument()
  })
})
