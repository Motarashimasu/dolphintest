#!/usr/bin/env python3
"""Packs a Mac build into the .zip players download (Docs/MACOS.md).

    python Tools/package_macos.py <mac build folder> <output .zip> [--config release.json]

Works on Windows too. First, if the build folder still has the Godot export's .zip (Godot on
Windows exports a Mac launcher as "<name>.zip" holding "<name>.app"), it's unpacked in place and
the .zip removed, so the folder is ready for `sparking_release.py publish ... --platform macos`
as well.

The archive holds exactly the files a Mac update would (release.json's include_macos /
exclude_macos, else the defaults), so a fresh install is already up to date, inside one folder,
"DRAGON BALL Sparking! Collection", plus a README and "First start (Mac).command", which clears
macOS's download quarantine from the folder and opens the launcher. The launcher's program and
Dolphin's programs are marked executable in the archive (Windows can't keep that mark itself).
No packages needed.
"""
import argparse
import io
import os
import shutil
import sys
import time
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sparking_release as release  # noqa: E402

TOP = "DRAGON BALL Sparking! Collection"
FIRST_START = "First start (Mac).command"

README = """DRAGON BALL Sparking! Collection (Mac)

Needs macOS 11 (Big Sur) or newer, Apple Silicon (M1 and later) or Intel.

1. Move this folder somewhere you keep things (Applications, Documents...), out of Downloads.
2. First start: double-click "{first}". macOS asks whether to open it, because this
   build isn't from the App Store: if it only offers "Done" / "Move to Bin", open
   System Settings > Privacy & Security, scroll down, click "Open Anyway" next to it, and
   double-click it again. It clears macOS's download mark from this folder (so the launcher may
   start the games) and opens the launcher.
   (Or in Terminal: xattr -dr com.apple.quarantine <this folder>, then open "{app}".)
3. After that, open "{app}" as usual. Updates arrive by themselves once you're logged in to
   DRAGON NET.

Keep the folder together: the launcher, Dolphin and SparkingData belong next to each other.
"""

FIRST_START_SCRIPT = """#!/bin/sh
# DRAGON BALL Sparking! Collection: clears macOS's download quarantine from this folder (an
# unsigned download is otherwise opened from a temporary copy, away from Dolphin and the game
# files) and opens the launcher. Only needed once.
cd "$(dirname "$0")" || exit 1
echo "Setting up $(pwd) ..."
xattr -dr com.apple.quarantine . 2>/dev/null
chmod +x "{app}/Contents/MacOS/"* Dolphin/dolphin-emu-nogui Dolphin/dolphin-tool 2>/dev/null
open "{app}"
echo "Done: from now on, open {app} as usual. You can close this window."
"""


def is_executable(rel: str) -> bool:
    """Same rule as the launcher's updater (scripts/updater.gd is_executable)."""
    name = rel.rsplit("/", 1)[-1]
    return rel.endswith(".sh") or rel.endswith(".command") or ".app/Contents/MacOS/" in rel \
        or (rel.startswith("Dolphin/") and rel.count("/") == 1 and "." not in name)


