#!/usr/bin/env python3
"""End-to-end smoke test for the Dolphin-Sparking frontend protocol (Docs/SPARKING.md).

Spawns a netplay host and a joiner as separate dolphin-emu-nogui processes on localhost, drives
them only through stdin commands, and asserts on the [SPARKING] events they print. Uses a tiny
generated DOL (a single `b .` loop) as the "game" so no disc image is needed.

    python3 Tools/sparking_smoke_test.py path/to/dolphin-emu-nogui
"""

import json
import signal
import os
import queue
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time

PREFIX = "[SPARKING] "


def make_test_dol(path):
    """GameCube DOL that sets up a plausible stack (Dolphin only runs Gecko codes when the stack
    looks valid) and then spins at 0x80003108. 0x8000310C holds a marker word the aspect test's
    fake widescreen code overwrites."""
    code = struct.pack(">IIII",
                       0x3C208000,   # lis r1, 0x8000
                       0x60214000,   # ori r1, r1, 0x4000   -> r1 = 0x80004000
                       0x48000000,   # b .
                       0x600DF00D,   # marker (never executed)
                       ).ljust(0x20, b"\0")
    # Stack: [sp] -> next frame at sp+0x10, whose saved LR points back into the code.
    data = struct.pack(">IIIIII", 0x80004010, 0, 0, 0, 0, 0x80003100).ljust(0x20, b"\0")
    header = bytearray(0x100)
    struct.pack_into(">I", header, 0x00, 0x100)                  # text0 file offset
    struct.pack_into(">I", header, 0x48, 0x80003100)             # text0 load address
    struct.pack_into(">I", header, 0x90, len(code))              # text0 size
    struct.pack_into(">I", header, 0x1C, 0x100 + len(code))      # data0 file offset
    struct.pack_into(">I", header, 0x64, 0x80004000)             # data0 load address
    struct.pack_into(">I", header, 0xAC, len(data))              # data0 size
    struct.pack_into(">I", header, 0xD8, 0x80005000)             # bss address
    struct.pack_into(">I", header, 0xDC, 0)                      # bss size
    struct.pack_into(">I", header, 0xE0, 0x80003100)             # entry point
    with open(path, "wb") as f:
        f.write(header + code + data)


