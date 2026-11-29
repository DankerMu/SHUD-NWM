# segment-detail-forecast-chart

## REMOVED Requirements

### Requirement: Multi-source forecast chart

**Reason**: no segment detail page exists. The chart of the river curve window requests no analysis series (`include_analysis=false` in `apps/frontend/src/lib/hydroMet/riverForecast.ts`), draws no threshold overlay and no peak highlight, and has no series toggle.

**Migration**: the GFS and IFS curves are stated by `multi-source-comparison-ui` "GFS 与 IFS 预报曲线同图渲染", the shorter IFS 06/18 horizon by `multi-source-comparison-ui` "IFS 06/18 周期可用时效标注". The analysis series, the Q2-Q100 threshold overlay, the peak highlight and the series toggle are gone; `map-feature-popups` "Curve windows SHALL NOT offer a forecast-source switch" states that both sources are always shown.
