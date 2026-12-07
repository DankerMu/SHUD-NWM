# Receipt — issue #3544: what each IFS mirror answers for an object that does not exist

One-off read-only measurement from node-27. #3536 classifies IFS HTTP errors by status code and its design left
one upstream fact unmeasured: whether a mirror answers 403 or 404 for an object that is not there. If every
mirror answered 403, a cycle that is merely not published yet would be recorded as "forbidden, do not retry".

- Measured at: `2026-12-07T11:58:43Z`, from node-27, production checkout `ce3ff895c`, owner go-ahead 2026-12-07.
- No IFS download pass was running (`nhms-node27-download@IFS.service` `inactive` at `11:58:42Z`).
- 17 outside requests in all: 12 GET and 4 HEAD by the probe, plus one follow-up GET to read the aws error body.
  The library's own SAS-token request for azure is extra. No credentials other than that SAS flow.
- Scope of what was measured: the `.index` object only (the first request the real download path makes),
  `oper` / `0p25` / parameter `2t`, 00Z cycles, one moment, one vantage point.
- Query strings are not recorded anywhere below; the probe prints host and path only.

## Result

Targets: **future** = cycle `2026121000` step 0 (three days ahead, cannot be published); **no such step** =
cycle `2026120700` step 1 (the 00Z run has no 1-hour step); **control** = cycle `2026120700` step 0 (complete
on disk on node-27 since `11:51Z`).

| Mirror | future, GET | future, HEAD | no such step, GET | control, GET | Control passed |
|---|---|---|---|---|---|
| aws | 503 — not measured | 404 | 503 — not measured | 503 | **no** |
| azure | 404 | 404 | 404 | 200 | yes |
| google | 404 | 404 | 404 | 200 | yes |
| ecmwf | 404 | 404 | 404 | 200 | yes |

`Retry-After` was absent from every response.

**The aws row is incomplete.** Its control failed, so the two GET cells say nothing about missing objects. The
follow-up GET on the control object showed what the 503 is: `Server: AmazonS3`, `Content-Type: application/xml`,
S3 error code `SlowDown` ("Please reduce your request rate."), 278 bytes, no `Retry-After`. No proxy variables
were set in the environment of the measurement. What is known about aws and missing objects, by source:

- the probe: one HEAD on the future object answered 404;
- the production IFS download log on node-27 (`2026-11-25T04:06Z` … `2026-12-07T11:51Z`): 213 lines
  `404 Client Error: Not Found` and 1164 lines `503 Server Error: Service Unavailable` for the aws host, and no
  403 line for any mirror host.

So aws does answer GETs at times (404 for missing objects), and was answering `SlowDown` to every GET at the
moment of the measurement. Whether the throttle is per source address or bucket-wide, and how much of the time
it holds, was not measured. Tracked separately in #3558.

## Conclusion

1. **No mirror answered 403 for a missing object.** azure, google and ecmwf — the three mirrors whose control
   passed — answer 404 for both a cycle that does not exist yet and a step that does not exist, on GET and on
   HEAD. The condition #3544 was opened for ("every mirror answers 403", or "every configured mirror answers
   403") therefore does not hold whatever aws does, and the conditional follow-up (changing how "all 403" is
   recorded) is not needed. No rule change is proposed.
2. **What a not-yet-published cycle gets under the code at `ce3ff895c`** (`workers/data_adapters/ifs_adapter.py`):
   - With every asked mirror answering 404: discovery (`_discover_cycle_availability`, `:433-538`, last branch
     `:529-538`) returns `status=unavailable`, `reason=source_cycle_unavailable`, `retryable=True`; a missing
     file in the download (`_download_entry`, final table `:1050-1075`) ends as `HTTP_404`.
   - With aws answering 503 and the others 404 — the state measured here: the rate-limited branch comes first
     in both places. Discovery returns `status=rate_limited`, `reason=source_cycle_rate_limited`,
     `retryable=True` (`:505-515`); the file ends as `RATE_LIMITED` (`:1060-1064`).
   - `forbidden` / `HTTP_403` needs every mirror to answer 403 (`:517-527`, `:1070-1074`); nothing measured
     here produces it.
   - Either way `workers/data_adapters/cli.py::_download_ifs` exits 1 and the node-27 runner only reads the
     return code, so the next timer tick retries. The difference is the label in the JSON evidence and the log.
