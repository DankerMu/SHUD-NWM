## REMOVED Requirements

### Requirement: /meteorology 合同门控保持不变

**Reason**: 它要求保留的门控 `hasMinimumMeteorologyContracts()` 已不存在（`apps/frontend/src` 无命中），也没有替代的门控：`/meteorology` 不再是页面或导航入口，而是到 `/?metStations=1` 的重定向（`apps/frontend/src/App.tsx`），气象代站图层开关不受任何合同条件限制（`apps/frontend/src/components/map/M11FloatingControls.tsx`，开关行 `disabled: false`）。

**Migration**: 没有替代的门控。`/meteorology` 的重定向由 `single-map-shell-routing`“旧展示路由收敛/重定向到单页”描述；气象代站图层的开关、取数与空态由 `met-station-cluster-layer` 描述。
