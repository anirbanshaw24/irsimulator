import tempfile
import threading
import unittest
from pathlib import Path

from irsimulator.cli import seed_profiles
from irsimulator.protocols import encode_nec
from irsimulator.profiles import Profile, ProfileStore
from irsimulator.simulator import Fault, Simulation, SimulationError


class SimulatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.path = Path(self.temporary.name) / "profiles.json"
        seed_profiles(ProfileStore(self.path))
        self.simulation = Simulation(self.path)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_send_reaches_compatible_virtual_appliance(self) -> None:
        event = self.simulation.controller.transmit("living-room-tv", "power")
        self.assertTrue(event.delivered)
        self.assertEqual(event.appliance_id, "living-room-tv")
        self.assertEqual(
            self.simulation.controller.appliances["living-room-tv"].state, "on"
        )

    def test_drop_fault_is_one_shot(self) -> None:
        self.simulation.controller.inject(Fault.DROP_NEXT)
        self.assertFalse(
            self.simulation.controller.transmit("living-room-tv", "power").delivered
        )
        self.assertTrue(
            self.simulation.controller.transmit("living-room-tv", "power").delivered
        )

    def test_power_loss_counts_reboot_and_requires_retry(self) -> None:
        self.simulation.controller.inject(Fault.POWER_LOSS)
        with self.assertRaises(SimulationError):
            self.simulation.controller.transmit("living-room-tv", "power")
        self.assertEqual(self.simulation.controller.boots, 2)
        self.assertTrue(
            self.simulation.controller.transmit("living-room-tv", "power").delivered
        )

    def test_offline_fault_is_persistent_until_cleared(self) -> None:
        self.simulation.controller.inject("offline")
        with self.assertRaises(SimulationError):
            self.simulation.controller.transmit("living-room-tv", "power")
        self.simulation.controller.clear_faults()
        self.assertTrue(
            self.simulation.controller.transmit("living-room-tv", "power").delivered
        )

    def test_learning_creates_persistent_profile(self) -> None:
        profile = self.simulation.controller.learn(
            "learned-remote", "Learned Remote", "Generic", "power",
            encode_nec(0x11, 0x22),
        )
        self.assertEqual(profile.protocol, "NEC")
        self.assertIn("learned-remote", ProfileStore(self.path).load_all())

    def test_unknown_capture_is_preserved_as_raw(self) -> None:
        raw_pulses = [1000, -300, 800, -300, 1200]
        profile = self.simulation.controller.learn(
            "raw-remote", "Raw Remote", "Generic", "power", raw_pulses, 36000
        )
        self.assertEqual(profile.protocol, "Raw")
        self.assertEqual(profile.raw_captures["power"], raw_pulses)
        self.assertTrue(
            self.simulation.controller.transmit("raw-remote", "power").delivered
        )

    def test_profile_store_round_trips(self) -> None:
        store = ProfileStore(self.path)
        store.save(Profile(
            id="test", name="Test", brand="Acme", protocol="NEC",
            address=1, commands={"power": 2},
        ))
        self.assertIn("test", store.load_all())

    def test_concurrent_profile_writes_preserve_all_updates(self) -> None:
        store = ProfileStore(self.path)
        errors = []

        def save(index: int) -> None:
            try:
                store.save(Profile(
                    id=f"concurrent-{index}",
                    name=f"Concurrent {index}",
                    brand="Acme",
                    protocol="NEC",
                    address=index,
                    commands={"power": index},
                ))
            except Exception as exc:  # Test captures failures from worker threads.
                errors.append(exc)

        threads = [threading.Thread(target=save, args=(index,))
                   for index in range(20)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertTrue(
            all(f"concurrent-{index}" in store.load_all() for index in range(20))
        )

    def test_store_rejects_malformed_profile_types(self) -> None:
        store = ProfileStore(self.path)
        with self.assertRaises(ValueError):
            Profile(
                id="bad", name="Bad", brand="Acme", protocol="NEC",
                address="1", commands={"power": 1},
            )
        with self.assertRaises(ValueError):
            store.replace_all([Profile(
                id="../unsafe", name="Unsafe", brand="Acme", protocol="NEC",
                address=1, commands={"power": 1},
            )])

    def test_corrupt_fault_is_recorded_as_undelivered(self) -> None:
        self.simulation.controller.inject(Fault.CORRUPT_NEXT)
        event = self.simulation.controller.transmit("living-room-tv", "power")
        self.assertFalse(event.delivered)
        self.assertIsNone(event.appliance_id)


if __name__ == "__main__":
    unittest.main()