def unpack_launcher_zip(build: str) -> None:
    """A Godot export .zip holding a .app, at the top of the build: unpack it, remove the zip."""
    for name in sorted(os.listdir(build)):
        path = os.path.join(build, name)
        if not name.lower().endswith(".zip") or not os.path.isfile(path):
            continue
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            apps = {n.split("/", 1)[0] for n in names if n.split("/", 1)[0].endswith(".app")}
            if len(apps) != 1 or any(not n.split("/", 1)[0].endswith(".app") for n in names):
                continue
            app = apps.pop()
            if os.path.isdir(os.path.join(build, app)):
                shutil.rmtree(os.path.join(build, app))   # the newer export replaces the old .app
            for info in z.infolist():
                dest = os.path.normpath(os.path.join(build, info.filename))
                if not dest.startswith(os.path.normpath(build) + os.sep):
                    raise SystemExit(f"{name}: a path outside the folder: {info.filename}")
                if info.is_dir():
                    os.makedirs(dest, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with z.open(info) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out)
                mode = (info.external_attr >> 16) & 0o777
                if mode and os.name != "nt":
                    os.chmod(dest, mode)
        os.remove(path)
        print(f"Unpacked {name} -> {app}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("build")
    ap.add_argument("output")
    ap.add_argument("--config", help="release.json, for include_macos / exclude_macos / launcher_macos")
    ap.add_argument("--with-packs", action="store_true",
                    help="also pack the optional downloads (Enhanced textures): by default they're left "
                         "out, players get them from Options when they want them")
    args = ap.parse_args()
    build = os.path.abspath(args.build)
    if not os.path.isdir(build):
        raise SystemExit(f"The build folder doesn't exist: {build}")
    if os.path.abspath(args.output).startswith(build + os.sep):
        raise SystemExit("Put the output .zip outside the build folder.")
    cfg = {}
    if args.config:
        import json
        with open(args.config, encoding="utf-8") as f:
            cfg = json.load(f)   # (only include_macos / exclude_macos / launcher_macos are used)
    unpack_launcher_zip(build)
    include, exclude, launcher = release.platform_settings(cfg, "macos")
    if not args.with_packs:
        exclude = list(exclude) + [pat for p in release.pack_settings(cfg, "macos").values() for pat in p["include"]]
    if not launcher:
        apps = sorted(n for n in os.listdir(build) if n.endswith(".app") and os.path.isdir(os.path.join(build, n)))
        if len(apps) != 1:
            raise SystemExit("Expected one .app (the Godot export) in the build folder, found: "
                             + (", ".join(apps) or "none"))
        launcher = release.mac_launcher(apps[0])
    app = launcher.split("/", 1)[0]
    files = []
    for root, dirs, names in os.walk(build):
        dirs.sort()
        for name in sorted(names):
            rel = os.path.relpath(os.path.join(root, name), build).replace(os.sep, "/")
            if release.matches(rel, include) and not release.matches(rel, exclude):
                files.append(rel)
    if any(f.endswith((".exe", ".x86_64", ".dll")) for f in files):
        raise SystemExit("Windows / Linux files in the build: is this the Mac build folder?")
    if launcher not in files:
        raise SystemExit(f"The launcher \"{launcher}\" isn't in the build.")
    for need in ("Dolphin/dolphin-emu-nogui", "Dolphin/dolphin-tool"):
        if need not in files:
            raise SystemExit(f"{need} isn't in the build (the Mac Dolphin: Docs/MACOS.md).")
    stamp = time.localtime()[:6]
    total = 0

    def entry(name: str, mode: int, is_dir=False) -> zipfile.ZipInfo:
        info = zipfile.ZipInfo(name + ("/" if is_dir else ""), date_time=stamp)
        info.create_system = 3   # Unix: macOS's Archive Utility then keeps the modes
        info.external_attr = ((0o040000 if is_dir else 0o100000) | mode) << 16 | (0x10 if is_dir else 0)
        info.compress_type = zipfile.ZIP_STORED if is_dir else zipfile.ZIP_DEFLATED
        return info

    with zipfile.ZipFile(args.output, "w", allowZip64=True) as z:
        seen = set()

        def add_dirs(rel: str) -> None:
            parts = rel.split("/")[:-1]
            for i in range(0, len(parts) + 1):
                d = "/".join([TOP] + parts[:i])
                if d not in seen:
                    seen.add(d)
                    z.writestr(entry(d, 0o755, True), b"")

        for rel in files:
            add_dirs(rel)
            full = os.path.join(build, rel)
            with open(full, "rb") as src, z.open(entry(f"{TOP}/{rel}", 0o755 if is_executable(rel) else 0o644),
                                                  "w", force_zip64=True) as out:
                shutil.copyfileobj(src, out, 1 << 20)
            total += os.path.getsize(full)
        add_dirs("README.txt")
        z.writestr(entry(f"{TOP}/README.txt", 0o644), README.format(first=FIRST_START, app=app))
        z.writestr(entry(f"{TOP}/{FIRST_START}", 0o755), FIRST_START_SCRIPT.format(app=app))
    print(f"{args.output}: {len(files)} files, {total / 1048576:.1f} MB "
          f"({os.path.getsize(args.output) / 1048576:.1f} MB packed)")


if __name__ == "__main__":
    main()
