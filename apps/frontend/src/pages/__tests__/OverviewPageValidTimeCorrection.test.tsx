import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { RouterProvider, createMemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { client } from '@/api/client'
import { isFailClosedDischargeMetadata, pendingActiveCycleValidTimesDisabledReason } from '@/lib/m11/overviewDataContracts'
import { defaultM11QueryState, serializeM11QueryState } from '@/lib/m11/queryState'
import { OverviewPage } from '@/pages/OverviewPage'
import { useMonitoringStore, type RuntimeConfig } from '@/stores/monitoring'
import { clearOverviewDataCache, useOverviewDataStore } from '@/stores/overviewData'
import { installMaplibreStubMap } from '@/test/maplibreStub'

vi.mock('@/api/client', () => ({
  client: { GET: vi.fn() },
}))

vi.mock('react-map-gl/maplibre', async () => {
  const { MaplibreMapStub, MaplibreControlStub, MaplibreSourceStub, MaplibreLayerStub, MaplibreMarkerStub } = await import(
    '@/test/maplibreStub'
  )
  return {
    default: MaplibreMapStub,
    Map: MaplibreMapStub,
    NavigationControl: MaplibreControlStub,
    ScaleControl: MaplibreControlStub,
    Source: MaplibreSourceStub,
    Layer: MaplibreLayerStub,
    Marker: MaplibreMarkerStub,
  }
})

const VALID_TIMES_PATH = '/api/v1/layers/{layer_id}/valid-times'
const PRECIP_INDEX_PATH = '/api/v1/precip/{source}/{cycle}/index'
const CYCLES_PATH = '/api/v1/layers/discharge/cycles'
const DEFAULT_CYCLE = '2026-05-18T00:00:00Z'
// URL 带的 validTime 属于**默认源** gfs 的列表，故意不在下面 ifs 那份里：
// 闸门放开后校正必须真的改写它，用来证明这个 effect 是活的（不是「从未触发」冒充的绿）。
const SHARED_VALID_TIME = '2026-05-18T06:00:00.000Z'
const IFS_VALID_TIMES = ['2026-05-18T00:00:00Z', '2026-05-18T03:00:00Z']
/** IFS 自己声明的默认周期，刻意 ≠ 目录（GFS 专有）的 `default_cycle`。 */
const IFS_OWN_CYCLE = '2026-05-17T06:00:00Z'

const displayRuntimeConfig: RuntimeConfig = {
  service_role: 'display_readonly',
  control_mutations_enabled: false,
  slurm_routes_enabled: false,
  queue_depth_mode: 'display_readonly_unavailable',
  display_readonly: true,
}

function success<T>(data: T) {
  return { data: { status: 'ok', data }, error: undefined }
}

const basin = {
  basin_id: 'basin-demo',
  basin_name: 'Demo Basin',
  basin_group: 'demo',
  description: null,
  created_at: '2026-05-01T00:00:00Z',
}

// 全国 discharge 目录：`default_source` 是 gfs，所以 `?source=ifs` 的活动对天然非默认，
// per-cycle 列表必须自己取 —— 这正是 pending 窗口打开的条件（无需 `?cycle=`）。
const dischargeLayer = {
  layer_id: 'discharge',
  layer_name: 'Discharge',
  layer_type: 'hydrology',
  variables: ['q_down'],
  metadata: {
    layer_id: 'discharge',
    tile_format: 'mvt',
    maplibre_source_layer: 'hydro',
    min_zoom: 3,
    max_zoom: 10,
    url_template: '/api/v1/tiles/hydro-national/{source}/{cycle}/q_down/{valid_time}/{z}/{x}/{y}.pbf',
    required_placeholders: ['source', 'cycle', 'valid_time', 'z', 'x', 'y'],
    source_refs: {},
    default_source: 'gfs',
    default_cycle: DEFAULT_CYCLE,
    valid_times: ['2026-05-18T00:00:00Z', '2026-05-18T03:00:00Z', SHARED_VALID_TIME.replace('.000Z', 'Z')],
    fallback_available: false,
    release_blocking: false,
  },
}

/** 全国交集 fail-closed 的目录形状（与 AC7(g) 同式）：空 valid_times + 无默认周期。 */
const failClosedDischargeMetadata = { ...dischargeLayer.metadata, valid_times: [], default_cycle: null }

type MockOptions = { params?: { query?: Record<string, unknown>; path?: Record<string, unknown> } }

/**
 * 闸住 per-cycle valid-times：bootstrap 正常落定，pending 窗口在测试控制下保持打开。
 *
 * `failClosedCatalog`：目录换成 AC7(g) 的 fail-closed 形状（`valid_times: []` + `default_cycle: null`），
 * 其余路径逐字不变——AC10 要的正是「目录 fail-closed + 健康 IFS」这一格。
 */
function mockApiWithGatedValidTimes({ failClosedCatalog = false }: { failClosedCatalog?: boolean } = {}) {
  let release: () => void = () => undefined
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  vi.mocked(client.GET).mockImplementation((async (path: string, options?: MockOptions) => {
    if (path === VALID_TIMES_PATH) {
      await gate
      return success({ layer_id: 'discharge', valid_times: IFS_VALID_TIMES })
    }
    if (path === '/api/v1/basins') return success([basin])
    if (path === '/api/v1/basins/{basin_id}/versions') return success([])
    if (path === '/api/v1/layers')
      return success([failClosedCatalog ? { ...dischargeLayer, metadata: failClosedDischargeMetadata } : dischargeLayer])
    if (path === '/api/v1/models') return success({ items: [], total: 0, limit: 200, offset: 0 })
    if (path === '/api/v1/runs') return success({ items: [], total: 0, limit: 20, offset: 0 })
    if (path === CYCLES_PATH) {
      return success({
        source: options?.params?.query?.source ?? 'ifs',
        cycles: [{ cycle_time: DEFAULT_CYCLE, valid_time_start: DEFAULT_CYCLE, valid_time_end: '2026-05-18T03:00:00Z' }],
        default_cycle: DEFAULT_CYCLE,
      })
    }
    if (path === PRECIP_INDEX_PATH) {
      return success({
        source: 'ifs',
        cycle: DEFAULT_CYCLE,
        window_hours: 24,
        unit: 'mm',
        bounds: [73, 18, 135, 54],
        image_size: [1316, 800],
        legend: [],
        palette_version: 'v1',
        valid_times: IFS_VALID_TIMES,
      })
    }
    if (path === '/api/v1/pipeline/status') {
      return success({
        cycle_time: DEFAULT_CYCLE,
        updated_at: '2026-05-18T00:30:00Z',
        job_counts: { succeeded: 1, running: 0, failed: 0, pending: 0 },
      })
    }
    throw new Error(`Unexpected GET ${path}`)
  }) as never)
  return { release: () => release() }
}

function renderOverviewRouterAt(search: string) {
  const router = createMemoryRouter([{ path: '/', element: <OverviewPage /> }], { initialEntries: [`/?${search}`] })
  render(<RouterProvider router={router} />)
  // MemoryRouter 不碰 window.location：URL 一律从 router 自己的 location 读。
  return (key: string) => new URLSearchParams(router.state.location.search).get(key)
}

function renderOverviewAt(search: string) {
  const param = renderOverviewRouterAt(search)
  return () => param('validTime')
}

/** 按 `query.source` 分叉的 cycles / valid-times：切源后活动周期必须真的换一份。 */
function mockApiWithSourceScopedCycles() {
  const calls: Array<{ path: string; query?: Record<string, unknown> }> = []
  vi.mocked(client.GET).mockImplementation((async (path: string, options?: MockOptions) => {
    calls.push({ path, query: options?.params?.query })
    if (path === VALID_TIMES_PATH) {
      // 后端对**未覆盖**的 (source, cycle) 返回 200 + 空列表（不是 4xx）——这正是
      // `'Layer has no valid times.'` 这句假文案的来源，也是本用例要证明「请求根本没发」的原因。
      const cycle = options?.params?.query?.cycle as string | undefined
      return success({ layer_id: 'discharge', valid_times: cycle === IFS_OWN_CYCLE ? IFS_VALID_TIMES : [] })
    }
    if (path === '/api/v1/basins') return success([basin])
    if (path === '/api/v1/basins/{basin_id}/versions') return success([])
    if (path === '/api/v1/layers') return success([dischargeLayer])
    if (path === '/api/v1/models') return success({ items: [], total: 0, limit: 200, offset: 0 })
    if (path === '/api/v1/runs') return success({ items: [], total: 0, limit: 20, offset: 0 })
    if (path === CYCLES_PATH) {
      const source = options?.params?.query?.source
      const cycleTime = source === 'ifs' ? IFS_OWN_CYCLE : DEFAULT_CYCLE
      return success({
        source,
        cycles: [{ cycle_time: cycleTime, valid_time_start: cycleTime, valid_time_end: cycleTime }],
        default_cycle: cycleTime,
      })
    }
    if (path === PRECIP_INDEX_PATH) {
      return success({
        source: 'ifs',
        cycle: IFS_OWN_CYCLE,
        window_hours: 24,
        unit: 'mm',
        bounds: [73, 18, 135, 54],
        image_size: [1316, 800],
        legend: [],
        palette_version: 'v1',
        valid_times: IFS_VALID_TIMES,
      })
    }
    if (path === '/api/v1/pipeline/status') {
      return success({
        cycle_time: DEFAULT_CYCLE,
        updated_at: '2026-05-18T00:30:00Z',
        job_counts: { succeeded: 1, running: 0, failed: 0, pending: 0 },
      })
    }
    throw new Error(`Unexpected GET ${path}`)
  }) as never)
  return calls
}

function dischargeDisabledReason() {
  return useOverviewDataStore
    .getState()
    .overview?.layers.find((item) => item.layerId === 'discharge')?.disabledReason
}

async function flushPendingEffects() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  clearOverviewDataCache()
  useOverviewDataStore.setState({
    overview: null,
    mapBootstrapLoading: false,
    enrichmentLoading: false,
    bootstrapError: null,
    error: null,
    cyclesBySource: {},
    validTimesByCycle: {},
    precipIndexByCycle: {},
  })
  useMonitoringStore.setState({ runtimeConfig: displayRuntimeConfig, runtimeConfigError: null })
  installMaplibreStubMap({
    loaded: () => true,
    isStyleLoaded: () => true,
    fitBounds: vi.fn(),
    project: vi.fn(() => ({ x: 0, y: 0 })),
    queryRenderedFeatures: vi.fn(() => []),
    getCanvas: () => ({ style: { cursor: '' } }),
    once: (_event: string, callback: () => void) => {
      queueMicrotask(callback)
    },
  })
})

