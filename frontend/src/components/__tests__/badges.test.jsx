import { render, screen } from '@testing-library/react'
import SeverityBadge from '../SeverityBadge'
import LlmBadge from '../LlmBadge'
import { getApiBaseUrl } from '../../api'

describe('SeverityBadge', () => {
  it('renders SEV-1 with critical styling', () => {
    render(<SeverityBadge severity="SEV-1" size="lg" />)
    const badge = screen.getByText('SEV-1')
    expect(badge).toBeInTheDocument()
    expect(badge.className).toContain('text-red-300')
  })

  it('renders fallback dash when severity is missing', () => {
    render(<SeverityBadge />)
    expect(screen.getByText('—')).toBeInTheDocument()
  })
})

describe('LlmBadge', () => {
  it('shows LLM Active when status is ok', () => {
    render(<LlmBadge status="ok" />)
    expect(screen.getByText('LLM Active')).toBeInTheDocument()
  })

  it('shows ML Fallback when status is unavailable', () => {
    render(<LlmBadge status="unavailable" />)
    expect(screen.getByText('ML Fallback')).toBeInTheDocument()
  })
})

describe('api config', () => {
  it('defaults API base URL to /api', () => {
    expect(getApiBaseUrl()).toBe('/api')
  })
})
