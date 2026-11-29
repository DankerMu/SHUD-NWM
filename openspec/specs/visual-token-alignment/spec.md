# visual-token-alignment Specification

## Purpose
Keep frontend visuals on shared design tokens: navigation, panels, controls, typography, status colours, focus rings
and overlay stacking come from shared tokens or shared component styles rather than one-off page styles, with
documented exceptions. The M15 screenshot evidence for this baseline is a historical baseline
(`responsive-screenshot-evidence`), produced only by the manual `m15-visual-evidence` workflow, which checks out
the commit named by `evidence_sha`; at HEAD the spec it runs is one smoke test.

## Requirements

### Requirement: Visual token alignment
The frontend SHALL align shared tokens for nav, panels, cards, controls, typography, colors, shadows, timeline, warnings, and chart defaults with 06B.

#### Scenario: Token audit
WHEN visual conformance begins
THEN the implementation documents current token mappings and updates shared CSS/components rather than one-off page styles

#### Scenario: Status colors
WHEN status levels render
THEN colors match the shared status palette consistently across the single-map page and monitoring page

#### Scenario: Shared component precedence
WHEN a route-specific visual issue is fixed
THEN the fix uses shared tokens or shared component styles first unless the route has a documented exception

#### Scenario: Focus and control tokens
WHEN buttons, icon controls, inputs, tabs, and toggles receive keyboard focus
THEN focus rings and active states use shared tokens and remain visible on supported backgrounds

#### Scenario: Shared control roots
WHEN select, tabs, dialog, toast, button, card, badge, app shell, filters, modals, or toast controls render
THEN radius, shadow, spacing, control height, focus ring, and overlay z-index use the shared M15 token baseline or a documented compatible override

#### Scenario: Map-first overlay stacking
WHEN shared select/dropdown popovers, dialogs/overlays, and toast layers render on map-first routes
THEN their computed z-index values exceed page navigation, map controls, map route popups, and timeline chrome in the order popover < overlay/modal < toast
