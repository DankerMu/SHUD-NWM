import { describe, expect, it } from 'vitest'

import type { components } from '@/api/types'
import {
  activeCycleValidTimesErrorDisabledReason,
  createSourceScenarioSelection,
  failClosedDischargeDisabledReason,
  getM11LayerLegend,
  mergeLayerCatalogs,
  mergeLayerStates,
  normalizeLayerStates,
  pendingActiveCycleValidTimesDisabledReason,
} from '@/lib/m11/overviewDataContracts'
import { defaultM11QueryState } from '@/lib/m11/queryState'
import type { M11QueryState } from '@/lib/m11/queryState'

const query: M11QueryState = {
  ...defaultM11QueryState,
  source: 'gfs',
  cycle: '2026-05-18T00:00:00.000Z',
  validTime: '2026-05-18T06:00:00.000Z',
}

describe('M11 overview data contracts', () => {
  it('retains runless base layers while scoped metadata overrides the matching dynamic layer', () => {
    const runless = [
      {
        layer_id: 'discharge',
        layer_name: 'Discharge',
        layer_type: 'hydrology',
        variables: ['q_down'],
        metadata: { source_generation: 'global' } as never,
      },
      {
        layer_id: 'river-network',
        layer_name: 'River network',
        layer_type: 'base',
        variables: ['geometry'],
        metadata: {
          valid_times: [],
          source_generation: 'river-v1',
          url_template: '/api/v1/tiles/river-network-national/{z}/{x}/{y}.pbf',
        } as never,
      },
    ] satisfies components['schemas']['Layer'][]
    const scoped = [
      {
        ...runless[0],
        metadata: { source_generation: 'run-123' } as never,
      },
      {
        ...runless[1],
        metadata: {
          valid_times: [],
          source_generation: null,
          url_template: '/api/v1/tiles/river-network/{basin_version_id}/{z}/{x}/{y}.pbf',
        } as never,
      },
    ] satisfies components['schemas']['Layer'][]

    const merged = mergeLayerCatalogs(runless, scoped)

    expect(merged.map((layer) => layer.layer_id)).toEqual(['discharge', 'river-network'])
    expect(merged[0].metadata?.source_generation).toBe('run-123')
    expect(merged[1].metadata?.source_generation).toBe('river-v1')
    expect(merged[1].metadata?.url_template).toContain('/river-network-national/')
  })

  it('retains bootstrap base layer state when a later snapshot only carries discharge', () => {
    const bootstrapStates = normalizeLayerStates({
      query,
      layers: [
        {
          layer_id: 'river-network',
          layer_name: 'River network',
          layer_type: 'base',
          variables: ['geometry'],
          metadata: {
            tile_format: 'mvt',
            url_template: '/api/v1/tiles/river-network-national/{z}/{x}/{y}.pbf',
            maplibre_source_layer: 'river_network',
            valid_times: [],
            source_generation: 'river-v1',
          } as never,
        },
      ],
    })
    const dischargeStates = normalizeLayerStates({
      query,
      layers: [
        {
          layer_id: 'discharge',
          layer_name: 'Discharge',
          layer_type: 'hydrology',
          variables: ['q_down'],
          metadata: { valid_times: ['2026-05-18T06:00:00Z'] } as never,
        },
      ],
    })

    expect(mergeLayerStates(bootstrapStates, dischargeStates).map((layer) => layer.layerId)).toEqual([
      'discharge',
      'river-network',
    ])
  })

  it('normalizes only the discharge renderable layer by default', () => {
    const layers = normalizeLayerStates({
      query,
      layers: [
        {
          layer_id: 'discharge',
          layer_name: 'Discharge',
          layer_type: 'hydrology',
          variables: ['q_down'],
          metadata: { layer_id: 'discharge', valid_times: ['2026-05-18T06:00:00Z'] } as never,
        },
      ],
    })

    expect(layers.map((layer) => layer.layerId)).toEqual(['discharge'])
    expect(layers[0]).toMatchObject({ available: true, currentValidTime: '2026-05-18T06:00:00.000Z' })
    expect(getM11LayerLegend('discharge')).not.toHaveLength(0)
  })

  it('defaults the timeline to lead 0, the first entry of the active list', () => {
    // spec map-layer-timeline-controls「Default position is the cycle start」：URL 无 validTime 时
    // 选活动周期列表的**首项**（本 issue 前是末项）。
    const layers = normalizeLayerStates({
      query: { ...query, validTime: null },
      layers: [
        {
          layer_id: 'discharge',
          layer_name: 'Discharge',
          layer_type: 'hydrology',
          variables: ['q_down'],
          metadata: {
            layer_id: 'discharge',
            valid_times: ['2026-05-18T00:00:00Z', '2026-05-18T03:00:00Z', '2026-05-18T06:00:00Z'],
          } as never,
        },
      ],
    })

    expect(layers[0].currentValidTime).toBe('2026-05-18T00:00:00.000Z')
  })

  it('falls back to lead 0 when the previous valid time is not in the new list', () => {
    // spec「Active layer changes」：切 source/cycle 后旧时次不在新列表 → 回首项，不渲染陈旧数据。
    const layers = normalizeLayerStates({
      query: { ...query, validTime: '2026-05-18T06:00:00.000Z' },
      layers: [
        {
          layer_id: 'discharge',
          layer_name: 'Discharge',
          layer_type: 'hydrology',
          variables: ['q_down'],
          metadata: { layer_id: 'discharge', valid_times: ['2026-05-19T00:00:00Z', '2026-05-19T03:00:00Z'] } as never,
        },
      ],
    })

    expect(layers[0].currentValidTime).toBe('2026-05-19T00:00:00.000Z')
  })

  it('lets the active (source, cycle) list override the default cycle metadata list', () => {
    // spec frontend-mvt-layer-consumption「Non-default cycle fetches its own list」：目录 metadata
    // 只带默认周期的列表，非默认周期必须由 store 取回的 per-cycle 列表顶掉（fixture 决策 4）。
    const layers = normalizeLayerStates({
      query: { ...query, cycle: '2026-05-18T12:00:00.000Z', validTime: null },
      layers: [
        {
          layer_id: 'discharge',
          layer_name: 'Discharge',
          layer_type: 'hydrology',
          variables: ['q_down'],
          metadata: { layer_id: 'discharge', valid_times: ['2026-05-18T06:00:00Z'] } as never,
        },
      ],
      activeCycleValidTimes: {
        discharge: { status: 'available', validTimes: ['2026-05-18T12:00:00Z', '2026-05-18T15:00:00Z'] },
      },
    })

    expect(layers[0].validTimes).toEqual(['2026-05-18T12:00:00.000Z', '2026-05-18T15:00:00.000Z'])
    expect(layers[0].currentValidTime).toBe('2026-05-18T12:00:00.000Z')
  })

  it('never falls back to the default cycle metadata while the active cycle list is unresolved', () => {
    // cand-01：`pending` / `error` 都必须解析成空列表 —— 否则非默认周期会带着**默认周期**的
    // metadata.valid_times 报 available，overlay 随即拼出跨周期瓦片 URL。
    const nonDefaultQuery = { ...query, cycle: '2026-05-18T12:00:00.000Z', validTime: null }
    const layerCatalog = [
      {
        layer_id: 'discharge',
        layer_name: 'Discharge',
        layer_type: 'hydrology',
        variables: ['q_down'],
        metadata: { layer_id: 'discharge', valid_times: ['2026-05-18T06:00:00Z'], default_cycle: '2026-05-18T00:00:00Z' } as never,
      },
    ]

    const pending = normalizeLayerStates({
      query: nonDefaultQuery,
      layers: layerCatalog,
      activeCycleValidTimes: { discharge: { status: 'pending' } },
    })
    expect(pending[0].validTimes).toEqual([])
    expect(pending[0].currentValidTime).toBeNull()
    expect(pending[0].validTimeSource).toBe('none')
    expect(pending[0].available).toBe(false)
    expect(pending[0].disabledReason).toBe(pendingActiveCycleValidTimesDisabledReason)

    const errored = normalizeLayerStates({
      query: nonDefaultQuery,
      layers: layerCatalog,
      activeCycleValidTimes: { discharge: { status: 'error' } },
    })
    expect(errored[0].validTimes).toEqual([])
    expect(errored[0].available).toBe(false)
    expect(errored[0].disabledReason).toBe(activeCycleValidTimesErrorDisabledReason)

    // 两条文案彼此不同，且与既有两条禁用文案都不同（I11/I12 据此出四种提示）。
    for (const reason of [pendingActiveCycleValidTimesDisabledReason, activeCycleValidTimesErrorDisabledReason]) {
      expect(reason).not.toBe('Layer has no valid times.')
      expect(reason).not.toBe(failClosedDischargeDisabledReason)
    }
    expect(pendingActiveCycleValidTimesDisabledReason).not.toBe(activeCycleValidTimesErrorDisabledReason)
  })

  it('marks an empty discharge list with a null default cycle as fail-closed, not time-less', () => {
    // spec「Discharge with an empty list is fail-closed, not time-less」：disabledReason 必须与
    // 'Layer has no valid times.' 不相等，供 I11/I12 出「无周期覆盖全部流域」文案。
    const layers = normalizeLayerStates({
      query,
      layers: [
        {
          layer_id: 'discharge',
          layer_name: 'Discharge',
          layer_type: 'hydrology',
          variables: ['q_down'],
          metadata: { layer_id: 'discharge', valid_times: [], default_cycle: null } as never,
        },
      ],
    })

    expect(layers[0].available).toBe(false)
    expect(layers[0].disabledReason).not.toBe('Layer has no valid times.')
    expect(layers[0].disabledReason).toContain('No cycle covers every basin')
  })

  it.each([
    { source: 'gfs' as const, resolved: 'GFS', other: 'IFS', scenario: 'forecast_gfs_deterministic' },
    { source: 'ifs' as const, resolved: 'IFS', other: 'GFS', scenario: 'forecast_ifs_deterministic' },
  ] as const)('resolves the $source selection against the sources the runs actually carry', ({ source, resolved, other, scenario }) => {
    // 源选择只有 gfs / ifs（#3504）：请求源原样透传，场景 id 一对一；run 里有该源（或还没有 run）→ 解析为
    // 该源；只有另一源的 run → `Unknown` + 不可用原因（代站曲线窗据此拒绝发 station-series）。
    const sel = (available: Array<'GFS' | 'IFS'>) =>
      createSourceScenarioSelection({ source, cycle: query.cycle, validTime: query.validTime }, available)

    for (const available of [[], [resolved], ['GFS', 'IFS']] as Array<Array<'GFS' | 'IFS'>>) {
      expect(sel(available)).toEqual({
        requestedSource: source,
        resolvedSource: resolved,
        scenarioIds: [scenario],
        cycleTime: query.cycle,
        validTime: query.validTime,
        unavailableReason: null,
      })
    }
    const missing = sel([other])
    expect(missing.requestedSource).toBe(source)
    expect(missing.resolvedSource).toBe('Unknown')
    expect(missing.scenarioIds).toEqual([scenario])
    expect(missing.unavailableReason).toBe('Requested source is not available in current payload.')
  })

  it('spells the discharge legend with a superscript exponent, never m3/s', () => {
    const labels = getM11LayerLegend('discharge').map((entry) => entry.label)

    const withUnit = labels.filter((label) => label.includes('/s'))
    expect(withUnit).not.toHaveLength(0)
    withUnit.forEach((label) => {
      expect(label).toContain('m³/s')
      expect(label).not.toContain('m3/s')
    })
  })
})
