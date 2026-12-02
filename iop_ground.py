"""Atros worker 'Preverian' as a ground unit (multi, skirmish and campaign).

The game decides a unit's kind from the top byte of its type id (0x05 infantry,
0x0B armor, 0x13 air; next byte = race, 0x40 Atros). Preverian is 0x13400011
(Atros air 0x11). Renaming it to 0x05400011 (Atros infantry 0x11, unused in
the original data) drops it out of the air test (kind byte == 0x13): ground
weapons hit it, air-only weapons cannot, terrain blocks it.

The id lives in:
  - iop.exe        45 sites (worker tests 25, tables 20) + 1 in the replay section
  - data/*.res     Gobject Gubattle Gucombat Gumobile Gvisual Actor Product Info
                   Button Kbutton (index and records). The Guair.res record
                   (air-only values) is dropped; the sorted Actor.res index is re-sorted.
  - script/*.dll / *.SCR  Atros campaign placement and AI tables

Every other launch step (hill vision, hotkeys, render fix, replay recorder,
private exe) checks and patches the ORIGINAL bytes, so this runs last: right
before the game process starts (apply), and is undone before the next
preparation, after the game exits and at launcher start (restore). Original
files are kept in the game folder under .preverian-ground; a file is restored
only if it is still exactly what we wrote. A/B compare hashes the original
bytes (original_bytes) and carries feature/preverian_ground, so both sides
must use the same rule. Config: preverian_ground (default on).
Ported from RTS-Arena launcher arena_games/iop_ground.py (v1.0.19).
"""
import hashlib
import json
import os
import struct
from pathlib import Path

