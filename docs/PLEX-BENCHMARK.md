# Plex artwork benchmark · #51

This is an opt-in diagnostic. The dashboard does not start it. It does not change
route preferences, flush images, or require a card update. Removing this branch
removes the diagnostic. Results are in memory only.

## Without installing a Home Assistant build

Use a trusted computer on the Plex network. Run from this checkout in a fresh
Python 3.11+ virtual environment with aiohttp and Pillow installed.

```sh
python -m pip install aiohttp Pillow
python scripts/plex-benchmark.py thumb
python scripts/plex-benchmark.py art
```

Enter your own verified Plex HTTPS origin (no path) or use
`http://127.0.0.1:32400` on the Plex host. Use a private terminal. Supply a
read-authorized Plex token only at the hidden local prompt. Never paste it
into chat, arguments, URLs or issue reports. No redirects, insecure TLS or
environment proxies are used. Only share the numeric JSON result privately.
The CLI samples movies from the first 100 recently added entries and checks
the selection again at the end. Use an otherwise idle machine. It cannot
observe other Plex clients, or represent HA CPU and networking on another host.

## Home Assistant path (requires this backend revision)

Read `mediarr/library` once for a complete snapshot. Leave the dashboard idle.
As an administrator send a one-shot HA WebSocket request, for example via callWS.

```json
{"type":"mediarr/artwork_benchmark","action":"start","source":0,"kind":"thumb"}
```

Use the configured Plex source index and repeat separately with kind `art`.
Poll with action `status` every few seconds or stop with `cancel`. Wait four
minutes between starts. One run at a time, 180 seconds maximum. New foreground
requests, source changes and warm-up can interrupt the diagnostic. Treat only
`complete` results as usable. There is no automatic retry. No credential, URL
or item identifier is accepted from a WebSocket caller.

## Reading the result

Each invocation uses eight recent movies with distinct Plex keys. It bypasses
Mediarr image caches. The first pass tries each route once per image, alternating
which goes first. If an original exceeds 5 MiB, the pair is discarded and a
replacement is tried in the same order. Up to ten candidates are considered
(20 reads maximum). Fewer than eight usable pairs returns insufficient_data.
The same eight accepted images then run through four combinations in forward
and reverse order (64 warm reads). Budget up to 84 image
requests per invocation, 5 MiB maximum per image. Do not compare different
hosts or samples as if they were paired. Repeat during several idle windows.

Read `first_pass` separately. The ready-time wins compare both routes on the
same image. Ties count for neither route. `first_in_pair_median_ms` uses only
the four occasions when each route ran first. These are different movies.
`oversized_originals` counts excluded images. Plex may already cache either
route, so the first pass does not prove a cache miss on Plex.

Compare `row_ms` in both rounds at fixed concurrency for route choice, and at
fixed route for concurrency. Opposing results are inconclusive. The elapsed
time runs from batch admission through the last server-ready image, including
slot waits and original resizing. `first_ms` measures first completion.
`queue_median_ms` and `queue_max_ms` include scheduling. Fetch and ready medians
are per image. Byte fields are batch totals. The diagnostic isolates 2 vs 4
slots and does not apply the production banner cap. It excludes browser
transfer, layout and display. Use the card's local timing snippet separately.

## Normal loading

The integration allows four concurrent upstream requests, including at most
two banners. A slow response no longer reduces both server and card capacity.
Revision-keyed images expire seven days after creation, including after a
restart. Memory and disk remain bounded at 32 and 128 MiB of payload. A new
revision or source uses a different key. Legacy unversioned images keep the
five-minute memory lifetime. HTTP cache headers are unchanged.

On complete refresh the integration considers the newest 12 covers and four
banners plus a rotating window of 24 older covers and eight banners. One
background worker runs on idle, skips hits and stops on repeated errors.
Unchanged landing selections are scheduled at most once per 15 minutes.
Rotation advances on refresh and restarts with the integration. This is
opportunistic preparation, not a bulk library download. Rollback restores
the old limits and expiry on the same cache schema.

### Cache timing

Debug output for custom_components.mediarr.artwork includes cache_read_ms
and cache_write_ms (including scheduling). before_plex_ms also includes
coalescing, disk lookup and waiting for an upstream slot. It is not a
measurement of slot contention alone. Responses use memory immediately.
A single background writer persists up to 64 queued renditions or 8 MiB
including the active write. Excess images stay memory-only. Unloading can
drop queued writes. An already dispatched SQLite transaction may finish.
A busy database can cause a cache miss. The on-disk schema is unchanged.