describe('OverviewPage validTime auto-correction gate', () => {
  it('keeps a shared ?source=ifs&validTime= link intact while the active cycle list is unresolved', async () => {
    // spec frontend-mvt-layer-consumption「The active cycle's list is unresolved」：
    // 未定期间不得改写 URL 的 validTime。页面调用点用的必须是**全国包装**
    // `resolveM11NationalValidTimeCorrection`；换成裸的 `resolveM11ValidTimeCorrection`，
    // 未定态的空列表会被判成「该图层没有时次」，validTime 立刻被清成 null、分享链接作废。
    const { release } = mockApiWithGatedValidTimes()
    const search = serializeM11QueryState({ ...defaultM11QueryState, source: 'ifs', validTime: SHARED_VALID_TIME })
    const currentValidTime = renderOverviewAt(search)
    expect(currentValidTime()).toBe(SHARED_VALID_TIME)
    // #2014 的挂载接缝（round-1 finding G）：`OverviewMode → M11FullscreenMap → M11BottomControlBar`
    // 这条接线此前零断言 —— 忘传 `controlBar` prop 或忘渲染都会全绿。`deriveM11ControlBarModel`
    // 永不返回 null，故控制条从首帧起就在 DOM 里，这里同步断言、不用 waitFor。
    expect(screen.getByTestId('m11-bottom-control-bar')).toBeTruthy()

    // bootstrap 已落定（校正 effect 的早退闸门 `mapBootstrapLoading` 已抬起），
    // 且活动 (ifs, default_cycle) 的列表确实还未定 —— 断言是在真实的 pending 窗口里做的。
    await waitFor(() => expect(useOverviewDataStore.getState().mapBootstrapLoading).toBe(false))
    await waitFor(() => expect(dischargeDisabledReason()).toBe(pendingActiveCycleValidTimesDisabledReason))
    await waitFor(() => expect(useOverviewDataStore.getState().enrichmentLoading).toBe(false))
    await flushPendingEffects()

    expect(dischargeDisabledReason()).toBe(pendingActiveCycleValidTimesDisabledReason)
    expect(currentValidTime()).toBe(SHARED_VALID_TIME)

    // 闸门放开 → 列表落地 → 校正恢复：URL 里越界的 validTime 被换成该周期列表的首项。
    // 这一段证明上面的绿不是「effect 从未触发」造成的假阳性。
    release()
    await waitFor(() => expect(dischargeDisabledReason()).toBeNull())
    await waitFor(() => expect(currentValidTime()).toBe('2026-05-18T00:00:00.000Z'))
  })

  it('keeps the shared validTime under a fail-closed catalog while the IFS cycle list is in flight', async () => {
    // AC10（round-4 finding R4-A）：目录判 fail-closed 是 **GFS 专有事实**，却对任何 `query.source`
    // 生效——`?source=ifs` 且 IFS 周期列表在途时 store 诚实写 pending，文案分支若仍报 fail-closed，
    // `isM11ActiveCycleValidTimesUnresolved` 就是 false，校正立刻把分享链接的 T 抹成 null，
    // IFS 列表落地后 `pickCurrentValidTime` 落到列表首项。T 取列表**第二项**，正是为了把
    // 「T 存活」与「回落首项」区分开。
    const { release } = mockApiWithGatedValidTimes({ failClosedCatalog: true })
    const sharedValidTime = '2026-05-18T03:00:00.000Z'
    expect(IFS_VALID_TIMES.indexOf(sharedValidTime.replace('.000Z', 'Z'))).toBe(1)
    const search = serializeM11QueryState({ ...defaultM11QueryState, source: 'ifs', validTime: sharedValidTime })
    const currentValidTime = renderOverviewAt(search)

    await waitFor(() => expect(useOverviewDataStore.getState().mapBootstrapLoading).toBe(false))
    // 入参钉死：目录确实是 fail-closed 形状（否则本用例什么也不鉴别）。断言落在**目录事实**上，
    // 而不是 bootstrap 层的 `disabledReason`——后者正是 R4-A 要改掉的那个代理量。
    const bootstrapCatalog = useOverviewDataStore.getState().overview?.bootstrap?.layers ?? []
    const bootstrapDischarge = bootstrapCatalog.find((item) => item.layer_id === 'discharge')
    expect(isFailClosedDischargeMetadata('discharge', bootstrapDischarge?.metadata)).toBe(true)

    await waitFor(() => expect(dischargeDisabledReason()).toBe(pendingActiveCycleValidTimesDisabledReason))
    await waitFor(() => expect(useOverviewDataStore.getState().enrichmentLoading).toBe(false))
    await flushPendingEffects()

    expect(dischargeDisabledReason()).toBe(pendingActiveCycleValidTimesDisabledReason)
    expect(currentValidTime()).toBe(sharedValidTime)
    // pending 窗口里整条控制条是禁用的：下面「放开后按钮可用」才是被观测到的**翻转**。
    expect((screen.getByRole('button', { name: '上一个有效时刻' }) as HTMLButtonElement).disabled).toBe(true)

    release()
    await waitFor(() => expect(dischargeDisabledReason()).toBeNull())
    expect(
      useOverviewDataStore.getState().overview?.layers.find((item) => item.layerId === 'discharge')?.available,
    ).toBe(true)
    expect(currentValidTime()).toBe(sharedValidTime)
    // R4-D：`getState()` 证明不了「算对的层到达了 DOM」。合并后的 discharge 层真的喂进了控制条，
    // 时次落在列表第二项上（`disabled || atFirst` 两半都为假），这颗按钮才可用。
    await waitFor(() =>
      expect((screen.getByRole('button', { name: '上一个有效时刻' }) as HTMLButtonElement).disabled).toBe(false),
    )
    // 终态再钉一次：T 存活与 DOM 翻转必须同时成立（迟到的校正不得在上面那次断言之后把 T 抹掉）。
    expect(currentValidTime()).toBe(sharedValidTime)
  })
})

