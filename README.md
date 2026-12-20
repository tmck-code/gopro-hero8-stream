# gopro-hero8-stream

Control a GoPro HERO8 Black over Bluetooth LE from macOS or Linux: discover the camera,
join its provisioned Wi-Fi network, start and stop an RTMP livestream, read and change
settings, and drive it from a local web dashboard.

## Architecture

```
GoPro HERO8
   |-- BLE ---------> gopro-live bridge (host process, :8766) --HTTP--> web container (:8080)
   '-- Wi-Fi RTMP --> MediaMTX container (:1935) --HLS--> LAN players (:8888)
```

- **Host camera bridge** (`gopro-live bridge`): a native process on the computer that owns the
  Bluetooth connection (Docker Desktop on macOS cannot access host Bluetooth, and host
  Bluetooth is not portable into Linux containers). It exposes the control API only (no
  dashboard) for the web container, requires a bearer token when configured, and talks to
  MediaMTX's control API on `127.0.0.1:9997`.
- **`rtmp` container**: MediaMTX (`bluenviron/mediamtx:1.22.1`) exposing RTMP ingest on
  `1935` and HLS preview on `8888` to the LAN. Its control API is published only on host
  loopback `127.0.0.1:9997`.
- **`web` container**: the packaged app running `python -m gopro_live serve`, published on
  `8080`. With `CAMERA_BRIDGE_URL` set it does not touch Bluetooth; it serves the dashboard
  and proxies `/api/*` to the host bridge using the shared `CAMERA_BRIDGE_TOKEN`.

The CLI can also run fully natively (no containers) and `gopro-live serve` without
`--upstream` connects BLE directly, which is handy on a Linux machine with host Bluetooth.

## Prerequisites

- GoPro HERO8 Black (Open GoPro BLE firmware), awake and not connected to the phone app.
  Put it in pairing mode (`Connections -> Connect Device`) if needed.
- GoPro and the computer on the same Wi-Fi network (the camera must have a provisioned
  network in range; password provisioning is not supported).
