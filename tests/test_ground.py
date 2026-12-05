"""Preverian ground unit (iop_ground): id rename, Guair record drop, sorted index, restore, A/B hashes."""
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import iop_ground as G

OLD, NEW = G.OLD, G.NEW
ORIGINAL_EXE = Path('game-assets/v0.019/iop.exe')


def res(records, sort=False):
    """[(key, body)] → .res 바이트 (레코드는 key 로 시작)."""
    items = sorted(records) if sort else list(records)
    head = 4 + 8 * len(items)
    out, body, pos = bytearray(struct.pack("<I", len(items))), bytearray(), head
    for key, extra in items:
        out += struct.pack("<II", key, pos)
        rec = struct.pack("<I", key) + extra
        body += rec
        pos += len(rec)
    return bytes(out + body)


def read(data):
    n = struct.unpack_from("<I", data, 0)[0]
    idx = [struct.unpack_from("<II", data, 4 + 8 * i) for i in range(n)]
    for key, off in idx:
        assert struct.unpack_from("<I", data, off)[0] == key, (hex(key), off)
    return [k for k, _ in idx]


class GroundTest(unittest.TestCase):
    def setUp(self):
        self.game = Path(tempfile.mkdtemp())
        (self.game / "data").mkdir()
        (self.game / "script").mkdir()
        self.files = {
            "data/Gubattle.res": res([(0x05000001, b"\x01" * 20), (OLD, b"pre" + struct.pack("<I", OLD)),
                                      (0x13400013, b"\x02" * 9)]),
            "data/Guair.res": res([(0x13000001, struct.pack("<I", 0x12000001)), (OLD, struct.pack("<I", 0x12000011)),
                                   (0x13400014, struct.pack("<I", 0x12000014))]),
            "data/Actor.res": res([(0x05000001, b"a"), (0x0A400011, b"b"), (OLD, b"c"), (0x13400012, b"d")], sort=True),
            "data/Gweapon.res": res([(0x07000001, b"w" * 30)]),
            "script/At11a.SCR": b"\x69\x00\x00\x00" + struct.pack("<I", OLD) + b"\x00\xf2\x0d\x00",
            "script/At11a.dll": b"MZ" + b"\0" * 100 + struct.pack("<I", OLD) + struct.pack("<I", 0x05400015),
            "iop.exe": b"MZ" + (b"\x3d" + struct.pack("<I", OLD) + b"\x74\x10") * 3 + b"\0" * 64,
        }
        for rel, data in self.files.items():
            (self.game / rel).write_bytes(data)

    def tearDown(self):
        shutil.rmtree(self.game, ignore_errors=True)

    def test_apply_and_restore(self):
        self.assertEqual(G.apply(self.game), 6)
        get = lambda rel: (self.game / rel).read_bytes()  # noqa: E731
        for rel in self.files:
            self.assertNotIn(G.OLD_B, get(rel), rel)
        self.assertEqual(get("data/Gweapon.res"), self.files["data/Gweapon.res"])
        self.assertEqual(get("iop.exe").count(G.NEW_B), 3)
        self.assertEqual(read(get("data/Gubattle.res")), [0x05000001, NEW, 0x13400013])
        self.assertEqual(len(get("data/Gubattle.res")), len(self.files["data/Gubattle.res"]))
        self.assertIn(b"pre" + G.NEW_B, get("data/Gubattle.res"))
        self.assertEqual(read(get("data/Guair.res")), [0x13000001, 0x13400014])
        self.assertEqual(read(get("data/Actor.res")), sorted([0x05000001, 0x0A400011, NEW, 0x13400012]))
        self.assertIn("applied, 6", G.status(self.game))
        self.assertEqual(G.apply(self.game), 0)
        self.assertEqual(G.restore(self.game), 6)
        for rel, data in self.files.items():
            self.assertEqual(get(rel), data, rel)
        self.assertEqual(G.restore(self.game), 0)
        self.assertIn("original files", G.status(self.game))

    def test_restore_leaves_files_changed_by_others(self):
        G.apply(self.game)
        (self.game / "iop.exe").write_bytes(b"MZ new exe from the original launcher")
        self.assertEqual(G.restore(self.game), 5)
        self.assertEqual((self.game / "iop.exe").read_bytes(), b"MZ new exe from the original launcher")
        self.assertIn("original files", G.status(self.game))

    def test_playback_exe(self):
        (self.game / "iop_replay.exe").write_bytes(self.files["iop.exe"])
        G.apply(self.game, self.game / "iop_replay.exe")
        self.assertNotIn(G.OLD_B, (self.game / "iop_replay.exe").read_bytes())
        self.assertIn(G.OLD_B, (self.game / "iop.exe").read_bytes())
        G.restore(self.game)
        self.assertEqual((self.game / "iop_replay.exe").read_bytes(), self.files["iop.exe"])

    def test_legacy_rts_arena_state_is_restored(self):
        """Files patched by the RTS-Arena launcher (v1.0.19, .arena-ground) come back too."""
        G.apply(self.game)
        os.rename(self.game / G.STATE_DIR, self.game / ".arena-ground")
        self.assertTrue((self.game / ".arena-ground" / "state.json").is_file())
        self.assertEqual(G.restore(self.game), 6)
        for rel, data in self.files.items():
            self.assertEqual((self.game / rel).read_bytes(), data, rel)

    def test_original_bytes_while_running(self):
        G.apply(self.game)
        for rel, data in self.files.items():
            path = self.game / rel
            self.assertEqual(G.original_bytes(self.game, path, path.read_bytes()), data, rel)
        other = b"MZ changed by someone else"
        self.assertEqual(G.original_bytes(self.game, self.game / "iop.exe", other), other)

    def test_enabled(self):
        self.assertTrue(G.enabled({}))
        self.assertTrue(G.enabled(None))
        self.assertFalse(G.enabled({"preverian_ground": False}))