3. Not covered: GRIB data objects (only `.index` was asked), other streams / resolutions, 06Z / 12Z / 18Z,
   repeated sampling over time, any other vantage point.

## Probe

Shipped to node-27 as scratch files outside the checkout, run once, not checked in.

`run.sh` (waits for the IFS download unit to be idle, picks the newest 00Z cycle on disk as the control):

```bash
#!/usr/bin/env bash
set -u
export PATH=$HOME/.local/bin:$PATH
export XDG_RUNTIME_DIR=/run/user/$(id -u)
cd /home/nwm/NWM || exit 1
echo "## head=$(git rev-parse --short HEAD) $(date -u +%FT%TZ)"
n=0; while [ "$(systemctl --user show nhms-node27-download@IFS.service -p ActiveState --value)" != inactive ] && [ $n -lt 240 ]; do n=$((n+1)); sleep 30; done
echo "## IFS download unit: $(systemctl --user show nhms-node27-download@IFS.service -p ActiveState --value) at $(date -u +%FT%TZ)"
PUB=$(ls /home/ghdc/nwm/object-store/raw/IFS/ | grep -E '^[0-9]{8}00$' | tail -1 | cut -c1-8)
env -u DATABASE_URL PROBE_PUBLISHED_DATE=$PUB uv run --no-sync python -I <probe.py> 2>&1 | grep -v -i "sig=\|token=" | cut -c1-220
```

`probe.py` (the adapter's own client class, so URL construction, session and the azure SAS flow are the
production ones):

```python
from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from workers.data_adapters.ifs_adapter import _ifs_open_data_client_class

TIMEOUT = 60
now = datetime.now(UTC)
future = (now + timedelta(days=3)).strftime("%Y%m%d")
published = os.environ["PROBE_PUBLISHED_DATE"]  # a cycle date whose 00Z run is complete on disk
targets = (
    ("future-cycle step 0", {"date": future, "time": 0, "step": 0}, ("GET", "HEAD")),
    ("published cycle, step that does not exist (1)", {"date": published, "time": 0, "step": 1}, ("GET",)),
    ("published cycle step 0 (control)", {"date": published, "time": 0, "step": 0}, ("GET",)),
)
print(f"utc={now:%Y-%m-%dT%H:%M:%SZ} future_date={future} published_date={published}")
client_class = _ifs_open_data_client_class()
for source in ("aws", "azure", "google", "ecmwf"):
    try:
        client = client_class(source=source, request_timeout_seconds=TIMEOUT)
    except Exception as error:  # noqa: BLE001 - report the class only
        print(f"{source:7} client construction failed: {type(error).__name__}")
        continue
    for label, when, methods in targets:
        request = {**when, "type": "fc", "param": "2t"}
        try:
            result = client._get_urls(request, target=None, use_index=False)  # noqa: SLF001
            data_url = result.urls[0]
            base, _ = os.path.splitext(data_url)
            index_url = f"{base}.index"
            urls = [index_url]
            if client.use_sas_token:
                urls = client._apply_sas_to_urls(urls)  # noqa: SLF001
            url = urls[0]
        except Exception as error:  # noqa: BLE001
            print(f"{source:7} {label}: url construction failed: {type(error).__name__}")
            continue
        parts = urlsplit(url)
        shown = f"{parts.netloc}{parts.path}"
        for method in methods:
            try:
                response = client.session.request(method, url, verify=client.verify, timeout=TIMEOUT, stream=True)
                status = response.status_code
                retry_after = "Retry-After" in response.headers
                response.close()
                print(f"{source:7} {method:4} {status} retry_after={retry_after} | {label} | {shown}")
            except Exception as error:  # noqa: BLE001
                print(f"{source:7} {method:4} ERROR {type(error).__name__} | {label} | {shown}")
```

The follow-up GET used `requests.get(<aws control .index URL>, timeout=30)` and printed the status, the `Server`
and `Content-Type` headers, whether `x-amz-request-id` and `Retry-After` were present, the body length, and the
`<Code>` / `<Message>` elements of the S3 error document. Request ids were not recorded.

