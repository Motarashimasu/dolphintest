# Dolphin-Sparking on macOS

The Mac build is like the Linux one: the same launcher (a Godot export) and SparkingData as on
Windows, with Dolphin built for macOS by GitHub Actions. One download runs on both Apple Silicon
(M1 and later) and Intel Macs, macOS 11 (Big Sur) or newer. Dolphin draws with **Metal** there
(Vulkan isn't built for the Mac; OpenGL works too but is slower). It isn't signed with an Apple
Developer ID (yet), so players clear macOS's download quarantine once (below).

Netplay checks only `Common::GetNetPlayVersionStr()`, so Mac, Linux and Windows players play
together when their builds share that string (Docs/LINUX.md > "Playing with Windows players").

## Dolphin (GitHub Actions)

GitHub > Actions > **"macOS build"**: it runs by itself on every push that touches Dolphin's
code (or by hand: Run workflow). The newest green run of your branch > Artifacts >
`dolphin-sparking-macos-universal` (a `.zip` holding `dolphin-sparking-macos-universal.tar.gz`):

```
Dolphin/dolphin-emu-nogui     (arm64 + x86_64, ad-hoc signed)
Dolphin/dolphin-tool
Dolphin/Sys/...
```

It only uses macOS's own libraries (the workflow refuses anything else), so players install
nothing. Unpack it on Windows with `tar -xzf dolphin-sparking-macos-universal.tar.gz` or 7-Zip:
Windows drops the "executable" mark on the way, the package script and the updater put it back.

## The launcher (Godot export, once)

Project > Export > Add... > **macOS**:

- Name it "macOS". Export Path: e.g. `../../../SparkingRelease-Mac/DRAGON BALL Sparking! Collection.zip`
  (Godot on Windows exports the Mac launcher as a `.zip` holding the `.app`;
  `package_macos.py` unpacks it).
- Options:
  - Binary Format > **Architecture: universal**; **Embed PCK off** (as on Windows: launcher
    updates are then just the `.pck`, inside the `.app`).
  - Application > **Bundle Identifier**: e.g. `net.tecshideout.sparking` (anything reverse-DNS,
    but keep it the same from now on); Name / Icon as you like.
  - Codesign > **Codesign: Built-in (ad-hoc)**, no identity / certificate (Apple Silicon only
    runs signed programs; ad-hoc is enough once the quarantine is gone).
  - Notarization: **Disabled**.
- Resources: the same filters as Windows (**Filters to export non-resource files**:
  `*.ini, *.json, *.txt, *.pem`; exclude `tests/*`).
- **No encryption** on the Mac (Encryption tab: leave it off): the stock template is used, no
  custom build. The scripts in the Mac `.pck` are then readable by anyone who unpacks it; nothing
  secret is in them (keys and passwords stay on the server and in `C:\SparkingKeys`).
- Export Project with **Export With Debug unticked**.

## Put the build together

A folder next to the Windows one, e.g. `E:\SparkDol\DBZSC-mac`:

```
DRAGON BALL Sparking! Collection.zip     (Godot export: package_macos.py turns it into the .app)
Dolphin\dolphin-emu-nogui                (from the Actions artifact)
Dolphin\dolphin-tool                     (from the Actions artifact)
Dolphin\Sys\...                          (from the Actions artifact)
SparkingData\states\...                  (copy from the Windows build)
SparkingData\textures\...                (copy from the Windows build)
SparkingData\discs\...                   (copy from the Windows build)
SparkingData\saves\netplay\...           (copy from the Windows build)
```

## Package (new players), then publish (automatic updates)

```
python Tools\package_macos.py E:\SparkDol\DBZSC-mac E:\SparkDol\DBZSC-mac-220.zip --config C:\SparkingKeys\release.json
python Tools\sparking_release.py publish E:\SparkDol\DBZSC-mac --config C:\SparkingKeys\release.json --version 220 --platform macos --dry-run
python Tools\sparking_release.py publish E:\SparkDol\DBZSC-mac --config C:\SparkingKeys\release.json --version 220 --platform macos
python Tools\sparking_release.py upload E:\SparkDol\DBZSC-mac-220.zip installers/Sparking-macos-220.zip --config C:\SparkingKeys\release.json
```

- Run `package_macos.py` first: it unpacks the Godot `.zip` into the `.app` (and removes the
  `.zip`), which `publish` then hashes.
- The package holds exactly what a Mac update would, in a folder "DRAGON BALL Sparking!
  Collection", with the launcher's and Dolphin's programs marked executable, a README and
  **"First start (Mac).command"** (clears the quarantine, opens the launcher). The optional
  Enhanced textures are left out (`--with-packs` puts them in).
- Mac launchers ask for `manifest-macos.json`; the files share one store with Windows and Linux.
  `release.json` may have `include_macos` / `exclude_macos` / `launcher_macos` (else the
  defaults: `*.app/**`, `Dolphin/**` and the same SparkingData as Linux; the launcher is the
  Windows one's name as `.app/Contents/MacOS/...`).
- The server: `update.php` knows the Mac list (upload the new `Server/ranked/update.php`), and
  the website has a fourth download, **Mac**: in config.php > 'downloads', the 4th entry, e.g.
  `['label' => 'Mac', 'note' => 'For macOS 11 or newer (Apple Silicon and Intel)', 'r2' => 'installers/Sparking-macos-220.zip']`
  (upload the new `index.php` and `download.php` too).
- An update replaces files inside the launcher's `.app` after a restart (all of them together),
  like the launcher's own files on Windows.

## Players: the first start

macOS opens an unsigned download from a temporary read-only copy ("App Translocation") and won't
let it start other programs, so the launcher wouldn't find Dolphin. Once per install:

1. Unzip, move the folder out of Downloads (Applications, Documents...).
2. Double-click **"First start (Mac).command"**. macOS refuses the first time: System Settings >
   Privacy & Security > scroll down > **Open Anyway**, then double-click it again. It clears the
   quarantine from the whole folder and opens the launcher.
   Or in Terminal: `xattr -dr com.apple.quarantine "<the folder>"`.
3. From then on, open the `.app` as usual.

The launcher clears the quarantine from its folder by itself whenever it can (it wasn't opened
from a temporary copy), so Dolphin starts after updates too. If it was opened from a temporary
copy anyway, it says so and shows the Terminal command instead of the menus.

Controllers: Dolphin's Mac build reads pads through SDL. The PlayStation presets work as they
are; the Xbox presets (XInput on Windows) are switched to the connected Xbox pad through SDL by
the launcher, on Linux too.

## Trying it without a Mac

There's no way to run macOS here, so the workflow itself checks that Dolphin builds for both
chips, links only system libraries, and starts (`--platform headless`, "ready"). The rest needs a
real Mac: a tester unpacks the package, does the first start above, then checks: the menus,
a game offline (Metal), the controller, DRAGON NET login, and a netplay match against Windows.
Their launcher's crash logs are in the folder's `SparkingData/logs`.
