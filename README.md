# Immich Spectra 6 Frame

A portrait photo frame for the **Waveshare 13.3-inch e-Paper HAT+ (E)** and a
classic ESP32 with 4 MB flash. The frame wakes up, fetches a photo over HTTPS,
updates the display and goes back to deep sleep. No PSRAM is needed.

A small Python service picks a random portrait from one Immich album, crops it
to 3:4 and dithers it to the six panel colors. The ESP32 checks the 960,000-byte
image in flash, turns Wi-Fi off and sends one half to each display controller
over hardware SPI. It reports the displayed image checksum on its next wake.

Home Assistant is optional for automatic rotation. It provides device status,
manual controls and sign-in for the optional web gallery. The gallery and
device labels are in German.

## Hardware and wiring

This build uses an ESP32-WROOM-32D development board and the dual-controller
HAT+ (E). Check the [Waveshare manual](https://www.waveshare.com/wiki/13.3inch_e-Paper_HAT%2B_%28E%29_Manual)
and [P2 schematic](https://files.waveshare.com/wiki/13.3inch%20e-Paper%20HAT%2B/13.3inch_e-Paper_HAT%2B.pdf)
for your exact revision. Disconnect USB and the battery before wiring.
Use the signal names on the HAT and ESP32 GPIO numbers, as wire colors vary.

| HAT P2 | Signal | ESP32 | Purpose |
| --- | --- | --- | --- |
| 1 | VCC | 3V3 | Regulated supply in this build |
| 2 | GND | GND | Common ground |
| 3 | DIN | GPIO14 | SPI data from the ESP32 |
| 4 | SCLK | GPIO13 | SPI clock |
| 5 | CS_M | GPIO18 | Main controller select |
| 6 | CS_S | GPIO22 | Second controller select |
| 7 | DC | GPIO27 | Held low by this driver |
| 8 | RST | GPIO26 | Hardware reset |
| 9 | BUSY | GPIO25 | Input, low while busy |
| 10 | PWR | GPIO33 | HAT power enable, high to turn on |

The display pins are defined in [portrait.h](firmware/portrait.h). SPI2 uses mode 0
at 2 MHz. Keep both chip selects separate. The driver waits for a stable
BUSY high after reset before starting SPI.

- **GPIO32** accepts an active-high 3.3 V signal from an external touch
  module. It uses an internal pulldown and RTC wake. You can leave it
  unconnected. If you move it, update both the YAML and `Panel::TOUCH`.
- **GPIO34** measures an optional battery divider on ADC1. The value in
  Home Assistant is the voltage **at the pin**. Never connect a LiPo cell
  directly to the pin. Without a divider, remove the ADC sensor and its
  `component.update` action. See [battery estimation](docs/battery.md).

## 1. Start the image service

Use Docker Compose on a host that can reach Immich. Create the local
configuration once and keep it out of version control.

```sh
cp -n .env.example .env
cp -n secrets.example.yaml secrets.yaml
chmod 600 .env secrets.yaml
```

Edit `.env` for the service.

| Variable | Value |
| --- | --- |
| `IMMICH_BASE_URL` | HTTPS URL of Immich without `/api` |
| `IMMICH_ALBUM_ID` | ID after `/albums/` in Immich. Omit the query string, including `?at=…`. |
| `IMMICH_API_KEY` | Server only. Use an account with access to the album and the minimum permissions below. |
| `FRAME_TOKEN` | A unique random token shared only with this frame. Generate with `openssl rand -hex 32`. |
| `FRAME_MODE` | `photo` by default. See the mode table below. |
| `INTERVAL_MINUTES` | Time between automatic photos. Default 1440. |
| `CHECK_MINUTES` | Maximum sleep between maintenance checks in `dev`. Default 15. |
| `GALLERY_ORIGIN`, `HA_ORIGIN` | Optional pair of HTTPS origins, with no paths. Leave both blank to disable the gallery. |
| `FRAME_PORT` | Host loopback port, default 8000. |

The service calls [metadata search](https://github.com/immich-app/immich/blob/main/server/src/controllers/search.controller.ts)
(`asset.read`) and [preview retrieval](https://github.com/immich-app/immich/blob/main/server/src/controllers/asset-media.controller.ts)
(`asset.view`). The configured album filters the selection. It does not scope
the API key itself. Include at least one portrait photo in the album.

```sh
docker compose config --quiet
docker compose up -d --build
docker compose logs -f frame
```

Put an HTTPS reverse proxy with a trusted certificate on the same host.
Forward traffic to `127.0.0.1:8000` or the port you chose. Only the frame
needs access to `GET /v1/frame`. Keep the gallery on a trusted network.
Preserve the request and response headers and disable caching. An anonymous
GET to the frame endpoint should return HTTP 401.

### Deploy from Git with Coolify

Create a Git application using the [Coolify GitHub App](https://coolify.io/docs/applications/sources/github/app)
for selected repositories or a read-only deploy key for one private repo.
Choose the Dockerfile build pack on `main`, base directory `/server`,
Dockerfile location `/Dockerfile` and internal port `8000`. Route the domain
through the proxy and leave host port mappings empty. The Compose file above
is for a standalone host.

Set the environment variables above at runtime only. Omit `FRAME_PORT`.
Mount persistent storage at `/srv/data` writable by UID 65534. When migrating,
back up and reuse the existing directory with `gallery.json`. Keep the old
deployment stopped after switching the route. The Dockerfile checks for an
anonymous HTTP 401 without requesting a photo.

On a private network, **Deploy** pulls the current branch over an outbound
connection. For [webhook deployments](https://coolify.io/docs/applications/deployments/automatic-deployments),
the Git provider must be able to reach the webhook. Set Watch Paths to
`server/**` so firmware-only pushes skip the service build. Manual deploys
ignore this filter. Deploying the service never flashes the ESP32.

## 2. Flash the ESP32

Set these values in `secrets.yaml` on the build machine.

- `wifi_ssid` and `wifi_password` for the device network.
- `frame_url` with the full HTTPS endpoint, such as `https://frame.example.org/v1/frame`.
- `frame_token` with the same value as `FRAME_TOKEN`.
- `frame_api_key` with an independent key from `openssl rand -base64 32`.
  It protects the ESPHome API and encrypted OTA.

The local [device file](photo-frame.yaml) supplies secrets to the
[firmware package](firmware/frame.yaml). Override `device_name`, `friendly_name`
or `timezone` in the device file's `substitutions` if needed.
Use USB for the initial install or when changing the [partition table](firmware/portrait.csv).
Back up any existing firmware before flashing. This layout uses two OTA
slots and a separate image partition.

```sh
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install esphome==2026.12.2
esphome config photo-frame.yaml
esphome run photo-frame.yaml --device /dev/ttyUSB0
```

Replace the serial port with your board's port. Check that the device can
reach DNS, NTP and the HTTPS endpoint. A cold boot keeps it awake for three
minutes by default. Add the ESPHome integration in Home Assistant during
that window using the device IP and `frame_api_key`. Keep compiled binaries
private because they contain the device configuration.

### Home Assistant ESPHome Device Builder

Keep the device file and `secrets.yaml` local. For a private repository,
clone it once with read-only access from the Home Assistant terminal.
Use a separate key for this checkout, stored outside the repository.

```sh
cd /config/esphome
git clone --branch main git@github.com:OWNER/REPOSITORY.git .photo-frame
```

Replace `OWNER/REPOSITORY` with your fork. For a new device, copy the contents
of [photo-frame.yaml](photo-frame.yaml) into the Device Builder editor.
For an existing frame, back up your YAML first and keep its device name,
Wi-Fi, API key, frame token and endpoint. Match the `!secret` references to
your local keys. Change the package section to

```yaml
packages:
  frame: !include .photo-frame/firmware/frame.yaml
```

Review changes before updating. In the same terminal run
`git -C /config/esphome/.photo-frame pull --ff-only`, then validate and
compile the device in ESPHome. The checkout supplies the YAML, driver and
partition table together. A pull never uploads firmware. To return to a
known build, check out its commit in `.photo-frame` and recompile. Switch
back to `main` before the next pull.

## Operation

| Mode | On wake |
| --- | --- |
| `photo` | Sleep until the next regular photo, unless awakened manually. |
| `dev` | Check more frequently. A check with no image due skips Immich, image flash writes and panel refresh. |
| `ota` | Stay awake for ten minutes to accept a firmware upload. |
| `calibrate` | Show an orientation arrow and six color patches. Return to normal mode after testing. |

Use `docker compose up -d` after changing the environment. The sleeping ESP32
picks up changes on its next contact. A touch can request an earlier change
after a four-minute cooldown. A normal refresh can take tens of seconds.

For the gallery, set `GALLERY_ORIGIN` to the frame site's HTTPS origin and
`HA_ORIGIN` to the Home Assistant HTTPS origin. Open the frame site and
sign in as a Home Assistant administrator. The service checks the role,
revokes the temporary Home Assistant token and keeps its own session in
memory for up to seven days. Run a single Uvicorn worker.

**Foto vormerken** queues one image. After the frame confirms it, random
rotation resumes. The gallery estimates the next change from the device's
last request and its programmed sleep. Saved intervals (5–43,200 minutes)
override environment defaults. The named volume stores the schedule and
selection in `gallery.json`. Restarting the service ends gallery sessions.

## Updates and tests

For a wireless update, build first with `esphome compile photo-frame.yaml`.
Set `FRAME_MODE=ota`, apply the environment and wake the frame. Watch for
`Frame OTA window` in the logs. Restore the previous mode and apply it
**before** running `esphome upload photo-frame.yaml --device photo-frame.local`.
Use the IP if mDNS is unavailable. The ESP32 accepts a manually pushed build.

For service changes, run `docker compose up -d --build`. The firmware can
stay in place as long as the frame endpoint and wire format remain compatible.

```sh
sh tests/test_panel.sh
node --check server/app/gallery.js
python -m pip install -r server/requirements.txt
(cd server && python -m unittest -q test_portrait)
```

The C++17 test simulates GPIO, flash, SPI and timeouts. The service tests
use synthetic images. Neither test needs the physical panel or an Immich key.

## License

[MIT](LICENSE)