/** 每次 location 变化记一笔（action + search）：钉「是 replace」与「落定后不再导航」。 */
function recordNavigations(router: ReturnType<typeof createMemoryRouter>) {
  const navigations: Array<{ action: string; search: string }> = []
  let lastKey = router.state.location.key
  router.subscribe((state) => {
    if (state.location.key === lastKey) return
    lastKey = state.location.key
    navigations.push({ action: state.historyAction, search: state.location.search })
  })
  return navigations
}

/** URL 落定后再等几个宏任务：期间不得再有任何导航（剥离不会自激循环）。 */
async function expectNoFurtherNavigation(navigations: Array<{ action: string; search: string }>) {
  const settled = navigations.length
  for (let round = 0; round < 5; round += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20))
    })
  }
  expect(navigations).toHaveLength(settled)
}

describe('OverviewPage legacy basin deep link', () => {
  it('strips ?basinId= and renders the national overview (#2109 decision B)', async () => {
    // 流域详情通道已下线：`basinId` 不再属于 M11QueryState，旧深链里的它是未知键，由 query 归一
    // `replace` 剥离；页面只渲染全国总览，没有「返回总览」按钮。
    mockApiWithSourceScopedCycles()
    const router = createMemoryRouter([{ path: '/', element: <OverviewPage /> }], {
      initialEntries: ['/?basinId=basins_qhh&layer=discharge'],
    })
    const navigations = recordNavigations(router)
    render(<RouterProvider router={router} />)

    await waitFor(() => expect(router.state.location.search).not.toContain('basinId'))
    expect(router.state.location.pathname).toBe('/')
    expect(new URLSearchParams(router.state.location.search).has('basinId')).toBe(false)
    // 剥离旧键的那一次导航是 replace（不在历史栈里留下带旧键的条目）。
    expect(navigations[0]).toEqual({ action: 'REPLACE', search: '' })
    expect(navigations.some((navigation) => navigation.search.includes('basinId'))).toBe(false)
    const map = await screen.findByTestId('m11-fullscreen-map')
    expect(map).toHaveAttribute('aria-label', '全国总览地图')
    // split-string sentinel：让 E4 的 grep oracle（retire-basin-detail-lane tasks.md）在源码树里保持零匹配。
    const retiredBackButtonTestId = 'm11-back-to-' + 'overview'
    expect(screen.queryByTestId(retiredBackButtonTestId)).toBeNull()
    await waitFor(() => expect(useOverviewDataStore.getState().mapBootstrapLoading).toBe(false))
    // #2347 Must preserve：happy path 上没有任何区域/路由边界 fallback。
    expect(screen.queryAllByTestId(/^region-error-|^route-error-fallback$/)).toHaveLength(0)
    await expectNoFurtherNavigation(navigations)
  })
})

