import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'

import App from './App'

afterEach(cleanup)

describe('App', () => {
  it('renders the application heading', () => {
    render(<App />)

    expect(
      screen.getByRole('heading', { name: 'Semquill' }),
    ).toBeInTheDocument()
  })

  it('renders the application tagline', () => {
    render(<App />)

    expect(
      screen.getByText('Your semester, organized.'),
    ).toBeInTheDocument()
  })
})