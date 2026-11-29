# segment-detail-station-forcing

## REMOVED Requirements

### Requirement: Station forcing side panel

**Reason**: no segment detail page and no station side panel exist. Stations are reached through the met-station map layer and its curve window, not from a river segment.

**Migration**: stations on the map are stated by `met-station-cluster-layer` "气象代站作为可切换的 clustered-GeoJSON 图层", the forcing curves of a clicked station by `map-feature-popups` "点击代站弹出当前 station-series forcing 曲线", and the rule that a missing variable is marked unavailable and no fake curve is drawn by `hydromet-multibasin-display` "站点发现迁移到地图 popup". The station list of a segment and the restricted-reason display are gone.
