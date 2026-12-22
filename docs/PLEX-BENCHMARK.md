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
Mediarr image caches, primes both routes in alternating order (16 reads), then
runs four combinations in forward and reverse order (64 reads). This tests
warm Plex behavior. Plex may itself cache renditions. Budget up to 80 image
requests per invocation, 5 MiB maximum per image. Do not compare different
hosts or samples as if they were paired. Repeat during several idle windows.

Compare `row_ms` in both rounds at fixed concurrency for route choice, and at
fixed route for concurrency. Opposing results are inconclusive. The elapsed
time runs from batch admission through the last server-ready image, including
slot waits and original resizing. `first_ms` measures first completion.
`queue_median_ms` and `queue_max_ms` include scheduling. Fetch and ready medians
are per image. Byte fields are batch totals. The diagnostic isolates 2 vs 4
slots and does not apply the production banner cap. It excludes browser
transfer, layout and display. Use the card's local timing snippet separately.
