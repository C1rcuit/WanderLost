# Configuration reference

Everything is set through environment variables, read once at start. The README's
[Essential configuration](../README.md#essential-configuration) lists the common ones.

| Variable | Default | Meaning |
|---|---|---|
| `DATA_DIR` | `./data` (relative to the working directory) | Where all data lives. Created if missing. |
| `PORT` | `8420` | Listen port. |
| `HOST` | `0.0.0.0` | Listen address. Use `127.0.0.1` for this machine only. Behind a reverse proxy on another host, bind the one address the proxy reaches, or firewall the port to the proxy (and any LAN range that needs direct access): every other path skips the proxy's request buffering. |
| `WANDERLOST_SOCKET_TIMEOUT` | `60` | Seconds one read or write on a connection may wait before it is closed. See [Connection limits](auth.md#connection-limits). |
| `WANDERLOST_MAX_CONNECTIONS` | `128` | Connections handled at once; one over the cap gets `503` with `Retry-After: 5`. |
| `WANDERLOST_INITIAL_SETUP` | *(empty: off)* | `on` arms [first-run setup](auth.md#first-run-and-the-fail-closed-gate) for a brand-new install: only while no setup-complete marker exists, the data folder held no data when the server started, and `WANDERLOST_REQUIRE_SIGNIN` is off. It has no effect once the first admin exists, so it may stay set. |
| `WANDERLOST_REQUIRE_SIGNIN` | *(empty: off)* | `on` makes an empty account list always a hard 503, whatever else is set, unless setup is re-armed on the host with `initial-setup.arm`. **Set it in production.** |
| `WANDERLOST_SECURE_COOKIES` | *(empty: off)* | `on` marks the sign-in cookies `Secure` on every response. Without it they are `Secure` when the request says it came over HTTPS (`X-Forwarded-Proto: https` from your reverse proxy). |
| `WANDERLOST_PASSWORD` | *(empty: off)* | Optional [break-glass shared password](auth.md#break-glass-shared-password). |
| `WANDERLOST_API_TOKEN` | *(empty: off)* | Optional [bearer token](auth.md#api-token) for scripts (admin-equivalent). |
| `WANDERLOST_OIDC_SECRET` | *(empty: off)* | The OpenID Connect client secret. Set, it turns on [OIDC sign-in](auth.md#sign-in-with-openid-connect) and limits password sign-in to the local network; unset, the app behaves as without OIDC. |
| `WANDERLOST_OIDC_ISSUER` | *(required with the secret)* | The provider, e.g. `https://auth.example.com`; its discovery document is `<issuer>/.well-known/openid-configuration`. With the secret set and no issuer, OIDC stays off and the server logs a warning at start. |
| `WANDERLOST_OIDC_CLIENT_ID` | `wanderlost` | This app's client id at the provider. |
| `WANDERLOST_OIDC_REDIRECT_URI` | *(required with the secret)* | The callback URL registered at the provider, `<origin>/oidc/callback`. Several may be given, comma-separated: the one on the browser's host is used, else the first. |
| `WANDERLOST_LOCAL_NETWORKS` | `127.0.0.0/8,::1/128` (loopback only) | Peer addresses that may use first-admin setup mode (always) and, while OIDC is on, the password sign-in, as comma-separated CIDRs. The value replaces the default, so keep loopback in it (e.g. `127.0.0.0/8,::1/128,192.0.2.0/24`). |
| `WANDERLOST_NONLOCAL_NETWORKS` | *(empty)* | Peer addresses that never count as local, whatever the list above says: for example a VPN tunnel or relay host inside a local range that carries public traffic. |
| `WANDERLOST_TRUSTED_PROXIES` | *(empty: loopback only)* | Reverse proxies on other hosts, as comma-separated IPs or CIDRs, whose `X-Forwarded-For` names the client. Loopback is always trusted. Trust does not make a proxy local: see [Password sign-in only on the local network](auth.md#password-sign-in-only-on-the-local-network). |
| `WANDERLOST_LOOPBACK_XFF_REQUIRED` | *(empty: off)* | `on`: a loopback peer that sends no `X-Forwarded-For` is not local (for deployments where every local request arrives through a proxy). |
| `MAX_UPLOAD_MB` | `25` | Largest accepted upload. |
| `MAX_IMPORT_MB` | `512` (the compose file sets `2048`) | Largest trip or flights ZIP accepted by import, both as uploaded and as unpacked. |
| `TILE_URL`, `TILE_ATTRIBUTION` | OpenStreetMap | The *Streets* layer's tile URL template (for example a self-hosted tile server) and its attribution. |
| `DARK_TILE_URL`, `DARK_TILE_ATTRIBUTION` | Esri World Dark Gray Canvas | The *Dark* layer. `off` removes it (dark themes then use the streets layer). |
| `SATELLITE_TILE_URL`, `SATELLITE_TILE_ATTRIBUTION` | Esri World Imagery | The *Satellite* layer. `off` removes it. |
| `TOPO_TILE_URL`, `TOPO_TILE_ATTRIBUTION` | OpenTopoMap | The *Topographic* layer. `off` removes it. |
| `LIGHT_TILE_URL`, `LIGHT_TILE_ATTRIBUTION` | Esri World Light Gray Canvas | The *Light* layer. `off` removes it. |
| `WANDERLOST_FLIGHTAWARE_KEY` | *(empty: off)* | FlightAware AeroAPI key for live [flight tracking](flights.md#flight-tracking). Without it the Flights tab shows booked times only. |
| `WANDERLOST_GOOGLE_MAPS_KEY` | *(empty: off)* | Optional Google Maps Platform key (Places API (New) and Geocoding API, your own Cloud project, daily quota caps set). When set at start, place search uses Google instead of Nominatim, and photo fetch uses Google Places instead of Wikimedia (descriptions still come from Wikipedia). |
| `WANDERLOST_IMMICH_URL` | *(empty: off)* | Your Immich API base, e.g. `http://immich.example.local:2283/api` (a bare `http://host:port` gets `/api` added). See [Photos from Immich](online-services.md#photos-from-immich). |
| `WANDERLOST_IMMICH_API_KEY` | *(empty: off)* | The Immich API key. Both Immich variables must be set for the feature to appear. |
| `WANDERLOST_AUTO_COVER` | `on` | `off` stops new trips from looking up an [automatic cover](features.md#automatic-cover) (which sends the trip's name to Wikimedia). |
| `WANDERLOST_SCHEDULER` | `on` | `off` keeps the [background jobs](background-jobs.md#background-jobs) from starting on their own. |
| `WANDERLOST_CONTACT` | *(empty)* | Optional URL or email that reaches whoever runs this instance, e.g. `https://example.com/wanderlost`. It is added to the User-Agent sent to Wikimedia, Nominatim and the ECB, whose usage policies ask for a contact; a value with parentheses, `;`, `\` or non-ASCII characters is ignored. |
| `WANDERLOST_QUIET` | *(empty)* | Any value silences the request log and the scheduler's and admin records' notes on stderr (the tests use it). |

**Docker-only variables** (read by `docker-compose.yml`, not by the app): `WANDERLOST_PORT` (the
host port, default 8420), `WANDERLOST_UID` / `WANDERLOST_GID` (the container's user, default
`1000:1000`) and `TZ` (the zone the background jobs use, default UTC).

**Command line.** `python3 -m wanderlost` serves. `--sample` adds the fictional sample trip to a
data directory with no trips yet and exits; with `--serve` it then serves. `--sample` leaves a
data directory that already holds a trip as it is, so it is safe to leave on.