## Output

```text
## head=ce3ff895c 2026-12-07T11:58:42Z
## IFS download unit: inactive at 2026-12-07T11:58:42Z
utc=2026-12-07T11:58:43Z future_date=20261210 published_date=20261207
aws     GET  503 retry_after=False | future-cycle step 0 | ecmwf-forecasts.s3.eu-central-1.amazonaws.com/20261210/00z/ifs/0p25/oper/20261210000000-0h-oper-fc.index
aws     HEAD 404 retry_after=False | future-cycle step 0 | ecmwf-forecasts.s3.eu-central-1.amazonaws.com/20261210/00z/ifs/0p25/oper/20261210000000-0h-oper-fc.index
aws     GET  503 retry_after=False | published cycle, step that does not exist (1) | ecmwf-forecasts.s3.eu-central-1.amazonaws.com/20261207/00z/ifs/0p25/oper/20261207000000-1h-oper-fc.index
aws     GET  503 retry_after=False | published cycle step 0 (control) | ecmwf-forecasts.s3.eu-central-1.amazonaws.com/20261207/00z/ifs/0p25/oper/20261207000000-0h-oper-fc.index
azure   GET  404 retry_after=False | future-cycle step 0 | ai4edataeuwest.blob.core.windows.net/ecmwf/20261210/00z/ifs/0p25/oper/20261210000000-0h-oper-fc.index
azure   HEAD 404 retry_after=False | future-cycle step 0 | ai4edataeuwest.blob.core.windows.net/ecmwf/20261210/00z/ifs/0p25/oper/20261210000000-0h-oper-fc.index
azure   GET  404 retry_after=False | published cycle, step that does not exist (1) | ai4edataeuwest.blob.core.windows.net/ecmwf/20261207/00z/ifs/0p25/oper/20261207000000-1h-oper-fc.index
azure   GET  200 retry_after=False | published cycle step 0 (control) | ai4edataeuwest.blob.core.windows.net/ecmwf/20261207/00z/ifs/0p25/oper/20261207000000-0h-oper-fc.index
google  GET  404 retry_after=False | future-cycle step 0 | storage.googleapis.com/ecmwf-open-data/20261210/00z/ifs/0p25/oper/20261210000000-0h-oper-fc.index
google  HEAD 404 retry_after=False | future-cycle step 0 | storage.googleapis.com/ecmwf-open-data/20261210/00z/ifs/0p25/oper/20261210000000-0h-oper-fc.index
google  GET  404 retry_after=False | published cycle, step that does not exist (1) | storage.googleapis.com/ecmwf-open-data/20261207/00z/ifs/0p25/oper/20261207000000-1h-oper-fc.index
google  GET  200 retry_after=False | published cycle step 0 (control) | storage.googleapis.com/ecmwf-open-data/20261207/00z/ifs/0p25/oper/20261207000000-0h-oper-fc.index
ecmwf   GET  404 retry_after=False | future-cycle step 0 | data.ecmwf.int/forecasts/20261210/00z/ifs/0p25/oper/20261210000000-0h-oper-fc.index
ecmwf   HEAD 404 retry_after=False | future-cycle step 0 | data.ecmwf.int/forecasts/20261210/00z/ifs/0p25/oper/20261210000000-0h-oper-fc.index
ecmwf   GET  404 retry_after=False | published cycle, step that does not exist (1) | data.ecmwf.int/forecasts/20261207/00z/ifs/0p25/oper/20261207000000-1h-oper-fc.index
ecmwf   GET  200 retry_after=False | published cycle step 0 (control) | data.ecmwf.int/forecasts/20261207/00z/ifs/0p25/oper/20261207000000-0h-oper-fc.index
PROBE_DONE
```

One line of library banner text (the ECMWF portal's notice about its connection limit) is omitted from the output above.

Follow-up GET on the aws control object:

```text
proxy_env_set= False
status= 503 server= AmazonS3 content_type= application/xml
has_amz_request_id= True retry_after= False len= 278
s3_code= SlowDown | s3_message= Please reduce your request rate.
```