OLD = 0x13400011
NEW = 0x05400011
OLD_B = struct.pack("<I", OLD)
NEW_B = struct.pack("<I", NEW)
STATE_DIR = ".preverian-ground"
LEGACY_STATE_DIRS = (".arena-ground",)  # RTS-Arena launcher v1.0.19
FEATURE_VERSION = "1"  # compared between A and B launchers
STATE = "state.json"
VERSION = 1


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write(path: Path, data: bytes):
    tmp = path.with_name(path.name + ".ground-tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


# .res container: [u32 n][n x (u32 key, u32 offset)][records...]
def _parse_res(data: bytes):
    if len(data) < 4:
        return None
    n = struct.unpack_from("<I", data, 0)[0]
    if not 0 < n < 100000 or 4 + n * 8 > len(data):
        return None
    index = [list(struct.unpack_from("<II", data, 4 + i * 8)) for i in range(n)]
    if any(not 4 + n * 8 <= off <= len(data) for _, off in index):
        return None
    return index


def patch_res(name: str, data: bytes) -> bytes:
    """One .res: rename the id, drop the Guair Preverian record, re-sort a sorted index."""
    index = _parse_res(data)
    if index is None:
        return data.replace(OLD_B, NEW_B)
    n = len(index)
    was_sorted = [k for k, _ in index] == sorted(k for k, _ in index)
    offsets = sorted({off for _, off in index}) + [len(data)]
    span = {off: (off, offsets[offsets.index(off) + 1]) for off in offsets[:-1]}
    head_end = 4 + n * 8
    gap = data[head_end:offsets[0]] if offsets[0] > head_end else b""
    drop = name.lower() == "guair.res"
    keep = [(k, off) for k, off in index if not (drop and k == OLD)]
    # Records are rebuilt in their original file order (only the dropped one is missing).
    used = sorted({off for _, off in keep})
    new_head = 4 + len(keep) * 8
    moved, body, pos = {}, bytearray(), new_head + len(gap)
    for off in used:
        a, b = span[off]
        moved[off] = pos
        body += data[a:b]
        pos += b - a
    entries = [(NEW if k == OLD else k, moved[off]) for k, off in keep]
    if was_sorted:
        entries.sort(key=lambda e: e[0])
    out = bytearray(struct.pack("<I", len(entries)))
    for k, off in entries:
        out += struct.pack("<II", k, off)
    out += gap + body
    return bytes(out).replace(OLD_B, NEW_B)  # ids inside records too


def patched(name: str, data: bytes) -> bytes:
    if name.lower().endswith(".res"):
        return patch_res(name, data)
    return data.replace(OLD_B, NEW_B)


def targets(game_dir, exe=None) -> list[Path]:
    game = Path(game_dir)
    out = []
    for folder, pattern in (("data", "*.res"), ("data", "*.RES"), ("script", "*.dll"), ("script", "*.DLL"),
                            ("script", "*.SCR"), ("script", "*.scr")):
        out += [p for p in (game / folder).glob(pattern) if p.is_file()]
    exe = Path(exe) if exe else game / "iop.exe"
    if not exe.is_absolute():
        exe = game / exe
    out.append(exe)
    seen, unique = set(), []
    for p in out:
        key = str(p).lower()
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


def _state_path(game_dir, state_dir=STATE_DIR) -> Path:
    return Path(game_dir) / state_dir / STATE


def _load_state(game_dir, state_dir=STATE_DIR) -> dict:
    try:
        state = json.loads(_state_path(game_dir, state_dir).read_text(encoding="utf-8"))
        return state if isinstance(state, dict) and isinstance(state.get("files"), dict) else {"files": {}}
    except (OSError, ValueError):
        return {"files": {}}


def _save_state(game_dir, state, state_dir=STATE_DIR):
    path = _state_path(game_dir, state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    state["version"] = VERSION
    _write(path, json.dumps(state, ensure_ascii=False, indent=1).encode("utf-8"))


def _restore_dir(game: Path, state_dir: str) -> int:
    state = _load_state(game, state_dir)
    if not state["files"]:
        return 0
    done = 0
    for rel, info in list(state["files"].items()):
        path = game / rel
        backup = game / state_dir / info["backup"]
        try:
            current = path.read_bytes()
        except OSError:
            state["files"].pop(rel)
            continue
        if _sha(current) == info["patched"]:
            try:
                original = backup.read_bytes()
            except OSError:
                original = None
            if original is not None and _sha(original) == info["original"]:
                try:
                    _write(path, original)
                except OSError:
                    continue                       # in use (game still running): next time
                done += 1
        state["files"].pop(rel)
        backup.unlink(missing_ok=True)
    _save_state(game, state, state_dir)
    return done


def restore(game_dir) -> int:
    """Put the original files back, only where the current file is exactly what apply wrote. Returns the count."""
    game = Path(game_dir)
    done = 0
    for state_dir in (STATE_DIR,) + LEGACY_STATE_DIRS:
        if (game / state_dir).is_dir():
            done += _restore_dir(game, state_dir)
    return done


def original_bytes(game_dir, path, data: bytes) -> bytes:
    """Bytes of path as they were before apply (for A/B hashes while a game is running)."""
    game = Path(game_dir)
    try:
        rel = os.path.relpath(path, game)
    except ValueError:
        return data
    for state_dir in (STATE_DIR,) + LEGACY_STATE_DIRS:
        info = next((v for k, v in _load_state(game, state_dir)["files"].items()
                     if os.path.normcase(k) == os.path.normcase(rel)), None)
        if info and _sha(data) == info["patched"]:
            try:
                original = (game / state_dir / info["backup"]).read_bytes()
            except OSError:
                return data
            if _sha(original) == info["original"]:
                return original
    return data


def apply(game_dir, exe=None) -> int:
    """Right before the game starts: Preverian becomes a ground unit. Returns the count (already patched files are left)."""
    game = Path(game_dir)
    state = _load_state(game)
    done = 0
    for path in targets(game, exe):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if OLD_B not in data:
            continue
        new = patched(path.name, data)
        rel = os.path.relpath(path, game)
        if rel.startswith(".."):
            continue
        backup_name = rel.replace("\\", "_").replace("/", "_") + ".orig"
        backup = game / STATE_DIR / backup_name
        backup.parent.mkdir(parents=True, exist_ok=True)
        _write(backup, data)
        _write(path, new)
        state["files"][rel] = {"backup": backup_name, "original": _sha(data), "patched": _sha(new)}
        _save_state(game, state)
        done += 1
    return done


def enabled(cfg) -> bool:
    return bool((cfg or {}).get("preverian_ground", True))


def configured() -> bool:
    """The saved launcher setting (for code that has no cfg at hand, e.g. the A/B manifest)."""
    try:
        import iop_config
        return enabled(iop_config.read(iop_config.config_path()))
    except Exception:
        return True


def status(game_dir) -> str:
    files = _load_state(game_dir)["files"]
    return f"Preverian ground: {'applied, ' + str(len(files)) + ' files' if files else 'original files'}"
