# meteorology-station-page

## REMOVED Requirements

### Requirement: Meteorology station page

**Reason**: no meteorology station page exists: no station list, no basin, search or sort filter, no `stationId` deep link and no adjacent-station interaction. Stations are a map layer and a curve window.

**Migration**: the station markers, their clusters and the layer's empty and failure states are stated by `met-station-cluster-layer` "气象代站作为可切换的 clustered-GeoJSON 图层" and "代站数据按选中流域严格身份取数，分页至 client cap 且诚实标注 truncation"; the PRCP/TEMP/RH/wind/Rn curves of a clicked station and the unavailable `Press` by `map-feature-popups` "点击代站弹出当前 station-series forcing 曲线"; the retirement of the list, variable and QC filters and the truthful quality flags by `hydromet-multibasin-display` "站点发现迁移到地图 popup". The station list and its filters, the `stationId` deep link, the selected-out-of-page state and the adjacent-station highlight are gone.
