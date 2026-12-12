from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path

from .api import serve
from .profiles import Profile, ProfileStore
from .simulator import Simulation


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        prog="irsimulator",
        description="Simulate IR learning, transmission, appliance state, and faults.",
    )
    result.add_argument(
        "--profiles", default="data/profiles.json",
        help="JSON profile store (default: data/profiles.json)",
    )
    commands = result.add_subparsers(dest="action", required=True)

    server = commands.add_parser("serve", help="start the local simulation API")
    server.add_argument("--host", default=os.getenv("IRSIMULATOR_HOST", "127.0.0.1"))
    server.add_argument(
        "--port", type=int, default=int(os.getenv("IRSIMULATOR_PORT", "8765"))
    )
    server.add_argument(
        "--api-token",
        default=os.getenv("IRSIMULATOR_API_TOKEN"),
        help="bearer token; required for non-loopback addresses (or set IRSIMULATOR_API_TOKEN)",
    )
    server.add_argument(
        "--max-request-bytes",
        type=int,
        default=int(os.getenv("IRSIMULATOR_MAX_REQUEST_BYTES", str(256 * 1024))),
    )

    commands.add_parser("list", help="list stored remote profiles")

    send = commands.add_parser("send", help="simulate sending one command")
    send.add_argument("profile")
    send.add_argument("command")

    learn = commands.add_parser("learn", help="learn a raw pulse fixture")
    learn.add_argument("fixture", type=Path)
    learn.add_argument("--id", dest="profile_id", required=True)
    learn.add_argument("--name", required=True)
    learn.add_argument("--brand", required=True)
    learn.add_argument("--command", default="power")

    seed = commands.add_parser("seed", help="create the bundled example profiles")
    seed.add_argument("--force", action="store_true")
    return result


def seed_profiles(store: ProfileStore, force: bool = False) -> None:
    existing = store.load_all()
    if existing and not force:
        raise ValueError("profile store is not empty; use --force to replace it")
    store.replace_all([
        Profile(
            id="living-room-tv",
            name="Living Room TV",
            brand="Acme",
            protocol="NEC",
            address=0x20,
            frequency_hz=38000,
            commands={"power": 0x12, "volume_up": 0x13, "volume_down": 0x14},
            layout=["power", "volume_up", "volume_down"],
        ),
        Profile(
            id="bedroom-stb",
            name="Bedroom Set-Top Box",
            brand="Example Media",
            protocol="Sony12",
            address=0x05,
            frequency_hz=40000,
            commands={"power": 0x15, "channel_up": 0x20, "channel_down": 0x21},
            layout=["power", "channel_up", "channel_down"],
        ),
    ])


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=os.getenv("IRSIMULATOR_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)sZ %(levelname)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    args = parser().parse_args(argv)
    store = ProfileStore(args.profiles)
    try:
        if args.action == "serve":
            if not 1 <= args.port <= 65535:
                raise ValueError("port must be between 1 and 65535")
            serve(
                Simulation(args.profiles).controller,
                args.host,
                args.port,
                args.api_token,
                args.max_request_bytes,
            )
        elif args.action == "seed":
            seed_profiles(store, args.force)
            print(f"Seeded profiles at {args.profiles}")
        elif args.action == "list":
            print(json.dumps(
                [profile.to_dict() for profile in store.load_all().values()],
                indent=2, sort_keys=True,
            ))
        elif args.action == "send":
            simulation = Simulation(args.profiles)
            event = simulation.controller.transmit(args.profile, args.command)
            print(json.dumps({
                "delivered": event.delivered,
                "appliance_id": event.appliance_id,
                "pulse_count": len(event.pulses),
            }, sort_keys=True))
        elif args.action == "learn":
            fixture = json.loads(args.fixture.read_text(encoding="utf-8"))
            profile = Simulation(args.profiles, seed=False).controller.learn(
                args.profile_id, args.name, args.brand, args.command,
                fixture["pulses"], fixture.get("frequency_hz", 38000),
            )
            print(json.dumps(profile.to_dict(), indent=2, sort_keys=True))
    except (KeyError, ValueError, OSError, json.JSONDecodeError) as exc:
        parser().error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

