"""The turn in Denwright's line (lodestar.ai_turn): waited for, held, given back, given up, and not needed."""
import os
import socket
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lodestar.ai_turn import VARIABLE, AiTurn  # noqa: E402


class TurnTests(unittest.TestCase):
    def setUp(self):
        self.denwright = socket.create_server(("127.0.0.1", 0))
        self.denwright.settimeout(10)
        self.addCleanup(self.denwright.close)
        env = mock.patch.dict(os.environ, {VARIABLE: f"127.0.0.1:{self.denwright.getsockname()[1]}"})
        env.start()
        self.addCleanup(env.stop)

    def hold(self, **how):
        """A thread that takes a turn and holds it until `done` is set."""
        began, done = threading.Event(), threading.Event()

        def work():
            with AiTurn(**how):
                began.set()
                done.wait(10)
        t = threading.Thread(target=work, daemon=True)
        t.start()
        self.addCleanup(t.join, 10)
        self.addCleanup(done.set)
        place, _ = self.denwright.accept()
        place.settimeout(10)
        self.addCleanup(place.close)
        self.assertEqual(place.recv(5), b"turn\n")
        return began, done, place

    def test_it_waits_holds_and_gives_back(self):
        said = []
        began, done, place = self.hold(say=said.append)
        self.assertFalse(began.wait(1.3))
        self.assertEqual(len(said), 1)  # told once, however long it takes
        place.sendall(b"\x01")
        self.assertTrue(began.wait(10))
        place.settimeout(0.3)
        with self.assertRaises(TimeoutError):  # still held
            place.recv(1)
        place.settimeout(10)
        done.set()
        self.assertEqual(place.recv(1), b"")

    def test_stopped_while_it_waits(self):
        stop = threading.Event()
        began, _, place = self.hold(stop=stop.is_set)
        stop.set()
        self.assertTrue(began.wait(10))
        self.assertEqual(place.recv(1), b"")  # the place is given up

    def test_denwright_closed_while_it_waits(self):
        began, _, place = self.hold()
        place.close()
        self.assertTrue(began.wait(10))

    def test_without_denwright_nothing_waits(self):
        self.denwright.close()
        for value in (os.environ[VARIABLE], "", "example.com:80", "127.0.0.1:x", "127.0.0.1:99999"):
            with self.subTest(value), mock.patch.dict(os.environ, {VARIABLE: value}), AiTurn():
                pass


if __name__ == "__main__":
    unittest.main()
