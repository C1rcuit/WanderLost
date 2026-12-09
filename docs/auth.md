# Accounts, sign-in and security

Overview: README [User management and sharing](../README.md#user-management-and-sharing).

Once an account exists, every page, API call and file needs a sign-in (the static assets, the
service worker and [share links](share-links.md#share-links) excepted). The connection is plain HTTP, so put a
TLS reverse proxy (Caddy, nginx) in front before exposing it beyond your LAN, and set
`WANDERLOST_SECURE_COOKIES=on` if the proxy does not send `X-Forwarded-Proto`. All access checks
go through `Handler.require_auth()` in `server.py`.

## First run and the fail-closed gate

The step-by-step version is in the README's [First-run setup](../README.md#first-run-setup).

**First run (bootstrap).** Start a new install with `WANDERLOST_INITIAL_SETUP=on` and an empty
data folder. The app is then in *setup mode*: only requests from `WANDERLOST_LOCAL_NETWORKS`
(loopback by default; add your LAN, or the Docker bridge, to set up from another machine) are
served, as the admin-equivalent "open" user, and others get a 403 page. A notice links to
`/setup`, a one-time form that creates the first **admin** account and signs it in on its
password alone: there is no authenticator step in setup (two-step sign-in is off on a fresh
install and is turned on later, if wanted, under [Authentication settings](#authentication-settings)).
With `WANDERLOST_PASSWORD` set, sign in
with that password first (leave the username empty). Creating that admin writes
`DATA_DIR/setup-complete.json` (a timestamp and format version, mode 600, no secrets) and ends
setup mode for good: `/setup` is gone, and `WANDERLOST_INITIAL_SETUP` no longer has any effect,
even after a restart. An existing install gains the marker on its first start.

**Fail closed.** With no accounts and setup not armed, every request gets a 503 and no sign-in of
any kind works (OpenID Connect, passwords and the shared password included). That covers a
`users.json` deleted, emptied or skipped by a restore once setup was done (the marker is there),
a data folder that holds trips or settings but no accounts (never a genuine first run), and an
unmounted or empty `DATA_DIR` without the first-run switch. A public request sees only
"temporarily unavailable"; a local one also sees the reason and the recovery steps. A
`users.json` that cannot be parsed also answers 503. Production should set
`WANDERLOST_REQUIRE_SIGNIN=on`, which keeps the app closed with no accounts even if the
first-run switch is set by mistake.

**Recovery is done on the host, never through the web.** No page or API call can re-arm setup.
Either:

1. restore `users.json` from a backup into the data folder (the app notices on the next request;
   restarting also works); or
2. re-arm setup deliberately: `touch "$DATA_DIR/initial-setup.arm"` (a regular file, newer than
   `setup-complete.json`; a stale copy from a restore does not count), optionally restart, then
   open `/setup` from the local network and create an admin. This overrides the marker, existing
   data and `WANDERLOST_REQUIRE_SIGNIN`; setup mode is still local-only, and the file is deleted
   when the admin is created (or whenever the app finds accounts).

## Accounts

There is no sign-up page. An admin creates each account under *Settings → Admin → Accounts*
(username, display name, e-mail, admin or not). The app answers with a **one-time setup code**
and a link, `https://<host>/redeem#<code>`: give it to the person by any channel you trust (the
app sends no email). They open it, choose their own password (at least 10 characters), and are signed in (with a
two-step code only if their account already has one set up and switched on). A code works once, for 48 hours, and only its SHA-256 digest is
stored. *Reset code* issues a new one for a forgotten password; redeeming it ends that account's
other sign-ins. Admins can also rename, disable (signed out at once) and re-enable accounts, set
e-mails (used for OpenID Connect linking), and make or remove admins; at least one admin always
stays enabled. Everyone can change their own display name and password under *Settings →
Account* (a password change signs out their other devices). No account is created before the
first admin exists.

## Passwords, throttling and sessions

Passwords are hashed with scrypt (N=2^17, r=8, p=1, a random salt each; the parameters are stored
with the hash and weaker hashes are upgraded at the next sign-in). Sign-in failures all show the
same message, an unknown username costs the same work as a real one, and repeated failures are
slowed down: after 5 for one username (20 for one address) each further failure doubles a
lockout, up to 15 minutes. For an account that must give a code, a right password does not
clear the counters; only a right code does, so a password holder cannot get unlimited code
guesses. Sessions live in memory:
they end after 14 days unused, 60 days after sign-in, at sign-out, at a password change, or when
the server restarts.

The sign-in, setup and redeem forms carry a `form_token` that must match a `SameSite=Strict`
cookie (double submit), so a cross-site post fails. API writes need the `X-Wanderlost` header
(see [HTTP API](http-api.md#http-api)).

## Two-step codes (TOTP)

Two-step sign-in is **optional**, set by an admin (see [Authentication
settings](#authentication-settings)), and applies to password sign-ins to an account only. The
code is a 6-digit one from an authenticator app (RFC 6238: SHA-1, 30 seconds; Aegis, Google
Authenticator, 1Password and the like).

**When is a code asked for?** Only when all three hold: the master *Two-step sign-in* switch is
on, it is switched on for that account, and the account has a **confirmed** authenticator. Then
a right password answers 303 to `/login/2fa` with a short-lived `wl_2fa` cookie, not a session,
and the session starts when the code is right. In every other case the password alone signs in:

- master switch off: nobody is asked (enrolments are kept, and apply again when it is turned on);
- switched on for the account but no authenticator yet: the password signs in, and the browser
  is sent to `/two-step`, which offers the set-up with a **Skip for now** link. The account is
  never held at a code it cannot produce.

**Setting one up.** Enrolment happens only once signed in: on the `/two-step` offer after a
password sign-in, or under *Settings → Account* (*Set up authenticator*; `POST
/api/me/two-factor/start`, then `POST /api/me/two-factor/confirm` with a code). The new key is
held in server memory for that session (10 minutes, 5 wrong codes) and is written to
`users.json` only when a right code confirms it, so walking away at any point (Skip, Back,
closing the tab) leaves the account exactly as it was: no half-enrolled record. *Replace
authenticator* works the same way and needs the current password first; the old authenticator
keeps working until the new one is confirmed.

A code is accepted for its own 30 seconds and one step either side, and only once: each account
remembers the last step it used, so a code cannot be replayed, and five wrong codes mean entering
the password again. The shared password and OpenID Connect sign-ins have no second step here (the
provider does its own). The key is a shared secret, stored in `users.json` (mode 600) as
`totp_secret` with `totp_last_step`; the per-account switch is `"totp_enabled": true`.

*Lost the authenticator?* An admin presses *Reset 2FA* on the account (`POST
/api/users/<id>/totp-reset`): the key is removed and the account is signed out everywhere; it
signs in with its password and is offered the set-up again. Switching two-step sign-in **off**
for the account (`PATCH /api/users/<id>` `{"two_factor": false}`) removes the key and the switch
together. Without a working admin sign-in, delete the account's `"totp_secret"` and
`"totp_last_step"` lines from `DATA_DIR/users.json` (keep the file valid JSON and mode 600; no
restart is needed, the server rereads the file).

## Authentication settings

*Settings → Admin → Authentication* (admins only: `GET` / `PUT /api/admin/auth`; anyone else gets
403, a signed-out request 401). Changes apply at once, with no restart. Stored in
`DATA_DIR/auth-settings.json` (mode 600, written atomically; see `authsettings.py`):

| Setting | Default | Meaning |
|---|---|---|
| `two_factor` (*Two-step sign-in*) | **off** | Off: no account is asked for a code, anywhere (setup included). On: per account, below. |
| per account (`PATCH /api/users/<id>` `{"two_factor"}`) | off | Shown while the master switch is on. On + authenticator set up: a code at password sign-in. On + not set up: password alone, set-up offered. Off: the key is removed too. |
| `require_sso_remote` (*Require SSO outside local networks*) | **on** | On: while OIDC is configured, password sign-in works only from local networks ([below](#password-sign-in-only-on-the-local-network)). Off: password sign-in works from any network, still subject to the account's two-step state. |

`require_sso_remote` governs the sign-in routes (`/login`, `/login/2fa`, `/redeem`) only. It never
opens first-admin setup to the internet: `/setup` stays local-only whatever it says (and setup
mode serves only local requests in any case). Without OIDC configured there is no SSO to require,
and password sign-in works from any network, as before. No environment variable sets these;
the defaults above are the starting point of a fresh install.

**Migration of an existing install.** The first time the new code finds accounts but no
`auth-settings.json`, it derives the settings from what is there, once, so the posture is
unchanged: every account with a confirmed `totp_secret` gets `"totp_enabled": true`; the master
switch starts **on** if there is at least one such account (else off); *Require SSO outside
local networks* starts **on**. (`users.json` is written first, then the settings file; if the
process stops in between, the next start reaches the same answer; if neither can be written,
the old rule holds, every enrolled account still gives its code, and it is retried.) A fresh install (no accounts)
writes nothing until the first admin exists and then stores the defaults. From then on the file
is authoritative and is never derived again over an admin's changes. A settings file that
cannot be read is never overwritten: the app logs it and runs strict (both switches on, which
asks a code only of accounts that are switched on and already enrolled), and refuses changes
until the file is fixed or removed on the host.

## Sign in with OpenID Connect

With `WANDERLOST_OIDC_SECRET` set (and `WANDERLOST_OIDC_ISSUER` and
`WANDERLOST_OIDC_REDIRECT_URI`), the sign-in page leads with a **Sign in with Authelia** button
(the provider it was built and tested against; any standard provider works). WanderLost is a
confidential client using the authorization code flow with PKCE (S256) and
`client_secret_basic` at the token endpoint, asking for the scopes `openid profile email`.
Register the client at the provider with those settings, each callback URL you serve
(`https://<host>/oidc/callback`), and plain JSON userinfo. For Authelia, roughly (with
`WANDERLOST_OIDC_ISSUER=https://auth.example.com` and
`WANDERLOST_OIDC_REDIRECT_URI=https://wanderlost.example.com/oidc/callback`):

```yaml
identity_providers:
  oidc:
    clients:
      - client_id: wanderlost
        client_name: WanderLost
        client_secret: '<the hashed secret>'
        authorization_policy: two_factor
        redirect_uris: ['https://wanderlost.example.com/oidc/callback']
        scopes: [openid, profile, email]
        grant_types: [authorization_code]
        response_types: [code]
        require_pkce: true
        pkce_challenge_method: S256
        token_endpoint_auth_method: client_secret_basic
        id_token_signed_response_alg: RS256
        userinfo_signed_response_alg: none
```

**What is checked:** the `state` must come back to the same browser (a cookie) and match a
pending sign-in, once, within 10 minutes; the ID token's RS256/RS384/RS512 signature must verify
against the provider's published keys (anything else, `none` included, is refused); its issuer,
audience (and `azp`), expiry, issue time and `nonce` must be right; and the `sub` that the
userinfo endpoint returns for the access token must be the ID token's. Any failure shows one
generic message; the reason goes to the server log (the callback's `code` and `state` are
redacted from the request log).

**Who you become.** The provider's `sub` is stored on the account it signs in as (`oidc_issuer`,
`oidc_sub` in `users.json`), and later sign-ins find the account by it. At the first sign-in,
WanderLost links to an existing account whose **username** equals the `preferred_username`
claim, or whose **e-mail** equals the `email` claim (unless the provider says
`email_verified: false`). If the two point at different accounts, or the account is already
linked to another identity, nothing is linked and an admin sorts it out (*Unlink Authelia* on the account
clears a link). Only when nothing matches is a new account created: non-admin, without a password, named
after `preferred_username`. No account is created before the first admin exists.

## Password sign-in only on the local network

While OIDC is on and *Require SSO outside local networks* is on (the default; see
[Authentication settings](#authentication-settings)), the password form (with the shared
password, `/redeem` and `/setup`) is shown and accepted only for requests whose TCP peer is
local. Switching it off lets the password form work from any network; `/setup` stays local-only
regardless. By default that is loopback only; list
your own networks in `WANDERLOST_LOCAL_NETWORKS`, and any addresses inside them that relay
outside traffic (a tunnel endpoint, say) in `WANDERLOST_NONLOCAL_NETWORKS`, which always wins.
Other requests get the OIDC button alone, and a password post from them is refused with 403. The
peer address decides, not a header: a header from a remote client changes nothing.

One exception narrows the rule: when the peer is a trusted proxy (loopback, i.e. a reverse proxy
on the same machine, or an address in `WANDERLOST_TRUSTED_PROXIES`) and sends `X-Forwarded-For`,
the client it names (the right-most entry that is not itself a trusted proxy) must be local too.
So a proxy that serves the public internet must set `X-Forwarded-For`, as Caddy, nginx and Nginx
Proxy Manager do by default. Where every local request arrives through a proxy,
`WANDERLOST_LOOPBACK_XFF_REQUIRED=on` makes a loopback peer that sends no `X-Forwarded-For`
non-local. The peer must still be local in its own right: trusting a proxy on another host only
tells its clients apart in the records and the throttle, unless that host is also in
`WANDERLOST_LOCAL_NETWORKS`. Put it in `WANDERLOST_NONLOCAL_NETWORKS` as well to keep everything
it forwards off the password sign-in. If a CDN sits in front of that proxy, list the CDN's
published ranges in `WANDERLOST_TRUSTED_PROXIES` too (or have the proxy restore the real client
address), or the CDN's edge is what the records show. A session, once made, works from anywhere.

The client address used in the sign-in log, the audit log, the per-address throttle and this
locality rule is the peer, or for a trusted proxy the right-most `X-Forwarded-For` entry that is
not itself a trusted proxy; any other peer's header is ignored.

## Roles and trip sharing

Each trip has an **owner**, the account that created or imported it. On the trip, *Trip
Functions → Share…* (owner only) gives other accounts **editor** (changes the content) or
**viewer** (reads only; the server refuses their writes) access, and hands the trip to another
account (*Transfer ownership*; the old owner stays on as an editor). Only the owner deletes a
trip or changes who has access. Someone a trip is shared with can *Leave trip*, which removes
only their own access. Everyone sees just their own trips and those shared with them, also in
search and on the Flights tab. **Admins** see and can do everything (their access shows as
*admin*, not as owner), and only admins change app-wide things: Settings (theme, categories,
jobs, the shared-password switch, the authentication settings), accounts, the full backup, the trash, the admin panel and the
Immich library. Trips from before accounts belong to the first admin.

## Break-glass shared password

`WANDERLOST_PASSWORD` keeps working as an admin sign-in (leave the username empty) so you cannot
lock yourself out while setting up. Once an admin account works, switch it off under *Settings →
Admin → Shared password* (`{"auth": {"break_glass": false}}` in `settings.json`): its sessions
end and it can no longer sign in. Switching it off is refused while no admin account has a
password. Unsetting the variable and restarting does the same.

## API token

With sign-in on, set `WANDERLOST_API_TOKEN` too, and API calls (`/api/...`) and file reads (`GET
/files/...`) may send `Authorization: Bearer <token>` instead of signing in. It acts as an admin.
Pages still need the sign-in. Write requests with the token send the header `X-Wanderlost: 1`.
The token is compared in constant time, is never returned by any route, and opens everything, so
treat it like a password: a long random value (`python3 -c "import secrets;
print(secrets.token_urlsafe(32))"`), kept out of scripts you share.

```sh
curl -H "Authorization: Bearer $WANDERLOST_API_TOKEN" http://<host>:8420/api/trips
curl -H "Authorization: Bearer $WANDERLOST_API_TOKEN" -O http://<host>:8420/files/<slug>/<file>
```

## Connection limits

Each connection is handled on its own thread. `WANDERLOST_SOCKET_TIMEOUT` (default 60 s) closes a
connection whose read or write waits longer, so a client that stops part-way through a request
no longer holds a thread for ever; live-update streams write a keepalive every 20 seconds and are
unaffected. `WANDERLOST_MAX_CONNECTIONS` (default 128) caps connections handled at once, streams
included; one over the cap is answered `503` with `Retry-After: 5` straight away. The listen
backlog is 64. Live-update streams are further capped at 64 in the process and 8 per account.
Request bodies with JSON nested too deeply are refused with 400.
