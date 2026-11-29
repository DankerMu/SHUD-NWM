# segment-detail-forecast-chart Specification

## Purpose
Define the forecast chart of the segment detail page: analysis, GFS and IFS series with design-specified styling,
threshold values shown with the peak discharge highlighted, series toggles that leave URL identity state untouched,
and truncation with a labelled horizon when an IFS cycle covers a shorter period.
## Requirements
### Requirement: Multi-source forecast chart
The segment detail page SHALL render analysis, GFS forecast, and IFS forecast series with design-specified styling and controls.

#### Scenario: Threshold overlay
WHEN Q2/Q5/Q10/Q20/Q50/Q100 values are available
THEN the chart displays the forecast series and highlights the peak q_down value

#### Scenario: Scenario toggle
WHEN a user toggles Analysis, GFS, or IFS
THEN the corresponding series visibility changes without mutating URL identity state

#### Scenario: Insufficient IFS horizon
WHEN IFS 06/18 cycle has shorter horizon
THEN the chart truncates the IFS series and labels the available horizon
