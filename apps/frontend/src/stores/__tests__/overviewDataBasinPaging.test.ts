// #3505 A6：`fetchBasins` 逐页取全 `GET /api/v1/basins`（响应不带总数，页长不足是唯一的末页信号），
// 页数上限 `BASIN_LIST_MAX_PAGES` 触顶仍满页 / 任一页失败或变形 → 整个清单失败，不留半份；跨页按
// `basin_id` 去重保留首次出现。共享 mock 忽略 `offset`，这里按 `offset` 逐页作答的覆盖只在本文件内。
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { BASIN_LIST_MAX_PAGES, BASIN_LIST_PAGE_LENGTH, useOverviewDataStore } from '@/stores/overviewData'
import { apiError, basin, mockApi, query, resetOverviewDataTestState, success, type MockCall } from '@/test/overviewDataFixture'

vi.mock('@/api/client', () => ({
  client: { GET: vi.fn() },
}))

beforeEach(() => {
  resetOverviewDataTestState()
})

const BASINS_PATH = '/api/v1/basins'

/** 一个合法流域行：沿用 fixture 的单流域对象，只换唯一的 `basin_id` / `basin_name`。 */
function basinRow(index: number) {
  const id = String(index).padStart(5, '0')
  return { ...basin, basin_id: `basin-${id}`, basin_name: `Basin ${id}` }
}

/** 从全局序号 `start` 起连续 `count` 行。 */
function basinRows(start: number, count: number) {
  return Array.from({ length: count }, (_, i) => basinRow(start + i))
}

/** 按 `offset` 逐页作答：`pages[n]` 是第 n 页（`offset = n * 页长`）的响应；超出脚本的页一律空页。 */
function mockBasinPages(pages: Array<() => unknown>) {
  return mockApi({
    [BASINS_PATH]: (options) => {
      const offset = Number(options.params?.query?.offset ?? 0)
      const page = pages[offset / BASIN_LIST_PAGE_LENGTH]
      return page ? page() : success([])
    },
  })
}

function fullPage(pageIndex: number) {
  return () => success(basinRows(pageIndex * BASIN_LIST_PAGE_LENGTH, BASIN_LIST_PAGE_LENGTH))
}

function basinsQueries(calls: MockCall[]) {
  return calls.filter((call) => call.path === BASINS_PATH).map((call) => call.query)
}

function pageQuery(pageIndex: number) {
  return { limit: 200, offset: pageIndex * 200, has_display_product: true }
}

async function settleLoad(load: Promise<unknown>) {
  return load.then(
    () => 'resolved' as const,
    () => 'rejected' as const,
  )
}

function overviewBasinIds() {
  return (useOverviewDataStore.getState().overview?.basins ?? []).map((item) => item.basinId)
}

function bootstrapBasinIds() {
  return (useOverviewDataStore.getState().overview?.bootstrap?.basins ?? []).map((item) => item.basin_id)
}

