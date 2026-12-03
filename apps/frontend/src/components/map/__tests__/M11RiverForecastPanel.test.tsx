import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { client } from '@/api/client'
import { formatIssueTime, M11IssueTimeSelect } from '@/components/map/M11PopupChrome'
import { M11RiverForecastPanel, type M11RiverPopupSegment } from '@/components/map/M11RiverForecastPanel'
import type { HydroMetSource } from '@/lib/hydroMet/queryState'
import { fetchHydroMetLatestProduct, type QhhLatestProduct } from '@/stores/hydroMetBootstrap'

vi.mock('@/api/client', () => ({ client: { GET: vi.fn() } }))

// 面板按源解析 latest-product（GFS+IFS 各一次），mock 它隔离双源/honest 逻辑。
vi.mock('@/stores/hydroMetBootstrap', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/stores/hydroMetBootstrap')>()
  return { ...actual, fetchHydroMetLatestProduct: vi.fn() }
})

vi.mock('echarts-for-react/lib/core', () => ({
  default: ({ option }: { option: unknown }) => <pre data-testid="mock-forecast-echarts">{JSON.stringify(option)}</pre>,
}))
vi.mock('@/components/charts/echartsCore', () => ({ echarts: {} }))

function success<T>(data: T) {
  return { status: 'success', data }
}

function product(source: HydroMetSource, overrides: Partial<QhhLatestProduct> = {}): QhhLatestProduct {
  return {
    basin_id: 'basins_qhh',
    model_id: 'basins_qhh_shud',
    basin_version_id: 'bv-1',
    river_network_version_id: 'rn-1',
    source_id: source,
    cycle_time: '2026-05-21T00:00:00Z',
    run_id: 'run-1',
    forcing_version_id: 'forc-1',
    station_count: 10,
    expected_station_count: 10,
    segment_count: 20,
    expected_segment_count: 20,
    status: 'ready',
    run_status: 'published',
    valid_time_start: '2026-05-21T00:00:00Z',
    valid_time_end: '2026-05-28T00:00:00Z',
    river_valid_time_start: '2026-05-21T00:00:00Z',
    river_valid_time_end: '2026-05-28T00:00:00Z',
    forcing_valid_time_start: '2026-05-21T00:00:00Z',
    forcing_valid_time_end: '2026-05-28T00:00:00Z',
    available_horizon_hours: 168,
    expected_horizon_hours: 168,
    shorter_horizon: false,
    availability: {
      ready: true,
      unavailable_reasons: [],
      quality_flags: [],
      quality_notes: [],
    },
    quality: {
      station_sample_count: 1,
      river_sample_count: 1,
      required_station_variables: ['PRCP', 'TEMP', 'RH', 'wind', 'Rn', 'Press'],
      station_variable_coverage: [],
      candidate_limit: 20,
      search_limit: 20,
      context_limit: 20,
      query_indexes: [],
    },
    ...overrides,
  } as QhhLatestProduct
}

const segment: M11RiverPopupSegment = {
  river_segment_id: 'seg-009',
  segment_id: 'seg-009',
  river_network_version_id: 'rn-1',
  basin_version_id: 'bv-1',
  name: 'Main Stem 009',
}

function forecastFor(source: HydroMetSource, riverSegmentId = 'seg-009') {
  const scenario = source === 'IFS' ? 'forecast_ifs_deterministic' : 'forecast_gfs_deterministic'
  const base = source === 'IFS' ? 4000 : 3225
  return {
    river_segment_id: riverSegmentId,
    issue_time: '2026-05-21T00:00:00Z',
    variable: 'q_down',
    unit: 'm3/s',
    series: [
      {
        scenario_id: scenario,
        source_id: source,
        cycle_time: '2026-05-21T00:00:00Z',
        points: [
          { valid_time: '2026-05-21T06:00:00Z', value: base },
          { valid_time: '2026-05-21T12:00:00Z', value: base + 75 },
        ],
      },
    ],
  }
}