class Instance:
    def __init__(self, name, argv):
        self.name = name
        self.events = queue.Queue()
        self.history = []  # every event ever received, for order-independent checks
        self.log = []
        self.proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, bufsize=1)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            line = line.rstrip("\n")
            self.log.append(line)
            if line.startswith(PREFIX):
                ev = json.loads(line[len(PREFIX):])
                self.history.append(ev)
                self.events.put(ev)
        self.events.put({"event": "__eof__"})

    def send(self, cmd):
        self.proc.stdin.write(cmd + "\n")
        self.proc.stdin.flush()

    def seen(self, event, pred=lambda e: True, timeout=20):
        """Like wait_for, but also matches events that already arrived (any order)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            for e in list(self.history):
                if e["event"] == event and pred(e):
                    return e
            time.sleep(0.1)
        raise AssertionError(f"{self.name}: never saw '{event}'")

    def wait_for(self, event, pred=lambda e: True, timeout=20):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                e = self.events.get(timeout=max(0.05, deadline - time.time()))
            except queue.Empty:
                break
            if e["event"] == event and pred(e):
                return e
            if e["event"] == "__eof__":
                break
        tail = "\n    ".join(self.log[-25:])
        raise AssertionError(f"{self.name}: timed out waiting for '{event}'. Last output:\n    {tail}")


def check(label, cond):
    print(("  PASS  " if cond else "  FAIL  ") + label)
    if not cond:
        raise SystemExit(1)


def main():
    exe = os.path.abspath(sys.argv[1])
    work = tempfile.mkdtemp(prefix="sparking-test-")
    dol = os.path.join(work, "sparking_test.dol")
    make_test_dol(dol)

    def user_dir(name):
        d = os.path.join(work, name)
        if os.path.isdir(d):
            return d
        os.makedirs(os.path.join(d, "Config"))
        with open(os.path.join(d, "Config", "Dolphin.ini"), "w") as f:
            # SyncCodes = True on purpose: Sparking must force it off for per-player codes.
            f.write("[NetPlay]\nTraversalChoice = direct\nHostPort = 26262\n"
                    "SyncSaves = False\nSyncCodes = True\n"
                    # No EnableCheats here on purpose: Dolphin's default is off, and Sparking
                    # must still run the chosen codes.

                    "[Analytics]\nPermissionAsked = True\nEnabled = False\n")
        return d

    def write_gecko_ini(name, game_id):
        d = os.path.join(user_dir(name), "GameSettings")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{game_id}.ini"), "w") as f:
            f.write("[Gecko]\n"
                    "$Splitscreen Remover P1 [Sparking]\n04001000 00000001\n"
                    "$Splitscreen Remover P2 [Sparking]\n04001004 00000002\n"
                    "$Infinite Health [Sparking]\n04001008 00000003\n"
                    "$Big Head [Sparking]\n04001010 00000004\n"
                    "$Tiny Head [Sparking]\n04001014 00000005\n"
                    "[Gecko_Enabled]\n$Infinite Health\n"
                    # host-optional codes, and two that can't be on together
                    "[Sparking.LobbyCodes]\nBig Head\nTiny Head\n"
                    "[Sparking.Exclusive]\nheads = Big Head | Tiny Head\n"
                    "[Sparking.Watch]\np1_marker = u32 0x8000310C\np2_marker = u32 0x8000310C\n"
                    # health, for round counting in netplay (automatic pad buffer test)
                    "p1_health_pct = f32 0x80001100\np2_health_pct = f32 0x80001104\n")

    common = ["-p", "headless", "-v", "Null"]
    nands = {n: os.path.join(work, f"nand-{n}") for n in ("solo", "host", "joiner")}
    states = {n: os.path.join(work, f"states-{n}") for n in ("solo", "host", "joiner")}
    for d in states.values():
        os.makedirs(d)
    try:
        print("solo mode")
        solo = Instance("solo", [exe, *common, "--sparking", "-u", user_dir("solo"),
                                 "--state-dir", states["solo"],
                                 "--nand", nands["solo"], "--local-players", "2", "-e", dol])
        check("ready event, mode=solo", solo.wait_for("ready")["mode"] == "solo")
        solo.send("hello")
        check("hello handshake", solo.wait_for("hello")["protocol"] == 1)
        solo.wait_for("game_started")
        check("game_started", True)
        game_id = solo.seen("game_info")["game_id"]
        info = solo.seen("game_info")["session"]
        check(f"solo: 2 GameCube pads, no Wii Remotes {info['pads']}",
              info["pads"] == ["gc", "gc", "none", "none"] and set(info["wiimotes"]) == {"none"})
        check("solo: own save folder (NAND)", info["nand"].rstrip("/\\").endswith("nand-solo"))
        check("solo: Dolphin's built-in Discord presence off", info["dolphin_discord"] is False)
        titles = [l for l in solo.log if "Sparking! Collection" in l or l.startswith("Dolphin ")]
        check(f"window title is the collection's name {titles[-1:] }",
              bool(titles) and all(t == "DRAGON BALL Sparking! Collection PC v205" for t in titles))
        check("overlay: Dolphin's own OSD text off, pads work in background",
              info["dolphin_osd_messages"] is False and info["background_input"] is True)
        solo.send("stats 200")
        st = solo.wait_for("stats")
        check(f"stats event for the overlay HUD {st}",
              all(isinstance(st[k], (int, float)) for k in ("fps", "vps", "speed")))
        solo.send("stats 0")
        solo.send("save_state 1")
        check("save_state acknowledged", solo.wait_for("state_saved")["slot"] == 1)
        time.sleep(1)
        solo.send("save_state_file battle.sst")
        saved = solo.wait_for("state_file_saved")
        battle = os.path.join(states["solo"], "battle.sst")
        check(f"captured battle state (sha1 {saved['sha1'][:12]}...)",
              os.path.getsize(battle) > 0 and saved["name"] == "battle.sst")
        solo.send("save_state_file ../escape.sst")
        check("path traversal in state name rejected",
              solo.wait_for("error")["code"] == "bad_state_name")
        solo.send("quit")
        check("exit code 0", solo.wait_for("exit")["code"] == 0)
        solo.proc.wait(timeout=20)

        print("gecko codes")
        for n in ("solo", "host", "joiner"):
            write_gecko_ini(n, game_id)
        lister = Instance("list", [exe, "-u", user_dir("solo"), "--list-gecko", game_id])
        codes = lister.wait_for("gecko_codes")["codes"]
        check("list-gecko returns the game's 5 codes " + str([c["name"] for c in codes]),
              [c["name"] for c in codes] == ["Splitscreen Remover P1", "Splitscreen Remover P2",
                                             "Infinite Health", "Big Head", "Tiny Head"])
        check("list-gecko marks the host's lobby options and exclusive groups",
              [(c["lobby_option"], c["group"]) for c in codes] ==
              [(False, ""), (False, ""), (False, ""), (True, "heads"), (True, "heads")])
        lister.proc.wait(timeout=20)

        def solo_gecko(extra):
            inst = Instance("solo-gecko", [exe, *common, "--sparking", "-u", user_dir("solo"),
                                           "--nand", nands["solo"], *extra, "-e", dol])
            inst.send("hello")
            ga = inst.seen("gecko_active") if extra else None
            count = inst.seen("game_info")["session"]["gecko_active_count"]
            inst.send("quit")
            inst.wait_for("exit")
            inst.proc.wait(timeout=20)
            return ga, count
        _, count = solo_gecko([])
        check(f"solo default: Dolphin's ini selection used ({count} code: Infinite Health)",
              count == 1)
        ga, count = solo_gecko(["--gecko", "Splitscreen Remover P1", "--gecko", "Nope"])
        check(f"solo --gecko: exactly the chosen code, ini's choice off (active={count})",
              count == 1 and ga["codes"] == ["Splitscreen Remover P1"])
        check("solo --gecko: unknown code reported", ga["missing"] == ["Nope"])
        ga, count = solo_gecko(["--no-gecko"])
        check("solo --no-gecko: all codes off", count == 0 and ga["codes"] == [])
        ga, count = solo_gecko(["--gecko-extra", "Splitscreen Remover P1"])
        check(f"solo --gecko-extra: the defaults + the extra code ({ga['codes']})",
              count == 2 and ga["codes"] == ["Infinite Health", "Splitscreen Remover P1"])

        print("action replay codes (Training Display: offline only, by name)")
        d = os.path.join(user_dir("artest"), "GameSettings")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{game_id}.ini"), "w") as f:
            f.write("[Gecko]\n$Infinite Health [Sparking]\n04001008 00000003\n"
                    "[Gecko_Enabled]\n$Infinite Health\n"
                    "[ActionReplay]\n$Overlay Core\n04003110 12345678\n$Overlay Menu\n04003114 0BADF00D\n"
                    "$Not Asked For\n04003118 DEADBEEF\n")

        def ar_solo(extra):
            inst = Instance("solo-ar", [exe, *common, "--sparking", "-u", user_dir("artest"),
                                        "--nand", nands["solo"], *extra, "-e", dol])
            inst.send("hello")
            inst.wait_for("game_started")
            time.sleep(1)
            vals = []
            for addr in ("80003110", "80003114", "80003118"):
                inst.send("peek " + addr)
                vals.append(inst.wait_for("peek")["value"])
            ga = inst.seen("gecko_active") if extra else None
            inst.send("quit")
            inst.wait_for("exit")
            inst.proc.wait(timeout=20)
            return ga, vals
        ga, vals = ar_solo(["--action-replay", "Overlay Core", "--action-replay", "Overlay Menu",
                            "--action-replay", "Nope AR"])
        check(f"--action-replay runs exactly the named codes {vals} {ga}",
              vals == ["12345678", "0BADF00D", "00000000"] and ga["action_replay"] == ["Overlay Core", "Overlay Menu"]
              and ga["codes"] == ["Infinite Health"] and ga["missing"] == ["Nope AR"])
        _, vals = ar_solo(["--gecko", "Infinite Health"])
        check(f"without --action-replay no Action Replay code runs {vals}", vals == ["00000000"] * 3)

        print("aspect ratio (16:9 default, also 21:9; F3 / aspect command <-> 4:3, output only)")
        d = os.path.join(user_dir("aspect"), "GameSettings")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{game_id}.ini"), "w") as f:
            f.write("[Gecko]\n"
                    "$Infinite Health [Sparking]\n04001008 00000003\n"
                    "$Widescreen [Sparking]\n0400310C CAFEBABE\n"
                    "[Gecko_Enabled]\n$Infinite Health\n$Widescreen\n")

        def peek(inst, want, timeout=10):
            end = time.time() + timeout
            value = None
            while time.time() < end:
                inst.send("peek 8000310C")
                value = inst.wait_for("peek")["value"]
                if value == want:
                    break
                time.sleep(0.3)
            return value

        for extra, mode in (([], "16:9"), (["--aspect", "4:3"], "4:3"), (["--aspect", "21:9"], "21:9")):
            asp = Instance("aspect", [exe, *common, "--sparking", "-u", user_dir("aspect"),
                                      "--nand", nands["solo"], *extra, "-e", dol])
            asp.send("hello")
            check(f"boots in {mode} {extra}", asp.wait_for("aspect")["mode"] == mode)
            asp.wait_for("game_started")
            check(f"{mode}: game's widescreen code on (both codes live)",
                  asp.seen("game_info")["session"]["gecko_active_count"] == 2)
            v = peek(asp, "CAFEBABE")
            check(f"{mode}: widescreen code really patches the game ({v})", v == "CAFEBABE")
            asp.send("aspect")
            other = "4:3" if mode != "4:3" else "16:9"
            asp.wait_for("aspect", lambda e: e["mode"] == other)
            time.sleep(1)
            v = peek(asp, "CAFEBABE")
            check(f"toggle -> {other}: widescreen code still on ({v})", v == "CAFEBABE")
            if mode != "4:3":
                asp.send("aspect")
                check(f"toggle again: back to {mode}, the wide one chosen",
                      asp.wait_for("aspect")["mode"] == mode)
            asp.send("aspect 5:4")
            check("bad aspect argument rejected", asp.wait_for("error")["code"] == "bad_argument")
            asp.send("quit")
            asp.wait_for("exit")
            asp.proc.wait(timeout=20)

        print("memory watcher")
        d = os.path.join(user_dir("watch"), "GameSettings")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{game_id}.ini"), "w") as f:
            f.write("[Gecko]\n"
                    "$Health [Sparking]\n04001010 42BC0000\n"   # f32 94.0
                    "$Patch [Sparking]\n0400310C CAFEBABE\n"    # overwrites the DOL's marker
                    "$HP [Sparking]\n04001020 00007200\n04001024 00007530\n"   # 29184 of 30000
                    "[Gecko_Enabled]\n$Health\n$Patch\n$HP\n"
                    "[Sparking.Watch]\n"
                    "p1_health_pct = f32 0x80001010\n"
                    "marker = u32 0x8000310C\n"
                    "via_pointer = u32 0x80004000 > 0x4\n"       # [0x80004000]=0x80004010, +0x4
                    "mem2 = u32 0x94000000\n"                   # just past MEM2 (64 MiB) -> null
                    # ratios (BT2's health: current HP / max HP * 100)
                    "hp_pct = u32 0x80001020 / u32 0x80001024 * 100\n"
                    "ptr_ratio = u32 0x80004000 > 0x4 / u32 0x80004000 > 0x4\n"
                    "bad_div = u32 0x80001020 / u32 0x94000000 * 100\n"
                    "broken = f64 0x80000000\n"
                    "[Sparking.Trigger]\n"
                    "p1_patched = marker == 3405691582 && p1_health_pct > 50\n"
                    "never = p1_health_pct < 0\n"
                    "bad = nosuchwatch == 1\n")
        w = Instance("watch", [exe, *common, "--sparking", "-u", user_dir("watch"),
                               "--nand", nands["solo"], "--nickname", "Trunks", "-e", dol])
        w.send("hello")
        loaded = w.wait_for("watches_loaded")
        check(f"watches loaded from the game ini {loaded}",
              sorted(loaded["watches"]) == ["bad_div", "hp_pct", "marker", "mem2", "p1_health_pct",
                                            "ptr_ratio", "via_pointer"]
              and sorted(loaded["triggers"]) == ["never", "p1_patched"])
        errors = {e.get("name") for e in w.history if e["event"] == "error"}
        check(f"bad watch / trigger lines reported {errors}", {"broken", "bad"} <= errors)

        def latest(name, want, timeout=10):
            end = time.time() + timeout
            while time.time() < end:
                vals = [e["value"] for e in w.history if e["event"] == "watch" and e["name"] == name]
                if vals and vals[-1] == want:
                    return want
                time.sleep(0.2)
            return vals[-1] if vals else "missing"
        check("f32 watch reads the float (94.0)", latest("p1_health_pct", 94) == 94)
        check("u32 watch follows the change (DOL marker -> Gecko patch)",
              latest("marker", 0xCAFEBABE) == 0xCAFEBABE)
        check("pointer chain resolved (0x80004000 > 0x4 -> 0x80003100)",
              latest("via_pointer", 0x80003100) == 0x80003100)
        check("unreadable address reports null", latest("mem2", None) is None)
        check("ratio watch: 29184 / 30000 * 100 = 97.28", latest("hp_pct", 97.28) == 97.28)
        check("ratio of pointer chains (same value: 1)", latest("ptr_ratio", 1) == 1)
        check("ratio with an unreadable divisor reports null", latest("bad_div", None) is None)
        markers = [e["value"] for e in w.history if e["event"] == "watch" and e["name"] == "marker"]
        check(f"marker seen unpatched first, then patched {markers}",
              markers[:1] == [0x600DF00D] and markers[-1] == 0xCAFEBABE)
        ev = w.wait_for("game_event", lambda e: e["name"] == "p1_patched")
        time.sleep(1)
        fired = [e["name"] for e in w.history if e["event"] == "game_event"]
        check(f"trigger fires once on its rising edge, false trigger never {fired}",
              fired == ["p1_patched"])
        check(f"p1_ trigger carries the player's name (solo --nickname) {ev}",
              ev.get("port") == 1 and ev.get("player") == "Trunks"
              and ev.get("label") == "Trunks_patched")
        w.send("watch_values")
        vals = w.wait_for("watch_values")["values"]
        check(f"watch_values snapshot {vals}",
              vals["p1_health_pct"] == 94 and vals["marker"] == 0xCAFEBABE and vals["mem2"] is None)
        w.send("quit")
        w.wait_for("exit")
        w.proc.wait(timeout=20)

        print("game patches switched by a Gecko code of the same name (60 FPS (Beta))")
        with open(os.path.join(user_dir("watch"), "GameSettings", f"{game_id}.ini"), "w") as f:
            f.write("[Gecko]\n"
                    "$Linked Patch\nE0000000 80008000\n"
                    "$Other Code\nE0000000 80008000\n"
                    "[Gecko_Enabled]\n$Linked Patch\n"
                    "[OnFrame]\n"
                    "$Linked Patch\n0x80001030:dword:0x12345678\n"
                    "$Other Code\n0x80001034:dword:0x87654321\n"
                    "[Sparking.Watch]\n"
                    "linked = u32 0x80001030\n"
                    "other = u32 0x80001034\n")
        w = Instance("linked", [exe, *common, "--sparking", "-u", user_dir("watch"),
                                "--nand", nands["solo"], "-e", dol])
        w.send("hello")
        w.wait_for("watches_loaded")
        end = time.time() + 15
        while time.time() < end and not any(e["event"] == "watch" and e["name"] == "linked"
                                            and e["value"] == 0x12345678 for e in w.history):
            time.sleep(0.2)
        vals = {e["name"]: e["value"] for e in w.history if e["event"] == "watch"}
        check(f"[OnFrame] patch on with its Gecko code, the other one off {vals}",
              vals.get("linked") == 0x12345678 and vals.get("other") != 0x87654321)
        # Written once at boot, not every frame (the patch's own variables must keep the game's
        # values: 60 FPS (Beta) counts frames in its new code).
        w.send("poke 80001030 00000042")
        w.wait_for("poked")
        time.sleep(2)
        last = [e["value"] for e in w.history if e["event"] == "watch" and e["name"] == "linked"][-1]
        check(f"the linked patch isn't written again every frame (0x{last:08X})", last == 0x42)
        w.send("quit")
        w.wait_for("exit")
        w.proc.wait(timeout=20)

        print("round counting (temporary HUD score bar + round_result event)")
        with open(os.path.join(user_dir("watch"), "GameSettings", f"{game_id}.ini"), "w") as f:
            f.write("[Sparking.Watch]\n"
                    "p1_health_pct = f32 0x80001100\n"
                    "p2_health_pct = f32 0x80001104\n")
        m = Instance("result", [exe, *common, "--sparking", "-u", user_dir("watch"),
                                "--nand", nands["solo"], "--nickname", "Trunks", "-e", dol])
        m.send("hello")
        m.wait_for("game_started")
        m.seen("watches_loaded")
        FULL, HALF, ZERO = "42C80000", "42480000", "00000000"   # 100.0, 50.0, 0.0

        def poke(addr, val):
            m.send(f"poke {addr} {val}")
            m.wait_for("poked", lambda e: e["address"] == addr and e["value"] == val)
            time.sleep(0.15)  # let the watcher (once per frame) see it

        def events(name):
            return [e for e in m.history if e["event"] == name]

        P1, P2 = "80001100", "80001104"
        poke(P1, FULL); poke(P2, FULL)
        rs = m.wait_for("round_started")
        check(f"round 1 starts when both are at 100% {rs}",
              rs["round"] == 1 and rs["p1"] == "Trunks" and rs["p2"] == "P2")
        poke(P2, ZERO)
        r = m.wait_for("round_result")
        check(f"P2 hits 0% -> P1 (Trunks) gets the win {r}",
              r["winner"] == "Trunks" and r["wins"] == {"Trunks": 1, "P2": 0}
              and r["local_result"] == "win")
        poke(P1, ZERO)                      # result screen resetting health: ignored
        poke(P1, HALF); poke(P2, HALF)      # not back to 100% yet: still no new round
        poke(P2, ZERO)
        time.sleep(0.5)
        check("no new round until both bars are back at 100%",
              len(events("round_result")) == 1 and len(events("round_started")) == 1)
        poke(P1, FULL); poke(P2, FULL)
        m.seen("round_started", lambda e: e["round"] == 2)
        poke(P1, ZERO)
        r = m.seen("round_result", lambda e: e["round"] == 2)
        check(f"round 2: P1 hits 0% -> P2 scores {r}",
              r["winner"] == "P2" and r["wins"] == {"Trunks": 1, "P2": 1}
              and r["local_result"] == "lose")
        poke(P1, FULL); poke(P2, FULL)
        m.seen("round_started", lambda e: e["round"] == 3)
        poke(P2, ZERO)
        r = m.seen("round_result", lambda e: e["round"] == 3)
        check(f"round 3: wins keep adding up in one session {r['wins']}",
              r["wins"] == {"Trunks": 2, "P2": 1})
        # Leaving a match / loading the next one: the game clears BOTH values within a moment.
        poke(P1, FULL); poke(P2, FULL)
        m.seen("round_started", lambda e: e["round"] == 4)
        poke(P1, ZERO); poke(P2, ZERO)
        v = m.seen("round_void")
        time.sleep(1.2)
        check(f"both bars to 0% together -> round void, nobody scores {v}",
              len(events("round_result")) == 3 and v["reason"] == "both_health_zero")
        poke(P1, FULL); poke(P2, FULL)
        m.seen("round_started", lambda e: e["round"] == 4 and
               len([x for x in events("round_started") if x["round"] == 4]) >= 2)
        poke(P1, ZERO)
        r = m.seen("round_result", lambda e: e["round"] == 4)
        check(f"after a void the next real KO counts normally {r['wins']}",
              r["wins"] == {"Trunks": 2, "P2": 2})
        m.send("score reset")
        check("score reset -> 0-0", m.wait_for("score")["wins"] == {})
        m.send("hud off")
        check("hud can be switched off", m.wait_for("hud")["enabled"] is False)
        m.send("quit")
        m.wait_for("exit")
        m.proc.wait(timeout=20)

        print("texture variants (@Group/Option folders)")
        # Shared texture library outside any user folder (--textures-dir).
        tex_lib = os.path.join(work, "texture-library")
        tex_root = os.path.join(tex_lib, game_id)
        A, B, C, D, E = (f"tex1_8x8_{c * 16}_5" for c in "abcde")
        layout = {
            f"{C}.png": "base",                          # loose texture outside any group
            f"@Graphics/Enhanced/{A}.png": "hd",         # HD pack also ships a button texture
            f"@Graphics/Enhanced/world/{D}.png": "hd",
            f"@Graphics/Enhanced/world/{E}.png": "hd",
            f"@Graphics/Legacy/readme.txt": "",
            f"@Buttons/PlayStation/{A}.png": "ps",
            f"@Buttons/PlayStation/sub/{B}.png": "ps",   # nested folders inside an option are fine
            f"@Buttons/Xbox/{A}.png": "xbox",
            f"@Buttons/Xbox/{B}.png": "xbox",
            f"@Buttons/Vanilla/readme.txt": "",
            f"@Buttons/{C}.png": "stray",                # directly in the group: never loaded
        }
        for rel, tag in layout.items():
            full = os.path.join(tex_root, *rel.split("/"))
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as f:
                f.write(tag)

        lister = Instance("list-tex", [exe, "-u", user_dir("tex"), "--textures-dir", tex_lib,
                                       "--list-textures", game_id])
        groups = lister.wait_for("texture_groups")["groups"]
        check(f"list-textures finds both groups {groups}",
              groups == [{"name": "Buttons", "options": ["PlayStation", "Vanilla", "Xbox"]},
                         {"name": "Graphics", "options": ["Enhanced", "Legacy"]}])
        lister.proc.wait(timeout=20)

        def tex_owner(inst, name):
            inst.send(f"texture_path {name}")
            path = inst.wait_for("texture_path", lambda e: e["name"] == name)["path"]
            if not path:
                return None
            with open(path) as f:
                return f.read()

        def tex_state(inst, want, timeout=10):
            end = time.time() + timeout
            got = None
            while time.time() < end:
                got = [tex_owner(inst, n) for n in (A, B, C, D, E)]
                if got == want:
                    break
                time.sleep(0.3)
            return got

        tex = Instance("tex", [exe, *common, "--sparking", "-u", user_dir("tex"),
                               "--nand", nands["solo"], "--textures-dir", tex_lib,
                               "--textures", "buttons=playstation",
                               "--textures", "Graphics=Enhanced", "-e", dol])
        tex.send("hello")
        tex.wait_for("game_started")
        session = tex.seen("game_info")["session"]
        osd = tex.seen("osd", lambda e: "custom textures" in e["text"])
        check(f"Dolphin's OSD messages are forwarded to the frontend {osd}",
              osd["kind"] == "message" and osd["ms"] > 0 and osd["color"].startswith("#"))
        check(f"--textures turns custom textures on {session['textures']}",
              session["custom_textures"] is True
              and session["textures"] == {"buttons": "playstation", "graphics": "enhanced"})
        #        A (button)  B (button)  C (loose)  D, E (HD world)
        steps = [
            (None, ["ps", "ps", "base", "hd", "hd"],
             "PlayStation + Enhanced: buttons from PS (not the HD pack), stray ignored"),
            ("Buttons=Xbox", ["xbox", "xbox", "base", "hd", "hd"], "switch in game -> Xbox"),
            ("Graphics=Legacy", ["xbox", "xbox", "base", None, None],
             "Legacy: HD textures off, Xbox buttons untouched"),
            ("Buttons=Vanilla", [None, None, "base", None, None],
             "Vanilla: game's own buttons (HD pack's button copy never used)"),
            ("Graphics=Enhanced", [None, None, "base", "hd", "hd"],
             "Enhanced + Vanilla: HD back, buttons still the game's own"),
            ("Buttons=PlayStation", ["ps", "ps", "base", "hd", "hd"], "back to PlayStation"),
            # F4 / F3 hotkeys = textures_cycle; options cycle alphabetically and wrap.
            ("cycle Buttons", [None, None, "base", "hd", "hd"], "F4: PlayStation -> Vanilla"),
            ("cycle buttons", ["xbox", "xbox", "base", "hd", "hd"], "F4: Vanilla -> Xbox"),
            ("cycle Buttons", ["ps", "ps", "base", "hd", "hd"], "F4: Xbox -> PlayStation (wraps)"),
            ("cycle Graphics", ["ps", "ps", "base", None, None], "F3: Enhanced -> Legacy"),
            ("cycle Graphics", ["ps", "ps", "base", "hd", "hd"], "F3: Legacy -> Enhanced (wraps)"),
        ]
        for command, want, label in steps:
            if command and command.startswith("cycle "):
                tex.send(f"textures_cycle {command[6:]}")
                tex.wait_for("textures")
            elif command:
                tex.send(f"textures {command}")
                tex.wait_for("textures")
            got = tex_state(tex, want)
            check(f"{label} {got}", got == want)
        tex.send("textures_cycle Nope")
        check("cycling an unknown group rejected", tex.wait_for("error")["code"] == "no_such_group")
        tex.send("textures nonsense")
        check("bad textures argument rejected", tex.wait_for("error")["code"] == "bad_argument")
        tex.send("quit")
        tex.wait_for("exit")
        tex.proc.wait(timeout=20)

        print("netplay: host + joiner")
        # Netplay saves: host has the "unlocked" save, joiner a different one. A DOL has title ID 0,
        # so its Wii save folder is title/00000000/00000000/data inside each NAND.
        def write_save(nand, payload):
            d = os.path.join(nands[nand], "title", "00000000", "00000000", "data")
            os.makedirs(d, exist_ok=True)
            with open(os.path.join(d, "save.bin"), "wb") as f:
                f.write(payload)
        write_save("host", b"ALL-CHARACTERS-UNLOCKED" * 100)
        write_save("joiner", b"FRESH-SAVE" * 100)

        host = Instance("host", [exe, *common, "-u", user_dir("host"), "--netplay-host", dol,
                                 "--state-dir", states["host"], "--nand", nands["host"],
                                 "--nickname", "Goku", "--automap", "gc", "--netplay-direct", "--test-hooks",
                                 "--link", "wired",
                                 "--netplay-gecko", "1=Splitscreen Remover P1",
                                 "--netplay-gecko", "2=Splitscreen Remover P2"])
        host.send("hello")
        check("host lobby_ready", host.wait_for("lobby_ready")["role"] == "host")
        room = host.wait_for("room", lambda e: e["state"] == "ready")
        check(f"room is direct on port 26262 ({room.get('addresses')})",
              room["type"] == "direct" and room["port"] == 26262)

        joiner = Instance("joiner", [exe, *common, "-u", user_dir("joiner"),
                                     "--netplay-join", "127.0.0.1:26262",
                                     "--netplay-game", dol, "--nickname", "Vegeta",
                                     "--link", "wireless",
                                     "--state-dir", states["joiner"], "--nand", nands["joiner"],
                                     "--netplay-gecko", "1=Splitscreen Remover P1",
                                     "--netplay-gecko", "2=Splitscreen Remover P2"])
        joiner.send("hello")
        check("joiner lobby_ready", joiner.wait_for("lobby_ready")["role"] == "client")
        gc = joiner.wait_for("game_changed")
        check(f"joiner sees host's game, local_status={gc['local_status']}",
              gc["local_status"] == "ok")

        host.wait_for("player_joined", lambda e: e["name"] == "Vegeta")
        both = host.wait_for("players", lambda e: len(e["players"]) == 2 and
                             all(p["gc_slot"] > 0 for p in e["players"]))
        check("automap put both players in GC slots " +
              str({p["name"]: p["gc_slot"] for p in both["players"]}), True)
        check("all_have_game", both["all_have_game"])

        # Wired/Wi-Fi: each player reports its own link; everyone sees everyone's.
        for inst in (host, joiner):
            pl = inst.seen("players", lambda e: len(e["players"]) == 2 and
                           {p["name"]: p["link"] for p in e["players"]} ==
                           {"Goku": "wired", "Vegeta": "wireless"}, timeout=15)
            check(f"{inst.name} sees both players' links {[(p['name'], p['link']) for p in pl['players']]}",
                  True)
        q = host.seen("players", lambda e: len(e["players"]) == 2)["players"][0]
        check(f"players carry connection quality fields {q.get('quality')}/{q.get('jitter')}",
              q.get("quality") in ("good", "ok", "poor", "measuring") and isinstance(q.get("jitter"), int))

        joiner.send("chat kakarot!")
        check("host receives chat", "kakarot!" in host.wait_for("chat")["text"])

        joiner.send("start")
        check("joiner cannot start (host_only)",
              joiner.wait_for("error")["code"] == "host_only")

        print("netplay: save data must match")
        p = host.wait_for("players", lambda e: len(e["players"]) == 2 and
                          any(x["save_status"] == "mismatch" for x in e["players"]))
        check("host sees joiner's save differs (save_status=mismatch)", bool(p))
        check("joiner told its save doesn't match",
              joiner.seen("save_data", lambda e: e.get("local_status") == "mismatch")["host_hash"]
              != "missing")
        host.send("start")
        check("start blocked: save_data_mismatch",
              host.wait_for("error")["code"] == "save_data_mismatch")
        write_save("joiner", b"ALL-CHARACTERS-UNLOCKED" * 100)  # joiner installs the same save
        host.send("save_check")
        host.wait_for("save_data", lambda e: e.get("ready") is True)
        check("after identical saves: every player verified -> ready", True)

        print("netplay: default Gecko codes must match")
        jini = os.path.join(user_dir("joiner"), "GameSettings", f"{game_id}.ini")
        with open(jini) as f:
            original_ini = f.read()
        with open(jini, "w") as f:  # joiner has an extra default-on code -> would desync
            f.write(original_ini.replace("[Gecko_Enabled]\n$Infinite Health\n",
                                         "[Gecko_Enabled]\n$Infinite Health\n$Sneaky Code\n")
                    .replace("[Gecko]\n", "[Gecko]\n$Sneaky Code\n0400100C 00000009\n"))
        host.send("save_check")
        p = host.wait_for("players", lambda e: any(x["save_status"] == "codes_mismatch"
                                                   for x in e["players"]))
        check("host sees joiner codes_mismatch (different default codes)", bool(p))
        host.send("start")
        check("start blocked while codes differ",
              host.wait_for("error")["code"] == "save_data_mismatch")
        with open(jini, "w") as f:
            f.write(original_ini)
        host.send("save_check")
        host.wait_for("save_data", lambda e: e.get("ready") is True)
        check("identical codes again -> ready", True)

        print("netplay: the host's optional lobby codes")
        joiner.send("codes Big Head")
        check("only the host picks the lobby codes", joiner.wait_for("error")["code"] == "host_only")
        host.send("codes Big Head|Tiny Head")
        hl = host.wait_for("lobby_codes", lambda e: e["on"])
        check(f"host: lobby codes on, exclusive group keeps the first {hl}",
              hl["available"] == ["Big Head", "Tiny Head"] and hl["on"] == ["Big Head"])
        check("joiner is told which lobby codes are on",
              joiner.wait_for("lobby_codes", lambda e: e["on"])["on"] == ["Big Head"])
        host.wait_for("save_data", lambda e: e.get("ready") is True)
        check("everyone re-verified their setup with the lobby code -> ready", True)

        print("netplay: battle state sync")
        shutil.copy(battle, states["host"])
        with open(battle, "rb") as f:
            tampered = bytearray(f.read())
        tampered[-1] ^= 0xFF
        with open(os.path.join(states["joiner"], "battle.sst"), "wb") as f:
            f.write(tampered)

        host.send("battle_state battle.sst")
        bs = host.wait_for("battle_state", lambda e: e["active"])
        check("host selects battle state, matching captured sha1", bs["sha1"] == saved["sha1"])
        jbs = joiner.wait_for("battle_state", lambda e: e["active"])
        check("joiner detects tampered copy (local_ok=false)", jbs["local_ok"] is False)
        p = host.wait_for("players", lambda e: any(x["state_status"] == "mismatch"
                                                   for x in e["players"]))
        check("host sees joiner state_status=mismatch", bool(p))
        host.send("start")
        check("start blocked: battle_state_not_ready",
              host.wait_for("error")["code"] == "battle_state_not_ready")

        shutil.copy(battle, states["joiner"])  # joiner gets the right bytes
        host.send("battle_state battle.sst")
        host.wait_for("battle_state", lambda e: e.get("ready") is True)
        check("after fix, every player verified -> ready", True)

        host.send("start")
        hb = host.wait_for("game_booting", timeout=40)
        jb = joiner.wait_for("game_booting", timeout=40)
        check("both boot with battle state injected",
              hb["battle_state"] == "battle.sst" and jb["battle_state"] == "battle.sst")
        host.wait_for("state_applied", timeout=40)
        joiner.wait_for("state_applied", timeout=40)
        check("state actually loaded on both peers despite netplay", True)
        host.wait_for("game_started", timeout=40)
        joiner.wait_for("game_started", timeout=40)
        check("both instances running the match", True)
        for inst in (host, joiner):
            names = {e["name"]: (e.get("player"), e.get("label")) for e in
                     (inst.seen("watch", lambda e, n=n: e["name"] == n) for n in ("p1_marker", "p2_marker"))}
            check(f"{inst.name}: watch events name netplay players by port {names}",
                  names == {"p1_marker": ("Goku", "Goku_marker"),
                            "p2_marker": ("Vegeta", "Vegeta_marker")})
        for inst in (host, joiner):
            si = inst.seen("game_info")["session"]
            check(f"{inst.name}: netplay mapped 2 GameCube pads, no Wii Remotes {si}",
                  si["pads"] == ["gc", "gc", "none", "none"] and set(si["wiimotes"]) == {"none"})
            check(f"{inst.name}: netplay uses host save, read-only",
                  si["netplay_save_load"] is True and si["netplay_save_write"] is False)
            check(f"{inst.name}: netplay save folder separate from solo",
                  "nand-solo" not in si["nand"])
        hg, jg = host.seen("gecko_active"), joiner.seen("gecko_active")
        check(f"host on port {hg['port']} runs defaults + own code {hg['codes']}",
              hg["port"] == 1 and hg["codes"] == ["Infinite Health", "Big Head", "Splitscreen Remover P1"])
        check(f"joiner on port {jg['port']} runs defaults + lobby + own code {jg['codes']}",
              jg["port"] == 2 and jg["codes"] == ["Infinite Health", "Big Head", "Splitscreen Remover P2"])
        for inst in (host, joiner):
            n = inst.seen("game_info")["session"]["gecko_active_count"]
            check(f"{inst.name}: exactly 3 codes live (default + lobby + own port), other port's off", n == 3)

        print("netplay: automatic pad buffer (host: ping / 12, also during a fight)")
        FULL = "42C80000"   # 100.0
        HP1, HP2 = "80001100", "80001104"

        def hpoke(addr, val):  # changes only the host's memory: enough for its round counter
            host.send(f"poke {addr} {val}")
            host.wait_for("poked", lambda e: e["address"] == addr and e["value"] == val)
            time.sleep(0.15)

        host.send("buffer 9")
        host.wait_for("buffer_changed", lambda e: e["buffer"] == 9)
        host.send("buffer auto")
        t0 = time.time()   # the target (1) differs from 9 from now on: it must hold 3 s first
        check("host turns the automatic buffer on", host.wait_for("buffer_mode")["auto"] is True)
        hpoke(HP1, FULL); hpoke(HP2, FULL)
        host.seen("round_started", lambda e: e["round"] == 1)
        # In the middle of the fight: the typical ping here (~0 ms) / 12 -> 1, once that has held
        # for 3 s.
        live = host.seen("buffer_auto", lambda e: e.get("reason") == "live", timeout=20)
        check(f"during the fight the buffer follows the ping ({time.time() - t0:.1f} s) {live}",
              live["from"] == 9 and live["to"] == 1 and live["ping"] < 12 and time.time() - t0 >= 3)
        host.seen("buffer_changed", lambda e: e["buffer"] == 1)
        joiner.seen("buffer_changed", lambda e: e["buffer"] == 1)
        check("everyone gets the new buffer", True)
        time.sleep(3)
        check("and it stays put while the ping does",
              len([e for e in host.history if e["event"] == "buffer_auto" and e.get("reason") == "live"]) == 1)
        time.sleep(1)
        joiner.send("stop")  # a client-initiated stop ends the match for everyone
        host.wait_for("game_stopped", timeout=30)
        joiner.wait_for("game_stopped", timeout=30)
        check("both instances returned to the lobby", True)

        again = host.wait_for("players", lambda e: len(e["players"]) == 2 and not e["in_game"])
        check("session survives the match (still 2 players, not in game)", bool(again))

        # Automatic buffer at the start of a match: picked before the game boots.
        host.send("buffer 9")
        host.wait_for("buffer_changed", lambda e: e["buffer"] == 9)
        modes = [e["auto"] for e in host.history if e["event"] == "buffer_mode"]
        check(f"a number turns the automatic buffer off {modes}", modes[-1] is False)
        host.send("buffer auto")
        host.wait_for("buffer_mode", lambda e: e["auto"] is True)
        host.send("start")
        ms = host.wait_for("buffer_auto", lambda e: e.get("reason") == "match_start", timeout=20)
        check(f"match start: buffer chosen before boot (ping / 12) {ms}", ms["from"] == 9 and ms["to"] == 1)
        host.wait_for("game_started", timeout=40)
        joiner.wait_for("game_started", timeout=40)
        time.sleep(1)
        joiner.send("stop")
        host.wait_for("game_stopped", timeout=30)
        joiner.wait_for("game_stopped", timeout=30)

        joiner.send("quit")
        check("joiner exit 0", joiner.wait_for("exit")["code"] == 0)
        host.wait_for("player_left", lambda e: e["name"] == "Vegeta")
        check("host sees joiner leave", True)
        host.proc.stdin.close()  # frontend "crashes": EOF after hello should quit
        check("host exits on stdin EOF", host.wait_for("exit")["code"] == 0)
        for inst in (host, joiner):
            inst.proc.wait(timeout=20)
        spectator_check(exe, dol, work, game_id)
        training_check(exe, dol, work, game_id, os.path.join(states["solo"], "battle.sst"))
        koth_check(exe, dol, work, game_id)
        gecko_state_check(exe, dol, work, game_id)
        ranked_check(exe, dol, work, game_id)
        replay_check(exe, dol, work, game_id)
        local_replay_check(exe, dol, work, game_id)
        rollback_test_check(exe, work)
        rollback_ios_check(exe, work)
        rollback_fs_check(exe, work)
        rollback_gpu_check(exe, work)
        neocode_check(exe, work)
        lobby_check(exe, dol, work, game_id)
        discord_check(exe, dol)
        discord_presence_check(exe)
        team_rule_check(exe, dol, work, game_id)
        crash_check(exe, dol, work)
        print("ALL PASSED")
    finally:
        for inst in [v for v in locals().values() if isinstance(v, Instance)]:
            if inst.proc.poll() is None:
                inst.proc.kill()
        shutil.rmtree(work, ignore_errors=True)


def team_rule_check(exe, dol, work, game_id):
    """A lobby rule for one mode ([Sparking.LobbyCodeModes]: Team Battle's 3 characters): only in
    that mode's lobbies, the Player Match host's toggle; always on ([Sparking.CompetitiveCodes]),
    no toggle, in ranked and Battle Lounge lobbies of that mode."""
    print("netplay: Team Battle rule (lobby option of one mode, forced in ranked / Battle Lounge)")
    common = ["-p", "headless", "-v", "Null"]

    def setup(name, port):
        d = os.path.join(work, "tr-" + name)
        os.makedirs(os.path.join(d, "Config"), exist_ok=True)
        os.makedirs(os.path.join(d, "GameSettings"), exist_ok=True)
        with open(os.path.join(d, "Config", "Dolphin.ini"), "w") as f:
            f.write(f"[NetPlay]\nTraversalChoice = direct\nHostPort = {port}\nSyncSaves = False\n"
                    "[Analytics]\nPermissionAsked = True\nEnabled = False\n")
        with open(os.path.join(d, "GameSettings", f"{game_id}.ini"), "w") as f:
            f.write("[Gecko]\n"
                    "$Splitscreen Remover P1 [Sparking]\n04001000 00000001\n"
                    "$Splitscreen Remover P2 [Sparking]\n04001004 00000002\n"
                    "$Big Head [Sparking]\n04001010 00000004\n"
                    "$Team Rule [Sparking]\n04001018 00000006\n"
                    "[Sparking.LobbyCodes]\nBig Head\nTeam Rule\n"
                    "[Sparking.LobbyCodeModes]\nTeam Rule = team\n"
                    "[Sparking.CompetitiveCodes]\nTeam Rule\n")
        nand = os.path.join(work, "tr-nand-" + name)
        data = os.path.join(nand, "title", "00000000", "00000000", "data")
        os.makedirs(data, exist_ok=True)
        with open(os.path.join(data, "save.bin"), "wb") as f:
            f.write(b"ALL-CHARACTERS-UNLOCKED" * 100)
        return ["-u", d, "--nand", nand, "--netplay-gecko", "1=Splitscreen Remover P1",
                "--netplay-gecko", "2=Splitscreen Remover P2"]

    insts = []
    try:
        host = Instance("tr-host", [exe, *common, *setup("host", 26341), "--netplay-host", dol,
                                    "--netplay-direct", "--mode", "single", "--nickname", "Goku",
                                    "--automap", "gc"])
        insts.append(host)
        host.send("hello")
        lc = host.wait_for("lobby_codes")
        check(f"Single Battle lobby: the Team Battle rule isn't offered {lc}",
              lc["available"] == ["Big Head"] and lc["on"] == [] and lc["forced"] == [])
        joiner = Instance("tr-joiner", [exe, *common, *setup("joiner", 26342), "--netplay-join",
                                        "127.0.0.1:26341", "--netplay-game", dol, "--nickname", "Vegeta"])
        insts.append(joiner)
        joiner.send("hello")
        joiner.wait_for("players", lambda e: len(e["players"]) == 2, timeout=30)
        host.send("codes Team Rule")
        time.sleep(1)
        check("switching it on in a Single Battle lobby does nothing",
              [e for e in host.history if e["event"] == "lobby_codes"][-1]["on"] == [])
        host.send("mode team")
        lc = host.wait_for("lobby_codes", lambda e: "Team Rule" in e["available"])
        check(f"Team Battle lobby: offered, and the host's earlier choice applies {lc}",
              lc["on"] == ["Team Rule"] and lc["forced"] == [])
        jl = joiner.wait_for("lobby_codes", lambda e: e["on"] == ["Team Rule"], timeout=20)
        check(f"joiner: on for them too, shown as a toggle of the host's {jl}",
              "Team Rule" in jl["available"] and jl["forced"] == [])
        host.send("codes none")
        host.wait_for("lobby_codes", lambda e: e["on"] == [])
        joiner.wait_for("lobby_codes", lambda e: e["on"] == [], timeout=20)
        host.send("codes Team Rule")
        host.wait_for("lobby_codes", lambda e: e["on"] == ["Team Rule"])
        # (the setup check re-runs after each switch: start once everyone has the last one)
        ga = None
        for _ in range(8):
            time.sleep(2)
            host.send("start")
            try:
                ga = host.wait_for("gecko_active", timeout=8)
                break
            except AssertionError:
                pass
        check("the match starts with the rule on", ga is not None)
        gj = joiner.wait_for("gecko_active", timeout=60)
        check(f"in the game: the rule runs for both {ga['codes']} / {gj['codes']}",
              "Team Rule" in ga["codes"] and "Team Rule" in gj["codes"])
        host.seen("game_started", timeout=40)   # (stop once it runs: a stop during boot can hang, separate issue)
        host.send("stop")
        host.wait_for("game_stopped", timeout=30)
        host.send("mode single")
        lc = host.wait_for("lobby_codes", lambda e: "Team Rule" not in e["available"])
        check(f"back to Single Battle: the rule is off and not offered {lc}", lc["on"] == [])
        for inst in insts:
            inst.send("quit")
            inst.wait_for("exit", timeout=20)
        insts.clear()

        for kind, flag, port in (("ranked", "--ranked", 26343), ("Battle Lounge", "--koth", 26344)):
            h = Instance(f"tr-{flag}", [exe, *common, *setup(flag, port), "--netplay-host", dol,
                                        "--netplay-direct", "--mode", "team", flag, "--nickname", "Goku"])
            insts.append(h)
            h.send("hello")
            lc = h.wait_for("lobby_codes")
            check(f"{kind} Team Battle: always on, no toggle {lc}",
                  lc["on"] == ["Team Rule"] and lc["forced"] == ["Team Rule"])
            h.send("codes none")
            time.sleep(1)
            check(f"{kind}: the host can't switch it off",
                  [e for e in h.history if e["event"] == "lobby_codes"][-1]["on"] == ["Team Rule"])
            h.send("quit")
            h.wait_for("exit", timeout=20)
            insts.clear()
        h = Instance("tr-ranked-single", [exe, *common, *setup("rs", 26345), "--netplay-host", dol,
                                          "--netplay-direct", "--mode", "single", "--ranked",
                                          "--nickname", "Goku"])
        insts.append(h)
        h.send("hello")
        lc = h.wait_for("lobby_codes")
        check(f"ranked Single Battle: not there {lc}", lc["on"] == [] and "Team Rule" not in lc["available"])
        h.send("quit")
        h.wait_for("exit", timeout=20)
        insts.clear()
    finally:
        for inst in insts:
            if inst.proc.poll() is None:
                inst.proc.kill()


def crash_check(exe, dol, work):
    print("crash reports")
    crash_dir = os.path.join(work, "crash-logs")
    for how, sig, where in (("segv", signal.SIGSEGV, "env"), ("abort", signal.SIGABRT, "user"),
                            ("terminate", signal.SIGABRT, "env")):
        user = os.path.join(work, f"crash-{how}")
        os.makedirs(os.path.join(user, "Config"), exist_ok=True)
        old = os.environ.pop("SPARKING_CRASH_DIR", None)
        if where == "env":
            os.environ["SPARKING_CRASH_DIR"] = crash_dir   # the launcher sets this
        try:
            inst = Instance(f"crash-{how}", [exe, "-p", "headless", "-v", "Null", "--sparking",
                                             "--test-hooks", "-u", user, "-e", dol])
        finally:
            os.environ.pop("SPARKING_CRASH_DIR", None)
            if old is not None:
                os.environ["SPARKING_CRASH_DIR"] = old
        inst.send("hello")
        inst.wait_for("game_started", timeout=60)
        time.sleep(0.5)
        inst.send(f"test_crash {how}")
        ev = inst.wait_for("crash", timeout=30)
        rc = inst.proc.wait(timeout=30)
        folder = crash_dir if where == "env" else os.path.join(user, "Logs")
        report = ev.get("report", "")
        check(f"{how}: crash event, report in {'SPARKING_CRASH_DIR' if where == 'env' else '<user>/Logs'} "
              f"({ev.get('summary')})",
              report != "" and os.path.dirname(report) == folder and os.path.isfile(report)
              and os.path.basename(report).startswith("dolphin_crash_"))
        text = open(report, encoding="utf-8", errors="replace").read()
        check(f"{how}: the report says what, where, and the last events",
              "crashed" in text and "Stack (crashing thread):" in text and "Last events" in text
              and '"event":"game_started"' in text and "Context: offline" in text)
        check(f"{how}: and the process still dies of it (exit {rc})", rc == -sig)
        if how != "terminate":
            os.remove(report)   # (two crashes in one second would share a name)


class FakeLobbyServer:
    """Speaks the NetPlay index protocol (lobby.dolphin-emu.org) on localhost."""

    def __init__(self):
        import http.server
        import urllib.parse
        self.sessions = {}  # secret -> dict
        self.next = 1
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                url = urllib.parse.urlparse(self.path)
                q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
                if url.path == "/v0/session/add":
                    secret = f"s{outer.next}"
                    outer.next += 1
                    outer.sessions[secret] = {
                        "name": q["name"], "region": q["region"], "game": q["game"],
                        "password": q["password"] == "1", "method": q["method"],
                        "server_id": q["server_id"], "in_game": q["in_game"] == "1",
                        "port": int(q["port"]), "player_count": int(q["player_count"]),
                        "version": q["version"]}
                    body = {"status": "OK", "secret": secret}
                elif url.path == "/v0/session/active":
                    sess = outer.sessions.get(q.get("secret"))
                    if sess:
                        sess["player_count"] = int(q["player_count"])
                        sess["in_game"] = q["in_game"] == "1"
                        sess["game"] = q["game"]
                    body = {"status": "OK" if sess else "BAD_SECRET"}
                elif url.path == "/v0/session/remove":
                    outer.sessions.pop(q.get("secret"), None)
                    body = {"status": "OK"}
                elif url.path == "/v0/list":
                    out = []
                    for sess in outer.sessions.values():
                        if "version" in q and sess["version"] != q["version"]:
                            continue
                        if "password" in q and sess["password"] != (q["password"] == "1"):
                            continue
                        if "in_game" in q and sess["in_game"] != (q["in_game"] == "1"):
                            continue
                        out.append(sess)
                    body = {"status": "OK", "sessions": out}
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def names(self):
        return sorted(s["name"] for s in self.sessions.values())


def spectator_check(exe, dol, work, game_id):
    """2 players + 2 spectators: spectators never get a port, run only the default codes (no
    splitscreen remover), a 3rd spectator and a 3rd player are turned away, and a spectator
    stopping only stops their own game."""
    print("netplay: spectators (2 players + 2 spectators)")
    common = ["-p", "headless", "-v", "Null"]

    def setup(name):
        d = os.path.join(work, "spec-" + name)
        os.makedirs(os.path.join(d, "Config"), exist_ok=True)
        os.makedirs(os.path.join(d, "GameSettings"), exist_ok=True)
        with open(os.path.join(d, "Config", "Dolphin.ini"), "w") as f:
            f.write("[NetPlay]\nTraversalChoice = direct\nHostPort = 26290\nSyncSaves = False\n"
                    "[Analytics]\nPermissionAsked = True\nEnabled = False\n")
        with open(os.path.join(d, "GameSettings", f"{game_id}.ini"), "w") as f:
            f.write("[Gecko]\n"
                    "$Splitscreen Remover P1 [Sparking]\n04001000 00000001\n"
                    "$Splitscreen Remover P2 [Sparking]\n04001004 00000002\n"
                    "$Infinite Health [Sparking]\n04001008 00000003\n"
                    "[Gecko_Enabled]\n$Infinite Health\n")
        nand = os.path.join(work, "spec-nand-" + name)
        data = os.path.join(nand, "title", "00000000", "00000000", "data")
        os.makedirs(data, exist_ok=True)
        with open(os.path.join(data, "save.bin"), "wb") as f:
            f.write(b"ALL-CHARACTERS-UNLOCKED" * 100)
        return ["-u", d, "--nand", nand, "--netplay-gecko", "1=Splitscreen Remover P1",
                "--netplay-gecko", "2=Splitscreen Remover P2"]

    def joiner(name, *extra):
        inst = Instance(name, [exe, *common, *setup(name), "--netplay-join", "127.0.0.1:26290",
                               "--netplay-game", dol, "--nickname", name, *extra])
        inst.send("hello")
        return inst

    host = Instance("spec-host", [exe, *common, *setup("host"), "--netplay-host", dol,
                                  "--netplay-direct", "--nickname", "Goku", "--automap", "gc"])
    insts = [host]
    try:
        host.send("hello")
        host.wait_for("lobby_ready")
        vegeta = joiner("Vegeta"); insts.append(vegeta)
        vegeta.wait_for("lobby_ready")
        kaio = joiner("Kaio", "--spectate"); insts.append(kaio)
        kaio.wait_for("lobby_ready")
        bulma = joiner("Bulma", "--spectate"); insts.append(bulma)
        bulma.wait_for("lobby_ready")

        def roles(e):
            return {p["name"]: (p.get("role"), p["gc_slot"]) for p in e["players"]}

        full = host.seen("players", lambda e: roles(e) == {
            "Goku": ("player", 1), "Vegeta": ("player", 2),
            "Kaio": ("spectator", -1), "Bulma": ("spectator", -1)}, timeout=20)
        check(f"2 players on ports 1-2, 2 spectators with no port {roles(full)}", True)
        check("everyone sees the roles", kaio.seen("players", lambda e: roles(e).get("Vegeta") == ("player", 2)
              and roles(e).get("Bulma", ("",))[0] == "spectator", timeout=15) is not None)

        piccolo = joiner("Piccolo", "--spectate"); insts.append(piccolo)
        err = piccolo.wait_for("error", lambda e: e["code"] in ("spectators_full", "lobby_full"), timeout=20)
        check(f"a 3rd spectator is turned away {err}", err["code"] == "spectators_full")
        piccolo.proc.wait(timeout=20)
        krillin = joiner("Krillin"); insts.append(krillin)
        err = krillin.wait_for("error", lambda e: e["code"] in ("spectators_full", "lobby_full"), timeout=20)
        check(f"a 3rd player is turned away {err}", err["code"] == "lobby_full")
        for inst in (piccolo, krillin):
            inst.proc.wait(timeout=20)
        back = host.seen("players", lambda e: len(e["players"]) == 4 and
                         all(p["name"] not in ("Piccolo", "Krillin") for p in e["players"]), timeout=20)
        check("the lobby is back to 2 + 2", bool(back))

        host.seen("players", lambda e: len(e["players"]) == 4 and
                  all(p["save_status"] == "ok" for p in e["players"] if not p["is_host"]), timeout=20)
        host.send("start")
        for inst in (host, vegeta, kaio, bulma):
            inst.wait_for("game_started", timeout=40)
        check("the match runs on all four", True)
        for inst, port, codes in ((host, 1, ["Infinite Health", "Splitscreen Remover P1"]),
                                  (vegeta, 2, ["Infinite Health", "Splitscreen Remover P2"]),
                                  # Watchers run pad 1's codes: their game runs exactly like P1's.
                                  (kaio, 0, ["Infinite Health", "Splitscreen Remover P1"]),
                                  (bulma, 0, ["Infinite Health", "Splitscreen Remover P1"])):
            g = inst.seen("gecko_active")
            check(f"{inst.name}: port {g['port']}, codes {g['codes']}", g["port"] == port and g["codes"] == codes)
        time.sleep(4)
        check("no desync with spectators watching",
              not any(e["event"] == "desync" for inst in (host, vegeta, kaio, bulma) for e in inst.history))
        kaio.send("stop")
        kaio.wait_for("game_stopped", timeout=20)
        time.sleep(2)
        check("a spectator stopping only stops their own game",
              not any(e["event"] == "game_stopped" for inst in (host, vegeta, bulma) for e in inst.history))
        host.send("stop")
        for inst in (host, vegeta, bulma):
            inst.wait_for("game_stopped", timeout=30)
        for inst in (vegeta, kaio, bulma, host):
            inst.send("quit")
            inst.wait_for("exit", timeout=20)
    finally:
        for inst in insts:
            if inst.proc.poll() is None:
                inst.proc.kill()


def ranked_check(exe, dol, work, game_id):
    """Ranked lobbies: 2 players only (no spectators, a 3rd is turned away), Single Battle first
    to 2, and after the set nothing starts again until the host does."""
    print("netplay: ranked lobby")
    common = ["-p", "headless", "-v", "Null"]
    FULL, ZERO = "42C80000", "00000000"
    HP1, HP2 = "80001100", "80001104"

    def setup(name):
        d = os.path.join(work, "rk-" + name)
        os.makedirs(os.path.join(d, "Config"), exist_ok=True)
        os.makedirs(os.path.join(d, "GameSettings"), exist_ok=True)
        with open(os.path.join(d, "Config", "Dolphin.ini"), "w") as f:
            f.write("[NetPlay]\nTraversalChoice = direct\nHostPort = 26335\nSyncSaves = False\n"
                    "[Analytics]\nPermissionAsked = True\nEnabled = False\n")
        with open(os.path.join(d, "GameSettings", f"{game_id}.ini"), "w") as f:
            f.write("[Sparking.Watch]\np1_health_pct = f32 0x80001100\np2_health_pct = f32 0x80001104\n")
        return ["-u", d, "--nand", os.path.join(work, "rk-nand-" + name)]

    def joiner(name, *extra):
        inst = Instance("rk-" + name, [exe, *common, *setup(name), "--netplay-join", "127.0.0.1:26335",
                                       "--netplay-game", dol, "--nickname", name, *extra])
        inst.send("hello")
        return inst

    def count(inst, event, pred=lambda e: True):
        return len([e for e in list(inst.history) if e["event"] == event and pred(e)])

    host = Instance("rk-host", [exe, *common, *setup("host"), "--netplay-host", dol, "--netplay-direct",
                                "--ranked", "--mode", "single", "--public", "--nickname", "Goku",
                                "--automap", "gc", "--test-hooks"])
    insts = [host]

    def hpoke(addr, val):
        host.send(f"poke {addr} {val}")
        host.wait_for("poked", lambda e: e["address"] == addr and e["value"] == val)
        time.sleep(0.15)

    def ko(loser):
        hpoke(HP1, FULL); hpoke(HP2, FULL)
        n = count(host, "round_result")
        hpoke(loser, ZERO)
        deadline = time.time() + 10
        while count(host, "round_result") <= n and time.time() < deadline:
            time.sleep(0.1)

    try:
        host.send("hello")
        host.wait_for("lobby_ready")
        room = host.seen("room")
        check("ranked lobby never goes on Dolphin's lobby list", room.get("public") is False)
        vegeta = joiner("Vegeta"); insts.append(vegeta)
        host.seen("koth", lambda e: [x["name"] for x in e["line"]] == ["Goku", "Vegeta"], timeout=20)
        kaio = joiner("Kaio", "--spectate"); insts.append(kaio)
        err = kaio.wait_for("error", lambda e: e["code"] not in ("connection_error",), timeout=20)
        check(f"no spectators in ranked ({err['code']})", err["code"] == "ranked_no_spectators")
        piccolo = joiner("Piccolo"); insts.append(piccolo)
        err = piccolo.wait_for("error", lambda e: e["code"] not in ("connection_error",), timeout=20)
        check(f"a 3rd player is turned away ({err['code']})", err["code"] == "lobby_full")
        for inst in (kaio, piccolo):
            inst.proc.wait(timeout=20)
        host.seen("players", lambda e: len(e["players"]) == 2 and
                  all(p["save_status"] == "ok" for p in e["players"] if not p["is_host"]), timeout=20)
        # The host asks; the other player answers (the launcher starts the match on a yes).
        host.send("ask_start")
        asked = vegeta.wait_for("start_asked", timeout=10)
        check(f"the other player is asked to approve the start {asked}", asked["from"] == "Goku")
        vegeta.send("answer_start no")
        check("declining is heard", host.wait_for("start_answered", timeout=10)["accepted"] is False)
        vegeta.send("answer_start yes")
        time.sleep(1)
        check("an answer nobody asked for is ignored", count(host, "start_answered") == 1)
        host.send("ask_start")
        vegeta.wait_for("start_asked", timeout=10)
        vegeta.send("answer_start yes")
        ans = host.wait_for("start_answered", timeout=10)
        check(f"accepting is heard {ans}", ans["accepted"] is True and ans["name"] == "Vegeta")
        host.send("start")
        host.wait_for("game_started", timeout=40)
        vegeta.wait_for("game_started", timeout=40)
        ko(HP1)
        ko(HP2)
        time.sleep(1)
        check("1-1 isn't over (first to 2)", count(host, "koth_set") == 0)
        ko(HP1)
        ks = host.seen("koth_set", timeout=10)
        check(f"ranked match decided 2-1 {ks}", ks["winner"] == "Vegeta" and ks["wins"] == [2, 1])
        host.wait_for("game_stopped", timeout=20)
        k = host.seen("koth", lambda e: e["state"] == "ready", timeout=10)
        check("back in the lobby, waiting for the host", bool(k))
        time.sleep(12)
        check("no automatic next match in ranked", count(host, "game_started") == 1)
        for inst in (vegeta, host):
            inst.send("quit")
            inst.proc.wait(timeout=20)
    finally:
        for inst in insts:
            if inst.proc.poll() is None:
                inst.proc.kill()


def replay_check(exe, dol, work, game_id):
    """Ranked replays (--record-replays): both players record the decided match from its first
    round (.dtm + .dtm.sav + .json, same inputs on both sides); a match nobody won is dropped;
    --replay plays one back and stops at its end, like a demo."""
    print("netplay: ranked replays")
    common = ["-p", "headless", "-v", "Null"]
    FULL, ZERO = "42C80000", "00000000"
    HP1, HP2 = "80001100", "80001104"
    dirs = {}

    def setup(name):
        d = os.path.join(work, "rp-" + name)
        os.makedirs(os.path.join(d, "Config"), exist_ok=True)
        os.makedirs(os.path.join(d, "GameSettings"), exist_ok=True)
        with open(os.path.join(d, "Config", "Dolphin.ini"), "w") as f:
            f.write("[NetPlay]\nTraversalChoice = direct\nHostPort = 26341\nSyncSaves = False\n"
                    "[Analytics]\nPermissionAsked = True\nEnabled = False\n")
        with open(os.path.join(d, "GameSettings", f"{game_id}.ini"), "w") as f:
            f.write("[Sparking.Watch]\np1_health_pct = f32 0x80001100\np2_health_pct = f32 0x80001104\n")
        dirs[name] = os.path.join(work, "rp-replays-" + name)
        return ["-u", d, "--nand", os.path.join(work, "rp-nand-" + name),
                "--record-replays", dirs[name], "--test-hooks"]

    def count(inst, event, pred=lambda e: True):
        return len([e for e in list(inst.history) if e["event"] == event and pred(e)])

    host = Instance("rp-host", [exe, *common, *setup("host"), "--netplay-host", dol, "--netplay-direct",
                                "--ranked", "--mode", "single", "--nickname", "Goku", "--automap", "gc"])
    insts = [host]

    def poke(addr, val):
        for inst in (host, vegeta):
            inst.send(f"poke {addr} {val}")
            inst.wait_for("poked", lambda e: e["address"] == addr and e["value"] == val)
        time.sleep(0.15)

    def ko(loser):
        poke(HP1, FULL); poke(HP2, FULL)
        n = count(host, "round_result")
        poke(loser, ZERO)
        deadline = time.time() + 10
        while count(host, "round_result") <= n and time.time() < deadline:
            time.sleep(0.1)

    try:
        host.send("hello")
        host.wait_for("lobby_ready")
        vegeta = Instance("rp-Vegeta", [exe, *common, *setup("Vegeta"), "--netplay-join", "127.0.0.1:26341",
                                        "--netplay-game", dol, "--nickname", "Vegeta"])
        insts.append(vegeta)
        vegeta.send("hello")
        host.seen("players", lambda e: len(e["players"]) == 2 and
                  all(p["save_status"] == "ok" for p in e["players"] if not p["is_host"]), timeout=20)

        # A match stopped by hand: recorded from its first round, then dropped (nobody won).
        host.send("start")
        for inst in (host, vegeta):
            inst.wait_for("game_started", timeout=40)
        poke(HP1, FULL); poke(HP2, FULL)
        for inst in (host, vegeta):
            inst.wait_for("replay_recording", timeout=20)
        check("recording starts with the first round (both players)", True)
        host.send("stop")
        for inst in (host, vegeta):
            d = inst.wait_for("replay_dropped", timeout=20)
            check(f"{inst.name}: a match nobody won is dropped ({d['reason']})", d["reason"] == "no_result")
            inst.wait_for("game_stopped", timeout=20)
        check("nothing written for it", not any(os.listdir(d) for d in dirs.values() if os.path.isdir(d)))
        host.seen("koth", lambda e: e["state"] == "ready", timeout=20)

        # A decided match: Vegeta wins 2-1. Both players save it.
        host.send("start")
        for inst in (host, vegeta):
            until_n = 2
            deadline = time.time() + 40
            while count(inst, "game_started") < until_n and time.time() < deadline:
                time.sleep(0.1)
        ko(HP1)
        for inst in (host, vegeta):
            deadline = time.time() + 20
            while count(inst, "replay_recording") < 2 and time.time() < deadline:
                time.sleep(0.1)
        time.sleep(1)
        ko(HP2)
        ko(HP1)
        host.seen("koth_set", timeout=10)
        saved = {}
        for inst in (host, vegeta):
            saved[inst.name] = inst.wait_for("replay_saved", timeout=30)
        sh = saved["rp-host"]
        check(f"replay saved: inputs + start state ({sh['bytes']} bytes, {sh['frames']} frames)",
              os.path.isfile(sh["dtm"]) and os.path.isfile(sh["dtm"] + ".sav") and sh["frames"] > 0)
        with open(sh["json"]) as f:
            meta = json.load(f)
        check(f"replay info: players, score, winner, mode {meta['players']} {meta['wins']} {meta['winner']}",
              meta["players"] == ["Goku", "Vegeta"] and meta["wins"] == [1, 2] and
              meta["winner"] == "Vegeta" and meta["mode"] == "single" and meta["recorded_by_port"] == 1
              and meta["game_id"] == game_id and meta["frames"] == sh["frames"])
        with open(saved["rp-Vegeta"]["json"]) as f:
            meta_v = json.load(f)
        check("the other player's copy says the same (recorded from port 2, mode from the host)",
              meta_v["players"] == meta["players"] and meta_v["wins"] == meta["wins"]
              and meta_v["recorded_by_port"] == 2 and meta_v["mode"] == "single")
        for inst in (host, vegeta):
            inst.send("quit")
            inst.proc.wait(timeout=20)

        # Playback: from the start state to the end of the inputs, then the game stops by itself.
        play = Instance("rp-play", [exe, *common, "--sparking", "-u", os.path.join(work, "rp-host"),
                                    "--nand", os.path.join(work, "rp-nand-host"), "--local-players", "2",
                                    "--replay", sh["dtm"], "-e", dol])
        insts.append(play)
        play.send("hello")
        st = play.wait_for("replay_started", timeout=30)
        check(f"replay starts ({st['frames']} frames)", st["frames"] == sh["frames"])
        play.wait_for("state_applied", timeout=30)
        end = play.wait_for("replay_ended", timeout=120)
        check("replay plays to its end and stops, like a demo", end["frames"] == sh["frames"])
        play.wait_for("exit", timeout=30)
    finally:
        for inst in insts:
            if inst.proc.poll() is None:
                inst.proc.kill()


def local_replay_check(exe, dol, work, game_id):
    """Player Match recordings (the launcher's Record matches: kept on that PC): switched on in
    the lobby with the record_replays command, a Player Match (no sets) is saved when the game
    stops, marked kind player_match with no winner; switched off, the next game isn't recorded.
    Buffer Training is never recorded."""
    print("netplay: Player Match recordings (local)")
    common = ["-p", "headless", "-v", "Null"]
    FULL = "42C80000"
    HP1, HP2 = "80001100", "80001104"

    def setup(name):
        d = os.path.join(work, "lr-" + name)
        os.makedirs(os.path.join(d, "Config"), exist_ok=True)
        os.makedirs(os.path.join(d, "GameSettings"), exist_ok=True)
        with open(os.path.join(d, "Config", "Dolphin.ini"), "w") as f:
            f.write("[NetPlay]\nTraversalChoice = direct\nHostPort = 26351\nSyncSaves = False\n"
                    "[Analytics]\nPermissionAsked = True\nEnabled = False\n")
        with open(os.path.join(d, "GameSettings", f"{game_id}.ini"), "w") as f:
            f.write("[Sparking.Watch]\np1_health_pct = f32 0x80001100\np2_health_pct = f32 0x80001104\n")
        return ["-u", d, "--nand", os.path.join(work, "lr-nand-" + name), "--test-hooks"]

    local = os.path.join(work, "lr-local-replays")
    host = Instance("lr-host", [exe, *common, *setup("host"), "--netplay-host", dol, "--netplay-direct",
                                "--mode", "single", "--nickname", "Goku", "--automap", "gc"])
    insts = [host]

    def count(inst, event, pred=lambda e: True):
        return len([e for e in list(inst.history) if e["event"] == event and pred(e)])

    def play_round_and_stop():
        host.send("start")
        for inst in (host, vegeta):
            n = count(inst, "game_started")
            deadline = time.time() + 40
            while count(inst, "game_started") <= n - 1 and time.time() < deadline:
                time.sleep(0.1)
            inst.wait_for("game_started", timeout=40)
        for addr in (HP1, HP2):
            for inst in (host, vegeta):
                inst.send(f"poke {addr} {FULL}")
                inst.wait_for("poked", lambda e: e["address"] == addr)
        time.sleep(2)
        host.send("stop")
        for inst in (host, vegeta):
            inst.wait_for("game_stopped", timeout=30)

    try:
        host.send("hello")
        host.wait_for("lobby_ready")
        vegeta = Instance("lr-Vegeta", [exe, *common, *setup("Vegeta"), "--netplay-join", "127.0.0.1:26351",
                                        "--netplay-game", dol, "--nickname", "Vegeta"])
        insts.append(vegeta)
        vegeta.send("hello")
        host.seen("players", lambda e: len(e["players"]) == 2 and
                  all(p["save_status"] == "ok" for p in e["players"] if not p["is_host"]), timeout=20)

        host.send(f"record_replays {local}")
        check("record_replays switches recording on in the lobby",
              host.wait_for("record_replays")["enabled"] is True)
        play_round_and_stop()
        saved = host.seen("replay_saved", timeout=30)
        with open(saved["json"]) as f:
            meta = json.load(f)
        check(f"a Player Match is kept when it's stopped (no set result) {meta.get('kind')} {meta.get('winner')!r}",
              os.path.isfile(saved["dtm"]) and os.path.isfile(saved["dtm"] + ".sav")
              and meta["kind"] == "player_match" and meta["winner"] == "" and meta["players"] == ["Goku", "Vegeta"]
              and os.path.dirname(saved["dtm"]) == local)
        check("only the player who switched it on records", count(vegeta, "replay_saved") == 0)

        host.send("record_replays off")
        check("record_replays off", host.wait_for("record_replays", lambda e: e["enabled"] is False)["enabled"] is False)
        files = len(os.listdir(local))
        play_round_and_stop()
        time.sleep(2)
        check("switched off: the next game isn't recorded",
              count(host, "replay_saved") == 1 and len(os.listdir(local)) == files)
        for inst in (host, vegeta):
            inst.send("quit")
            inst.proc.wait(timeout=20)
    finally:
        for inst in insts:
            if inst.proc.poll() is None:
                inst.proc.kill()


def rollback_test_check(exe, work):
    """--rollback-test: a program that changes memory every instant (a counter) with a Gecko
    code on rewinds and re-runs to exactly the same memory every time; a change from outside the
    game (a poke) during a test is caught at its address; the times and the log are reported."""
    print("rollback test mode")
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "gecko"))
    from asm import Prog, li, lis, ori, addi, lwz, stw
    p = Prog()
    p(lis(1, 0x8000)); p(ori(1, 1, 0x4000))
    p(lis(5, 0x8000)); p(ori(5, 5, 0x2000))
    p.label("loop")
    p(lwz(4, 0, 5)); p(addi(4, 4, 1)); p(stw(4, 0, 5))
    p.b("loop")
    code = b"".join(struct.pack(">I", w) for w in p.words())
    header = bytearray(0x100)
    struct.pack_into(">I", header, 0x00, 0x100)
    struct.pack_into(">I", header, 0x48, 0x80003100)
    struct.pack_into(">I", header, 0x90, len(code))
    struct.pack_into(">I", header, 0xE0, 0x80003100)
    dol = os.path.join(work, "counter.dol")
    with open(dol, "wb") as f:
        f.write(bytes(header) + code)
    u = os.path.join(work, "rbtest")
    os.makedirs(os.path.join(u, "Config"), exist_ok=True)
    log = os.path.join(work, "rbtest.jsonl")
    probe = Instance("rbtest-id", [exe, "-p", "headless", "-v", "Null", "--sparking", "-u", u, "-e", dol])
    probe.send("hello")
    gid = probe.seen("game_info")["game_id"]
    probe.send("quit")
    probe.proc.wait(timeout=20)
    os.makedirs(os.path.join(u, "GameSettings"), exist_ok=True)
    with open(os.path.join(u, "GameSettings", f"{gid}.ini"), "w") as f:
        f.write("[Gecko]\n$Test Code [Sparking]\n04001200 12345678\n")
    inst = Instance("rbtest", [exe, "-p", "headless", "-v", "Null", "--sparking", "-u", u, "--test-hooks",
                               "--gecko", "Test Code",
                               "--rollback-test", "4", "--rollback-gap", "10", "--rollback-log", log,
                               "--rollback-trace", "80001100", "--rollback-diagnose",
                               "-C", "Graphics.Settings.SaveTextureCacheToState=False", "-e", dol])
    try:
        inst.send("hello")
        ga = inst.seen("gecko_active")
        check(f"a Gecko code is on during the test {ga['codes']}", ga["codes"] == ["Test Code"])
        st = inst.seen("rollback_test", timeout=30)
        check(f"rollback test started ({st['fields']} fields, every {st['gap']}, graphics in states: "
              f"{st['gpu_state']})", st["fields"] == 4 and st["gpu_state"] is False)
        s = inst.wait_for("rollback_test_stats", lambda e: e["cycles"] >= 15, timeout=120)
        check(f"every rewind re-runs to the same memory ({s['cycles']} tests, {s['mismatches']} mismatches)",
              s["mismatches"] == 0)
        check(f"times measured: save {s['save_ms']} ms, load {s['load_ms']} ms, re-run "
              f"{s['rerun_ms_per_field']} ms/field, state {s['state_kb']} KB",
              s["save_ms"] > 0 and s["load_ms"] > 0 and s["rerun_ms_per_field"] > 0 and s["state_kb"] > 0)
        # Poke until one lands between a save and its compare (timing varies with the PC).
        deadline = time.time() + 60
        i = 0
        while time.time() < deadline and not any(e["event"] == "rollback_mismatch" for e in list(inst.history)):
            inst.send(f"poke 80001100 {i:08X}")
            i += 1
            time.sleep(0.03)
        m = inst.seen("rollback_mismatch", timeout=10)
        check(f"a change from outside the game is caught at its address {m['mem1']}",
              any(r["address"] == "0x80001100" for r in m["mem1"]))
        check("--rollback-diagnose: the mismatch says where the runs parted "
              f"({m.get('first_divergence', {}).get('first_run_entries')} entries logged)",
              "first_divergence" in m and "gpu_copies_divergence" in m)
        tr = [t for t in m["trace"] if t["address"] == "0x80001100"]
        check(f"the traced word field by field: first run {tr[0]['first_run'] if tr else '-'}, "
              f"re-run {tr[0]['re_run'] if tr else '-'}",
              # Equal traces: the poke landed after the last field's sample, before the compare.
              bool(tr) and len(tr[0]["first_run"]) == 4 and len(tr[0]["re_run"]) == 4)
        inst.send("quit")
        inst.proc.wait(timeout=20)
        with open(log) as f:
            lines = [json.loads(l) for l in f if l.strip()]
        check("no Dolphin warnings during the test", not any(e["event"] == "alert" and "hidapi" not in e.get("text", "")
                                                             for e in inst.history))
        check("everything is in the results log", any(l["event"] == "rollback_mismatch" for l in lines)
              and any(l["event"] == "rollback_test_stats" for l in lines))
    finally:
        if inst.proc.poll() is None:
            inst.proc.kill()


def rollback_ios_check(exe, work):
    """--rollback-test on a Wii program that opens and closes an IOS device over and over: a
    rewind must give the re-run the same file descriptors (a state load used to leave the fds
    opened after the save taken, so the re-run's open got another one: BT3's play_rec.dat)."""
    print("rollback test mode: IOS file descriptors")
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "gecko"))
    from asm import Prog, li, lis, ori, addi, lwz, stw

    def andi_(ra, rs, i):
        return (28 << 26) | (rs << 21) | (ra << 16) | (i & 0xFFFF)
    p = Prog()
    p(lis(1, 0x8000)); p(ori(1, 1, 0x4000))
    p(lis(9, 0xCD00)); p(lis(5, 0x8000)); p(ori(5, 5, 0x2000)); p(li(6, 0x2000))
    p(lis(8, 0x4000)); p(lis(7, 0x8000))
    p(li(3, 6)); p(stw(3, 4, 9)); p(stw(8, 0x30, 9))   # clear the ack / reply left from boot
    n = [0]

    def call(setup):   # send the request at 0x2000, wait for its reply (clearing the ack)
        setup()
        p(stw(6, 0, 9)); p(li(3, 1)); p(stw(3, 4, 9))
        k = n[0]
        n[0] += 1
        p.label(f"w{k}"); p(lwz(3, 4, 9))
        p(andi_(10, 3, 2)); p.bc("eq", f"n{k}"); p(li(10, 2)); p(stw(10, 4, 9)); p(stw(8, 0x30, 9))
        p.label(f"n{k}"); p(andi_(10, 3, 4)); p.bc("eq", f"w{k}")
        p(li(3, 4)); p(stw(3, 4, 9)); p(stw(8, 0x30, 9))

    def open_():   # open("/dev/fs")
        p(li(3, 1)); p(stw(3, 0, 5)); p(li(3, 0)); p(stw(3, 4, 5)); p(stw(3, 8, 5))
        p(li(3, 0x2100)); p(stw(3, 0xC, 5)); p(li(3, 0)); p(stw(3, 0x10, 5))

    def close_():
        p(li(3, 2)); p(stw(3, 0, 5)); p(stw(4, 8, 5))
    p.label("loop")
    call(open_)
    p(lwz(4, 4, 5)); p(stw(4, 0x2300, 7))                          # the fd IOS gave
    p(lwz(3, 0x2304, 7)); p(addi(3, 3, 1)); p(stw(3, 0x2304, 7))   # opens done
    call(close_)
    p.b("loop")
    p(0x7C13FBA6)   # mtspr HID4 (never run): makes Dolphin boot it as a Wii program
    code = b"".join(struct.pack(">I", w) for w in p.words())
    code = code.ljust((len(code) + 31) // 32 * 32, b"\0")
    data = b"/dev/fs\0".ljust(32, b"\0")
    header = bytearray(0x100)
    for o, v in ((0x00, 0x100), (0x48, 0x80003100), (0x90, len(code)), (0x1C, 0x100 + len(code)),
                 (0x64, 0x80002100), (0xAC, len(data)), (0xE0, 0x80003100)):
        struct.pack_into(">I", header, o, v)
    dol = os.path.join(work, "ios_open_close.dol")
    with open(dol, "wb") as f:
        f.write(bytes(header) + code + data)
    u = os.path.join(work, "rbios")
    os.makedirs(os.path.join(u, "Config"), exist_ok=True)
    log = os.path.join(work, "rbios.jsonl")
    inst = Instance("rbios", [exe, "-p", "headless", "-v", "Null", "--sparking", "-u", u, "--test-hooks",
                              "--rollback-test", "4", "--rollback-gap", "10", "--rollback-log", log,
                              "-C", "Graphics.Settings.SaveTextureCacheToState=False", "-e", dol])
    try:
        inst.send("hello")
        inst.seen("rollback_test", timeout=30)
        s = inst.wait_for("rollback_test_stats", lambda e: e["cycles"] >= 30, timeout=120)
        inst.send("peek 80002304")
        opens = int(inst.seen("peek")["value"], 16)
        check(f"the program keeps opening and closing /dev/fs ({opens} times)", opens > 1000)
        bad = [e for e in inst.history if e["event"] == "rollback_mismatch"]
        check(f"every rewind gives the same file descriptors ({s['cycles']} tests, {s['mismatches']} mismatches"
              + (f": {bad[0].get('first_divergence', {}).get('re_run')}" if bad else "") + ")",
              s["mismatches"] == 0)
        check(f"saves copy only the changed memory pages (tracking: {s['memory_tracking']}, "
              f"{s['pages_saved']} pages per save, state {s['state_kb']} KB, save {s['save_ms']} ms, "
              f"load {s['load_ms']} ms)",
              s["memory_tracking"] is True and int(s["pages_saved"]) < 1000 and s["state_kb"] < 20000)
        check(f"every rewind restores MEM1 + MEM2 exactly as at the save ({s['restore_errors']} wrong pages)",
              s["restore_errors"] == 0)
        inst.send("quit")
        inst.proc.wait(timeout=20)
    finally:
        if inst.proc.poll() is None:
            inst.proc.kill()


def rollback_fs_check(exe, work):
    """--rollback-test on a Wii program that keeps creating /tmp/sparking.bin, holding it a while,
    deleting it and waiting: rollback states skip an unchanged /tmp on load, so a rewind across a
    create or a delete must still bring /tmp back (else the re-run's create / delete answers
    differently)."""
    print("rollback test mode: the Wii file system's /tmp across rewinds")
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "gecko"))
    from asm import Prog, li, lis, ori, addi, lwz, stw, mtctr

    def andi_(ra, rs, i):
        return (28 << 26) | (rs << 21) | (ra << 16) | (i & 0xFFFF)
    p = Prog()
    p(lis(1, 0x8000)); p(ori(1, 1, 0x4000))
    p(lis(9, 0xCD00)); p(lis(5, 0x8000)); p(ori(5, 5, 0x2000)); p(li(6, 0x2000))
    p(lis(8, 0x4000)); p(lis(7, 0x8000))
    p(li(3, 6)); p(stw(3, 4, 9)); p(stw(8, 0x30, 9))   # clear the ack / reply left from boot
    n = [0]

    def call(setup):   # send the request at 0x2000, wait for its reply (clearing the ack)
        setup()
        p(stw(6, 0, 9)); p(li(3, 1)); p(stw(3, 4, 9))
        k = n[0]
        n[0] += 1
        p.label(f"w{k}"); p(lwz(3, 4, 9))
        p(andi_(10, 3, 2)); p.bc("eq", f"n{k}"); p(li(10, 2)); p(stw(10, 4, 9)); p(stw(8, 0x30, 9))
        p.label(f"n{k}"); p(andi_(10, 3, 4)); p.bc("eq", f"w{k}")
        p(li(3, 4)); p(stw(3, 4, 9)); p(stw(8, 0x30, 9))

    def open_():   # open("/dev/fs")
        p(li(3, 1)); p(stw(3, 0, 5)); p(li(3, 0)); p(stw(3, 4, 5)); p(stw(3, 8, 5))
        p(li(3, 0x2100)); p(stw(3, 0xC, 5)); p(li(3, 0)); p(stw(3, 0x10, 5))

    def ioctl(num, inbuf, insize):
        def setup():
            p(li(3, 6)); p(stw(3, 0, 5)); p(li(3, 0)); p(stw(3, 4, 5)); p(stw(20, 8, 5))
            p(li(3, num)); p(stw(3, 0xC, 5)); p(li(3, inbuf)); p(stw(3, 0x10, 5))
            p(li(3, insize)); p(stw(3, 0x14, 5)); p(li(3, 0)); p(stw(3, 0x18, 5)); p(stw(3, 0x1C, 5))
        return setup
    call(open_)
    p(lwz(20, 4, 5))   # the /dev/fs fd
    p.label("loop")
    call(ioctl(9, 0x2400, 0x4C))                        # CreateFile /tmp/sparking.bin
    p(lwz(4, 4, 5)); p(stw(4, 0x2300, 7))
    p(lis(11, 0x80)); p(mtctr(11)); p.label("d1"); p.bc("dnz", "d1")   # keep it a while
    call(ioctl(7, 0x2500, 0x40))                        # Delete it
    p(lwz(4, 4, 5)); p(stw(4, 0x2304, 7))
    p(lwz(3, 0x2308, 7)); p(addi(3, 3, 1)); p(stw(3, 0x2308, 7))
    p(lis(11, 0x80)); p(mtctr(11)); p.label("d2"); p.bc("dnz", "d2")   # and go without it
    p.b("loop")
    p(0x7C13FBA6)   # mtspr HID4 (never run): makes Dolphin boot it as a Wii program
    code = b"".join(struct.pack(">I", w) for w in p.words())
    code = code.ljust((len(code) + 31) // 32 * 32, b"\0")
    path = b"/tmp/sparking.bin".ljust(64, b"\0")
    data = bytearray(0x480)
    data[0:8] = b"/dev/fs\0"
    attr = struct.pack(">IH", 0, 0) + path + bytes([3, 3, 3, 0])   # owner, group, path, modes
    data[0x300:0x300 + len(attr)] = attr   # 0x80002400
    data[0x400:0x440] = path               # 0x80002500
    header = bytearray(0x100)
    for o, v in ((0x00, 0x100), (0x48, 0x80003100), (0x90, len(code)), (0x1C, 0x100 + len(code)),
                 (0x64, 0x80002100), (0xAC, len(data)), (0xE0, 0x80003100)):
        struct.pack_into(">I", header, o, v)
    dol = os.path.join(work, "fs_tmp.dol")
    with open(dol, "wb") as f:
        f.write(bytes(header) + code + bytes(data))
    u = os.path.join(work, "rbfs")
    os.makedirs(os.path.join(u, "Config"), exist_ok=True)
    inst = Instance("rbfs", [exe, "-p", "headless", "-v", "Null", "--sparking", "-u", u, "--test-hooks",
                             "--rollback-test", "4", "--rollback-gap", "10",
                             "-C", "Graphics.Settings.SaveTextureCacheToState=False", "-e", dol])
    try:
        inst.send("hello")
        inst.seen("rollback_test", timeout=30)
        s = inst.wait_for("rollback_test_stats", lambda e: e["cycles"] >= 40, timeout=180)
        peeks = {}
        for a in ("80002300", "80002304", "80002308"):
            inst.send(f"peek {a}")
            peeks[a] = int(inst.seen("peek", lambda e, a=a: e["address"] == a)["value"], 16)
        check(f"the program keeps creating and deleting /tmp/sparking.bin ({peeks['80002308']} times, "
              f"last results {peeks['80002300']:#x} / {peeks['80002304']:#x})",
              peeks["80002308"] > 20 and peeks["80002300"] == 0 and peeks["80002304"] == 0)
        check(f"every rewind brings /tmp back as it was ({s['cycles']} tests, {s['mismatches']} mismatches)",
              s["mismatches"] == 0)
        inst.send("quit")
        inst.proc.wait(timeout=20)
    finally:
        if inst.proc.poll() is None:
            inst.proc.kill()


def rollback_gpu_check(exe, work):
    """--rollback-test on a program that keeps drawing through the GPU FIFO: re-runs skip the
    vertex loading and drawing (nobody sees those frames), drawing comes back after every re-run,
    and nothing comes out different; --rollback-draw draws them again."""
    print("rollback test mode: skipping the drawing in re-runs")
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "gecko"))
    from asm import Prog, li, lis, ori, addi, lwz, stw, mtctr, D

    def stb(r, d, ra):
        return D(38, r, ra, d)

    def sth(r, d, ra):
        return D(44, r, ra, d)
    p = Prog()
    p(lis(1, 0x8000)); p(ori(1, 1, 0x4000)); p(lis(9, 0xCC00))
    p(lis(3, 0x0040)); p(stw(3, 0x300C, 9)); p(stw(3, 0x3014, 9))   # PI FIFO base / write pointer
    p(lis(3, 0x0050)); p(addi(3, 3, -32)); p(stw(3, 0x3010, 9))      # PI FIFO end
    for off, val in ((0x20, 0), (0x22, 0x40), (0x24, -32), (0x26, 0x4F), (0x28, 0), (0x2A, 8),
                     (0x2C, 0x4000), (0x2E, 0), (0x30, 0), (0x32, 0), (0x34, 0), (0x36, 0x40),
                     (0x38, 0), (0x3A, 0x40), (0x02, 0x11)):
        p(li(3, val)); p(sth(3, off, 9))   # CP FIFO: the same memory; GP read + linked mode
    p(lis(8, 0xCC00)); p(ori(8, 8, 0x8000))   # gather pipe
    for reg, val in ((0x50, 0x200), (0x70, 0x9)):   # VCD: position direct; VAT 0: xyz floats
        p(li(3, 8)); p(stb(3, 0, 8)); p(li(3, reg)); p(stb(3, 0, 8)); p(li(3, val)); p(stw(3, 0, 8))
    p(lis(5, 0x3F80)); p(lis(7, 0x8000))
    p.label("loop")
    p(li(3, 0x90)); p(stb(3, 0, 8)); p(li(3, 300)); p(sth(3, 0, 8))   # draw 100 triangles
    p(li(4, 300)); p(mtctr(4))
    p.label("v"); p(stw(5, 0, 8)); p(stw(5, 0, 8)); p(stw(5, 0, 8)); p.bc("dnz", "v")
    p(lwz(3, 0x2304, 7)); p(addi(3, 3, 1)); p(stw(3, 0x2304, 7))      # batches sent
    p(lis(6, 0x0001)); p(mtctr(6)); p.label("d"); p.bc("dnz", "d")     # pause
    p.b("loop")
    code = b"".join(struct.pack(">I", w) for w in p.words())
    code = code.ljust((len(code) + 31) // 32 * 32, b"\0")
    header = bytearray(0x100)
    for o, v in ((0x00, 0x100), (0x48, 0x80003100), (0x90, len(code)), (0xE0, 0x80003100)):
        struct.pack_into(">I", header, o, v)
    dol = os.path.join(work, "gx_draw.dol")
    with open(dol, "wb") as f:
        f.write(bytes(header) + code)

    def run(name, extra):
        u = os.path.join(work, name)
        os.makedirs(os.path.join(u, "Config"), exist_ok=True)
        inst = Instance(name, [exe, "-p", "headless", "-v", "Null", "--sparking", "-u", u,
                               "--rollback-test", "4", "--rollback-gap", "10", *extra, "-e", dol])
        try:
            inst.send("hello")
            st = inst.seen("rollback_test", timeout=30)
            first = inst.wait_for("rollback_test_stats", lambda e: e["cycles"] >= 5, timeout=120)
            last = inst.wait_for("rollback_test_stats", lambda e: e["cycles"] >= 25, timeout=120)
            alerts = [e for e in inst.history if e["event"] == "alert" and "hidapi" not in e.get("text", "")]
            inst.send("quit")
            inst.proc.wait(timeout=20)
            return st, first, last, alerts
        finally:
            if inst.proc.poll() is None:
                inst.proc.kill()
    st, first, last, alerts = run("rbgx", [])
    check(f"re-runs skip the drawing by default (skip_draw: {st.get('skip_draw')}, diagnose: "
          f"{st.get('diagnose')})", st.get("skip_draw") is True and st.get("diagnose") is False)
    check(f"the GPU skipped the re-runs' vertex batches ({last['draws_skipped']} skipped, "
          f"{last['draws']} drawn)", last["draws_skipped"] > 0)
    check(f"drawing comes back after re-runs ({first['draws']} -> {last['draws']} drawn)",
          last["draws"] > first["draws"])
    check(f"nothing comes out different ({last['cycles']} tests, {last['mismatches']} mismatches)",
          last["mismatches"] == 0)
    check("no GPU errors", not alerts)
    check(f"tracked saves with the GPU writing its FIFO into memory ({last['pages_saved']} pages per save, "
          f"{last['write_faults_per_field']} write faults per field, {last['restore_errors']} wrong pages)",
          last["memory_tracking"] is True and int(last["pages_saved"]) > 0 and last["restore_errors"] == 0)
    check(f"rewinds keep the compiled code (code thrown away {first['jit_clears']} -> "
          f"{last['jit_clears']} times; a state load used to throw it all away)",
          last["jit_clears"] == first["jit_clears"])
    st, first, last, alerts = run("rbgx-hist", ["--rollback-history", "--rollback-test", "8"])
    check(f"rewinds through 7 newer memory snapshots come back exact ({last['cycles']} tests, "
          f"{last['restore_errors']} wrong pages, {last['mismatches']} mismatches)",
          last["restore_errors"] == 0 and last["mismatches"] == 0 and int(last["pages_restored"]) > 0
          and not alerts)
    st, first, last, alerts = run("rbgx-full", ["--rollback-full-copy"])
    check(f"--rollback-full-copy copies everything ({last['state_kb']} KB states, {last['mismatches']} "
          "mismatches)", st.get("memory_tracking") is False and last["state_kb"] > 40000
          and last["mismatches"] == 0 and not alerts)
    st, first, last, alerts = run("rbgx-draw", ["--rollback-draw"])
    check(f"--rollback-draw draws the re-runs ({last['draws_skipped']} skipped, {last['mismatches']} "
          "mismatches)", st.get("skip_draw") is False and last["draws_skipped"] == 0
          and last["mismatches"] == 0 and not alerts)


def neocode_check(exe, work):
    """NEOcode (hidden netcode): host + joiner on a Wii program that keeps folding both
    controllers' SI input into memory, with changing test inputs and 150 ms of fake lag: inputs get
    guessed, wrong guesses rewind and re-run, the final-state checksums both players exchange all
    match, the watch events (held until final) come out identical on both sides, and a change
    from outside the game shows up as a checksum mismatch."""
    print("netplay: NEOcode")
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "gecko"))
    from asm import Prog, li, lis, ori, addi, lwz, stw, mtctr

    def mullw(d, a, b):
        return (31 << 26) | (d << 21) | (a << 16) | (b << 11) | (235 << 1)

    def add(d, a, b):
        return (31 << 26) | (d << 21) | (a << 16) | (b << 11) | (266 << 1)

    def xor(a, s_, b):
        return (31 << 26) | (s_ << 21) | (a << 16) | (b << 11) | (316 << 1)
    p = Prog()
    p(lis(1, 0x8000)); p(ori(1, 1, 0x4000)); p(lis(9, 0xCC00)); p(ori(9, 9, 0x6400))
    p(lis(7, 0x8000)); p(li(12, 33))
    p.label("loop")
    p(lwz(3, 0x2000, 7))   # acc = acc * 33 + in0_hi ^ in0_lo + in1_hi ^ in1_lo
    p(lwz(4, 0x04, 9)); p(lwz(5, 0x08, 9)); p(lwz(6, 0x10, 9)); p(lwz(8, 0x14, 9))
    p(mullw(3, 3, 12)); p(add(3, 3, 4)); p(xor(3, 3, 5)); p(add(3, 3, 6)); p(xor(3, 3, 8))
    p(stw(3, 0x2000, 7))
    p(lwz(3, 0x2004, 7)); p(addi(3, 3, 1)); p(stw(3, 0x2004, 7))
    p(stw(4, 0x2010, 7)); p(stw(6, 0x2014, 7))   # each port's latest input (watched)
    p(lis(11, 0x0001)); p(mtctr(11)); p.label("d"); p.bc("dnz", "d")
    p.b("loop")
    p(0x7C13FBA6)   # mtspr HID4 (never run): a Wii program
    code = b"".join(struct.pack(">I", w) for w in p.words())
    code = code.ljust((len(code) + 31) // 32 * 32, b"\0")
    header = bytearray(0x100)
    for o, v in ((0x00, 0x100), (0x48, 0x80003100), (0x90, len(code)), (0xE0, 0x80003100)):
        struct.pack_into(">I", header, o, v)
    d = os.path.join(work, "neocode")
    os.makedirs(d, exist_ok=True)
    dol = os.path.join(d, "pads.dol")
    with open(dol, "wb") as f:
        f.write(bytes(header) + code)
    common = ["-p", "headless", "-v", "Null"]

    def user(name):
        u = os.path.join(d, name)
        os.makedirs(os.path.join(u, "Config"), exist_ok=True)
        os.makedirs(os.path.join(u, "GameSettings"), exist_ok=True)
        with open(os.path.join(u, "GameSettings", "ID-pads.ini"), "w") as f:
            # Per-port codes like the splitscreen removers: the same address, a different value
            # per port. (This program never runs the code handler; the poke below plays that part.)
            f.write("[Gecko]\n$Port Code P1\n04100100 00000000\n$Port Code P2\n04100100 00000001\n"
                    "[Sparking.Watch]\np1_in = u32 0x80002010\np2_in = u32 0x80002014\n")
        with open(os.path.join(u, "Config", "Dolphin.ini"), "w") as f:
            f.write("[NetPlay]\nTraversalChoice = direct\nHostPort = 26410\nSyncSaves = False\n"
                    "[Analytics]\nPermissionAsked = True\nEnabled = False\n")
        return u
    host = Instance("neo-host", [exe, *common, "-u", user("host"), "--netplay-host", dol, "--nickname", "Goku",
                                 "--automap", "gc", "--netplay-direct", "--test-hooks", "--input-display", "on",
                                 "--netplay-gecko", "1=Port Code P1", "--netplay-gecko", "2=Port Code P2"])
    joiner = None
    try:
        host.send("hello")
        host.wait_for("room", lambda e: e["state"] == "ready")
        joiner = Instance("neo-joiner", [exe, *common, "-u", user("joiner"), "--netplay-join", "127.0.0.1:26410",
                                         "--netplay-game", dol, "--nickname", "Vegeta", "--test-hooks",
                                         "--netplay-gecko", "1=Port Code P1", "--netplay-gecko", "2=Port Code P2"])
        joiner.send("hello")
        host.wait_for("players", lambda e: len(e["players"]) == 2 and all(x["gc_slot"] > 0 for x in e["players"]),
                      timeout=30)
        joiner.send("netcode neocode")
        check("only the host can switch the netcode", joiner.wait_for("error")["code"] == "host_only")
        host.send("buffer 2")   # a real pad buffer: NEOcode must keep it at 2, not add 2 per poll
        host.send("netcode neocode")
        check("the host switches to NEOcode", host.wait_for("netcode")["mode"] == "neocode")
        check("the joiner is told", joiner.seen("netcode", timeout=10)["mode"] == "neocode")
        host.send("start force")
        for inst in (host, joiner):
            inst.seen("game_started", timeout=40)
            check(f"{inst.name}: NEOcode on for the match", inst.seen("neocode", timeout=10)["state"] == "on")
        host.send("netcode delay")
        check("the netcode can't change during a match", host.wait_for("error")["code"] == "game_running")
        for inst, seed in ((host, 1), (joiner, 2)):
            inst.send(f"test_input {seed}")
            inst.send("test_lag 150")
        # Time sync: the joiner's inputs come in far too late to guess past (here: 400 ms of fake
        # lag, as when its PC can't keep full speed): the host waits for them on most fields, so
        # it runs a little slower (98.5%); once they're on time again it goes back to full speed.
        # (Not judged in the first 5 s of a match.)
        joiner.send("test_lag 400")
        slow = host.wait_for("neocode_sync", lambda e: e["slow"], timeout=40)
        check(f"time sync: the host slows down while it waits on most fields ({slow['stalls']} waits in a second)",
              slow["stalls"] >= 15)
        joiner.send("test_lag 0")
        back = host.wait_for("neocode_sync", lambda e: not e["slow"], timeout=40)
        joiner.send("test_lag 150")
        check("time sync: back to full speed once the waits stop", not back["slow"])
        for inst in (host, joiner):
            inst.wait_for("neocode_check", timeout=120)
            inst.wait_for("neocode_check", timeout=120)
            inst.wait_for("neocode_check", timeout=120)
        # Input history bar: the local player's inputs as the game got them, newest first.
        host.send("input_display dump")
        hist = host.wait_for("input_history")
        ent = hist["entries"]
        check(f"input history: on, records the local inputs ({len(ent)} entries, newest "
              f"{ent[:1]})", hist["enabled"] and len(ent) >= 10
              and all(e["frames"] >= 1 for e in ent) and len({(e["dir"], tuple(e["buttons"]), e["dpad"])
                                                              for e in ent}) >= 5
              and any(e["buttons"] for e in ent) and any(e["dir"] != 5 for e in ent))
        check("input history: only buttons the pattern presses",
              all(set(e["buttons"]) <= {"A", "B", "X", "Y"} for e in ent))
        host.send("input_display off")
        check("input_display off", host.wait_for("input_display")["enabled"] is False)
        host.send("input_display toggle")
        check("input_display toggle -> on", host.wait_for("input_display")["enabled"] is True)
        host.send("input_display clear")
        host.send("input_display dump")
        check("input_display clear empties it", len(host.wait_for("input_history")["entries"]) <= 2)
        check("online: the other port's history isn't allowed",
              host.seen("input_display", lambda e: e["other_allowed"] is False)["other"] is False)
        joiner.send("input_display_other on")
        check("online: switching the opponent's history on is refused",
              joiner.wait_for("error")["code"] == "not_allowed_online")
        for cmd in ("aspect toggle", "textures_cycle Buttons", "textures Graphics=Legacy"):
            host.send(cmd)
            err = host.wait_for("error")
            check(f"netplay battle: '{cmd}' locked (no F1-F3 switching) {err['code']}",
                  err["code"] == "not_allowed_in_netplay")
        host.send("input_display sideways")
        check("bad input_display argument rejected", host.wait_for("error")["code"] == "bad_argument")
        # The player list (ping / jitter) keeps coming during the match (rollback match logs).
        host.wait_for("players", lambda e: e.get("in_game"), timeout=10)
        joiner.wait_for("players", lambda e: e.get("in_game"), timeout=10)
        check("ping / jitter reported during the match", True)
        caps = [e["max_rewind"] for e in host.history if e["event"] == "neocode" and "max_rewind" in e]
        check(f"rewind cap reported and in range ({sorted(set(caps))})", caps and all(3 <= c <= 12 for c in caps))
        # The automatic minimum buffer: both PCs' re-run speed reaches the host.
        speed = host.wait_for("neocode_speed", lambda e: len(e["players"]) == 2, timeout=60)
        check(f"neocode_speed: both players' re-run speed ({speed['players']}, R {speed['rollback_fields']}, "
              f"budget {speed['budget_ms']} ms)", 1 <= speed["rollback_fields"] <= 6 and speed["budget_ms"] == 34
              and all(float(p["ms_per_field"]) > 0 for p in speed["players"]))
        host.send("neo_budget 150")
        nb = host.wait_for("neo_budget")
        check(f"neo_budget changes the rewind budget (R {nb['rollback_fields']})",
              nb["ms"] == 150 and nb["rollback_fields"] >= speed["rollback_fields"])
        host.send("neo_budget 5")
        check("neo_budget out of range refused", host.wait_for("error")["code"] == "bad_argument")
        host.send("neo_budget 34")
        host.wait_for("neo_budget")
        seqs = {}
        for inst in (host, joiner):
            stats = [e for e in inst.history if e["event"] == "neocode" and "rollbacks" in e][-1]
            checks = [e for e in inst.history if e["event"] == "neocode_check"]
            queued = [e["queued"] for e in inst.history if e["event"] == "neocode" and "queued" in e]
            check(f"{inst.name}: inputs don't pile up (most queued per stats: {queued})",
                  len(queued) >= 3 and max(queued) <= 12)
            check(f"{inst.name}: re-run time reported ({stats.get('resim_ms')} ms)", "resim_ms" in stats)
            check(f"{inst.name}: re-runs skip the saves nothing can rewind to "
                  f"({stats.get('saves_skipped')} skipped, {stats['rollback_fields']} fields re-run)",
                  stats.get("saves_skipped", 0) > 0)
            check(f"{inst.name}: wrong guesses are rewound and re-run ({stats['wrong_guesses']} wrong of "
                  f"{stats['guesses']} guesses, {stats['rollbacks']} rewinds, R {stats['r']})",
                  stats["wrong_guesses"] > 0 and stats["rollbacks"] > 0)
            check(f"{inst.name}: the final states match the other player's ({len(checks)} checksums at fields "
                  f"{[c['field'] for c in checks]})", len(checks) >= 3 and all(c["match"] for c in checks))
            seqs[inst.name] = [(e["name"], e["value"]) for e in inst.history if e["event"] == "watch"]
        a, b = seqs["neo-host"], seqs["neo-joiner"]
        n = min(len(a), len(b))
        check(f"what the game did comes out the same on both sides, guesses never leak ({n} watch events)",
              n > 50 and a[:n] == b[:n])
        # The Gecko code area differs between the players by design (each runs its own port's
        # splitscreen remover): a change there on one side only isn't a desync.
        # Same for what the per-port codes write in the game's own memory.
        for i in range(20):
            host.send(f"poke 80001900 {0x0BADC0DE + i:08X}")
            host.send(f"poke 80100100 {0x0BADF00D + i:08X}")
            time.sleep(0.1)
        after = [joiner.wait_for("neocode_check", timeout=120) for _ in range(2)]
        check(f"a different Gecko code area / port code target isn't called a desync (fields "
              f"{[c['field'] for c in after]})", all(c["match"] for c in after))
        # The host's game goes its own way. (Its rewinds take back a change made after the save they
        # go back to, so keep changing it for a moment: one change gets saved and stays.)
        for i in range(20):
            host.send(f"poke 80100000 {0x12345678 + i:08X}")
            time.sleep(0.1)
        bad = joiner.wait_for("neocode_check", lambda e: not e["match"], timeout=120)
        check(f"a desync shows up in the checksums (field {bad['field']})", True)
        for inst in (joiner, host):
            diff = inst.wait_for("neocode_diff", timeout=60)
            check(f"{inst.name}: the mismatch is narrowed to the 64 KiB piece that differs {diff}",
                  diff["blocks"] == ["80100000"] and diff["block_size"] == 65536)
        for inst in (host, joiner):
            inst.send("quit")
        for inst in (host, joiner):
            inst.proc.wait(timeout=30)
    finally:
        for inst in (host, joiner):
            if inst and inst.proc.poll() is None:
                inst.proc.kill()


def gecko_state_check(exe, dol, work, game_id):
    """A battle state keeps the Gecko code list in game RAM: booting from it must still run this
    player's codes (per-port), not the ones that were on when the state was captured."""
    print("netplay: per-port Gecko codes after a battle-state boot")
    common = ["-p", "headless", "-v", "Null"]
    states = os.path.join(work, "gx-states")
    os.makedirs(states, exist_ok=True)

    def user(name):
        d = os.path.join(work, "gx-" + name)
        os.makedirs(os.path.join(d, "Config"), exist_ok=True)
        os.makedirs(os.path.join(d, "GameSettings"), exist_ok=True)
        with open(os.path.join(d, "Config", "Dolphin.ini"), "w") as f:
            f.write("[NetPlay]\nTraversalChoice = direct\nHostPort = 26330\nSyncSaves = False\n"
                    "[Analytics]\nPermissionAsked = True\nEnabled = False\n")
        with open(os.path.join(d, "GameSettings", f"{game_id}.ini"), "w") as f:
            f.write("[Gecko]\n$Code A [x]\n04001000 00000001\n$Code B [x]\n04001004 00000002\n"
                    "[Sparking.Modes]\nTraining = cap.sst\n"
                    "[Sparking.Watch]\ncode_a = u32 0x80001000\ncode_b = u32 0x80001004\n")
        return d

    def latest(inst, name):
        v = [e["value"] for e in inst.history if e["event"] == "watch" and e["name"] == name]
        return v[-1] if v else None

    solo = Instance("gx-capture", [exe, *common, "--sparking", "-u", user("solo"), "--state-dir",
                                   states, "-e", dol, "--gecko", "Code A"])
    host = None
    try:
        solo.send("hello")
        solo.seen("game_started")
        time.sleep(2)
        solo.send("save_state_file cap.sst")
        solo.seen("state_file_saved")
        solo.send("quit")
        solo.proc.wait(timeout=20)
        host = Instance("gx-host", [exe, *common, "-u", user("host"), "--state-dir", states,
                                    "--netplay-host", dol, "--netplay-direct", "--mode", "training",
                                    "--nickname", "Goku", "--netplay-gecko", "1=Code B",
                                    "--netplay-gecko-defaults", "off"])
        host.send("hello")
        host.seen("battle_state", lambda e: e.get("ready"), timeout=20)
        host.send("start")
        host.seen("game_started", timeout=40)
        time.sleep(3)
        check(f"state captured with Code A, pad's Code B runs after the boot (code_b={latest(host, 'code_b')})",
              latest(host, "code_b") == 2)
        host.send("quit")
        host.proc.wait(timeout=20)
    finally:
        for inst in (solo, host):
            if inst and inst.proc.poll() is None:
                inst.proc.kill()


def koth_check(exe, dol, work, game_id):
    """King of the Hill: the line fills pads 1-2, the host counts KOs per port (Single Battle:
    first to 2), stops the game after the deciding KO, rotates the line (winner to pad 1, loser
    to the back, next in line to pad 2) and starts the next set by itself; joining during a set
    waits for it to end; listings carry the format."""
    print("netplay: King of the Hill")
    common = ["-p", "headless", "-v", "Null"]
    server = FakeLobbyServer()
    FULL, ZERO = "42C80000", "00000000"
    HP1, HP2 = "80001100", "80001104"

    def setup(name):
        d = os.path.join(work, "koth-" + name)
        os.makedirs(os.path.join(d, "Config"), exist_ok=True)
        os.makedirs(os.path.join(d, "GameSettings"), exist_ok=True)
        with open(os.path.join(d, "Config", "Dolphin.ini"), "w") as f:
            f.write(f"[NetPlay]\nTraversalChoice = direct\nHostPort = 26297\nSyncSaves = False\n"
                    f"IndexServer = {server.url}\n"
                    "[Analytics]\nPermissionAsked = True\nEnabled = False\n")
        with open(os.path.join(d, "GameSettings", f"{game_id}.ini"), "w") as f:
            f.write("[Gecko]\n"
                    "$Splitscreen Remover P1 [Sparking]\n04001000 00000001\n"
                    "$Splitscreen Remover P2 [Sparking]\n04001004 00000002\n"
                    "$Infinite Health [Sparking]\n04001008 00000003\n"
                    "[Gecko_Enabled]\n$Infinite Health\n"
                    "[Sparking.Watch]\np1_health_pct = f32 0x80001100\np2_health_pct = f32 0x80001104\n")
        nand = os.path.join(work, "koth-nand-" + name)
        data = os.path.join(nand, "title", "00000000", "00000000", "data")
        os.makedirs(data, exist_ok=True)
        with open(os.path.join(data, "save.bin"), "wb") as f:
            f.write(b"ALL-CHARACTERS-UNLOCKED" * 100)
        return ["-u", d, "--nand", nand, "--netplay-gecko", "1=Splitscreen Remover P1",
                "--netplay-gecko", "2=Splitscreen Remover P2"]

    def joiner(name, *extra):
        inst = Instance("koth-" + name, [exe, *common, *setup(name), "--netplay-join",
                                         "127.0.0.1:26297", "--netplay-game", dol,
                                         "--nickname", name, "--test-hooks", *extra])
        inst.send("hello")
        return inst

    def count(inst, event, pred=lambda e: True):
        return len([e for e in list(inst.history) if e["event"] == event and pred(e)])

    def until(inst, event, n, pred=lambda e: True, timeout=40):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if count(inst, event, pred) >= n:
                return
            time.sleep(0.1)
        for e in inst.history[-30:]:
            print("   ", e)
        raise AssertionError(f"{inst.name}: expected {n} x '{event}'")

    def line(e):
        return [x["name"] for x in e["line"]]

    def hpoke(addr, val, inst=None):
        inst = inst or host
        inst.send(f"poke {addr} {val}")
        inst.wait_for("poked", lambda e: e["address"] == addr and e["value"] == val)
        time.sleep(0.15)

    def ko(loser_addr, inst=None):
        """A KO in `inst`'s game (only its memory is poked: the others' games don't see it)."""
        inst = inst or host
        hpoke(HP1, FULL, inst); hpoke(HP2, FULL, inst)
        before = count(inst, "round_result")
        hpoke(loser_addr, ZERO, inst)
        until(inst, "round_result", before + 1, timeout=10)

    host = Instance("koth-host", [exe, *common, *setup("host"), "--netplay-host", dol,
                                  "--netplay-direct", "--koth", "--mode", "single", "--public",
                                  "--public-address", "127.0.0.1", "--region", "EU",
                                  "--nickname", "Goku", "--automap", "gc", "--test-hooks"])
    insts = [host]
    try:
        host.send("hello")
        host.wait_for("lobby_ready")
        vegeta = joiner("Vegeta", "--koth", "--account", "vegeta_p"); insts.append(vegeta)
        host.seen("koth", lambda e: line(e) == ["Goku", "Vegeta"], timeout=20)
        acc = host.seen("players", lambda e: any(p.get("account") == "vegeta_p" for p in e["players"]), timeout=20)
        check("a player's DRAGON NET account is told to the lobby (friends get a pop-up)",
              [p["account"] for p in acc["players"] if p["name"] == "Goku"] == [""])
        piccolo = joiner("Piccolo"); insts.append(piccolo)   # joins by address: no flag needed
        k = host.seen("koth", lambda e: line(e) == ["Goku", "Vegeta", "Piccolo"], timeout=20)
        check(f"line in join order, Single Battle first to 2 {line(k)} cap {k['cap']}",
              k["cap"] == 2 and k["state"] == "ready")
        pk = piccolo.seen("koth", lambda e: line(e) == ["Goku", "Vegeta", "Piccolo"], timeout=20)
        check("everyone sees the line (and their place)", pk["local_pos"] == 2)
        ports = host.seen("players", lambda e: {p["name"]: p["gc_slot"] for p in e["players"]}
                          == {"Goku": 1, "Vegeta": 2, "Piccolo": -1}, timeout=20)
        check("pads 1-2 for the first two, the rest of the line waits", bool(ports))

        time.sleep(6)  # index heartbeat
        def list_lobbies(*extra):
            inst = Instance("koth-list", [exe, "-u", os.path.join(work, "koth-host"), "--list-lobbies", *extra])
            ev = inst.wait_for("lobbies")
            inst.proc.wait(timeout=20)
            return ev["lobbies"]
        kl = list_lobbies("--koth")
        check(f"--list-lobbies --koth lists it {kl}", len(kl) == 1 and kl[0]["format"] == "koth"
              and kl[0]["mode"] == "single" and kl[0]["players"] == 2 and kl[0]["spectators"] == 1
              and kl[0]["joinable"] is True)
        check("regular browsing never shows it", list_lobbies() == [])

        host.send("mode team")
        check("Battle Lounge: the mode can't be switched in the lobby",
              host.seen("error", lambda e: e.get("command") == "mode" and e["code"] == "not_allowed", timeout=10)
              is not None and count(host, "lobby_mode") == 0)

        host.seen("players", lambda e: len(e["players"]) == 3 and
                  all(p["save_status"] == "ok" for p in e["players"] if not p["is_host"]), timeout=20)
        host.send("start")
        for inst in (host, vegeta, piccolo):
            until(inst, "game_started", 1)
        check("set 1: Goku (P1) vs Vegeta (P2)",
              vegeta.seen("gecko_active")["port"] == 2 and piccolo.seen("gecko_active")["port"] == 0)
        ko(HP2)
        time.sleep(1)
        check("one KO isn't the set (first to 2)", count(host, "game_stopped") == 0)
        ko(HP2)
        ks = host.seen("koth_set", timeout=10)
        check(f"set decided {ks}", ks["winner"] == "Goku" and ks["loser"] == "Vegeta" and ks["wins"] == [2, 0])
        check("everyone hears who won", vegeta.seen("koth_set")["winner"] == "Goku")
        for inst in (host, vegeta, piccolo):
            until(inst, "game_stopped", 1, timeout=20)
        k = host.seen("koth", lambda e: line(e) == ["Goku", "Piccolo", "Vegeta"] and e["state"] == "next")
        check(f"rotated: winner stays P1, next up P2, loser to the back (streak {k['streak']})",
              k["streak"] == 1 and k["champion"] == "Goku")

        # Set 2 starts by itself after the break; Krillin tries to join in the middle of it.
        for inst in (host, vegeta, piccolo):
            until(inst, "game_started", 2, timeout=40)
        check("set 2 started on its own: Piccolo on pad 2, Vegeta waiting",
              [e for e in piccolo.history if e["event"] == "gecko_active"][-1]["port"] == 2
              and [e for e in vegeta.history if e["event"] == "gecko_active"][-1]["port"] == 0)
        krillin = joiner("Krillin", "--koth"); insts.append(krillin)
        krillin.seen("koth_waiting", timeout=20)
        check("joining during a set waits for it", count(krillin, "lobby_ready") == 0)
        ko(HP1)
        ko(HP1)
        ks = host.seen("koth_set", lambda e: e["winner"] == "Piccolo", timeout=10)
        check("set 2: the challenger takes it 2-0", ks["wins"] == [2, 0] and ks["streak"] == 1)
        until(host, "game_stopped", 2, timeout=20)
        krillin.seen("lobby_ready", timeout=30)
        k = host.seen("koth", lambda e: line(e) == ["Piccolo", "Vegeta", "Goku", "Krillin"], timeout=30)
        check(f"new champion on pad 1, old one to the back, Krillin got in between sets {line(k)}",
              k["champion"] == "Piccolo" and k["streak"] == 1)

        # Set 3: Piccolo vs Vegeta, the host waits in line without a pad but still referees.
        for inst in (host, vegeta, piccolo, krillin):
            until(inst, "game_started", 3 if inst is not krillin else 1, timeout=60)
        hg = [e for e in host.history if e["event"] == "gecko_active"][-1]
        check(f"host waiting in line has no pad, runs pad 1's codes {hg['codes']}",
              hg["port"] == 0 and "Splitscreen Remover P1" in hg["codes"])
        # KOs only the host's own game sees don't count: it isn't fighting (a drifted game).
        ko(HP2)
        ko(HP2)
        time.sleep(2)
        check("the host's own game (no pad) can't decide a set", count(host, "koth_set") == 2)
        # The players' games decide it: Piccolo (pad 1) tells the host each KO.
        ko(HP2, piccolo)
        ko(HP2, piccolo)
        ks = host.seen("koth_set", lambda e: e["winner"] == "Piccolo" and e["streak"] == 2, timeout=10)
        check(f"decided from the player's own KO count {ks}", ks["wins"] == [2, 0])
        until(host, "game_stopped", 3, timeout=20)
        k = host.seen("koth", lambda e: line(e) == ["Piccolo", "Goku", "Krillin", "Vegeta"], timeout=20)
        check(f"champion defends: streak {k['streak']}, the host's set ends without a pad", k["streak"] == 2)

        # Set 4: stopping by hand pauses the ladder until the host starts it again.
        for inst in (host, vegeta, piccolo, krillin):
            until(inst, "game_started", 4 if inst is not krillin else 2, timeout=60)
        host.send("stop")
        until(host, "game_stopped", 4, timeout=20)
        k = host.seen("koth", lambda e: e["state"] == "ready" and line(e)[:2] == ["Piccolo", "Goku"], timeout=10)
        check("stopped by hand: nobody moves, waiting for Start", bool(k))
        time.sleep(12)
        check("no set starts on its own while paused", count(host, "game_started") == 4)
        # Step down: the champion goes to the back of the line between sets...
        piccolo.send("step_down")
        k = host.seen("koth", lambda e: line(e) == ["Goku", "Krillin", "Vegeta", "Piccolo"], timeout=10)
        check(f"step down between sets: to the back, the champion's streak ends {line(k)}", k["streak"] == 0)
        # ...and one of the two fighting forfeits the set.
        host.send("start")
        for inst in (host, krillin):
            until(inst, "game_started", 5 if inst is host else 3, timeout=60)
        krillin.send("step_down")
        ks = host.seen("koth_set", lambda e: e.get("reason") == "stepped_down", timeout=10)
        check(f"stepping down during a set forfeits it {ks}", ks["winner"] == "Goku" and ks["loser"] == "Krillin")
        until(host, "game_stopped", 5, timeout=20)
        k = host.seen("koth", lambda e: line(e) == ["Goku", "Vegeta", "Piccolo", "Krillin"], timeout=20)
        check(f"...and goes to the back {line(k)}", bool(k))
        for inst in insts:
            inst.send("quit")
        for inst in insts:
            inst.proc.wait(timeout=20)
    finally:
        for inst in insts:
            if inst.proc.poll() is None:
                inst.proc.kill()
        server.httpd.shutdown()

    # Team Battle: one win takes the set.
    host = Instance("koth-team", [exe, *common, *setup("team"), "--netplay-host", dol,
                                  "--netplay-direct", "--koth", "--mode", "team", "--nickname", "Goku"])
    try:
        host.send("hello")
        k = host.seen("koth", timeout=20)
        check(f"Team Battle King of the Hill: 1 win takes the set (cap {k['cap']})", k["cap"] == 1)
        host.send("quit")
        host.proc.wait(timeout=20)
    finally:
        if host.proc.poll() is None:
            host.proc.kill()


def training_check(exe, dol, work, game_id, battle_sst):
    """Buffer Training: a solo lobby ("--mode training") that boots the Training state, starts with
    one player, is never listed (even with --public), turns everyone else away and takes buffer
    changes live."""
    print("netplay: Buffer Training (solo)")
    common = ["-p", "headless", "-v", "Null"]
    server = FakeLobbyServer()

    def setup(name):
        d = os.path.join(work, "train-" + name)
        os.makedirs(os.path.join(d, "Config"), exist_ok=True)
        os.makedirs(os.path.join(d, "GameSettings"), exist_ok=True)
        with open(os.path.join(d, "Config", "Dolphin.ini"), "w") as f:
            f.write(f"[NetPlay]\nTraversalChoice = direct\nHostPort = 26295\nSyncSaves = False\n"
                    f"IndexServer = {server.url}\n"
                    "[Analytics]\nPermissionAsked = True\nEnabled = False\n")
        with open(os.path.join(d, "GameSettings", f"{game_id}.ini"), "w") as f:
            f.write("[Sparking.Modes]\nSingle = single.sst\nTraining = training.sst\n")
        states = os.path.join(work, "train-states-" + name)
        os.makedirs(states, exist_ok=True)
        shutil.copy(battle_sst, os.path.join(states, "training.sst"))
        return ["-u", d, "--state-dir", states, "--nand", os.path.join(work, "train-nand-" + name)]

    host = Instance("train-host", [exe, *common, *setup("host"), "--netplay-host", dol,
                                   "--netplay-direct", "--public", "--mode", "training",
                                   "--nickname", "Goku", "--automap", "gc"])
    insts = [host]
    try:
        host.send("hello")
        host.wait_for("lobby_ready")
        mode_ev = host.seen("mode", timeout=20)
        check(f"training lobby picks the Training state {mode_ev}",
              mode_ev["mode"] == "training" and mode_ev["battle_state"] == "training.sst")
        ready = host.seen("battle_state", lambda e: e.get("name") == "training.sst" and e.get("ready"), timeout=20)
        check("training state ready with one player", bool(ready))
        room = host.seen("room")
        time.sleep(6)   # past an index heartbeat
        check(f"never listed, even with --public {room} {server.names()}",
              room.get("public") is False and not server.names())

        krillin = Instance("train-krillin", [exe, *common, *setup("krillin"), "--netplay-join",
                                             "127.0.0.1:26295", "--netplay-game", dol,
                                             "--nickname", "Krillin"])
        insts.append(krillin)
        krillin.send("hello")
        err = krillin.wait_for("error", lambda e: e["code"] in ("training_solo", "lobby_full"), timeout=20)
        check(f"anyone joining a training session is turned away {err}", err["code"] == "training_solo")
        krillin.proc.wait(timeout=20)
        host.seen("players", lambda e: [p["name"] for p in e["players"]] == ["Goku"], timeout=20)

        host.send("buffer 7")
        check("buffer set in the lobby", bool(host.seen("buffer_changed", lambda e: e["buffer"] == 7)))
        host.send("start")
        booting = host.wait_for("game_booting", timeout=30)
        check(f"solo start boots the Training state {booting}", booting["battle_state"] == "training.sst")
        host.wait_for("game_started", timeout=40)
        host.send("buffer 12")
        check("buffer changed live while training", bool(host.seen("buffer_changed", lambda e: e["buffer"] == 12)))
        host.send("aspect 4:3")
        check("Buffer Training (solo): the aspect switch still works",
              host.wait_for("aspect", lambda e: e["mode"] == "4:3", timeout=10)["mode"] == "4:3")
        host.send("input_display_other on")
        ev = host.wait_for("input_display", lambda e: e["other"], timeout=10)
        check(f"training: the other port's input history can be shown {ev}", ev["other_allowed"] is True)
        host.send("input_display on")
        host.wait_for("input_display", lambda e: e["enabled"], timeout=10)
        host.send("input_display dump")
        hist = host.wait_for("input_history")
        check(f"training: both columns shown, P1 own {hist['shown']}",
              hist["shown"] == [True, True] and hist["local_port"] == 1)
        time.sleep(2)
        host.send("stop")
        host.wait_for("game_stopped", timeout=30)
        host.send("quit")
        check("training host exits 0", host.wait_for("exit", timeout=20)["code"] == 0)
    finally:
        for inst in insts:
            if inst.proc.poll() is None:
                inst.proc.kill()
        server.httpd.shutdown()


def lobby_check(exe, dol, work, game_id):
    print("public lobbies + matchmaking (fake lobby server)")
    server = FakeLobbyServer()
    common = ["-p", "headless", "-v", "Null"]

    def user(name, port):
        d = os.path.join(work, "lobby-" + name)
        os.makedirs(os.path.join(d, "Config"), exist_ok=True)
        with open(os.path.join(d, "Config", "Dolphin.ini"), "w") as f:
            f.write(f"[NetPlay]\nTraversalChoice = direct\nHostPort = {port}\n"
                    f"IndexServer = {server.url}\nSyncSaves = False\n"
                    "[Analytics]\nPermissionAsked = True\nEnabled = False\n")
        return d

    # Lobbies that must never show up: a regular Dolphin user, and a Sparking lobby on another
    # build.
    server.sessions["x1"] = {"name": "Bob's room", "region": "NA", "game": "Something (GXXE01)",
                             "password": False, "method": "traversal", "server_id": "AAAAAAAA",
                             "in_game": False, "port": 2626, "player_count": 1,
                             "version": "whatever"}
    # Lobby mode -> battle state: the game ini maps "Single" to a state file in --state-dir.
    host_dir = user("host", 26281)
    os.makedirs(os.path.join(host_dir, "GameSettings"), exist_ok=True)
    with open(os.path.join(host_dir, "GameSettings", f"{game_id}.ini"), "w") as f:
        f.write("[Sparking.Modes]\nSingle = single.sst\nTeam = team.sst\n")
    host_states = os.path.join(work, "lobby-states")
    os.makedirs(host_states, exist_ok=True)
    with open(os.path.join(host_states, "single.sst"), "wb") as f:
        f.write(b"fake state")
    host = Instance("pub-host", [exe, *common, "-u", host_dir, "--state-dir", host_states,
                                 "--netplay-host", dol,
                                 "--netplay-direct", "--public", "--mode", "single",
                                 "--region", "EU", "--public-address", "127.0.0.1",
                                 "--link", "wired", "--nickname", "Goku"])
    host.send("hello")
    listed = host.wait_for("public", timeout=30)
    check(f"host listed publicly {listed}", listed["listed"] is True)
    version = next(iter(v["version"] for v in server.sessions.values()
                        if v["name"].startswith("SPK1|")))
    server.sessions["x2"] = dict(server.sessions["x1"], name="SPK1|single|wired|OtherBuild",
                                 version=version + "-other")
    check(f"lobby name carries mode + link + host {server.names()}",
          "SPK1|single|wired|Goku" in server.names())
    mode_ev = host.seen("mode")
    bs = host.seen("battle_state", lambda e: e.get("name") == "single.sst")
    check(f"single-mode lobby auto-selects the Single battle state {mode_ev}",
          mode_ev["battle_state"] == "single.sst" and bs["active"] is True)
    room = host.seen("room", lambda e: e.get("public") is True)
    check(f"room event shows public + mode {room}", room["mode"] == "single")

    def list_lobbies(*extra):
        inst = Instance("list", [exe, "-u", user("list", 26282), "--list-lobbies", *extra])
        ev = inst.wait_for("lobbies")
        inst.proc.wait(timeout=20)
        return ev["lobbies"]

    lob = list_lobbies()
    check(f"--list-lobbies: only Sparking lobbies of this build {[l['host'] for l in lob]}",
          [l["host"] for l in lob] == ["Goku"])
    g = lob[0]
    check(f"lobby entry {g}",
          g["mode"] == "single" and g["link"] == "wired" and g["region"] == "EU"
          and g["players"] == 1 and g["joinable"] is True and g["join"] == "127.0.0.1:26281"
          and g["spectators"] == 0 and g["watchable"] is True
          and "version" not in g)
    check("--list-lobbies --mode team hides single lobbies", list_lobbies("--mode", "team") == [])
    check("--list-lobbies --mode any shows them", len(list_lobbies("--mode", "any")) == 1)

    finder = Instance("finder", [exe, *common, "-u", user("finder", 26283), "--netplay-find",
                                 "single", "--netplay-game", dol, "--link", "wireless",
                                 "--nickname", "Vegeta"])
    finder.send("hello")
    j = finder.wait_for("matchmaking", lambda e: e["state"] == "joining", timeout=30)
    check(f"finder joins the open single lobby {j}", j["host"] == "Goku")
    m = finder.wait_for("matchmaking", lambda e: e["state"] == "matched", timeout=30)
    check(f"matched, on GameCube port {m['port']}", m["port"] == 2)
    time.sleep(6)  # index heartbeat (5 s) updates the player count
    lob = list_lobbies()
    check(f"full lobby no longer joinable {[(l['players'], l['joinable']) for l in lob]}",
          lob and lob[0]["players"] == 2 and lob[0]["joinable"] is False)

    # Player Match: the host switches the mode in the lobby. The joiner is told, the mode's battle
    # state is selected for everyone, the public listing follows.
    finder.seen("lobby_mode", lambda e: e["mode"] == "single", timeout=10)
    check("a joiner is told the lobby's mode on joining", True)
    with open(os.path.join(host_states, "team.sst"), "wb") as f:
        f.write(b"fake team state")
    host.send("mode team")
    check("host: mode switched to team", host.seen("lobby_mode", lambda e: e["mode"] == "team", timeout=10) is not None)
    finder.seen("lobby_mode", lambda e: e["mode"] == "team", timeout=10)
    check("the joiner is told the new mode", True)
    bs = host.seen("battle_state", lambda e: e.get("name") == "team.sst", timeout=10)
    check(f"the Team battle state is selected {bs}", bs["active"] is True
          and finder.seen("battle_state", lambda e: e.get("name") == "team.sst", timeout=10) is not None)
    deadline = time.time() + 20
    while time.time() < deadline:
        lob = list_lobbies()
        if lob and lob[0]["mode"] == "team":
            break
        time.sleep(1)
    check(f"listed again as a team lobby {[(l['host'], l['mode']) for l in lob]}",
          len(lob) == 1 and lob[0]["mode"] == "team" and lob[0]["host"] == "Goku")
    host.send("mode bogus")
    check("a bad mode is refused", host.seen("error", lambda e: e.get("command") == "mode"
                                              and e["code"] == "bad_argument", timeout=10) is not None)
    finder.send("mode single")
    check("only the host switches the mode", finder.seen("error", lambda e: e.get("command") == "mode"
                                                         and e["code"] == "host_only", timeout=10) is not None)
    host.send("mode single")
    host.seen("lobby_mode", lambda e: e["mode"] == "single", timeout=10)
    deadline = time.time() + 10
    while time.time() < deadline and len([e for e in list(finder.history)
                                          if e["event"] == "lobby_mode" and e["mode"] == "single"]) < 2:
        time.sleep(0.1)
    check("switched back to single, the joiner too",
          len([e for e in list(finder.history) if e["event"] == "lobby_mode" and e["mode"] == "single"]) >= 2)

    # Nobody hosting a team lobby: the finder hosts one and waits.
    solo = Instance("finder2", [exe, *common, "-u", user("finder2", 26284), "--netplay-find",
                                "team", "--netplay-game", dol, "--netplay-direct",
                                "--public-address", "127.0.0.1", "--nickname", "Trunks"])
    solo.send("hello")
    hs = solo.wait_for("matchmaking", lambda e: e["state"] == "hosting", timeout=30)
    check(f"no open team lobby -> hosts one {hs}", hs["mode"] == "team")
    check("...listed publicly as a team lobby",
          solo.wait_for("public", timeout=30)["listed"] is True
          and any(n.startswith("SPK1|team|") and n.endswith("|Trunks") for n in server.names()))

    for inst in (finder, solo, host):
        inst.send("quit")
        inst.wait_for("exit", timeout=30)
        inst.proc.wait(timeout=20)
    time.sleep(0.5)
    check(f"lobbies removed from the server when hosts quit {server.names()}",
          not any(n.startswith("SPK1|") and ("Goku" in n or "Trunks" in n) for n in server.names()))
    server.httpd.shutdown()


def discord_presence_check(exe):
    """--discord-presence: a fake Discord app on the IPC socket; the helper must hand-shake with
    our application ID, report the user, forward presence (SET_ACTIVITY) and clear it on quit."""
    import socket, struct, threading
    print("discord: presence helper")
    work = tempfile.mkdtemp(prefix="sparking-rpc-")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(os.path.join(work, "discord-ipc-0"))
    srv.listen(1)
    srv.settimeout(10)
    frames, lock = [], threading.Lock()

    def serve():
        try:
            c, _ = srv.accept()
        except socket.timeout:
            return
        c.settimeout(10)
        def recv(n):
            b = b""
            while len(b) < n:
                chunk = c.recv(n - len(b))
                if not chunk:
                    raise EOFError
                b += chunk
            return b
        try:
            while True:
                op, ln = struct.unpack("<II", recv(8))
                body = json.loads(recv(ln))
                with lock:
                    frames.append((op, body))
                if op == 0:   # handshake -> READY
                    ready = json.dumps({"cmd": "DISPATCH", "evt": "READY", "data": {"v": 1, "user": {
                        "id": "1234", "username": "Tester", "discriminator": "0", "avatar": ""}}}).encode()
                    c.sendall(struct.pack("<II", 1, len(ready)) + ready)
                elif op == 1 and body.get("nonce"):
                    reply = json.dumps({"cmd": body.get("cmd"), "nonce": body["nonce"], "data": {}, "evt": None}).encode()
                    c.sendall(struct.pack("<II", 1, len(reply)) + reply)
        except (EOFError, OSError, socket.timeout):
            pass

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    env = dict(os.environ, XDG_RUNTIME_DIR=work, TMPDIR=work)
    p = subprocess.Popen([exe, "--discord-presence", "111122223333444455"], env=env,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    events = []
    def read():
        for line in p.stdout:
            if line.startswith("[SPARKING] "):
                events.append(json.loads(line[11:]))
    threading.Thread(target=read, daemon=True).start()

    def wait(pred, secs=8):
        end = time.time() + secs
        while time.time() < end:
            if pred():
                return True
            time.sleep(0.05)
        return False

    def send(line):
        p.stdin.write(line + "\n")
        p.stdin.flush()

    try:
        send("hello")
        check("helper ready", wait(lambda: any(e["event"] == "ready" and e.get("mode") == "discord" for e in events)))
        check("handshake carries our application ID", wait(lambda: any(
            op == 0 and b.get("client_id") == "111122223333444455" for op, b in list(frames))))
        check("connected event names the Discord user", wait(lambda: any(
            e["event"] == "connected" and e.get("username") == "Tester" for e in events)))
        send('presence ' + json.dumps({"details": "Budokai Tenkaichi 3", "state": "Single Battle lobby",
             "large_image": "bt3", "large_text": "BT3", "small_image": "single", "start": 1700000000,
             "party_id": "room-ABCD", "party_size": 1, "party_max": 2, "join_secret": "join-ABCD"}))
        def activity():
            for op, b in list(frames):
                if b.get("cmd") == "SET_ACTIVITY" and b.get("args", {}).get("activity"):
                    return b["args"]["activity"]
            return None
        check("presence reaches Discord", wait(lambda: activity() is not None))
        a = activity() or {}
        check("details / state", a.get("details") == "Budokai Tenkaichi 3" and a.get("state") == "Single Battle lobby")
        check("images", a.get("assets", {}).get("large_image") == "bt3" and a.get("assets", {}).get("small_image") == "single")
        check("party and join secret", a.get("party", {}).get("size") == [1, 2] and a.get("secrets", {}).get("join") == "join-ABCD")
        check("elapsed timer", a.get("timestamps", {}).get("start") == 1700000000)
        send("presence {broken")
        check("bad presence is refused", wait(lambda: any(e["event"] == "error" and e.get("code") == "bad_argument" for e in events)))
        n = len(frames)
        send("quit")
        p.wait(timeout=10)
        check("quits cleanly", p.returncode == 0)
        check("presence cleared on quit", any(b.get("cmd") == "SET_ACTIVITY" and not b.get("args", {}).get("activity")
                                              for op, b in frames[n - 1:]))
    finally:
        if p.poll() is None:
            p.kill()
        srv.close()


def discord_check(exe, dol):
    """A fake Discord IPC socket: Dolphin's built-in presence must NOT connect in Sparking mode.
    Plain dolphin-emu-nogui is the control (it should connect if Discord support is compiled in)."""
    import socket
    print("discord: built-in presence suppressed")
    work = tempfile.mkdtemp(prefix="sparking-discord-")
    sock_path = os.path.join(work, "discord-ipc-0")
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(sock_path)
    srv.listen(4)
    srv.settimeout(0.5)
    env = dict(os.environ, XDG_RUNTIME_DIR=work, TMPDIR=work)
    user = os.path.join(work, "user", "Config")
    os.makedirs(user)
    with open(os.path.join(user, "Dolphin.ini"), "w") as f:
        f.write("[Analytics]\nPermissionAsked = True\n[General]\nUseDiscordPresence = True\n")

    def connections(extra):
        p = subprocess.Popen([exe, "-p", "headless", "-v", "Null", "-u", os.path.dirname(user),
                              *extra, "-e", dol], env=env, stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        n, deadline = 0, time.time() + 6
        while time.time() < deadline:
            try:
                c, _ = srv.accept()
                n += 1
                c.close()
            except socket.timeout:
                pass
        p.kill()
        p.wait()
        return n

    try:
        control = connections([])
        if control == 0:
            print("  SKIP  Discord support not compiled into this build")
            return
        check(f"control: plain nogui connects to Discord ({control}x)", True)
        check("sparking mode never connects to Discord", connections(["--sparking"]) == 0)
    finally:
        srv.close()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
