extends RefCounted
## Controller presets: Dolphin GameCube pad profiles (.ini with a [Profile] section) that the
## frontend copies into the profile's Config/GCPadNew.ini as [GCPad1], the mapping the game
## uses (offline and in netplay). Every game has its own (its own button layout) and its own
## choice; the one of the game being launched goes in before every launch. Presets come from
## two places, the second winning on a name clash:
##   res://presets/controllers/<game>/*.ini        shipped with the frontend
##   <SparkingData>/controllers/<game>/*.ini       your own (Create / Edit config, or copy
##                                                  Dolphin profiles from
##                                                  User/Config/Profiles/GCPad here)
## <game> = bt3, bt2 (Settings.GAMES). Presets from before per-game folders
## (<SparkingData>/controllers/*.ini) were Tenkaichi 3's: they move into controllers/bt3.
## An optional [Sparking] section with `Match = xbox, xinput` lets "Auto" pick the preset when
## a controller with one of those words in its name is connected. Dolphin ignores that section.
## (No class_name, so the project runs without the editor's class cache: `preload` this.)

const BUILTIN_DIR := "res://presets/controllers"
const AUTO := "auto"   # pick by connected controller, else keep
const KEEP := "keep"   # leave GCPadNew.ini as it is


## The game whose presets these are: the one the menus are on.
static func game() -> String:
	return Settings.game


static func user_dir() -> String:
	return Settings.data_path("controllers").path_join(game())


static func builtin_dir() -> String:
	return BUILTIN_DIR.path_join(game())


## The current game's preset choice (Auto, Keep, or a preset name). Tenkaichi 3's was the one
## choice there was before per-game ones.
static func choice() -> String:
	var c := String(Settings.get_value("controller", game() + "_preset"))
	if c == "" and game() == "bt3":
		c = String(Settings.get_value("controller", "preset"))
	return c if c != "" else AUTO


static func set_choice(value: String) -> void:
	Settings.set_value("controller", game() + "_preset", value)


## Presets saved before per-game folders were Tenkaichi 3's.
static func migrate() -> void:
	var root := Settings.data_path("controllers")
	var d := DirAccess.open(root)
	if d == null:
		return
	for f in d.get_files():
		if f.get_extension().to_lower() != "ini":
			continue
		var bt3 := root.path_join("bt3")
		DirAccess.make_dir_recursive_absolute(bt3)
		if not FileAccess.file_exists(bt3.path_join(f)):
			DirAccess.rename_absolute(root.path_join(f), bt3.path_join(f))


static func gcpad_path() -> String:
	return Settings.data_path(Settings.get_value("paths", "profile")).path_join("Config/GCPadNew.ini")


## Dolphin-style ini: {section: [[key, value], ...]} keeping order. Keys are the raw text left of
## the first " = " / "=", values are everything right of it (backticks, |, & kept as-is).
static func parse_ini(text: String) -> Dictionary:
	var out := {}
	var section := ""
	for raw in text.split("\n"):
		var line := raw.strip_edges()
		if line == "" or line.begins_with("#") or line.begins_with(";"):
			continue
		if line.begins_with("[") and line.ends_with("]"):
			section = line.substr(1, line.length() - 2)
			if not out.has(section):
				out[section] = []
			continue
		var eq := line.find("=")
		if eq < 0 or section == "":
			continue
		out[section].append([line.substr(0, eq).strip_edges(), line.substr(eq + 1).strip_edges()])
	return out


static func write_ini(sections: Dictionary) -> String:
	var lines := PackedStringArray()
	for s in sections:
		lines.append("[%s]" % s)
		for kv in sections[s]:
			lines.append("%s = %s" % [kv[0], kv[1]])
	return "\n".join(lines) + "\n"


static func _value(pairs: Array, key: String, default := "") -> String:
	for kv in pairs:
		if kv[0] == key:
			return kv[1]
	return default


static func _load_dir(dir: String, into: Dictionary, builtin: bool) -> void:
	var d := DirAccess.open(dir)
	if d == null:
		return
	for f in d.get_files():
		if f.get_extension().to_lower() != "ini":
			continue
		var path := dir.path_join(f)
		var ini := parse_ini(FileAccess.get_file_as_string(path))
		var keys: Array = ini.get("Profile", ini.get("GCPad1", []))
		if keys.is_empty():
			continue
		var match_words: Array = []
		for w in _value(ini.get("Sparking", []), "Match").split(",", false):
			match_words.append(w.strip_edges().to_lower())
		var name := f.get_basename()
		into[name] = {"name": name, "path": path, "builtin": builtin, "keys": keys,
			"device": _value(keys, "Device", "?"), "match": match_words,
			"notes": _value(ini.get("Sparking", []), "Notes")}


