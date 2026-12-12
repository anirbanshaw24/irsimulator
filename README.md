# IR Simulator

A dependency-free software testbed for an IR remote product. It simulates raw
IR pulse learning, NEC and Sony SIRC decoding, unknown-capture preservation as
raw profiles, a remote controller, compatible
target appliances, persistent versionable JSON profiles, offline/power-loss
faults, and a local HTTP API.

It is deliberately transport-independent: a mobile client can use this API
today, then the same profiles and protocol engine can be connected to BLE,
MQTT, or an ESP32 adapter later.

## Quick start

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e .
irsimulator seed
irsimulator list
irsimulator send living-room-tv power
irsimulator serve
```

The API listens on `http://127.0.0.1:8765`.

```bash
curl http://127.0.0.1:8765/health
curl -X POST http://127.0.0.1:8765/transmit \
  -H 'Content-Type: application/json' \
  -d '{"profile_id":"living-room-tv","command":"power"}'
```

Loopback-only development does not require a token. Any non-loopback bind
requires `IRSIMULATOR_API_TOKEN` (at least 16 characters), or the server exits
without opening the port.

Raw captures can be learned from a JSON fixture:

```bash
irsimulator learn examples/nec-power.json \
  --id learned-tv --name "Learned TV" --brand Generic --command power
```

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Health and currently active faults |
| `GET` | `/ready` | Readiness and blocking faults |
| `GET` | `/profiles` | List device profiles |
| `POST` | `/profiles` | Upsert a versionable profile |
| `DELETE` | `/profiles/{id}` | Delete a profile |
| `POST` | `/learn` | Decode and persist a raw pulse capture |
| `POST` | `/transmit` | Send a profile command to virtual appliances |
| `GET` | `/state` | Inspect virtual appliance state |
| `GET` | `/metrics` | Transmission and reboot counters |
| `POST` | `/faults` | Inject `offline`, `drop_next`, `corrupt_next`, or `power_loss` |
| `POST` | `/faults/clear` | Restore normal operation |

## Automated checks

```bash
python -m unittest discover -v
```

## Production deployment

Copy `.env.example` to `.env` and replace the token with a random secret:

```bash
cp .env.example .env
openssl rand -hex 32
docker compose up --build -d
```

The Compose deployment binds only to host loopback, persists profiles in a named
volume, runs as a non-root UID, uses a read-only root filesystem, drops Linux
capabilities, and prevents privilege escalation. Seed demonstration devices
once if wanted:

```bash
docker compose run --rm simulator \
  python -m irsimulator --profiles /data/profiles.json seed
```

Health checks are public at `/health` (liveness) and `/ready` (blocking faults).
All other API calls require:

```http
Authorization: Bearer <IRSIMULATOR_API_TOKEN>
```

For network deployment, terminate TLS at a trusted reverse proxy and forward
only the required API paths. Do not expose the simulator port directly to the
internet. Keep the token in your secret manager, rotate it periodically, retain
backups of the `simulator-data` volume, and place external rate limits in the
reverse proxy. The API intentionally has no built-in TLS or multi-user account
model.

## Simulation boundaries

This validates protocol decisions, payloads, persistence, concurrency, retry
logic, and fault behavior. It cannot validate analog carrier timing, LED range,
electromagnetic interference, power electronics, BLE/Wi-Fi radio behavior, or
compatibility with physical appliances. Keep 2-3 real target appliances and a
logic analyzer in a hardware-in-the-loop release gate.

## Release gates

The CI workflow runs all tests on Python 3.11, 3.12, and 3.13, builds the wheel,
builds the production container, verifies unauthenticated requests are denied,
and exercises profile creation and transmission through the container API.

Before a production rollout, also verify:

1. profile-volume backup and restore;
2. reverse-proxy TLS, request limits, rate limits, and access logs;
3. token rotation and disabled/compromised-secret behavior;
4. SIGTERM drain during a representative concurrent test;
5. the final appliance matrix through hardware-in-the-loop testing.