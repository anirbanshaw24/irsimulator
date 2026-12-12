from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import RLock
from typing import Any

from .protocols import DecodedFrame, encode, validate_pulses


@dataclass(frozen=True)
class Profile:
    id: str
    name: str
    brand: str
    protocol: str
    address: int
    schema_version: int = 1
    frequency_hz: int = 38000
    commands: dict[str, int] = field(default_factory=dict)
    raw_captures: dict[str, list[int]] = field(default_factory=dict)
    repeat_ms: int = 110
    layout: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not _valid_text(self.id) or not _valid_text(self.name) or not _valid_text(
            self.brand
        ):
            raise ValueError("profile id, name, and brand are required")
        if len(self.id) > 128 or len(self.name) > 256 or len(self.brand) > 256:
            raise ValueError("profile id, name, or brand is too long")
        if "/" in self.id or "\\" in self.id:
            raise ValueError("profile id cannot contain path separators")
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ValueError("unsupported profile schema_version")
        if type(self.address) is not int:
            raise ValueError("address must be an integer")
        if self.address < 0:
            raise ValueError("address cannot be negative")
        if type(self.frequency_hz) is not int:
            raise ValueError("frequency_hz must be an integer")
        if not 30_000 <= self.frequency_hz <= 60_000:
            raise ValueError("frequency_hz must be between 30000 and 60000")
        if type(self.repeat_ms) is not int:
            raise ValueError("repeat_ms must be an integer")
        if self.repeat_ms < 0:
            raise ValueError("repeat_ms cannot be negative")
        if not isinstance(self.commands, dict) or not isinstance(
            self.raw_captures, dict
        ):
            raise ValueError("commands and raw_captures must be objects")
        if not self.commands and not self.raw_captures:
            raise ValueError("profile must define at least one command or raw capture")
        for name, command in self.commands.items():
            if not _valid_command_name(name) or type(command) is not int or command < 0:
                raise ValueError("command names and values must be valid")
            encode(self.frame(command))
        for name, pulses in self.raw_captures.items():
            if not _valid_command_name(name):
                raise ValueError("raw capture names are invalid")
            validate_pulses(pulses)
        if not isinstance(self.layout, list) or any(
            not _valid_command_name(name) for name in self.layout
        ):
            raise ValueError("layout must contain command names")
        if len(set(self.layout)) != len(self.layout):
            raise ValueError("layout cannot contain duplicate command names")
        unknown_layout_names = (
            set(self.layout) - self.commands.keys() - self.raw_captures.keys()
        )
        if unknown_layout_names:
            raise ValueError("layout references undefined commands")
        overlap = self.commands.keys() & self.raw_captures.keys()
        if overlap:
            raise ValueError(
                f"command names cannot also be raw captures: {', '.join(overlap)}"
            )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Profile":
        if not isinstance(data, dict):
            raise ValueError("profile must be a JSON object")
        allowed = {item.name for item in cls.__dataclass_fields__.values()}
        unknown = set(data) - allowed
        if unknown:
            raise ValueError(f"unknown profile fields: {', '.join(sorted(unknown))}")
        return cls(**data)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def frame(self, command: int) -> DecodedFrame:
        return DecodedFrame(
            protocol=self.protocol,
            frequency_hz=self.frequency_hz,
            address=self.address,
            command=command,
        )

    def pulses(self, command_name: str) -> list[int]:
        if command_name in self.raw_captures:
            return validate_pulses(self.raw_captures[command_name])
        try:
            command = self.commands[command_name]
        except KeyError as exc:
            raise KeyError(f"unknown command: {command_name}") from exc
        return validate_pulses(encode(self.frame(command)))


class ProfileStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = RLock()

    def load_all(self) -> dict[str, Profile]:
        with self._lock:
            if not self.path.exists():
                return {}
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise ValueError(f"cannot read profile store: {exc}") from exc
            if not isinstance(data, list):
                raise ValueError("profile store must contain a JSON array")
            profiles = {}
            for item in data:
                profile = Profile.from_dict(item)
                if profile.id in profiles:
                    raise ValueError(f"duplicate profile id: {profile.id}")
                profiles[profile.id] = profile
            return profiles

    def save(self, profile: Profile) -> None:
        with self._lock:
            profiles = self.load_all()
            profiles[profile.id] = profile
            self._write(profiles)

    def delete(self, profile_id: str) -> bool:
        with self._lock:
            profiles = self.load_all()
            if profile_id not in profiles:
                return False
            del profiles[profile_id]
            self._write(profiles)
            return True

    def replace_all(self, profiles: list[Profile]) -> None:
        with self._lock:
            by_id = {}
            for profile in profiles:
                if profile.id in by_id:
                    raise ValueError(f"duplicate profile id: {profile.id}")
                by_id[profile.id] = profile
            self._write(by_id)

    def _write(self, profiles: dict[str, Profile]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        payload = json.dumps(
            [profile.to_dict() for profile in profiles.values()],
            indent=2,
            sort_keys=True,
        )
        file_descriptor = os.open(
            temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600
        )
        try:
            with os.fdopen(file_descriptor, "w", encoding="utf-8") as handle:
                handle.write(payload + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
            directory_descriptor = os.open(
                self.path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
            )
            try:
                os.fsync(directory_descriptor)
            finally:
                os.close(directory_descriptor)
        finally:
            temporary.unlink(missing_ok=True)


def _valid_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_command_name(value: object) -> bool:
    return _valid_text(value) and len(str(value)) <= 128

