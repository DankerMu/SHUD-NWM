import { expect, test } from '@playwright/test'

import { controlBarParts } from './support/controlBar.mocked'
import { mockMinimalDischargeCatalogApi } from './support/layerCatalog.mocked'
import { installRiverWindowMocks } from './support/riverWindow.mocked'

test.describe('M11 mocked discharge routes', () => {
  test.beforeEach(async ({ page }) => {
    await mockMinimalDischargeCatalogApi(page)
  })

  test('normalizes overview route to the public discharge map shell', async ({ page }) => {
    await page.goto('/overview?source=gfs&layer=discharge&basemap=terrain')

    // spec frontend-mvt-layer-consumption「序列化三翻」：默认源已是 `gfs`，序列化不再写入
    // `source=gfs`；非默认 basemap 仍必须保留。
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

// #3510：全国河网只走 MVT 分片，单图页不取任何静态全国几何文件（`/geo/` 下）。
// 记录器在 goto 之前注册；等 GFS 起报时次请求发出（地图数据已落地）再断言，否定断言不会因时序空过。
test.describe('M11 mocked static national geometry', () => {
  test('loading / makes no request under /geo/', async ({ page }) => {
    const log = await installRiverWindowMocks(page)
    const requestPaths: string[] = []
    page.on('request', (request) => {
      const url = new URL(request.url())
      requestPaths.push(`${decodeURIComponent(url.pathname)}${url.search}`)
    })

    await page.goto('/')

    await expect(page.locator('[data-testid="m11-fullscreen-map"]')).toBeVisible()
    await expect
      .poll(() => requestPaths.filter((entry) => entry.startsWith('/api/v1/layers/discharge/cycles?')))
      .toContain('/api/v1/layers/discharge/cycles?source=gfs')
    expect(requestPaths.filter((entry) => entry.startsWith('/geo/'))).toEqual([])
    expect(log.unmocked).toEqual([])
  })
})

// #3504（owner ruling 2026-11-30 on #3495）：`best` / `compare` 已退役，旧链接按未知值回落默认源 GFS，
// URL 归一掉 `source`，页面照常渲染、不报错。用带流域的 river-window 基线 mock：最小目录 mock 的
// 流域清单为空，`m11-overview-empty` 会如实亮起，无法区分「回落正常」与「页面落空」。
test.describe('M11 mocked retired source links', () => {
  for (const retired of ['best', 'compare']) {
    test(`falls back to GFS for a retired ?source=${retired} link`, async ({ page }) => {
      const log = await installRiverWindowMocks(page)
      const apiRequests: string[] = []
      page.on('request', (request) => {
        const url = new URL(request.url())
        if (url.pathname.startsWith('/api/v1/')) apiRequests.push(`${decodeURIComponent(url.pathname)}${url.search}`)
      })

      // 记录每次 history 写入：URL 落定不够——之后的 validTime 校正（push）也会顺手丢掉 `source`，
      // 只有「第一次写入就是去掉 source 的 replace」才证明是归一路径在工作。
      await page.addInitScript(() => {
        const log: Array<{ kind: string; url: string }> = []
        ;(window as unknown as { __m11HistoryLog: typeof log }).__m11HistoryLog = log
        for (const kind of ['pushState', 'replaceState'] as const) {
          const original = history[kind].bind(history)
          history[kind] = (data, unused, url) => {
            // 不带 url 的写入是 react-router 初始化时给当前条目补 state，不是导航。
            if (url != null) log.push({ kind, url: String(url) })
            return original(data, unused, url)
          }
        }
      })
      const historyLog = () =>
        page.evaluate(() => (window as unknown as { __m11HistoryLog: Array<{ kind: string; url: string }> }).__m11HistoryLog)

      await page.goto(`/?source=${retired}`)

      await expect.poll(() => new URL(page.url()).searchParams.has('source')).toBe(false)
      expect(new URL(page.url()).pathname).toBe('/')
      await expect.poll(async () => (await historyLog())[0]?.kind).toBe('replaceState')
      const [firstWrite] = await historyLog()
      expect(new URL(firstWrite.url, page.url()).searchParams.has('source')).toBe(false)
      await expect(page.locator('[data-testid="m11-fullscreen-map"]')).toBeVisible()
      const { sourceButtons } = controlBarParts(page)
      await expect(sourceButtons).toHaveCount(2)
      await expect(sourceButtons.filter({ hasText: 'GFS' })).toHaveAttribute('aria-pressed', 'true')
      await expect(sourceButtons.filter({ hasText: 'IFS' })).toHaveAttribute('aria-pressed', 'false')
      // 地图数据真的按 GFS 落了地（不是停在加载态）：GFS 起报时次请求已发出。
      await expect
        .poll(() => apiRequests.filter((entry) => entry.startsWith('/api/v1/layers/discharge/cycles?')))
        .toContain('/api/v1/layers/discharge/cycles?source=gfs')
      await expect(page.locator('[data-testid="m11-overview-loading"]')).toHaveCount(0)
      await expect(page.locator('[data-testid="m11-overview-empty"]')).toHaveCount(0)
      await expect(page.locator('[data-testid="m11-data-anomaly"]')).toHaveCount(0)
      await expect(page.locator('[data-testid^="region-error-"]')).toHaveCount(0)
      await expect(page.locator('[data-testid="route-error-fallback"]')).toHaveCount(0)
      expect(apiRequests.filter((entry) => /best|compare/i.test(entry))).toEqual([])
      expect((await historyLog()).filter((entry) => /source=/.test(entry.url))).toEqual([])
      expect(log.unmocked).toEqual([])
    })
  }
})
