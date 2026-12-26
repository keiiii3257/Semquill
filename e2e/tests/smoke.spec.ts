import { test, expect } from '@playwright/test'

test('Semquill frontend loads successfully', async ({ page }) => {
  await page.goto('/')

  await expect(page).toHaveTitle('Semquill')

  await expect(
    page.getByRole('heading', { name: 'Semquill' }),
  ).toBeVisible()

  await expect(
    page.getByText('Your semester, organized.'),
  ).toBeVisible()
})

test('FastAPI backend is alive', async ({ request }) => {
  const response = await request.get(
    'http://127.0.0.1:8000/health/live',
  )

  expect(response.ok()).toBeTruthy()

  expect(await response.json()).toEqual({
    status: 'ok',
  })
})