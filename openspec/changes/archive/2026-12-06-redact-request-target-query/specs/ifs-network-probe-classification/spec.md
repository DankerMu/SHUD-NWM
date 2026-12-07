## ADDED Requirements

### Requirement: A signed request target without scheme SHALL lose its query in IFS evidence

Error text that the IFS adapter and the download runner emit or persist (error messages, the persisted failure record, discovery evidence, the runner's output tails and summary) SHALL NOT contain the query of a request target that has no scheme (`/path?key=value…`, the form HTTP client libraries put into connection error messages) when that query carries a signature or another sensitive key: the query and fragment SHALL be removed and the path kept. A request target whose query has no sensitive key, and text that only contains `/` and `?` (a glob, a question), SHALL be left unchanged.

#### Scenario: Connection error text with a signed query

WHEN an error text contains `Max retries exceeded with url: /container/file.grib2?a=1&sig=<signature>&se=<expiry>`
THEN the emitted text contains `/container/file.grib2` and none of the query
AND this holds for the adapter's error message, the per-file result, the persisted failure record, discovery evidence and the download runner's tails and summary

#### Scenario: Request target without a sensitive key

WHEN a text contains `/api/v1/runs?source=GFS&limit=1`, `/data/gfs.t??z.pgrb2` or `is /tmp/x ready? yes`
THEN the redacted text is identical to the input
