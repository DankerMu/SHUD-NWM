# segment-detail-route-state

## REMOVED Requirements

### Requirement: Full-screen segment detail route

**Reason**: `/segments/:segmentId` is a `LegacyRedirect` to `/?segmentId=…` (`apps/frontend/src/App.tsx`); no segment detail page exists, so nothing renders a missing-identity or an invalid-segment state.

**Migration**: the redirect is stated by `single-map-shell-routing` "旧展示路由收敛/重定向到单页". A river segment is viewed in the river curve window, which opens from a click on a river feature and takes the segment, basin version and river network version from that feature: `map-feature-popups` "点击河段要素弹出按源独立加载的 q_down 预报曲线窗". The single map page keeps a `segmentId` query key in the URL but opens no window from it. The missing-identity and invalid-segment states are gone.