// client.GET 按 scenarios query 区分源返回；ifsSegmentId 可注入坏 segment 触发 IFS ok:false。
function mockForecastBySource(opts: { ifsSegmentId?: string } = {}) {
  vi.mocked(client.GET).mockImplementation((async (_path: string, init: { params: { query: { scenarios: string } } }) => {
    const isIfs = init.params.query.scenarios.includes('ifs')
    const body = isIfs ? forecastFor('IFS', opts.ifsSegmentId ?? 'seg-009') : forecastFor('GFS')
    return { data: success(body), error: undefined }
  }) as never)
}

async function openIssueTimeSelect(user: ReturnType<typeof userEvent.setup>, testId: string) {
  const trigger = await screen.findByTestId(testId)
  await user.click(trigger)
  const content = await screen.findByTestId(`${testId}-content`)
  expect(content).toHaveClass('bg-slate-950/95')
  return { trigger, content }
}

interface RenderedOption {
  legend?: unknown
  title?: unknown
  series: Array<{ name: string; lineStyle: { color: string; type: string } }>
}

function renderedOption() {
  return JSON.parse(screen.getByTestId('mock-forecast-echarts').textContent || '{}') as RenderedOption
}

/** 图表上方源标记行里某个源的标记（`<span>`，首个子元素是该源颜色的色块）。 */
function sourceMarker(source: HydroMetSource) {
  return screen.getByText(source, { selector: 'span' })
}

const originalViewport = { width: window.innerWidth, height: window.innerHeight }

function setViewport(width: number, height: number) {
  Object.defineProperty(window, 'innerWidth', { configurable: true, writable: true, value: width })
  Object.defineProperty(window, 'innerHeight', { configurable: true, writable: true, value: height })
  window.dispatchEvent(new Event('resize'))
}

function panelPosition(panel: HTMLElement) {
  return {
    x: Number.parseFloat(panel.style.left),
    y: Number.parseFloat(panel.style.top),
  }
}

async function positionedPanel(testId: string) {
  const panel = await screen.findByTestId(testId)
  await waitFor(() => expect(Number.isFinite(panelPosition(panel).x)).toBe(true))
  return panel
}

function rect(left: number, top: number, width: number, height: number): DOMRect {
  return {
    x: left,
    y: top,
    left,
    top,
    width,
    height,
    right: left + width,
    bottom: top + height,
    toJSON: () => ({}),
  } as DOMRect
}

function expectRectInside(container: DOMRect, target: DOMRect) {
  expect(target.left).toBeGreaterThanOrEqual(container.left)
  expect(target.top).toBeGreaterThanOrEqual(container.top)
  expect(target.right).toBeLessThanOrEqual(container.right)
  expect(target.bottom).toBeLessThanOrEqual(container.bottom)
}

