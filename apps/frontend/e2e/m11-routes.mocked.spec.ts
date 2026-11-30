import { expect, test } from '@playwright/test'

import { mockMinimalDischargeCatalogApi } from './support/layerCatalog.mocked'

test.describe('M11 mocked discharge routes', () => {
  test.beforeEach(async ({ page }) => {
    await mockMinimalDischargeCatalogApi(page)
  })

  test('normalizes overview route to the public discharge map shell', async ({ page }) => {
    await page.goto('/overview?source=gfs&layer=discharge&basemap=terrain')

    // spec frontend-mvt-layer-consumption「序列化三翻」：默认源已是 `gfs`，序列化不再写入
    // `source=gfs`（旧断言写于默认源为 `best` 的年代）；非默认 basemap 仍必须保留。
    await expect(page).toHaveURL(/basemap=terrain/)
    await expect(page).not.toHaveURL(/source=/)
    await expect(page.locator('[data-testid="m11-fullscreen-map"]')).toBeVisible()
    await expect(page.locator('[data-testid="m11-floating-layer-switcher"]')).toBeVisible()
  })

  test('keeps station overlay as a separate query flag', async ({ page }) => {
    await page.goto('/overview?metStations=1')

    await expect(page).toHaveURL(/metStations=1/)
    await expect(page.locator('[data-testid="m11-map-surface"]')).toHaveAttribute('data-met-station-feature-count', '0')
  })

  // #3503 裁决 A1：`segmentId` 不再是 URL 查询键；旧链接不得报错。
  test('lands a legacy /segments/:segmentId link on / without a segmentId key', async ({ page }) => {
    await page.goto('/segments/seg-1?source=ifs')

    await expect.poll(() => new URL(page.url()).pathname).toBe('/')
    await expect.poll(() => new URL(page.url()).searchParams.get('source')).toBe('ifs')
    expect(new URL(page.url()).searchParams.has('segmentId')).toBe(false)
    await expect(page.locator('[data-testid="m11-fullscreen-map"]')).toBeVisible()
    await expect(page.locator('[data-testid^="region-error-"]')).toHaveCount(0)
  })

  test('strips a legacy segmentId query key and still renders the overview', async ({ page }) => {
    await page.goto('/?segmentId=seg-1')

    await expect.poll(() => new URL(page.url()).searchParams.has('segmentId')).toBe(false)
    expect(new URL(page.url()).pathname).toBe('/')
    await expect(page.locator('[data-testid="m11-fullscreen-map"]')).toBeVisible()
    await expect(page.locator('[data-testid="m11-floating-layer-switcher"]')).toBeVisible()
    await expect(page.locator('[data-testid^="region-error-"]')).toHaveCount(0)
  })
})
