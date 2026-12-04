## REMOVED Requirements

### Requirement: National river geo builder derives basin identity from container depth

**Reason**: The builder (`scripts/geo/build_national_river_geo.py`) and the file it wrote are deleted (#3526): nothing reads the static national river GeoJSON, the river network is drawn from vector tiles.

**Migration**: None. The container-depth rule it mirrored lives on in `workers/model_registry/basins_discovery._find_model_dirs`, which has its own tests.