describe('fetchBasins paging (#3505 A6)', () => {
  it('requests offset 0 then offset 200 and brings all 203 basins into the overview in page order', async () => {
    const calls = mockBasinPages([fullPage(0), () => success(basinRows(200, 3))])

    await useOverviewDataStore.getState().loadOverview(query)

    expect(basinsQueries(calls)).toEqual([pageQuery(0), pageQuery(1)])
    const expectedIds = basinRows(0, 203).map((row) => row.basin_id)
    expect(overviewBasinIds()).toEqual(expectedIds)
    expect(bootstrapBasinIds()).toEqual(expectedIds)
    expect(overviewBasinIds()).toHaveLength(203)
    expect(overviewBasinIds()[0]).toBe('basin-00000')
    expect(overviewBasinIds()[202]).toBe('basin-00202')
    expect(useOverviewDataStore.getState().bootstrapError).toBeNull()
    expect(useOverviewDataStore.getState().error).toBeNull()
  })

  it('stops after an empty page that follows exactly one full page', async () => {
    const calls = mockBasinPages([fullPage(0), () => success([])])

    await useOverviewDataStore.getState().loadOverview(query)

    expect(basinsQueries(calls)).toEqual([pageQuery(0), pageQuery(1)])
    expect(overviewBasinIds()).toEqual(basinRows(0, 200).map((row) => row.basin_id))
  })

  it('makes one request when the first page is short', async () => {
    const calls = mockBasinPages([() => success(basinRows(0, 3))])

    await useOverviewDataStore.getState().loadOverview(query)

    expect(basinsQueries(calls)).toEqual([pageQuery(0)])
    expect(overviewBasinIds()).toEqual(['basin-00000', 'basin-00001', 'basin-00002'])
  })

  it('makes one request when the list is empty', async () => {
    const calls = mockBasinPages([() => success([])])

    await useOverviewDataStore.getState().loadOverview(query)

    expect(basinsQueries(calls)).toEqual([pageQuery(0)])
    expect(overviewBasinIds()).toEqual([])
    expect(useOverviewDataStore.getState().bootstrapError).toBeNull()
  })

  it('fails the list as 暂不可用 after BASIN_LIST_MAX_PAGES full pages without requesting another page', async () => {
    // 脚本比上限多一个满页再接一个短页：去掉上限检查时取数会成功（2201 行），本例必然变红。
    const pages = Array.from({ length: BASIN_LIST_MAX_PAGES + 1 }, (_, index) => fullPage(index))
    pages.push(() => success(basinRows((BASIN_LIST_MAX_PAGES + 1) * BASIN_LIST_PAGE_LENGTH, 1)))
    const calls = mockBasinPages(pages)

    const outcome = await settleLoad(useOverviewDataStore.getState().loadOverview(query))

    expect(basinsQueries(calls)).toEqual(Array.from({ length: BASIN_LIST_MAX_PAGES }, (_, index) => pageQuery(index)))
    const state = useOverviewDataStore.getState()
    expect(state.bootstrapError).toBe('basins: 暂不可用')
    expect(state.error).toBe('basins: 暂不可用')
    expect(overviewBasinIds()).toEqual([])
    expect(state.overview?.bootstrap ?? null).toBeNull()
    expect(state.dataAnomalies).toEqual([])
    expect(outcome).toBe('resolved')
  })

  it('fails the list as 暂不可用 when the second page is an API error, keeping no basin from page one', async () => {
    const calls = mockBasinPages([fullPage(0), () => apiError('BASINS_DOWN')])

    await settleLoad(useOverviewDataStore.getState().loadOverview(query))

    expect(basinsQueries(calls)).toEqual([pageQuery(0), pageQuery(1)])
    const state = useOverviewDataStore.getState()
    expect(state.bootstrapError).toBe('basins: 暂不可用')
    expect(state.error).toBe('basins: 暂不可用')
    expect(overviewBasinIds()).toEqual([])
    expect(state.overview?.bootstrap ?? null).toBeNull()
    expect(state.dataAnomalies).toEqual([])
  })

  it('fails the list as 数据异常 when the second page is malformed, keeping no basin from page one', async () => {
    const calls = mockBasinPages([fullPage(0), () => success({ items: basinRows(200, 3) })])

    await settleLoad(useOverviewDataStore.getState().loadOverview(query))

    expect(basinsQueries(calls)).toEqual([pageQuery(0), pageQuery(1)])
    const state = useOverviewDataStore.getState()
    expect(state.bootstrapError).toBe('basins: 数据异常')
    expect(state.error).toBe('basins: 数据异常')
    expect(overviewBasinIds()).toEqual([])
    expect(state.dataAnomalies).toEqual(['流域清单'])
  })

  it('keeps the first occurrence of a basin_id that appears on two pages', async () => {
    // 两页之间清单变动：第一页末行在第二页首行重现，且名字不同（「后者覆盖」不能蒙混过关）。
    const repeated = { ...basinRow(199), basin_name: 'Renamed on page two' }
    const calls = mockBasinPages([fullPage(0), () => success([repeated, ...basinRows(200, 2)])])

    await useOverviewDataStore.getState().loadOverview(query)

    expect(basinsQueries(calls)).toEqual([pageQuery(0), pageQuery(1)])
    const expectedIds = basinRows(0, 202).map((row) => row.basin_id)
    expect(bootstrapBasinIds()).toEqual(expectedIds)
    expect(overviewBasinIds()).toEqual(expectedIds)
    const kept = useOverviewDataStore.getState().overview?.basins.find((item) => item.basinId === 'basin-00199')
    expect(kept?.displayName).toBe('Basin 00199')
  })

  it('does not cache a failed paged fetch: the next load requests every page again', async () => {
    const calls = mockBasinPages([fullPage(0), () => apiError('BASINS_DOWN')])

    await settleLoad(useOverviewDataStore.getState().loadOverview(query))
    expect(basinsQueries(calls)).toEqual([pageQuery(0), pageQuery(1)])

    await settleLoad(useOverviewDataStore.getState().loadOverview(query))
    expect(basinsQueries(calls)).toEqual([pageQuery(0), pageQuery(1), pageQuery(0), pageQuery(1)])
  })
})
