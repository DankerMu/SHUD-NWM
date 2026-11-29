# meteorology-navigation-contract Specification

## Purpose
Define when and how the meteorology route is exposed: navigation appears only when the minimum metadata contracts
exist, with grid and station sub-tabs whose tab and source state restores from the URL. Unsupported query values are
corrected to supported defaults while validation evidence is preserved, missing contracts yield a hidden entry or an
explicit unavailable page, and existing routes keep their navigation and access control.
## Requirements
### Requirement: Meteorology navigation and tabs
The frontend SHALL expose meteorology navigation only when minimum contracts exist, with spatial grid and station query sub-tabs. The bundled frontend fixture contracts count as the minimum contract for M13 route exposure; missing live backend products are rendered as restricted/unavailable states within the route.

#### Scenario: Route available
WHEN metadata contracts are enabled
THEN `/meteorology?tab=grid` and `/meteorology?tab=stations` restore selected tab and source state

#### Scenario: Contracts absent
WHEN metadata contracts are absent
THEN navigation remains hidden/disabled or shows an explicit unavailable page

#### Scenario: Existing route compatibility
WHEN the meteorology route is added
THEN existing overview, basin, forecast, segment detail, and monitoring routes keep their current navigation behavior and access control

#### Scenario: Tab query correction
WHEN the user opens `/meteorology` with a missing or unsupported tab query value
THEN the route selects a supported default tab and updates or renders state without crashing

#### Scenario: Query repair evidence
WHEN the route normalizes unsupported tab, source, opacity, validTime, or other query parameters while another public parameter has validation evidence
THEN URL replacement preserves explicit validation evidence and keeps effective bounded values visible to the user