- [uv](https://docs.astral.sh/uv/) for running the bridge and development.
- Docker Desktop or Docker Engine with Compose v2 for the container stack.
- macOS or Linux.

## Quick start

```sh
make up        # generate .env if needed, build and start the rtmp + web containers
make bridge    # run the BLE camera bridge on the host using the token in .env
```

`make run` does both: it starts the containers and then runs the bridge in the foreground.
`make up` and `make bridge` generate a random `CAMERA_BRIDGE_TOKEN` in `.env` (mode 600,
gitignored; see `.env.example`) if one is not already present. The token is shared between
the host bridge and the web container, so the bridge API rejects unauthenticated requests
and Compose fails closed if `CAMERA_BRIDGE_TOKEN` is missing.
Open `http://localhost:8080` (or the LAN URL printed by `make up`) and press **Start** in
the Livestream card. The bridge resolves the stream URL to this computer's LAN IP, so the
camera publishes to MediaMTX and MediaMTX confirms the publisher via its API.

Useful URLs:

- Web dashboard: `http://localhost:8080` (LAN: `http://<host-lan-ip>:8080`)
- RTMP ingest (what the camera publishes to): `rtmp://<host-lan-ip>:1935/live/gopro`
- HLS preview: `http://<host-lan-ip>:8888/live/gopro/`

Preview HLS with VLC, Safari, or from a terminal:

```sh
ffplay http://localhost:8888/live/gopro/
mpv http://localhost:8888/live/gopro/
```

Stop containers with `make down`; follow logs with `make logs`.

## CLI

Run with `uv run gopro-live ...` (or `.venv/bin/gopro-live ...`, or
`uv run python -m gopro_live ...`). Global options go before the subcommand:
`--name SUBSTRING` to pick a camera, `--timeout SECONDS` for BLE scan/connect (default 15),
`-v/--verbose` to trace BLE packets, `--adapter HCI` to choose the Bluetooth adapter on
Linux/BlueZ (for example `--adapter hci1`; default is the system default adapter, and macOS
always uses CoreBluetooth), `--iface IFACE` to choose the local network interface
(auto-detected by default), and `--rtmp-api URL` (or `$MEDIAMTX_API_URL`) to check RTMP
publishers through MediaMTX instead of `lsof` and to feed the web UI's live monitor.
`--adapter` is accepted after `scan`, `start`, `serve` and `bridge` as well as before the
subcommand.

```sh
gopro-live scan                                  # list nearby GoPros
gopro-live start --res 720 --hold                # join Wi-Fi, stream, hold BLE until Ctrl-C
gopro-live start --url rtmp://192.168.1.20:1935/live/gopro
gopro-live status                                # battery, encoding, livestream state
gopro-live stop                                  # shutter off, confirm stopped
gopro-live release                               # shutter off and drop Wi-Fi (reset to idle)
gopro-live sleep                                 # put the camera to sleep
gopro-live settings                              # known settings the camera reports
gopro-live settings --all                        # every setting the camera reports
gopro-live get low-light
gopro-live set low-light on
gopro-live set ev +1.0
gopro-live set ev 2 --raw
gopro-live caps                                  # option values accepted in the current mode
gopro-live caps low-light ev
gopro-live dump-json --out camera-settings.json  # save the camera's gpControl JSON
gopro-live bridge --host 0.0.0.0 --port 8766 --rtmp-api http://127.0.0.1:9997 \
  --bridge-token "$CAMERA_BRIDGE_TOKEN"
gopro-live serve                                 # native web UI, BLE in this process
gopro-live serve --upstream http://localhost:8766 --bridge-token "$CAMERA_BRIDGE_TOKEN"
gopro-live serve --upstream http://localhost:8766 --hls-upstream http://localhost:8888
```

`start` options: `--url`, `--ssid`, `--res 480|720|1080` (default 720),
`--lens wide|superview|linear`, `--encode` (also record to SD card), `--skip-wifi`,
`--wait SECONDS` (default 20), `--min-bitrate`/`--max-bitrate`/`--start-bitrate` kbps
(default 500/2000/1500), and `--hold`.

## Web UI

- `serve`: defaults to `--host 0.0.0.0 --port 8080` and exposes the dashboard plus JSON API.
  If `--upstream` or `$CAMERA_BRIDGE_URL` is set it proxies `/api/*` to a bridge (sending
  the bearer token from `--bridge-token` or `$CAMERA_BRIDGE_TOKEN`) and does not use BLE;
  otherwise it connects BLE directly on this machine. The native dashboard itself stays
  unauthenticated (LAN-only by design).
- `bridge`: defaults to `--host 127.0.0.1 --port 8766`; connects BLE and exposes the control
  API only (`serve_ui=False`, no second dashboard) for the Docker web container
  (`CAMERA_BRIDGE_URL=http://host.docker.internal:8766`). Set `--bridge-token` or
  `CAMERA_BRIDGE_TOKEN` to require `Authorization: Bearer <token>`; when binding to a
  non-loopback address without a token it prints a warning.
- **Bluetooth adapter**: the dashboard adapter dropdown applies to the host bridge process
  only (the web container proxies the call through `/api/*`). It is shared between the
  Host bridge section of camera settings and the pair onboarding screen. Adapter selection
  uses BlueZ, so it is Linux-only; macOS uses CoreBluetooth's system default. Changing the
  adapter reconnects the camera immediately. The selection lives in memory for the running
  bridge process; pass `--adapter HCI` to `bridge`/`serve`/`scan` or set `ADAPTER=<hciN>`
  for `make bridge` to change the default after a restart.
- **Pair onboarding**: until a GoPro has connected to the host bridge for the first time,
  the dashboard shows a **Connect a GoPro** pair screen instead of the video interface.
  Put the camera in pairing mode (`Connections -> Connect Device`), keep it awake and make
  sure the GoPro phone app is disconnected, pick the shared Bluetooth adapter if needed,
  then press **Pair camera**. The screen shows live pairing progress and console messages
  and supports retry after an error and cancel while pairing is running. The bridge stays
  up waiting for pairing and does not auto-connect on its own. After the first successful
  pair the dashboard switches to the video interface; if the BLE link later drops the
  existing automatic reconnect runs and the pair screen is not shown again for the life of
  the bridge process.
- **Live preview**: `serve` proxies MediaMTX HLS same-origin at `/hls/` from
  `--hls-upstream` or `$HLS_UPSTREAM` (Compose sets `http://rtmp:8888`; native `serve`
  defaults to `http://127.0.0.1:8888`, `bridge` exposes no preview). When a stream is
  active the dashboard shows a live preview player: hls.js (bundled locally, no CDN) is
  used in Chrome/Firefox, native HLS in Safari. MediaMTX serves Low-Latency HLS with 200ms
  parts and the player runs hls.js in low-latency mode so the preview stays close to live.
  Direct HLS playback on `:8888` remains available for VLC/ffplay/Safari.
- **Live monitoring**: `serve` reads MediaMTX path stats via `/api/monitor` using the
  MediaMTX API at `--rtmp-api` or `$MEDIAMTX_API_URL` (Compose sets `http://rtmp:9997`;
  native `serve` defaults to `http://127.0.0.1:9997`; `bridge` exposes no UI). The
  dashboard shows an audio dBFS meter with an adjustable alert threshold persisted in the
  browser (plus a visual alert when the level is too low), stream latency, playback/ingest
  throughput, viewers, video codec/resolution/fps, buffer, dropped/errored frames, and
  source status. Server denoise and a low-frequency rumble filter (cutoff frequency and
  amount) are applied by an ffmpeg republish stage (`live/processed`) and can be adjusted
  from the Audio panel.
- **Settings**: camera settings use sliders for ordered choices and mark the default option
  with `(default)`. Related controls are combined where practical (ISO min/max, stream
  bitrate). Camera settings are locked while a live stream is active; stop the stream before
  changing them.

The dashboard shows connection, battery, mode and livestream status; start/stop,
release Wi-Fi, and sleep controls; and grouped camera settings (`Exposure & colour`,
`Video`) with validation and read-back errors shown inline. The top-right **Settings**
drawer contains a **Preview** section with video rotation (0°, 90°, 180°, 270°) and zoom
(fit, fill, stretch, 150%, 200%), persisted in the browser and applied to the dashboard
preview only, and a single **Livestream** section combining stream start options
(resolution, lens, encode, SSID, URL, stream bitrate) with the camera-reported livestream
settings (fps, record resolution/fps, GOP, IDR), without duplicate resolution or bitrate
controls. It polls status every 2 seconds.

## Settings

Aliases accepted by `get`, `set`, and `caps`:

| Alias | ID | Name |
| --- | --- | --- |
| `protune` | 114 | Protune |
| `low-light` | 8 | Auto Low Light |
| `iso-max` | 13 | ISO max (video) |
| `iso-min` | 102 | ISO min (video) |
| `shutter` | 145 | Shutter (video) |
| `ev` | 118 | EV compensation |
| `wb` | 115 | White balance |
| `color` | 116 | Color |
| `sharpness` | 117 | Sharpness |
| `anti-flicker` | 134 | Anti-flicker |
| `resolution` | 2 | Video resolution |
| `fps` | 3 | Video frames per second |
| `lens` | 121 | Video lens (FOV) |
| `hypersmooth` | 135 | HyperSmooth |
| `bitrate` | 124 | Video bit rate |
| `compression` | 106 | Video compression |
| `stream-res` | 41 | Livestream resolution |
| `stream-fps` | 42 | Livestream fps |
| `stream-rec-res` | 44 | Livestream record res |
| `stream-rec-fps` | 45 | Livestream record fps |
| `stream-window` | 47 | Livestream window size |
| `stream-gop` | 65 | Livestream GOP size |
| `stream-idr` | 66 | Livestream IDR interval |
| `stream-bitrate` | 67 | Livestream bit rate |

`set` accepts option labels (`on`, `3200`, `+1.0`, `1/60`, `50hz`, `720`, `1080`) or a
raw option value with `--raw` or a numeric setting id. Every write is checked for a
success reply and read back; a mismatch is reported as an error.

## HERO8 behaviour notes

- The HERO8 only livestreams from the video preset group; `start` switches to it
  automatically (in photo mode the shutter would take a photo).
- A stale non-idle livestream state (for example `ready` after an interrupted attempt)
  causes the HERO8 to ignore new livestream configuration. `start` stops any active
  stream and releases Wi-Fi to force idle before configuring.
- The camera reports `encoding 0` while streaming. If the shutter starts an ordinary
  SD-card recording instead, `start` detects it, turns the shutter off, and reports why.
- A listener must already be accepting RTMP before `start`; confirmation requires the
  camera to report streaming and, for a local URL, a publisher connection to be visible
  (`lsof` locally, or MediaMTX's API when `--rtmp-api` is set).
- Settings availability varies by mode/firmware. Use `settings` to see what the camera
  reports, `caps` to ask what values it currently accepts, and `set` to verify a change.

## Configuration

Environment variables read by the containers/Makefile and CLI (Compose loads `.env`
automatically; `.env` is generated by `make up`/`make bridge` and must not be committed):

| Variable | Default | Meaning |
| --- | --- | --- |
| `WEB_PORT` / `PORT` | `8080` | Host port for the web dashboard |
| `RTMP_PORT` | `1935` | Host port for RTMP ingest |
| `HLS_PORT` | `8888` | Host port for HLS preview |
| `RTMP_API_PORT` | `9997` | Host loopback port for the MediaMTX control API |
| `BRIDGE_PORT` | `8766` | Host port for the camera bridge (`make bridge`) |
| `CAMERA_BRIDGE_URL` | `http://host.docker.internal:8766` in Compose | Bridge URL used by `serve`/web container |
| `CAMERA_BRIDGE_TOKEN` | generated in `.env` | Shared bearer token for the bridge API; required by Compose |
| `HLS_UPSTREAM` | `http://rtmp:8888` in Compose; `http://127.0.0.1:8888` for native `serve` | MediaMTX HLS base URL proxied at `/hls/` |
| `MEDIAMTX_API_URL` | `http://rtmp:9997` in Compose web; `http://127.0.0.1:9997` for native `serve`; unset for host bridge CLI unless `--rtmp-api` | MediaMTX control API for publisher checks and `/api/monitor` live telemetry |
| `MEDIAMTX_RTMP_URL` | `rtmp://rtmp:1935` in Compose web; `rtmp://127.0.0.1:1935` for native `serve` | RTMP base URL used by the server-side audio processing stage |
| `IFACE` | auto-detect | Network interface for local IP detection (`make IFACE=en1 ...`) |
| `ADAPTER` | system default | Bluetooth adapter for BLE on Linux/BlueZ, distinct from the network interface `IFACE` (`make bridge ADAPTER=hci1`) |

Change ports with Make variables, for example `make up PORT=9090 RTMP_PORT=1936 HLS_PORT=8889`
(or edit `.env`); `make bridge` reads `CAMERA_BRIDGE_TOKEN` from `.env` and passes it to the
bridge. See `.env.example` for the expected format.

## Security

This tool is designed for a trusted local network only. The web dashboard, RTMP ingest,
and HLS preview have **no authentication**; anyone on the LAN can view the stream or
control the camera through the web UI. To keep the host camera bridge from being reachable
directly, the bridge (`gopro-live bridge`) serves the API only and requires the shared
Bearer token (`CAMERA_BRIDGE_TOKEN`) when one is configured; `make up`/`make bridge`
generate a random token in `.env` (mode 600, gitignored) and Compose refuses to start the
web container if the token is missing. This prevents LAN clients from bypassing the web
container and calling the bridge API directly (and avoids a future web-auth bypass), though
it does not authenticate the LAN web UI itself. The MediaMTX control API is bound to host
loopback (`127.0.0.1:9997`) so the bridge can query it without exposing it to the LAN.
Do not publish these ports to the internet; use firewall rules or a VPN if you need remote
access. Native `gopro-live serve` (no `--upstream`) intentionally keeps the local dashboard
unauthenticated for LAN use.

## Development

```sh
uv sync                 # install dependencies (including dev group) into .venv
uv run pytest           # test suite
uv run ruff check .     # lint
uv run mypy             # type-check the package
uv run gopro-live --help
```

Docker:

```sh
make build              # generate .env if needed and build the web image
make up                 # generate .env if needed, build and start rtmp + web (waits for healthchecks)
make bridge             # run the host camera bridge with the token from .env
make run                # make up, then make bridge in the foreground
make down               # stop and remove the stack
```

Copy `.env.example` to `.env` if you prefer to set `CAMERA_BRIDGE_TOKEN` yourself; never
commit `.env`.

You can check the bridge CLI with `uv run gopro-live bridge --help`; actually running it
needs Bluetooth access and a nearby GoPro. Native mode (`uv run gopro-live serve`) requires
BlueZ/D-Bus on Linux and uses CoreBluetooth on macOS.
