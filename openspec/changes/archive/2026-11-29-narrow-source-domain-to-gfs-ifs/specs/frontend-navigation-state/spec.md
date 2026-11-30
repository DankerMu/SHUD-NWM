## REMOVED Requirements

### Requirement: Cross-page handoff preserves relevant context

**Reason**: Nothing implements it. The overview page has no display-coverage summary and no forecast-run summary to click, and its only link to the operations page is a bare `/ops`. The last helper that built such a handoff (`contextHandoff` in `OverviewPage.tsx`) had no production caller and is deleted with the `best` / `compare` source values it special-cased (#3504).

**Migration**: None. The monitoring and operations pages take their own query parameters; a link that carries context there is specified with the page that adds it.
