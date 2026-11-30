import { act, renderHook } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import {
  CHINA_BOUNDS,
  M11_BASEMAP_UNAVAILABLE_NOTICE,
  M11_MAP_MIN_ZOOM,
  m11MapStyles,
  useM11MapCamera,
  useM11MapSourceError,
} from '@/components/map/m11MapRuntime'

type SourceErrorProps = { resetKey: string; basemap: Parameters<typeof useM11MapSourceError>[1] }

describe('m11MapStyles (Tianditu via same-origin proxy)', () => {
  it.each(Object.entries(m11MapStyles))('%s basemap has a background fallback and proxied, key-free tile URLs', (_basemap, style) => {
    expect(style.layers[0]).toMatchObject({ id: 'basemap-background', type: 'background' })
    const sources = Object.values(style.sources) as Array<{ type: string; tiles: string[]; maxzoom: number }>
    expect(sources).toHaveLength(2)
    for (const source of sources) {
      expect(source.type).toBe('raster')
      expect(source.tiles).toHaveLength(1)
      expect(source.tiles[0]).toMatch(
        new RegExp(`^${window.location.origin}/api/v1/basemap/tianditu/(vec|cva|img|cia|ter|cta)/\\{z\\}/\\{x\\}/\\{y\\}$`),
      )
      expect(source.tiles[0]).not.toContain('tianditu.gov.cn')
      expect(source.tiles[0]).not.toContain('tk=')
    }
  })

  it('stops requesting tiles above the provider published zoom', () => {
    const maxzoom = (basemap: keyof typeof m11MapStyles) =>
      Object.values(m11MapStyles[basemap].sources).map((source) => (source as { maxzoom: number }).maxzoom)
    expect(maxzoom('terrain')).toEqual([14, 14])
    expect(maxzoom('satellite')).toEqual([18, 18])
    expect(maxzoom('vector')).toEqual([18, 18])
  })
})

describe('useM11MapSourceError', () => {
  const tileError = (sourceId: string) => ({
    sourceId,
    error: { message: `AJAXError: Service Unavailable (503): ${window.location.origin}/api/v1/basemap/tianditu/vec/1/1/0` },
  })

  it('collapses basemap tile failures into one stable notice', () => {
    const { result } = renderHook(() => useM11MapSourceError('k', 'vector'))

    act(() => result.current.handleMapError(tileError('vec-base')))
    act(() => result.current.handleMapError(tileError('cva-anno')))

    expect(result.current.mapSourceError).toBe(M11_BASEMAP_UNAVAILABLE_NOTICE)
  })

  it('never hides a business-layer error behind the basemap notice', () => {
    const { result } = renderHook(() => useM11MapSourceError('k', 'vector'))

    act(() => result.current.handleMapError({ sourceId: 'hydro-mvt', error: { message: 'hydro tile failed' } }))
    act(() => result.current.handleMapError(tileError('img-base')))

    expect(result.current.mapSourceError).toBe('hydro tile failed')
  })

  it('lets a business-layer error replace the basemap notice', () => {
    const { result } = renderHook(() => useM11MapSourceError('k', 'vector'))

    act(() => result.current.handleMapError(tileError('ter-base')))
    act(() => result.current.handleMapError({ sourceId: 'hydro-mvt', error: { message: 'hydro tile failed' } }))

    expect(result.current.mapSourceError).toBe('hydro tile failed')
  })

  const businessError = { sourceId: 'hydro-mvt', error: { message: 'hydro tile failed' } }
  const renderSourceError = (initialProps: SourceErrorProps) =>
    renderHook(({ resetKey, basemap }: SourceErrorProps) => useM11MapSourceError(resetKey, basemap), { initialProps })

  it('keeps the basemap notice when the layer inputs change but the basemap does not', () => {
    const { result, rerender } = renderSourceError({ resetKey: '0||vector|discharge|', basemap: 'vector' })

    act(() => result.current.handleMapError(tileError('vec-base')))
    rerender({ resetKey: '0|hydro-mvt|vector|discharge|2026-10-10T00:00:00Z', basemap: 'vector' })

    expect(result.current.mapSourceError).toBe(M11_BASEMAP_UNAVAILABLE_NOTICE)
  })

  it('clears the basemap notice when the basemap changes', () => {
    const { result, rerender } = renderSourceError({ resetKey: 'k', basemap: 'vector' })

    act(() => result.current.handleMapError(tileError('vec-base')))
    rerender({ resetKey: 'k', basemap: 'satellite' })

    expect(result.current.mapSourceError).toBeNull()
  })

  it('clears a business-layer error when the layer inputs change', () => {
    const { result, rerender } = renderSourceError({ resetKey: 'k1', basemap: 'vector' })

    act(() => result.current.handleMapError(businessError))
    rerender({ resetKey: 'k2', basemap: 'vector' })

    expect(result.current.mapSourceError).toBeNull()
  })

  it('shows the basemap notice again once the business-layer error covering it is cleared', () => {
    const { result, rerender } = renderSourceError({ resetKey: 'k1', basemap: 'vector' })

    act(() => result.current.handleMapError(tileError('vec-base')))
    act(() => result.current.handleMapError(businessError))
    expect(result.current.mapSourceError).toBe('hydro tile failed')
    rerender({ resetKey: 'k2', basemap: 'vector' })

    expect(result.current.mapSourceError).toBe(M11_BASEMAP_UNAVAILABLE_NOTICE)
  })
})

describe('useM11MapCamera initial view', () => {
  it('fits the China bounds instead of a fixed zoom, so every viewport starts on the same extent', () => {
    const mapRef = { current: null }
    const { result } = renderHook(() => useM11MapCamera({ mapRef }))

    expect(result.current).toEqual({ bounds: CHINA_BOUNDS, fitBoundsOptions: { padding: 32 } })
    expect(result.current).not.toHaveProperty('zoom')
  })

  it('never lets the map zoom below the first Tianditu level', () => {
    expect(M11_MAP_MIN_ZOOM).toBe(1)
  })
})
