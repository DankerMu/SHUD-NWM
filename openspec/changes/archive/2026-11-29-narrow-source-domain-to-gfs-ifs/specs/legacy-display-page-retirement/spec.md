## REMOVED Requirements

### Requirement: AppRoutes 与受影响测试更新为单页地图模型

**Reason**: It was a migration instruction for one test file, `src/__tests__/AppRoutes.test.tsx`, and it stopped describing that file long ago: before this change the file held two tests of `contextHandoff` and nothing about routes, layer toggles or popups. `contextHandoff` had no production caller and is deleted with the `best` / `compare` source values (#3504), and the file goes with it.

**Migration**: None. The behaviours the requirement listed are specified and tested where they live: legacy route redirects in `single-map-shell-routing` (`AppLegacyRoutes.test.tsx`), layer toggles in `map-layer-timeline-controls` (`components/map/__tests__/M11FloatingControls.test.tsx`), river and station popups in `map-feature-popups` and `met-station-cluster-layer` (the `components/map/__tests__` and `pages/__tests__` suites, with their own `react-map-gl/maplibre` mocks).
