# Every Street Intelligence for ChatGPT

Every Street exposes an anonymous, Streamable HTTP MCP server at:

`https://www.everystreet.me/mcp`

It gives ChatGPT bounded tools for historical trips, driving analytics, places,
recurring routes, geographic and street coverage, live Redis-backed drive state,
vehicle economics, coverage forecasts, and coverage missions. It does not expose
an unrestricted database query surface.

## Security model

- Authentication is intentionally `none`; every public tool declares `noauth`.
- Trip coordinates, available telemetry and addresses are public to anyone with
  the endpoint. Read tools return structured data directly to the model.
  The confirmation card for goals and missions is the only custom ChatGPT UI.
- Goal and mission writes use a two-step flow. ChatGPT may prepare an exact,
  signed action, but only the app-only confirmation widget can commit it after an
  explicit click. Tokens expire after 10 minutes and are single-use.
- Fuel logging uses the model-visible `log_gas_fillup` write tool and the host's
  normal write approval. It always resolves Marquise, the Nissan, validates the
  readings, and deduplicates retries before using the existing fill-up service.
- MCP activity is redacted and retained for 30 days. Anonymous per-tool rate
  limits protect expensive operations.
- Live webhook trips remain ephemeral Redis state. Mission reconciliation runs
  only after historical Bouncie ingestion has persisted a completed trip.

Optional OpenAI client-certificate enforcement is available with
`EVERYSTREET_MCP_REQUIRE_MTLS=true`. Only enable it behind a trusted edge that
validates the OpenAI client certificate, strips incoming copies of the verified
header, and injects the configured header itself. The default expected assertion
is `cf-tls-client-auth-cert-verified: success`.

## ChatGPT setup

1. Deploy and verify the public `/mcp` endpoint.
2. In ChatGPT developer mode, create an app/connector using the endpoint above.
3. Copy the technical app ID assigned by ChatGPT into the private Codex plugin's
   `.app.json`, then reinstall the plugin.
4. Start a new ChatGPT conversation and ask for an Every Street snapshot or a
   coverage mission.

The technical app ID does not exist until ChatGPT registration, so `.app.json`
must not be guessed or committed beforehand.

## Trip and location questions

- Use `find_trips` to search by time window, origin, destination, recurring
  route, or proximity. A `near` filter takes latitude, longitude, radius in
  meters, and a target of `route`, `start`, or `end`. Proximity results include
  distance to the query point and sort nearest first. Follow `next_offset`
  with the same filters to continue.
- Use `get_trip_details` with the trip or transaction ID to read exact endpoints,
  addresses, time zones, odometers, duration, distance, fuel, idle time, driving
  events, and matching status when recorded. Its default page contains up to 50
  raw GPS positions. Select `raw`, `matched`, `display`, or `samples` with
  `track_source`. `point_counts` reports availability for each source.
- Follow `track.next_offset` with the same trip ID and source to retrieve
  the whole track in pages of up to 250 points. Coordinates are WGS84
  longitude/latitude pairs. Segment indices and offsets preserve gaps.
  Sample records carry their own timestamps and speeds when available.
- Use `get_live_drive` for the latest recorded position and paged samples of an
  active drive. It reads ephemeral Redis state. `get_coverage_streets` returns
  street segments by area and optional street name. Request `include_geometry`
  for their GeoJSON or for saved places in `analyze_places`.

After a tool change, refresh the existing plugin in ChatGPT settings and start a
new conversation to pick up its latest tool descriptions and parameters.

## Historical investigation

The public connection also exposes inferred parking patterns, unnamed stops,
calibrated odometer estimates, fill-ups, and regional activity. Anyone with the
endpoint can use these reads. Query plans operate on defined public projections.
They cannot execute database commands, choose storage collections, or read
credentials, live Redis records, or job messages.

Date-only inputs include the entire first and last local day. The default is
`America/Denver`, including daylight saving transitions. Supply an IANA
`timezone` to change it. An explicit timestamp at the end of a window is
exclusive. Trip searches use departure time, street credits use trip completion
and visits use arrival time. The saved account timezone is reported separately
from the query timezone. Keep original timestamps and explicit photo offsets.

- `get_data_quality` distinguishes scheduler successes, actual route builds,
  recent unassigned trips, geographic cache age, journal publication and
  available telemetry. `get_system_health` reports service availability and
  quality warnings separately. A successful schedule check can mean the inputs
  were unchanged. Manual builds and scheduled builds share a lock.
- `analyze_recurring_routes` defaults to active templates. Request
  `include_inactive` for retired routes. Repeat with the same filters and
  `next_offset` while it is present. Use vehicle IDs from `get_vehicle_history`
  to constrain trip searches and vehicle statistics.
- `get_coverage_history` returns the published journal revision, start and end
  percentages, change in percentage points, mileage, and individual credits.
  Supply only `end` for an as-of reading. Use the same calendar date at both
  ends for a single day. Current area geometry and owner corrections apply to
  the entire reconstruction. A street can gain partial miles on several drives.
  `first_time_streets` identifies newly credited names. `include_repeats`
  includes visits with zero credit. A `trip_id` narrows the rows only.
  `get_coverage_streets` counts distinct matched trips, including partial
  traversals. The actual first and last traversals exclude manual marks.
- `get_visit_history` pairs an arrival with the next departure by the same
  vehicle if the saved place matches or the endpoints are sufficiently close.
  Unpaired arrivals have unknown duration. Overnight means crossing local
  midnight. Use `group_by_site` and `unnamed_only` to discover repeated stops.
  A parking interval is evidence about the vehicle, not proof of attendance.