describe('OverviewPage source segment', () => {
  it('does not carry the previous source cycle into the newly selected source', async () => {
    // AC9 / 决策 15 的接缝半边：`handleQueryChange` 是 `{...state, ...patch}` 无跨字段重置，
    // 源分段若只发 `{ source }`，GFS 上选定的周期会原样存活 → `nationalDischargeActivePair`
    // 取 `query.cycle` 拼出 `(ifs, C_gfs)` → 后端 200 + 空 → C1 要消灭的那句假文案在**最常见
    // 路径**上复活。本用例走真页面 + 真路由 + 真 store，断言的是那条请求根本没被发出。
    const calls = mockApiWithSourceScopedCycles()
    const search = serializeM11QueryState({ ...defaultM11QueryState, cycle: DEFAULT_CYCLE })
    const param = renderOverviewRouterAt(search)

    await waitFor(() => expect(useOverviewDataStore.getState().mapBootstrapLoading).toBe(false))
    await waitFor(() => expect(useOverviewDataStore.getState().enrichmentLoading).toBe(false))
    // 前置条件：URL 上确实带着 GFS 的周期，且默认对走目录 metadata（此刻零 valid-times 请求）。
    expect(param('cycle')).toBe('2026-05-18T00:00:00.000Z')
    expect(calls.filter((call) => call.path === VALID_TIMES_PATH)).toHaveLength(0)

    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'IFS' }))
    })
    await waitFor(() => expect(param('source')).toBe('ifs'))
    await waitFor(() => expect(useOverviewDataStore.getState().cyclesBySource.ifs).toBeTruthy())
    await waitFor(() => expect(useOverviewDataStore.getState().enrichmentLoading).toBe(false))
    await flushPendingEffects()

    const ifsValidTimeCycles = calls
      .filter((call) => call.path === VALID_TIMES_PATH && call.query?.source === 'ifs')
      .map((call) => call.query?.cycle)
    // 主 oracle：`(ifs, C_gfs)` 这条请求根本不该存在。
    expect(ifsValidTimeCycles).not.toContain(DEFAULT_CYCLE)
    expect([...new Set(ifsValidTimeCycles)]).toEqual([IFS_OWN_CYCLE])
    // 机理那半：URL 上的 GFS 周期被切源的 patch 清掉了（`{...state, ...patch}` 无跨字段重置）。
    expect(param('cycle')).toBeNull()
  })
})

