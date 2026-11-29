# segment-detail-data-contract

## REMOVED Requirements

### Requirement: Normalized segment detail view model

**Reason**: no segment detail view model exists. The river curve window builds the segment identity from the clicked feature (`segmentIdentity` in `apps/frontend/src/components/map/M11RiverForecastPanel.tsx`) and validates each source's forecast-series on its own.

**Migration**: identity and validation of the series are stated by `map-feature-popups` "点击河段要素弹出按源独立加载的 q_down 预报曲线窗" and by `hydromet-multibasin-display` "strict identity 贯穿多流域（前端一致性）". A non-finite value is not omitted: it fails that source's validation and no curve is drawn for the source. Nothing assembles currentQ, a peak forecast, lineage or a geometry budget status for the window, and the endpoint-decision note is gone.