- `get_vehicle_history` supports `vehicles`, `fillups` and `odometer` views.
  The odometer view pairs manual readings with Bouncie readings in the trip or
  within 30 minutes of its end. It adds a time-varying offset between measured
  references. Outside those references the nearest offset is extrapolated.
  A milestone crossing within a trip assumes uniform progress. An observation
  gap supplies a time bracket only. This analysis never changes stored readings.
- `explore_geography` lists counties and cities with filters for visits and stops.
  A visit counts one intersecting trip. A stop requires a trip endpoint. The
  geographic sync measures clipped matched paths or raw paths when unmatched.
  List counts and miles can be null until the next sync. Use `view=trips` and a
  region ID for an independent current read or `view=boundary` for polygon and
  ring vertex pages. Nearest distances are approximate.
- `recommend_coverage_missions` ranks a bounded set of Valhalla car routes using
  the coverage interval matcher. The default destination is a return to the
  start. `preferred_minutes` caps total time and `max_additional_minutes` caps
  the detour over a directly routed drive to the end point. Estimated times
  include a conservative adjustment from up to 200 recent area trips. Repeat
  with the same inputs and a `route_index` for instructions and track pages.
  Predictions depend on map data and actual future driving. Saving a mission
  still requires confirmation and targets the selected street segments.
- Historical ingest retains measured times, speeds, headings and elevation or
  altitude when present in the REST response. Elevation fields retain source
  units. Geometry-only trips have no inferred timestamps. Live webhook samples
  remain ephemeral.

### Query examples

Use `query_driving_data` with a dataset and `limit=1` to inspect available
fields. Filters apply before grouping. An optional `any_of` adds an OR group.
After grouping, `having` filters aggregates and `sort` orders results before
pagination. Text search uses literal comparisons. Numeric aggregates skip
missing values. A projected read is limited to 50,000 source records and up to
200,000 expanded area observations. Narrow the date window for larger joins.

To compare mileage and driving days by month and vehicle, use the following
arguments.

```json
{
  "dataset": "trips",
  "plan": {
    "joins": ["vehicle"],
    "group_by": ["vehicle.vehicle_name", "month"],
    "metrics": [
      {"op": "count_distinct", "field": "date", "alias": "days"},
      {"op": "sum", "field": "distance_miles", "alias": "miles"}
    ],
    "sort": [{"field": "miles", "descending": true}]
  }
}
```

Other questions use the same plan structure.

| Question | Dataset and fields |
| --- | --- |
| Which roads did I drive once? | Filter `segments` by `trip_count` equal to 1 within an `area_id`. |
| Which drives added the most? | Sort `credits` by `new_miles`, join `trip` then `route`. |
| How long did I avoid repeating a road? | Rank `road_streaks` by `elapsed_hours` over trips in an area. This tracks named streets across trips. |
| Which junctions did I cross most? | Group `intersections` by longitude, latitude and intersection name, then count trips. The estimate requires evidence on two arms at a shared node. |
| Which trips ran long? | Join `route` on `trips` and rank `excess_distance_miles` or `excess_duration_seconds` against the route median. This cannot establish why a detour occurred. |
| How many days did I visit a job? | Filter `visits` by place and parked minutes, then count distinct local dates. |
| Which towns were drive-throughs? | Filter `cities` for visited and never stopped. Use `city_trips` with a region ID to inspect individual drives. |

## Gas logging from photos

Refresh the existing Every Street connection after deploying new tools. In
ChatGPT, select Every Street and attach the odometer, final pump display, and
optional receipt/price photos with **"Log gas"**. In Codex, the same request uses
the `log-gas-fillup` skill. The car is always Marquise; full tank is the default,
and **"partial"** overrides it. Mention any intervening unlogged fill-ups so MPG
is not calculated across a missing fuel purchase.

`get_fuel_logging_context` supplies the vehicle's five latest entries, US units,
and account timezone. `inspect_fuel_photos` accepts OpenAI file parameters and
reads original EXIF capture time/offset for JPEG, HEIC, PNG, and other supported
images. Downloads are restricted to ChatGPT attachment hosts, do not follow
redirects, and are limited to six images of 20 MiB each. Only capture timestamps
are returned; images, signed URLs, GPS coordinates, and other EXIF are not stored
or returned. In local Codex, an existing ExifTool can read original attachments.

Prefer receipt transaction time, then the completed pump photo capture time,
then the odometer photo capture time. Metadata without an offset remains a local
camera time. The account timezone does not prove the transaction's location.
If the platform stripped EXIF and no receipt date is visible, ask the owner for
the missing date/time; never use upload time or file modification time.

`log_gas_fillup` requires a timestamp with an explicit offset, its source, gallons,
total odometer, and total paid or unit price. The missing cost/price is calculated
with decimal rounding. It rejects inconsistent arithmetic, non-finite values,
future times, conflicting odometer chronology, and an apparent interval above
80 MPG without a missed-fill flag. A Redis lock serializes equal readings; an
existing fill with the same gallons/odometer within 30 minutes is returned
instead of inserted again. Conflicting existing values require review, not an
automatic overwrite. Entries retain the conversational source and time source
and use the normal MPG calculation and map-cache invalidation.

## Operations

The authenticated Every Street Control Center calls `/api/chatgpt/status` to show
the server version, tool count, authentication and mTLS mode, recent call count,
and latest redacted tool call. It never returns secrets or tool arguments.

Use the public endpoint when checking deployed protocol or tool metadata.
Follow `AGENTS.md`: focused lightweight checks on the Mac, broader tests and image
builds in GitHub Actions, and read-only deployment verification on the mini PC.
