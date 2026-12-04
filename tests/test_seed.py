"""First-run sample seeding (`python3 -m wanderlost --sample [--serve]`).

The contract: the sample trip is seeded only into a trips folder that holds
no trips at all, under its canonical slug, exactly once. Restarting, with or
without the flag, against a data dir that already has trips writes nothing.
Assertions look at the folders on disk, not just return values. Only
fictional data is used."""

import contextlib
import hashlib
import io
import os
import shutil
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("WANDERLOST_QUIET", "1")

from wanderlost import server  # noqa: E402
from wanderlost.sample import SAMPLE_NAME, seed_sample  # noqa: E402
from wanderlost.server import Config, make_server  # noqa: E402
from wanderlost.store import Store, slugify  # noqa: E402

CANONICAL = slugify(SAMPLE_NAME)


def snapshot(root):
    """Every path under root with its kind, size and content hash."""
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for d in dirnames:
            out[os.path.relpath(os.path.join(dirpath, d), root)] = "dir"
        for f in filenames:
            p = os.path.join(dirpath, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = hashlib.sha256(fh.read()).hexdigest()
    return out


class _FakeHttpd:
    """Stands in for the HTTP server so `--sample --serve` returns at once."""
    server_address = ("127.0.0.1", 0)

    def __init__(self, config):
        self.app = server.App(config)

    def serve_forever(self):
        pass

    def server_close(self):
        pass


class SeedTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="wanderlost-seed-")
        self.trips = os.path.join(self.dir, "trips")
        self.env = {"DATA_DIR": self.dir, "PORT": "0", "HOST": "127.0.0.1",
                    "WANDERLOST_SCHEDULER": "off", "WANDERLOST_QUIET": "1"}

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def main(self, *argv):
        """Run the real entry point (as `python3 -m wanderlost ...`)."""
        out = io.StringIO()
        with mock.patch.dict(os.environ, self.env), contextlib.redirect_stdout(out), \
                mock.patch.object(server, "make_server", _FakeHttpd):
            rc = server.main(list(argv))
        self.assertEqual(rc, 0, out.getvalue())
        return out.getvalue()

    def start_stop(self):
        """A real server start and stop, without any flag."""
        httpd = make_server(Config(self.env))
        httpd.server_close()

    def trip_folders(self):
        if not os.path.isdir(self.trips):
            return []
        return sorted(os.listdir(self.trips))

    # -- fresh data dir ---------------------------------------------------

    def test_fresh_dir_with_flag_gets_exactly_one_sample(self):
        msg = self.main("--sample")
        self.assertIn("Created sample trip", msg)
        self.assertEqual(self.trip_folders(), [CANONICAL])
        trips = Store(self.dir).list_trips()
        self.assertEqual([t["name"] for t in trips], [SAMPLE_NAME])

    def test_fresh_dir_without_flag_gets_none(self):
        self.start_stop()
        self.main()  # plain start, no --sample
        self.assertEqual(self.trip_folders(), [])

    # -- repeated starts --------------------------------------------------

    def test_repeated_seeding_creates_no_copies(self):
        self.main("--sample")
        first = snapshot(self.dir)
        for _ in range(3):
            msg = self.main("--sample")
            self.assertIn("already has trips", msg)
            self.main("--sample", "--serve")
        self.assertEqual(self.trip_folders(), [CANONICAL])
        self.assertFalse(any(f.startswith(CANONICAL + "-") for f in self.trip_folders()))
        self.assertEqual(snapshot(self.dir), first, "a repeat start changed the data dir")

    def test_restarts_with_and_without_flag_change_nothing(self):
        self.main("--sample", "--serve")
        before = snapshot(self.dir)
        for argv in ((), ("--sample",), ("--sample", "--serve"), ()):
            self.main(*argv)
            self.start_stop()
        self.assertEqual(snapshot(self.dir), before)

    def test_existing_real_trip_blocks_seeding(self):
        Store(self.dir).create_trip({"name": "Fictional weekend in Port Ember"})
        before = snapshot(self.dir)
        for _ in range(2):
            self.assertIn("already has trips", self.main("--sample"))
            self.main("--sample", "--serve")
            self.start_stop()
        self.assertEqual(self.trip_folders(), ["fictional-weekend-in-port-ember"])
        self.assertEqual(snapshot(self.dir), before)

    def test_sample_deleted_then_other_trip_remains_no_reseed(self):
        # Deleting the sample while a real trip exists must not bring it back.
        store = Store(self.dir)
        self.main("--sample")
        store.create_trip({"name": "Fictional trip to Lake Verrow"})
        store.delete_trip(CANONICAL)
        self.main("--sample")
        self.assertEqual(self.trip_folders(), ["fictional-trip-to-lake-verrow"])

    def test_unreadable_trip_folder_still_counts(self):
        # A trip whose trip.json is broken (or missing) is still a trip:
        # seeding must not step around it.
        os.makedirs(os.path.join(self.trips, "broken-trip"))
        with open(os.path.join(self.trips, "broken-trip", "trip.json"), "w") as f:
            f.write("{not json")
        self.assertIsNone(seed_sample(Store(self.dir)))
        self.assertEqual(self.trip_folders(), ["broken-trip"])

    def test_hidden_entries_do_not_count_as_trips(self):
        os.makedirs(self.trips)
        open(os.path.join(self.trips, ".DS_Store"), "w").close()
        trip = seed_sample(Store(self.dir))
        self.assertEqual(trip["slug"], CANONICAL)
        self.assertEqual(self.trip_folders(), [".DS_Store", CANONICAL])

    def test_settings_and_scheduler_state_untouched_by_start(self):
        # Startup writes neither settings.json nor scheduler state: defaults
        # are computed on read, and the scheduler records only after a job runs.
        self.main("--sample")
        for _ in range(3):
            self.start_stop()
            self.main("--sample")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "settings.json")))
        Store(self.dir).update_settings({"theme": {"accent": "#336699"}})
        before = snapshot(self.dir)
        for _ in range(3):
            self.start_stop()
            self.main("--sample", "--serve")
        self.assertEqual(snapshot(self.dir), before)


if __name__ == "__main__":
    unittest.main()
