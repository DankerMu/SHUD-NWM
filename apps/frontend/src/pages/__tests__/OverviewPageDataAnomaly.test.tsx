// #2129 裁决 B（design D2/D6）：变形载荷在默认 `/`（gfs）上降级为显式「数据异常」，
// 不再抛进渲染、不再与请求失败共用文案、也不再让地图 bootstrap 无限加载。
import { act, render, screen, waitFor } from '@testing-library/react'
import { RouterProvider, createMemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from 'vitest'

import { OverviewPage } from '@/pages/OverviewPage'
import { BASIN_LIST_MAX_PAGES, BASIN_LIST_PAGE_LENGTH, useOverviewDataStore } from '@/stores/overviewData'
import { installMaplibreStubMap, maplibreMapStubProps } from '@/test/maplibreStub'
import { CYCLES_PATH, DEFAULT_CYCLE, basin, mockApi, resetOverviewDataTestState, success } from '@/test/overviewDataFixture'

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

const validCycleEntry = { cycle_time: DEFAULT_CYCLE, valid_time_start: DEFAULT_CYCLE, valid_time_end: '2026-05-18T06:00:00Z' }

let consoleError: MockInstance<typeof console.error>

beforeEach(() => {
  resetOverviewDataTestState()
  consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined)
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

afterEach(() => {
  consoleError.mockRestore()
})

function renderDefaultOverview() {
  const router = createMemoryRouter([{ path: '/', element: <OverviewPage /> }], { initialEntries: ['/'] })
  render(<RouterProvider router={router} />)
}

async function enrichmentSettled() {
  await waitFor(() => expect(useOverviewDataStore.getState().enrichmentLoading).toBe(false))
}

function boundaryFallbacks() {
  return [...screen.queryAllByTestId(/^region-error-/), ...screen.queryAllByTestId('route-error-fallback')].map((node) =>
    node.getAttribute('data-testid'),
  )
}

describe('OverviewPage data anomaly notice (E7)', () => {
  const malformedCycles = [
    { label: 'a null entry', cycles: [null, validCycleEntry] },
    { label: 'a string array', cycles: [DEFAULT_CYCLE] },
  ]

  it.each(malformedCycles)('shows 数据异常 naming 起报时次 for gfs cycles with $label, keeping every region rendered', async ({ cycles }) => {
    mockApi({ [CYCLES_PATH]: () => success({ source: 'gfs', cycles, default_cycle: DEFAULT_CYCLE }) })
    renderDefaultOverview()
    await enrichmentSettled()
    await waitFor(() => expect(useOverviewDataStore.getState().cyclesBySource.gfs).toBeDefined())

    expect(boundaryFallbacks()).toEqual([])
    const notice = await screen.findByTestId('m11-data-anomaly', undefined, { timeout: 2000 })
    expect(notice).toHaveTextContent('数据异常：起报时次返回格式不符，已按不可用处理')
    expect(screen.getByTestId('m11-fullscreen-map')).toBeInTheDocument()
    expect(screen.getByTestId('m11-floating-legend')).toBeInTheDocument()
    expect(screen.getByTestId('m11-bottom-control-bar')).toBeInTheDocument()
  })
})

describe('OverviewPage bootstrap data anomaly (E8)', () => {
  it('names 数据异常 in the empty/error notice when basins are not an array', async () => {
    mockApi({ '/api/v1/basins': () => success({ items: [basin] }) })
    renderDefaultOverview()
    await enrichmentSettled()

    const notice = await screen.findByTestId('m11-overview-empty', undefined, { timeout: 2000 })
    expect(notice).toHaveTextContent('数据异常')
    expect(screen.queryByTestId('m11-overview-loading')).toBeNull()
  })

  it('settles the loading notice and names 数据异常 when layers contain a null element', async () => {
    mockApi({ '/api/v1/layers': () => success([null]) })
    renderDefaultOverview()
    await enrichmentSettled()

    // 有界等待：改动前 bootstrap 快照与 bootstrapError 都不写，加载提示会一直挂着。
    await waitFor(() => expect(screen.queryByTestId('m11-overview-loading')).toBeNull(), { timeout: 2000 })
    expect(screen.getByTestId('m11-overview-empty')).toHaveTextContent('数据异常')
  })
})

describe('OverviewPage floating notices keep the map usable', () => {
  function expectMapAndControlsRendered() {
    expect(screen.getByTestId('m11-fullscreen-map')).toBeInTheDocument()
    expect(screen.getByTestId('mock-maplibre-map')).toBeInTheDocument()
    expect(screen.getByTestId('m11-floating-legend')).toBeInTheDocument()
    expect(screen.getByTestId('m11-bottom-control-bar')).toBeInTheDocument()
  }

  it('states the reason in m11-overview-empty when the basin inventory is empty, with the map still rendered', async () => {
    mockApi({ '/api/v1/basins': () => success([]) })
    renderDefaultOverview()
    await enrichmentSettled()

    const notice = await screen.findByTestId('m11-overview-empty', undefined, { timeout: 2000 })
    expect(useOverviewDataStore.getState().overview?.basins ?? []).toHaveLength(0)
    expect(useOverviewDataStore.getState().bootstrapError).toBeNull()
    expect(notice.textContent).toBe('暂无可用流域数据')
    expectMapAndControlsRendered()
  })

  it('states the bootstrap failure in m11-overview-empty, with the map still rendered', async () => {
    mockApi({
      '/api/v1/basins': () => {
        throw new Error('basins down')
      },
    })
    renderDefaultOverview()
    await enrichmentSettled()

    await waitFor(() => expect(useOverviewDataStore.getState().bootstrapError).not.toBeNull())
    const notice = await screen.findByTestId('m11-overview-empty', undefined, { timeout: 2000 })
    expect(notice.textContent).toBe(useOverviewDataStore.getState().bootstrapError)
    expectMapAndControlsRendered()
  })

  it('states the basin page-cap failure in m11-overview-empty with the station overlay off (#3505)', async () => {
    // 比上限多一个满页、再接一个短页：取到 BASIN_LIST_MAX_PAGES 页即以暂不可用失败；
    // 去掉上限时取数有界地成功。下面先等两种结局都会到达的落定信号（加载结束、overview 已写入、
    // 加载提示消失），再同步断言错误文案：去掉上限时本例以断言失败变红，而不是等待超时。
    const calls = mockApi({
      '/api/v1/basins': (options) => {
        const offset = Number(options.params?.query?.offset ?? 0)
        const rowCount = offset <= BASIN_LIST_MAX_PAGES * BASIN_LIST_PAGE_LENGTH ? BASIN_LIST_PAGE_LENGTH : 1
        return success(
          Array.from({ length: rowCount }, (_, i) => ({
            ...basin,
            basin_id: `basin-${offset + i}`,
            basin_name: `Basin ${offset + i}`,
          })),
        )
      },
    })
    renderDefaultOverview()

    await waitFor(
      () => {
        const state = useOverviewDataStore.getState()
        expect(state.overview).not.toBeNull()
        expect(state.mapBootstrapLoading).toBe(false)
        expect(state.enrichmentLoading).toBe(false)
        expect(screen.queryByTestId('m11-overview-loading')).toBeNull()
      },
      { timeout: 10_000 },
    )
    expect(useOverviewDataStore.getState().bootstrapError).toBe('basins: 暂不可用')
    expect(screen.getByTestId('m11-overview-empty').textContent).toBe('basins: 暂不可用')
    expect(screen.queryByTestId('m11-met-station-status')).toBeNull()
    expect(useOverviewDataStore.getState().overview?.basins ?? []).toHaveLength(0)
    const offsets = calls.filter((call) => call.path === '/api/v1/basins').map((call) => Number(call.query?.offset))
    expect(offsets.length).toBeGreaterThan(0)
    expect(offsets.every((offset) => offset < BASIN_LIST_MAX_PAGES * BASIN_LIST_PAGE_LENGTH)).toBe(true)
    expectMapAndControlsRendered()
  }, 15_000)

  it('shows a business-layer map source error in m11-map-source-error and keeps the layers and controls', async () => {
    mockApi({})
    renderDefaultOverview()
    await enrichmentSettled()
    await waitFor(() => expect(screen.queryByTestId('m11-overview-loading')).toBeNull(), { timeout: 2000 })

    const sourcesBefore = screen.getAllByTestId('maplibre-source').map((node) => node.getAttribute('data-source-id'))
    expect(sourcesBefore.length).toBeGreaterThan(0)
    expect(screen.queryByTestId('m11-map-source-error')).toBeNull()

    // 生产 `onError` 经桩的 props 透出（桩类型只声明了它用到的事件，这里按 MapLibre 的 error 事件形状调用）。
    const mapProps = maplibreMapStubProps.current as { onError?: (event: { sourceId?: string; error?: { message?: string } }) => void } | null
    expect(mapProps?.onError).toBeTypeOf('function')
    act(() => mapProps?.onError?.({ sourceId: 'hydro-mvt', error: { message: 'hydro tile failed' } }))

    expect(screen.getByTestId('m11-map-source-error')).toHaveTextContent('hydro tile failed')
    expect(screen.getAllByTestId('maplibre-source').map((node) => node.getAttribute('data-source-id'))).toEqual(sourcesBefore)
    expectMapAndControlsRendered()
  })

  async function settledMapErrorHandler() {
    mockApi({})
    renderDefaultOverview()
    await enrichmentSettled()
    await waitFor(() => expect(screen.queryByTestId('m11-overview-loading')).toBeNull(), { timeout: 2000 })
    const mapProps = maplibreMapStubProps.current as { onError?: (event: { sourceId?: string; error?: { message?: string } }) => void } | null
    expect(mapProps?.onError).toBeTypeOf('function')
    return (event: { sourceId?: string; error?: { message?: string } }) => act(() => mapProps?.onError?.(event))
  }

  it('shows the fixed fallback text in m11-map-source-error when the business-layer error message is empty', async () => {
    const fireMapError = await settledMapErrorHandler()

    fireMapError({ sourceId: 'hydro-mvt', error: { message: '' } })

    expect(screen.getByTestId('m11-map-source-error').textContent).toBe('地图源加载失败，受影响图层暂不可用。')
    expectMapAndControlsRendered()
  })

  it('raises no m11-map-source-error notice for an error whose message mentions glyphs', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    try {
      const fireMapError = await settledMapErrorHandler()

      fireMapError({ sourceId: 'met-stations', error: { message: 'layers.met-station-count: use of "text-field" requires a style "glyphs" property' } })

      expect(screen.queryByTestId('m11-map-source-error')).toBeNull()
      expectMapAndControlsRendered()
    } finally {
      warn.mockRestore()
    }
  })
})

describe('OverviewPage runs data anomaly (E5 page)', () => {
  it('surfaces a runs shape error as the data anomaly notice while basins are non-empty', async () => {
    mockApi({ '/api/v1/runs': () => success({ items: 'x', total: 0, limit: 20, offset: 0 }) })
    renderDefaultOverview()
    await enrichmentSettled()

    const notice = await screen.findByTestId('m11-data-anomaly', undefined, { timeout: 2000 })
    expect(notice).toHaveTextContent('运行记录')
    expect(screen.queryByTestId('m11-overview-empty')).toBeNull()
    expect(useOverviewDataStore.getState().overview?.basins.length ?? 0).toBeGreaterThan(0)
  })
})