## Every preset, sorted by name.
static func list() -> Array:
	migrate()
	var all := {}
	_load_dir(builtin_dir(), all, true)
	_load_dir(user_dir(), all, false)
	var names := all.keys()
	names.sort_custom(func(a, b): return String(a).naturalnocasecmp_to(b) < 0)
	var out: Array = []
	for n in names:
		out.append(all[n])
	return out


static func find(name: String) -> Dictionary:
	for p in list():
		if p["name"] == name:
			return p
	return {}


static func connected_pads() -> PackedStringArray:
	var names := PackedStringArray()
	for id in Input.get_connected_joypads():
		names.append(Input.get_joy_name(id))
	return names


## The preset "Auto" would use right now (first connected pad that matches one), or {}.
static func auto_pick() -> Dictionary:
	var presets := list()
	for pad in connected_pads():
		var lower := pad.to_lower()
		for p in presets:
			for w in p["match"]:
				if w != "" and w in lower:
					return p
	return {}


## The preset the current setting resolves to ({} = keep GCPadNew.ini as it is).
static func selected() -> Dictionary:
	var c := choice()
	if c == KEEP:
		return {}
	if c == AUTO:
		return auto_pick()
	var p := find(c)
	# A preset that's gone (renamed or deleted): fall back to Auto rather than nothing.
	return p if not p.is_empty() else auto_pick()


## GCPadNew.ini is shared by every game, but each game has its own buttons. [GCPad1] remembers
## whose mapping it holds (Settings controller/gcpad_game); before another game's mapping goes in,
## the one there is kept as that game's last mapping (<SparkingData>/controllers/<game>/
## last_used.gcpad), so going back to a game with nothing to apply (Keep, or Auto finding no
## preset for the pad) gives it its own buttons back, never the other game's.
static func _last_used_path(game_key: String) -> String:
	return Settings.data_path("controllers").path_join(game_key).path_join("last_used.gcpad")


static func _keep_previous_game_mapping() -> void:
	var owner := String(Settings.get_value("controller", "gcpad_game"))
	if owner == "" or owner == game():
		return
	var keys := current_keys()
	if keys.is_empty():
		return
	DirAccess.make_dir_recursive_absolute(_last_used_path(owner).get_base_dir())
	var f := FileAccess.open(_last_used_path(owner), FileAccess.WRITE)
	if f:
		f.store_string(write_ini({"GCPad1": keys}))


## The current game's last mapping (see above), or [].
static func last_used_keys() -> Array:
	var path := _last_used_path(game())
	if not FileAccess.file_exists(path):
		return []
	return parse_ini(FileAccess.get_file_as_string(path)).get("GCPad1", [])


## Linux / Mac have no XInput: an Xbox preset's "XInput/N/Gamepad" becomes the connected Xbox pad
## through SDL ("SDL/N/Xbox Series X Controller"). Dolphin's SDL pads answer to XInput's button
## and axis names, so only the device changes. Windows (or no pad connected): as it is.
static func for_this_system(keys: Array, os_name := OS.get_name(), pads := connected_pads()) -> Array:
	if os_name == "Windows":
		return keys
	var out: Array = []
	for kv in keys:
		var parts := String(kv[1]).split("/")
		if kv[0] == "Device" and parts.size() >= 3 and parts[0] == "XInput" and parts[1].is_valid_int():
			var pad := ""
			for name in pads:
				if "xbox" in name.to_lower() or "xinput" in name.to_lower():
					pad = name
					break
			if pad == "" and not pads.is_empty():
				pad = pads[0]
			if pad != "":
				out.append(["Device", "SDL/%s/%s" % [parts[1], pad]])
				continue
		out.append(kv)
	return out


## Writes a preset into GCPadNew.ini as [GCPad1]; other sections (ports 2-4) are kept.
static func apply(preset: Dictionary) -> bool:
	if preset.is_empty():
		return false
	_keep_previous_game_mapping()
	var path := gcpad_path()
	DirAccess.make_dir_recursive_absolute(path.get_base_dir())
	var ini := parse_ini(FileAccess.get_file_as_string(path)) if FileAccess.file_exists(path) else {}
	var sections := {"GCPad1": for_this_system(preset["keys"])}
	for s in ini:
		if s != "GCPad1":
			sections[s] = ini[s]
	var f := FileAccess.open(path, FileAccess.WRITE)
	if f == null:
		return false
	f.store_string(write_ini(sections))
	Settings.set_value("controller", "gcpad_game", game())
	return true


## Called before every game launch: the game's preset, else (Keep, or no preset for the pad) the
## mapping it last used if [GCPad1] holds another game's, else what's there.
static func apply_selected() -> void:
	if apply(selected()):
		return
	var owner := String(Settings.get_value("controller", "gcpad_game"))
	if owner != "" and owner != game():
		var last := last_used_keys()
		if not last.is_empty():
			apply({"name": "last used", "keys": last})
			return
	Settings.set_value("controller", "gcpad_game", game())