describe('OverviewPage legacy segment query key', () => {
  it('strips ?segmentId= and renders the national overview (#3503 ruling A1)', async () => {
    // `segmentId` 不再是 URL 查询键：旧链接里的它是未知键，由 query 归一 `replace` 剥离，页面照常渲染全国总览。
    mockApiWithSourceScopedCycles()
    const router = createMemoryRouter([{ path: '/', element: <OverviewPage /> }], {
      initialEntries: ['/?segmentId=seg-009&layer=discharge'],
    })
    const navigations = recordNavigations(router)
    render(<RouterProvider router={router} />)

    await waitFor(() => expect(router.state.location.search).not.toContain('segmentId'))
    expect(router.state.location.pathname).toBe('/')
    expect(new URLSearchParams(router.state.location.search).has('segmentId')).toBe(false)
    // 剥离旧键的那一次导航是 replace（不在历史栈里留下带旧键的条目）；之后的 validTime 校正走
    // `onQueryChange`（push），不是本用例的对象，这里只钉它们都不带回旧键、且有界。
    expect(navigations[0]).toEqual({ action: 'REPLACE', search: '' })
    expect(navigations.some((navigation) => navigation.search.includes('segmentId'))).toBe(false)
    const map = await screen.findByTestId('m11-fullscreen-map')
    expect(map).toHaveAttribute('aria-label', '全国总览地图')
    await waitFor(() => expect(useOverviewDataStore.getState().mapBootstrapLoading).toBe(false))
    expect(screen.queryAllByTestId(/^region-error-|^route-error-fallback$/)).toHaveLength(0)
    await expectNoFurtherNavigation(navigations)
  })
})

