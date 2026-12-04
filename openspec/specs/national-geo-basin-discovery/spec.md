# national-geo-basin-discovery Specification

## Purpose
Guarantee that the national river GeoJSON builder derives each basin name from where the `input/` segment
sits under the Basins root, never from a hard-coded directory name, so models nested in a container directory keep
distinct basin identities and deeper nesting is skipped rather than collapsed onto its top-level directory.

## Requirements

### Requirement: National river geo builder derives basin identity from container depth

The national river GeoJSON builder SHALL derive each basin name from the position of the
`input/` segment in the shapefile path relative to the Basins root, never from a hard-coded
directory name. A model whose `input/` sits one level below the root SHALL take the root-level
directory name; a model whose `input/` sits two levels below SHALL take `<container>_<child-lowercased>`;
a model nested deeper SHALL be skipped rather than collapsed onto its top-level directory name.
This mirrors the depth-1/depth-2 rule already implemented by `basins_discovery._find_model_dirs`.

#### Scenario: Renamed container directory keeps per-child basin identity

- **WHEN** the national river builder discovers `HYS/BST/input/BST/gis/river.shp` and
  `HYS/MC/input/MC/gis/river.shp` under the Basins root
- **THEN** it yields two distinct basins named `HYS_bst` and `HYS_mc` — rather than collapsing both onto
  the container name `HYS` and emitting one basin id that silently overwrites the other — and a model
  nested three or more levels above its `input/` segment is skipped instead of being attributed to its
  top-level directory