class RealExeTest(unittest.TestCase):
    def test_original_exe_sites(self):
        data = ORIGINAL_EXE.read_bytes()
        self.assertEqual(data.count(G.OLD_B), 45)
        self.assertEqual(data.count(G.NEW_B), 0)          # the new id is free
        out = G.patched("iop.exe", data)
        self.assertEqual(len(out), len(data))
        self.assertEqual(out.count(G.NEW_B), 45)

    def test_manifest_hashes_original_files(self):
        """A/B compare must not change while one side's game runs with the patch applied."""
        from iop_sync import manifest
        game = Path(tempfile.mkdtemp())
        try:
            (game / "data").mkdir()
            raw = bytearray(12 + 0x30)
            struct.pack_into("<IHHI", raw, 0, 1, 7, 0x700, 12)
            (game / "data/Gweapon.res").write_bytes(raw)
            (game / "data/Gubattle.res").write_bytes(res([(0x05000001, b"x"), (OLD, b"y")]))
            shutil.copy(ORIGINAL_EXE, game / "iop.exe")
            with patch.object(G, "configured", lambda: True):
                before = manifest(game)
                self.assertEqual(G.apply(game), 2)
                self.assertEqual(manifest(game), before)
            self.assertEqual(before["files"]["feature/preverian_ground"], G.FEATURE_VERSION)
            with patch.object(G, "configured", lambda: False):
                self.assertEqual(manifest(game)["files"]["feature/preverian_ground"], "off")
        finally:
            G.restore(game)
            shutil.rmtree(game, ignore_errors=True)


class ExitHookTest(unittest.TestCase):
    def test_on_exit_runs_after_the_game(self):
        import iop_diagnostics
        calls = []
        with patch.object(iop_diagnostics, "snapshot", lambda *a, **k: None), \
             patch.object(iop_diagnostics, "background_snapshot", lambda *a, **k: None):
            exe = Path(tempfile.mkdtemp()) / "game.py"
            exe.write_text("import time; time.sleep(0.2)")
            real = subprocess.Popen
            with patch.object(iop_diagnostics.subprocess, "Popen",
                              lambda args, **kw: real([sys.executable, args[0]], **kw)):
                process = iop_diagnostics.launch(exe, str(exe.parent), on_exit=lambda: calls.append(process.poll()))
                for _ in range(100):
                    if calls:
                        break
                    time.sleep(0.05)
        self.assertEqual(calls, [0])


if __name__ == "__main__":
    unittest.main()
