from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from threading import RLock
from time import monotonic_ns
from typing import Iterable

from .profiles import Profile, ProfileStore
from .protocols import DecodedFrame, decode, validate_pulses


class Fault(str, Enum):
    OFFLINE = "offline"
    DROP_NEXT = "drop_next"
    CORRUPT_NEXT = "corrupt_next"
    POWER_LOSS = "power_loss"


class SimulationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Transmission:
    profile_id: str
    command_name: str
    frequency_hz: int
    pulses: tuple[int, ...]
    delivered: bool
    appliance_id: str | None
    timestamp_ns: int


@dataclass
class VirtualAppliance:
    id: str
    brand: str
    accepted: dict[str, int | str]
    state: str = "off"
    received: int = 0

    def receive(self, frame: DecodedFrame) -> bool:
        if frame.fingerprint() not in self.accepted:
            return False
        return self._apply(self.accepted[frame.fingerprint()])

    def receive_raw(self, frequency_hz: int, pulses: Iterable[int]) -> bool:
        fingerprint = raw_fingerprint(frequency_hz, pulses)
        if fingerprint not in self.accepted:
            return False
        return self._apply(self.accepted[fingerprint])

    def _apply(self, action: int | str) -> bool:
        self.received += 1
        if action == -1:
            self.state = "off" if self.state == "on" else "on"
        else:
            self.state = str(action)
        return True


class VirtualController:
    def __init__(
        self,
        profile_store: ProfileStore,
        appliances: Iterable[VirtualAppliance] = (),
        history_limit: int = 1000,
    ):
        self.profile_store = profile_store
        self.appliances = {appliance.id: appliance for appliance in appliances}
        self.history: deque[Transmission] = deque(maxlen=history_limit)
        self.faults: set[Fault] = set()
        self.boots = 1
        self._lock = RLock()

    @property
    def profiles(self) -> dict[str, Profile]:
        return self.profile_store.load_all()

    def transmit(
        self, profile_id: str, command_name: str, appliance_id: str | None = None
    ) -> Transmission:
        with self._lock:
            return self._transmit(profile_id, command_name, appliance_id)

    def _transmit(
        self, profile_id: str, command_name: str, appliance_id: str | None = None
    ) -> Transmission:
        if Fault.OFFLINE in self.faults:
            raise SimulationError("controller is offline")
        if Fault.POWER_LOSS in self.faults:
            self.boots += 1
            self.faults.remove(Fault.POWER_LOSS)
            raise SimulationError("controller rebooted; retry command")
        profile = self.profiles.get(profile_id)
        if profile is None:
            raise KeyError(f"unknown profile: {profile_id}")
        pulses = profile.pulses(command_name)

        if Fault.DROP_NEXT in self.faults:
            self.faults.remove(Fault.DROP_NEXT)
            return self._record(profile_id, command_name, profile.frequency_hz, pulses,
                                False, None)
        if Fault.CORRUPT_NEXT in self.faults:
            self.faults.remove(Fault.CORRUPT_NEXT)
            pulses = list(pulses)
            pulses[len(pulses) // 2] += 17_000

        targets = ([self.appliances[appliance_id]]
                   if appliance_id else list(self.appliances.values()))
        delivered = False
        delivered_to = None
        if profile.protocol.lower() == "raw":
            receivers = ((target, target.receive_raw) for target in targets)
            frame = (profile.frequency_hz, pulses)
        else:
            try:
                decoded = decode(pulses, profile.frequency_hz)
            except ValueError:
                return self._record(
                    profile_id, command_name, profile.frequency_hz, pulses,
                    False, None,
                )
            receivers = ((target, target.receive) for target in targets)
            frame = (decoded,)
        for target, receiver in receivers:
            if receiver(*frame):
                delivered = True
                delivered_to = target.id
                break
        return self._record(profile_id, command_name, profile.frequency_hz, pulses,
                            delivered, delivered_to)

    def learn(
        self,
        profile_id: str,
        name: str,
        brand: str,
        command_name: str,
        pulses: Iterable[int],
        frequency_hz: int = 38000,
    ) -> Profile:
        values = validate_pulses(pulses)
        try:
            frame = decode(values, frequency_hz)
        except ValueError:
            profile = Profile(
                id=profile_id,
                name=name,
                brand=brand,
                protocol="Raw",
                address=0,
                frequency_hz=frequency_hz,
                raw_captures={command_name: values},
                layout=[command_name],
            )
            self.profile_store.save(profile)
            self.register_profile(profile)
            return profile
        profile = Profile(
            id=profile_id,
            name=name,
            brand=brand,
            protocol=frame.protocol,
            address=frame.address,
            frequency_hz=frame.frequency_hz,
            commands={command_name: frame.command},
            layout=[command_name],
        )
        self.profile_store.save(profile)
        self.register_profile(profile)
        return profile

    def inject(self, fault: Fault | str) -> None:
        with self._lock:
            self.faults.add(Fault(fault))

    def clear_faults(self) -> None:
        with self._lock:
            self.faults.clear()

    def metrics(self) -> dict[str, int]:
        with self._lock:
            counts = Counter(item.delivered for item in self.history)
            return {
                "transmissions": len(self.history),
                "delivered": counts[True],
                "dropped": counts[False],
                "boots": self.boots,
            }

    def fault_snapshot(self) -> list[str]:
        with self._lock:
            return sorted(fault.value for fault in self.faults)

    def appliance_snapshot(self) -> dict[str, dict[str, int | str]]:
        with self._lock:
            return {
                appliance.id: {
                    "brand": appliance.brand,
                    "state": appliance.state,
                    "received": appliance.received,
                }
                for appliance in self.appliances.values()
            }

    def register_profile(self, profile: Profile) -> None:
        accepted: dict[str, int | str] = {}
        for command, value in profile.commands.items():
            accepted[profile.frame(value).fingerprint()] = (
                -1 if command.lower() in {"power", "toggle_power"} else command
            )
        for command, pulses in profile.raw_captures.items():
            accepted[raw_fingerprint(profile.frequency_hz, pulses)] = (
                -1 if command.lower() in {"power", "toggle_power"} else command
            )
        with self._lock:
            self.appliances[profile.id] = VirtualAppliance(
                id=profile.id, brand=profile.brand, accepted=accepted
            )

    def delete_profile(self, profile_id: str) -> bool:
        with self._lock:
            if not self.profile_store.delete(profile_id):
                return False
            self.appliances.pop(profile_id, None)
            return True

    def _record(
        self, profile_id: str, command_name: str, frequency_hz: int,
        pulses: Iterable[int], delivered: bool, appliance_id: str | None,
    ) -> Transmission:
        event = Transmission(
            profile_id=profile_id,
            command_name=command_name,
            frequency_hz=frequency_hz,
            pulses=tuple(pulses),
            delivered=delivered,
            appliance_id=appliance_id,
            timestamp_ns=monotonic_ns(),
        )
        self.history.append(event)
        return event

class Simulation:
    def __init__(
        self,
        profile_path: str | Path = "data/profiles.json",
        seed: bool = True,
    ):
        store = ProfileStore(profile_path)
        self.controller = VirtualController(store)
        if seed:
            for profile in store.load_all().values():
                self.controller.register_profile(profile)


def raw_fingerprint(frequency_hz: int, pulses: Iterable[int]) -> str:
    return f"raw:{frequency_hz}:{','.join(str(pulse) for pulse in pulses)}"