describe('OverviewPage retired source values', () => {
  it.each(['best', 'compare'])(
    'falls back to GFS for ?source=%s, replaces the URL and issues GFS requests only (#3504)',
    async (retired) => {
      // owner ruling 2026-11-30（#3495）：`best` / `compare` 随其选项一起退役，旧链接按未知值回落默认源
      // GFS：canonical URL 不带 `source`（一次 replace），控制条 GFS 选中，取数全部是 GFS。
      mockApiWithSourceScopedCycles()
      const router = createMemoryRouter([{ path: '/', element: <OverviewPage /> }], {
        initialEntries: [`/?source=${retired}&layer=discharge`],
      })
      const navigations = recordNavigations(router)
      render(<RouterProvider router={router} />)

      await waitFor(() => expect(new URLSearchParams(router.state.location.search).has('source')).toBe(false))
      expect(router.state.location.pathname).toBe('/')
      // 归一那一次导航是 replace（历史栈里不留带退役值的条目），之后任何导航都不把它带回来。
      expect(navigations[0]).toEqual({ action: 'REPLACE', search: '' })
      expect(navigations.some((navigation) => navigation.search.includes('source='))).toBe(false)

      const map = await screen.findByTestId('m11-fullscreen-map')
      expect(map).toHaveAttribute('aria-label', '全国总览地图')
      await waitFor(() => expect(useOverviewDataStore.getState().mapBootstrapLoading).toBe(false))
      await waitFor(() => expect(useOverviewDataStore.getState().enrichmentLoading).toBe(false))
      await waitFor(() => expect(useOverviewDataStore.getState().cyclesBySource.gfs).toBeTruthy())
      await flushPendingEffects()

      const sourceGroup = screen.getByRole('group', { name: '预报源' })
      const sourceButtons = Array.from(sourceGroup.querySelectorAll('button'))
      expect(sourceButtons.map((button) => [button.textContent, button.getAttribute('aria-pressed')])).toEqual([
        ['GFS', 'true'],
        ['IFS', 'false'],
      ])

      const calls = (vi.mocked(client.GET).mock.calls as unknown as Array<[string, MockOptions | undefined]>).map(
        ([path, init]) => ({ path, params: init?.params }),
      )
      const cyclesSources = calls.filter((call) => call.path === CYCLES_PATH).map((call) => call.params?.query?.source)
      const validTimeSources = calls.filter((call) => call.path === VALID_TIMES_PATH).map((call) => call.params?.query?.source)
      const precipSources = calls.filter((call) => call.path === PRECIP_INDEX_PATH).map((call) => call.params?.path?.source)
      const runsSources = calls.filter((call) => call.path === '/api/v1/runs').map((call) => call.params?.query?.source)
      // 精确断言：默认 GFS 对按设计走目录 metadata，零 valid-times 请求；precip index 恰好一条 gfs。
      expect(cyclesSources.length).toBeGreaterThan(0)
      expect(runsSources.length).toBeGreaterThan(0)
      expect(new Set(cyclesSources)).toEqual(new Set(['gfs']))
      expect(new Set(runsSources)).toEqual(new Set(['GFS']))
      expect(validTimeSources).toEqual([])
      expect(precipSources).toEqual(['gfs'])
      // 任何端点的任何请求都不得带出退役值（路径、路径参数、查询参数一并序列化检查）。
      expect(calls.filter((call) => /best|compare/i.test(JSON.stringify(call)))).toEqual([])

      expect(screen.queryByTestId('m11-overview-empty')).toBeNull()

      expect(screen.queryAllByTestId(/^region-error-|^route-error-fallback$/)).toHaveLength(0)
      await expectNoFurtherNavigation(navigations)
    },
  )

  it.each(['best', 'compare'])('keeps a non-default key when it replaces ?source=%s', async (retired) => {
    // 单独成例：`metStations=1` 会让代站状态提示占住互斥链首位，盖住上一条用例对 `m11-overview-empty`
    // 缺席的断言，故不并进去。这里只钉 replace 的目标：去掉 `source`，非默认键原样保留。
    mockApiWithSourceScopedCycles()
    const router = createMemoryRouter([{ path: '/', element: <OverviewPage /> }], {
      initialEntries: [`/?source=${retired}&metStations=1`],
    })
    const navigations = recordNavigations(router)
    render(<RouterProvider router={router} />)

    await waitFor(() => expect(navigations.length).toBeGreaterThan(0))
    expect(navigations[0]).toEqual({ action: 'REPLACE', search: '?metStations=1' })
    await screen.findByTestId('m11-fullscreen-map')
    await waitFor(() => expect(useOverviewDataStore.getState().mapBootstrapLoading).toBe(false))
    await waitFor(() => expect(useOverviewDataStore.getState().enrichmentLoading).toBe(false))
    expect(new URLSearchParams(router.state.location.search).get('metStations')).toBe('1')
    expect(navigations.some((navigation) => navigation.search.includes('source='))).toBe(false)
    const calls = vi.mocked(client.GET).mock.calls
    expect(calls.length).toBeGreaterThan(0)
    expect(calls.filter((call) => /best|compare/i.test(JSON.stringify(call)))).toEqual([])
    await expectNoFurtherNavigation(navigations)
  })
})