## The mapping currently in GCPadNew.ini's [GCPad1].
static func current_keys() -> Array:
	var path := gcpad_path()
	if not FileAccess.file_exists(path):
		return []
	return parse_ini(FileAccess.get_file_as_string(path)).get("GCPad1", [])


## Saves the current [GCPad1] mapping as <SparkingData>/controllers/<game>/<name>.ini.
static func save_current_as(name: String) -> String:
	return save_preset(name, current_keys())


## Writes <SparkingData>/controllers/<game>/<name>.ini ([Profile] = keys). Returns the saved name or "".
static func save_preset(name: String, keys: Array) -> String:
	if keys.is_empty():
		return ""
	var clean := name.strip_edges().validate_filename()
	if clean == "":
		return ""
	DirAccess.make_dir_recursive_absolute(user_dir())
	var path := user_dir().path_join(clean + ".ini")
	var f := FileAccess.open(path, FileAccess.WRITE)
	if f == null:
		return ""
	f.store_string(write_ini({"Profile": keys}))
	return clean


## Short "A = ..., B = ..." line for the description bar.
static func summary(preset: Dictionary) -> String:
	var parts: Array = []
	for b in ["A", "B", "X", "Y", "Z", "Start"]:
		var v := _value(preset.get("keys", []), "Buttons/" + b)
		if v != "":
			parts.append("%s: %s" % [b, v.replace("`", "")])
	return ",  ".join(parts)


# ---- Player 2 (offline only): a second controller in GameCube port 2, [GCPad2] in GCPadNew.ini.
# Its own preset choice per game (or the same as Player 1's) and its own controller: a Dolphin
# device string ("XInput/1/Gamepad"), or Auto = Player 1's controller type, next one along
# ("XInput/0/Gamepad" -> "XInput/1/Gamepad"). In netplay every player has one pad, [GCPad1].

const SAME := "same"   # Player 2: Player 1's preset


static func p2_on() -> bool:
	return bool(Settings.get_value("controller", "p2"))


static func set_p2_on(on: bool) -> void:
	Settings.set_value("controller", "p2", on)


static func p2_choice() -> String:
	var c := String(Settings.get_value("controller", game() + "_p2_preset"))
	return c if c != "" else SAME


static func set_p2_choice(value: String) -> void:
	Settings.set_value("controller", game() + "_p2_preset", value)


## Player 2's controller: a Dolphin device string, or "" (Auto).
static func p2_device() -> String:
	return String(Settings.get_value("controller", "p2_device"))


static func set_p2_device(device: String) -> void:
	Settings.set_value("controller", "p2_device", device)


## Player 2's mapping: the chosen preset's buttons (Player 1's own when "Same", or when that
## preset is gone), on Player 2's controller.
static func p2_keys() -> Array:
	var keys := for_this_system(p2_keys_base())
	var device := p2_device()
	if device == "":
		device = next_device(_value(keys, "Device"))
	var out: Array = []
	var has_device := false
	for kv in keys:
		if kv[0] == "Device":
			out.append(["Device", device])
			has_device = true
		else:
			out.append(kv)
	if not has_device and device != "":
		out.push_front(["Device", device])
	return out


## Player 2's preset buttons, on the preset's own controller (before Player 2's device goes in).
static func p2_keys_base() -> Array:
	var base: Dictionary = {} if p2_choice() == SAME else find(p2_choice())
	var keys: Array = base.get("keys", []) if not base.is_empty() else []
	if keys.is_empty():
		var p1 := selected()
		keys = p1.get("keys", []) if not p1.is_empty() else current_keys()
	return keys


## The same kind of controller, next one along: "XInput/0/Gamepad" -> "XInput/1/Gamepad".
## The keyboard stays the keyboard (two players on one keyboard need two presets).
static func next_device(device: String) -> String:
	var parts := device.split("/")
	if parts.size() < 3 or not parts[1].is_valid_int() or "Keyboard" in device:
		return device
	parts[1] = str(int(parts[1]) + 1)
	return "/".join(parts)


## Writes [GCPad2] (other sections kept). Before every offline launch while Player 2 is on.
static func apply_p2() -> bool:
	var keys := p2_keys()
	if keys.is_empty():
		return false
	var path := gcpad_path()
	DirAccess.make_dir_recursive_absolute(path.get_base_dir())
	var ini := parse_ini(FileAccess.get_file_as_string(path)) if FileAccess.file_exists(path) else {}
	ini["GCPad2"] = keys
	var sections := {}
	for s in ["GCPad1", "GCPad2", "GCPad3", "GCPad4"]:
		if ini.has(s):
			sections[s] = ini[s]
	for s in ini:
		if not sections.has(s):
			sections[s] = ini[s]
	var f := FileAccess.open(path, FileAccess.WRITE)
	if f == null:
		return false
	f.store_string(write_ini(sections))
	return true