function mockCurveWindowRects({
  containerTestId,
  panelTestId,
  handleTestId,
  closeLabel,
  panelWidth,
  panelHeight,
}: {
  containerTestId: string
  panelTestId: string
  handleTestId: string
  closeLabel: string
  panelWidth: number
  panelHeight: number
}) {
  const original = HTMLElement.prototype.getBoundingClientRect
  return vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function getBoundingClientRect(this: HTMLElement) {
    const testId = this.getAttribute('data-testid')
    const panel = document.querySelector(`[data-testid="${panelTestId}"]`) as HTMLElement | null
    const current = panel ? panelPosition(panel) : { x: 0, y: 0 }
    const left = Number.isFinite(current.x) ? current.x : 0
    const top = Number.isFinite(current.y) ? current.y : 0

    if (testId === containerTestId) return rect(0, 0, 900, 600)
    if (testId === panelTestId) return rect(left, top, panelWidth, panelHeight)
    if (testId === handleTestId) return rect(left, top, panelWidth, 72)
    if (this.getAttribute('aria-label') === closeLabel) return rect(left + panelWidth - 44, top + 12, 28, 28)
    return original.call(this)
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  setViewport(originalViewport.width, originalViewport.height)
  vi.mocked(fetchHydroMetLatestProduct).mockImplementation((async ({ source }: { source: HydroMetSource }) => product(source)) as never)
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('M11RiverForecastPanel', () => {
  it('renders GFS + IFS on one axis in a side panel with wheel zoom, no source switch', async () => {
    mockForecastBySource()
    render(<M11RiverForecastPanel basinId="basins_qhh" segment={segment} />)

    expect(screen.getByTestId('m11-river-forecast-panel')).toBeInTheDocument()
    await screen.findByTestId('m11-river-panel-chart')
    expect(screen.queryByTestId('m11-river-panel-loading')).not.toBeInTheDocument()
    const option = screen.getByTestId('mock-forecast-echarts').textContent ?? ''
    // 双源同图：GFS(3225) 与 IFS(4000) 两条 series 同时渲染
    expect(option).toContain('3225')
    expect(option).toContain('4000')
    // 滚轮缩放时间轴
    expect(option).toContain('"dataZoom"')
    // 不再有 GFS/IFS 切换控件（不做切换）
    expect(screen.queryByRole('button', { name: /GFS|IFS/ })).not.toBeInTheDocument()
    // 两源各解析一次 latest-product
    expect(fetchHydroMetLatestProduct).toHaveBeenCalledWith(expect.objectContaining({ source: 'GFS', basinId: 'basins_qhh' }))
    expect(fetchHydroMetLatestProduct).toHaveBeenCalledWith(expect.objectContaining({ source: 'IFS', basinId: 'basins_qhh' }))
  })

  it('drags only from the header and clamps the river window inside the viewport', async () => {
    setViewport(1024, 768)
    mockForecastBySource()
    render(<M11RiverForecastPanel basinId="basins_qhh" segment={segment} />)

    const panel = await positionedPanel('m11-river-forecast-panel')
    const initial = panelPosition(panel)
    await screen.findByTestId('m11-river-panel-chart')

    fireEvent.pointerDown(screen.getByTestId('m11-river-panel-chart'), { button: 0, clientX: initial.x + 80, clientY: initial.y + 160 })
    fireEvent.pointerMove(window, { clientX: initial.x + 240, clientY: initial.y + 260 })
    fireEvent.pointerUp(window)
    expect(panelPosition(panel)).toEqual(initial)

    const handle = screen.getByTestId('m11-river-forecast-panel-drag-handle')
    fireEvent.pointerDown(handle, { button: 0, clientX: initial.x + 24, clientY: initial.y + 24 })
    fireEvent.pointerMove(window, { clientX: -4000, clientY: -4000 })
    fireEvent.pointerUp(window)
    expect(panelPosition(panel)).toEqual({ x: 12, y: 12 })

    fireEvent.pointerDown(handle, { button: 0, clientX: 24, clientY: 24 })
    fireEvent.pointerMove(window, { clientX: 4000, clientY: 4000 })
    fireEvent.pointerUp(window)
    expect(panelPosition(panel).x).toBeCloseTo(1024 - Math.min(704, Math.max(1024 * 0.42, 480)) - 12)
    expect(panelPosition(panel).y).toBeCloseTo(768 - Math.min(Math.min(704, Math.max(1024 * 0.42, 480)) * 9 / 16, 768 - 24) - 12)
  })

  it('keeps the river window, drag handle, and close button inside a nonzero map container', async () => {
    setViewport(900, 600)
    mockForecastBySource()
    const rectSpy = mockCurveWindowRects({
      containerTestId: 'm11-map-container',
      panelTestId: 'm11-river-forecast-panel',
      handleTestId: 'm11-river-forecast-panel-drag-handle',
      closeLabel: '关闭面板',
      panelWidth: 378,
      panelHeight: 213,
    })

    try {
      render(
        <section data-testid="m11-map-container">
          <M11RiverForecastPanel basinId="basins_qhh" segment={segment} onClose={() => undefined} />
        </section>,
      )

      const panel = await positionedPanel('m11-river-forecast-panel')
      const handle = screen.getByTestId('m11-river-forecast-panel-drag-handle')
      const close = screen.getByLabelText('关闭面板')
      const initial = panelPosition(panel)

      fireEvent.pointerDown(handle, { button: 0, clientX: initial.x + 24, clientY: initial.y + 24 })
      fireEvent.pointerMove(window, { clientX: 5000, clientY: 5000 })
      fireEvent.pointerUp(window)

      const containerRect = screen.getByTestId('m11-map-container').getBoundingClientRect()
      expectRectInside(containerRect, panel.getBoundingClientRect())
      expectRectInside(containerRect, handle.getBoundingClientRect())
      expectRectInside(containerRect, close.getBoundingClientRect())
    } finally {
      rectSpy.mockRestore()
    }
  })

  it('keeps the dragged river window placement when the river identity changes', async () => {
    mockForecastBySource()
    const { rerender } = render(<M11RiverForecastPanel basinId="basins_qhh" segment={segment} />)

    const panel = await positionedPanel('m11-river-forecast-panel')
    const initial = panelPosition(panel)
    const handle = screen.getByTestId('m11-river-forecast-panel-drag-handle')
    fireEvent.pointerDown(handle, { button: 0, clientX: initial.x + 24, clientY: initial.y + 24 })
    fireEvent.pointerMove(window, { clientX: initial.x + 180, clientY: initial.y + 120 })
    fireEvent.pointerUp(window)
    const dragged = panelPosition(panel)
    expect(dragged).not.toEqual(initial)

    rerender(
      <M11RiverForecastPanel
        basinId="basins_qhh"
        segment={{ ...segment, river_segment_id: 'seg-010', segment_id: 'seg-010', name: 'Main Stem 010' }}
      />,
    )

    expect(screen.getByText('Main Stem 010')).toBeInTheDocument()
    await waitFor(() => expect(panelPosition(panel)).toEqual(dragged))
  })

  it('renders a readable river segment title while preserving the raw segment ID', async () => {
    const rawSegmentId = 'basins_qhh_shud_shud_riv_000974'
    mockForecastBySource()
    render(
      <M11RiverForecastPanel
        basinId="basins_qhh"
        segment={{
          ...segment,
          river_segment_id: rawSegmentId,
          segment_id: rawSegmentId,
          name: rawSegmentId,
        }}
      />,
    )

    expect(screen.getByText('QHH 河段 974')).toBeInTheDocument()
    expect(screen.getByText(`河段 ID ${rawSegmentId}`)).toBeInTheDocument()
    await screen.findByTestId('m11-river-panel-empty')
  })

  it('does not cache segment forecast-series across reopened segment panels', async () => {
    mockForecastBySource()
    const { unmount } = render(<M11RiverForecastPanel basinId="basins_qhh" segment={segment} />)

    await screen.findByTestId('m11-river-panel-chart')
    expect(fetchHydroMetLatestProduct).toHaveBeenCalledTimes(2)
    expect(client.GET).toHaveBeenCalledTimes(2)
    unmount()

    render(<M11RiverForecastPanel basinId="basins_qhh" segment={segment} />)

    await screen.findByTestId('m11-river-panel-chart')
    expect(fetchHydroMetLatestProduct).toHaveBeenCalledTimes(4)
    expect(client.GET).toHaveBeenCalledTimes(4)
    expect(screen.queryByTestId('m11-river-panel-loading')).not.toBeInTheDocument()
  })

  it('still draws the valid source and lists the failed one when one source fails validation', async () => {
    mockForecastBySource({ ifsSegmentId: 'seg-OTHER' }) // IFS 响应 segment 不匹配 → ok:false
    render(<M11RiverForecastPanel basinId="basins_qhh" segment={segment} />)

    await screen.findByTestId('m11-river-panel-chart')
    const option = screen.getByTestId('mock-forecast-echarts').textContent ?? ''
    expect(option).toContain('3225') // GFS 仍绘制
    expect(option).not.toContain('4000') // IFS 未绘制
    expect(screen.getByTestId('m11-river-panel-partial')).toHaveTextContent('IFS')
  })

  it('restores the 起报时间 selector from available_issue_times and reloads both sources on change', async () => {
    const user = userEvent.setup()
    const cycles = ['2026-05-21T00:00:00Z', '2026-05-20T12:00:00Z', '2026-05-20T00:00:00Z']
    // 后端如实回显所请求的 cycle（cycle=null → 最新一轮）
    vi.mocked(fetchHydroMetLatestProduct).mockImplementation(
      (async ({ source, cycle }: { source: HydroMetSource; cycle: string | null }) =>
        product(source, { available_issue_times: cycles, cycle_time: cycle ?? cycles[0] })) as never,
    )
    mockForecastBySource()
    render(<M11RiverForecastPanel basinId="basins_qhh" segment={segment} />)

    // 初次加载用最新一轮（cycle=null）
    await screen.findByTestId('m11-river-panel-chart')
    const { trigger } = await openIssueTimeSelect(user, 'm11-river-panel-cycle')
    expect(trigger).toHaveTextContent(formatIssueTime(cycles[0]))
    expect(screen.getAllByRole('option')).toHaveLength(cycles.length) // 双源一致 → 单一列表列出全部时次
    expect(trigger).not.toBeDisabled() // 加载完成后可交互（加载间隙 disabled，规避选到上一河段的 stale 列表）
    expect(screen.getByTestId('m11-river-forecast-panel')).toBeInTheDocument()
    expect(fetchHydroMetLatestProduct).toHaveBeenCalledWith(expect.objectContaining({ source: 'GFS', cycle: null }))

    // 切到第二个起报时次 → GFS+IFS 都用该 cycle 重载
    vi.mocked(fetchHydroMetLatestProduct).mockClear()
    await user.click(screen.getByRole('option', { name: formatIssueTime(cycles[1]) }))
    await waitFor(() => {
      expect(fetchHydroMetLatestProduct).toHaveBeenCalledWith(expect.objectContaining({ source: 'GFS', cycle: cycles[1] }))
      expect(fetchHydroMetLatestProduct).toHaveBeenCalledWith(expect.objectContaining({ source: 'IFS', cycle: cycles[1] }))
    })
  })

  it('keeps a stale selected cycle honest and recoverable when it drops out of available_issue_times', async () => {
    const user = userEvent.setup()
    const latestCycle = '2026-05-21T00:00:00Z'
    const staleCycle = '2026-05-20T12:00:00Z'
    const initialCycles = [latestCycle, staleCycle]
    // 选中的旧时次滑出候选窗口后，后端回退到 latest，且 refreshed available_issue_times 只剩 latest。
    vi.mocked(fetchHydroMetLatestProduct).mockImplementation(
      (async ({ source, cycle }: { source: HydroMetSource; cycle: string | null }) => {
        const availableIssueTimes = cycle === staleCycle || cycle === latestCycle ? [latestCycle] : initialCycles
        return product(source, { available_issue_times: availableIssueTimes, cycle_time: latestCycle })
      }) as never,
    )
    mockForecastBySource()
    render(<M11RiverForecastPanel basinId="basins_qhh" segment={segment} />)

    await screen.findByTestId('m11-river-panel-chart') // 初次（最新）正常渲染
    expect(screen.getByTestId('m11-river-panel-cycle')).toHaveAttribute('title', formatIssueTime(latestCycle)) // 普通时次：title 即普通标签
    await openIssueTimeSelect(user, 'm11-river-panel-cycle')
    await user.click(screen.getByRole('option', { name: formatIssueTime(staleCycle) })) // 选旧时次；后端仍回最新

    // honest 红线：不静默画 latest 数据，也不把 selector 假显示成 latest。
    const empty = await screen.findByTestId('m11-river-panel-empty')
    expect(empty.textContent).toMatch(/起报.*已不可用/)
    expect(screen.queryByTestId('m11-river-panel-chart')).not.toBeInTheDocument()
    expect(screen.getByTestId('m11-river-panel-cycle')).toHaveTextContent(formatIssueTime(staleCycle))
    // 触发器里的长标签会被截断，完整标签留在 title 上。
    expect(screen.getByTestId('m11-river-panel-cycle')).toHaveAttribute('title', `${formatIssueTime(staleCycle)} · 磁盘保留不可用`)

    await openIssueTimeSelect(user, 'm11-river-panel-cycle')
    const staleOption = screen.getByRole('option', { name: /05-20 12:00 UTC.*磁盘保留不可用/ })
    expect(staleOption).toHaveAttribute('aria-disabled', 'true')

    vi.mocked(fetchHydroMetLatestProduct).mockClear()
    vi.mocked(client.GET).mockClear()
    await user.click(screen.getByRole('option', { name: formatIssueTime(latestCycle) }))
    await waitFor(() => {
      expect(fetchHydroMetLatestProduct).toHaveBeenCalledWith(expect.objectContaining({ source: 'GFS', cycle: latestCycle }))
      expect(fetchHydroMetLatestProduct).toHaveBeenCalledWith(expect.objectContaining({ source: 'IFS', cycle: latestCycle }))
    })
    await screen.findByTestId('m11-river-panel-chart')
  })

  it('keeps issue-time choices recoverable when both downstream forecast-series paths fail after latest-product', async () => {
    const user = userEvent.setup()
    const latestCycle = '2026-05-21T00:00:00Z'
    const retainedCycle = '2026-05-20T12:00:00Z'
    const cycles = [latestCycle, retainedCycle]
    vi.mocked(fetchHydroMetLatestProduct).mockImplementation(
      (async ({ source, cycle }: { source: HydroMetSource; cycle: string | null }) =>
        product(source, { available_issue_times: cycles, cycle_time: cycle ?? latestCycle })) as never,
    )
    vi.mocked(client.GET).mockResolvedValue({ data: undefined, error: { message: 'forecast-series failed' } } as never)

    render(<M11RiverForecastPanel basinId="basins_qhh" segment={segment} />)

    const empty = await screen.findByTestId('m11-river-panel-empty')
    expect(empty).toHaveTextContent('GFS')
    expect(empty).toHaveTextContent('IFS')
    expect(screen.getByTestId('m11-river-panel-cycle')).toHaveTextContent(formatIssueTime(latestCycle))

    await openIssueTimeSelect(user, 'm11-river-panel-cycle')
    expect(screen.getAllByRole('option')).toHaveLength(cycles.length)

    vi.mocked(fetchHydroMetLatestProduct).mockClear()
    await user.click(screen.getByRole('option', { name: formatIssueTime(retainedCycle) }))
    await waitFor(() => {
      expect(fetchHydroMetLatestProduct).toHaveBeenCalledWith(expect.objectContaining({ source: 'GFS', cycle: retainedCycle }))
      expect(fetchHydroMetLatestProduct).toHaveBeenCalledWith(expect.objectContaining({ source: 'IFS', cycle: retainedCycle }))
    })
    await screen.findByTestId('m11-river-panel-empty')

    await openIssueTimeSelect(user, 'm11-river-panel-cycle')
    vi.mocked(fetchHydroMetLatestProduct).mockClear()
    vi.mocked(client.GET).mockClear()
    await user.click(screen.getByRole('option', { name: formatIssueTime(latestCycle) }))
    await waitFor(() => {
      expect(fetchHydroMetLatestProduct).toHaveBeenCalledWith(expect.objectContaining({ source: 'GFS', cycle: latestCycle }))
      expect(fetchHydroMetLatestProduct).toHaveBeenCalledWith(expect.objectContaining({ source: 'IFS', cycle: latestCycle }))
      expect(client.GET).toHaveBeenCalledTimes(2)
    })
  })

  it('draws GFS as a solid #22d3ee line and IFS as a dashed #34d399 line', async () => {
    mockForecastBySource()
    render(<M11RiverForecastPanel basinId="basins_qhh" segment={segment} />)

    await screen.findByTestId('m11-river-panel-chart')
    const option = renderedOption()
    expect(option.series.map((series) => series.name)).toEqual(['GFS', 'IFS'])
    expect(option.series.find((series) => series.name === 'GFS')?.lineStyle).toMatchObject({ color: '#22d3ee', type: 'solid' })
    expect(option.series.find((series) => series.name === 'IFS')?.lineStyle).toMatchObject({ color: '#34d399', type: 'dashed' })
  })

  it('shows the legend as a row of GFS and IFS source markers above the chart, with no echarts legend or title', async () => {
    mockForecastBySource()
    render(<M11RiverForecastPanel basinId="basins_qhh" segment={segment} />)

    const chart = await screen.findByTestId('m11-river-panel-chart')
    for (const [source, color] of [['GFS', 'rgb(34, 211, 238)'], ['IFS', 'rgb(52, 211, 153)']] as const) {
      const marker = sourceMarker(source)
      expect(marker).not.toHaveClass('line-through')
      expect(marker.firstElementChild).toHaveStyle({ backgroundColor: color })
      // 标记行在图表区之前（上方）。
      expect(marker.compareDocumentPosition(chart) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    }
    const option = renderedOption()
    expect(option).not.toHaveProperty('legend')
    expect(option).not.toHaveProperty('title')
  })

  it.each([
    { arm: 'fails validation (ok:false)', mockIfs: () => mockForecastBySource({ ifsSegmentId: 'seg-OTHER' }) },
    {
      arm: 'fails its request',
      mockIfs: () =>
        vi.mocked(client.GET).mockImplementation((async (_path: string, init: { params: { query: { scenarios: string } } }) =>
          init.params.query.scenarios.includes('ifs')
            ? { data: undefined, error: { message: 'forecast-series failed' } }
            : { data: success(forecastFor('GFS')), error: undefined }) as never),
    },
  ])('draws only GFS and strikes the IFS marker through when IFS $arm', async ({ mockIfs }) => {
    mockIfs()
    render(<M11RiverForecastPanel basinId="basins_qhh" segment={segment} />)

    await screen.findByTestId('m11-river-panel-chart')
    expect(renderedOption().series.map((series) => series.name)).toEqual(['GFS'])
    expect(sourceMarker('IFS')).toHaveClass('line-through')
    expect(sourceMarker('GFS')).not.toHaveClass('line-through')
    const partial = screen.getByTestId('m11-river-panel-partial')
    expect(partial.textContent).toMatch(/^IFS：\S/)
    expect(partial).not.toHaveTextContent('GFS')
  })

  it('lists both reasons in the empty state, draws no curve and keeps the segment display name as the title when both sources fail', async () => {
    vi.mocked(client.GET).mockResolvedValue({ data: undefined, error: { message: 'forecast-series failed' } } as never)
    render(<M11RiverForecastPanel basinId="basins_qhh" segment={segment} />)

    const empty = await screen.findByTestId('m11-river-panel-empty')
    const reasons = Array.from(empty.querySelectorAll('li')).map((item) => item.textContent ?? '')
    expect(reasons).toHaveLength(2)
    expect(reasons[0]).toMatch(/^GFS：\S/)
    expect(reasons[1]).toMatch(/^IFS：\S/)
    expect(screen.queryByTestId('mock-forecast-echarts')).not.toBeInTheDocument()
    expect(within(screen.getByTestId('m11-river-forecast-panel')).getByText('Main Stem 009')).toBeInTheDocument()
  })

  it('refuses only the source whose latest-product returns another cycle than the selected one', async () => {
    const user = userEvent.setup()
    const latestCycle = '2026-05-21T00:00:00Z'
    const olderCycle = '2026-05-20T12:00:00Z'
    // GFS 如实回显所请求的时次；IFS 总是回最新一轮。
    vi.mocked(fetchHydroMetLatestProduct).mockImplementation(
      (async ({ source, cycle }: { source: HydroMetSource; cycle: string | null }) =>
        product(source, {
          available_issue_times: [latestCycle, olderCycle],
          cycle_time: source === 'GFS' ? cycle ?? latestCycle : latestCycle,
        })) as never,
    )
    // forecast-series 回显所请求的 issue_time（GFS 选旧时次后仍能通过校验）。
    vi.mocked(client.GET).mockImplementation((async (
      _path: string,
      init: { params: { query: { scenarios: string; issue_time: string } } },
    ) => {
      const body = forecastFor(init.params.query.scenarios.includes('ifs') ? 'IFS' : 'GFS')
      const issueTime = init.params.query.issue_time
      return {
        data: success({ ...body, issue_time: issueTime, series: body.series.map((item) => ({ ...item, cycle_time: issueTime })) }),
        error: undefined,
      }
    }) as never)
    render(<M11RiverForecastPanel basinId="basins_qhh" segment={segment} />)

    await screen.findByTestId('m11-river-panel-chart')
    await openIssueTimeSelect(user, 'm11-river-panel-cycle')
    vi.mocked(client.GET).mockClear()
    await user.click(screen.getByRole('option', { name: formatIssueTime(olderCycle) }))

    await waitFor(() =>
      expect(screen.getByTestId('m11-river-panel-partial')).toHaveTextContent(`IFS：起报 ${formatIssueTime(olderCycle)} 已不可用`),
    )
    expect(screen.getByTestId('m11-river-panel-partial').textContent).toBe(`IFS：起报 ${formatIssueTime(olderCycle)} 已不可用`)
    expect(renderedOption().series.map((series) => series.name)).toEqual(['GFS'])
    // 不以返回的另一个时次代替：IFS 的 forecast-series 根本不请求。
    const scenarios = vi.mocked(client.GET).mock.calls.map(
      (call) => (call[1] as unknown as { params: { query: { scenarios: string } } }).params.query.scenarios,
    )
    expect(scenarios).toEqual(['forecast_gfs_deterministic'])
  })

  it('states that the segment basin could not be resolved and requests nothing when basinId=null', async () => {
    render(<M11RiverForecastPanel basinId={null} segment={segment} />)

    expect(screen.getByTestId('m11-river-panel-empty').textContent).toBe('未能确定该河段所属流域，暂无预报数据')
    expect(screen.queryByTestId('mock-forecast-echarts')).not.toBeInTheDocument()
    // 让挂载后的 effect 有机会跑完，再断言零请求。
    await act(async () => {})
    expect(screen.getByTestId('m11-river-panel-empty').textContent).toBe('未能确定该河段所属流域，暂无预报数据')
    expect(vi.mocked(fetchHydroMetLatestProduct)).not.toHaveBeenCalled()
    expect(vi.mocked(client.GET)).not.toHaveBeenCalled()
  })
})

describe('M11IssueTimeSelect', () => {
  it('filters blank and duplicate issue times and keeps a selected out-of-list issue time as a disabled first item', async () => {
    const user = userEvent.setup()
    const latestCycle = '2026-05-21T00:00:00Z'
    const staleCycle = '2026-05-20T12:00:00Z'
    const onIssueTimeChange = vi.fn()

    render(
      <M11IssueTimeSelect
        issueTimes={['', '  ', ` ${latestCycle} `, latestCycle, '']}
        issueTime={` ${staleCycle} `}
        onIssueTimeChange={onIssueTimeChange}
      />,
    )

    expect(screen.getByTestId('m11-popup-issue-time')).toHaveTextContent(formatIssueTime(staleCycle))
    await user.click(screen.getByTestId('m11-popup-issue-time'))

    const options = screen.getAllByRole('option')
    expect(options).toHaveLength(2)
    expect(options.map((option) => option.textContent)).toEqual([
      `${formatIssueTime(staleCycle)} · 磁盘保留不可用`,
      formatIssueTime(latestCycle),
    ])
    const staleOption = screen.getByRole('option', { name: /05-20 12:00 UTC.*磁盘保留不可用/ })
    expect(staleOption).toHaveAttribute('aria-disabled', 'true')
    expect(staleOption).toHaveAttribute('data-retention-unavailable', 'true')

    await user.click(screen.getByRole('option', { name: formatIssueTime(latestCycle) }))
    expect(onIssueTimeChange).toHaveBeenCalledWith(latestCycle)
  })

  it('keeps every listed issue time selectable and unlabelled, and labels the trigger by default', async () => {
    const user = userEvent.setup()
    const cycles = ['2026-05-21T00:00:00Z', '2026-05-20T12:00:00Z', '2026-05-20T00:00:00Z']
    const onIssueTimeChange = vi.fn()

    render(
      <M11IssueTimeSelect
        issueTimes={cycles}
        issueTime={cycles[0]}
        onIssueTimeChange={onIssueTimeChange}
      />,
    )

    // 不传 ariaLabel：测的是缺省可访问名。
    const trigger = screen.getByTestId('m11-popup-issue-time')
    expect(trigger).toHaveAccessibleName('起报时间选择')
    expect(trigger).toHaveTextContent(formatIssueTime(cycles[0]))
    await user.click(trigger)

    // 在列时次一律可选、无后缀：只有“已选但不在列表里”的保留时次才不可用。
    const options = screen.getAllByRole('option')
    expect(options.map((option) => option.textContent)).toEqual(cycles.map((cycle) => formatIssueTime(cycle)))
    for (const option of options) {
      expect(option).not.toHaveAttribute('data-retention-unavailable')
      expect(option).not.toHaveAttribute('aria-disabled', 'true')
    }

    await user.click(screen.getByRole('option', { name: formatIssueTime(cycles[1]) }))
    expect(onIssueTimeChange).toHaveBeenCalledTimes(1)
    expect(onIssueTimeChange).toHaveBeenCalledWith(cycles[1])
  })
})
