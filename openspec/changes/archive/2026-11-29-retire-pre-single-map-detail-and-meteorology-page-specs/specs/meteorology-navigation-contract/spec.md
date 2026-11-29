# meteorology-navigation-contract

## REMOVED Requirements

### Requirement: Meteorology navigation and tabs

**Reason**: `/meteorology` is a `LegacyRedirect` to `/?metStations=1` (`apps/frontend/src/App.tsx`). The display has no top navigation, no meteorology page, no grid or station tab, no `tab` query handling and no contract gate on a navigation entry.

**Migration**: the redirect and the query it keeps are stated by `single-map-shell-routing` "旧展示路由收敛/重定向到单页"; that the display has no top navigation by `single-map-shell-routing` "展示端为单一全屏地图入口，无顶部导航"; that the operations routes keep their access control by `single-map-shell-routing` "运维路由保留且 RBAC 不变". The tabs, the tab query correction, the contract-gated navigation entry and the query-repair evidence are gone.
