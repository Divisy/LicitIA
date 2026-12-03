import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import ExperienceUpload from './ExperienceUpload'

const importRup = vi.fn()

vi.mock('../api/client', () => ({
  importRup: (...args: unknown[]) => importRup(...args),
  formatApiError: (error: unknown) => String(error),
}))

describe('ExperienceUpload', () => {
  beforeEach(() => {
    importRup.mockReset()
    vi.spyOn(window, 'confirm').mockReturnValue(true)
  })

  it('enables Cargar RUP after a PDF is chosen even without a saved company name', async () => {
    importRup.mockResolvedValue({
      imported_experiences: 2,
      capacity: {},
    })
    const user = userEvent.setup()
    render(<ExperienceUpload defaultCompanyName="" />)

    expect(screen.getByRole('button', { name: /Cargar RUP/i })).toBeDisabled()

    const input = document.querySelector('input[type="file"]') as HTMLInputElement
    const file = new File(['%PDF'], 'RUP 2026.pdf', { type: 'application/pdf' })
    await user.upload(input, file)

    const upload = screen.getByRole('button', { name: /Cargar RUP/i })
    expect(upload).toBeEnabled()
    await user.click(upload)

    expect(importRup).toHaveBeenCalledWith(file, 'Mi Empresa')
  })
})
