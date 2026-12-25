extends "res://scripts/screens/form_screen.gd"
## Aspect ratio, music, in-game HUD and other preferences.



func _init() -> void:
	super()
	notices = false   # no notification bars here


func screen_title() -> String:
	return "Options"


func build_rows() -> Array:
	return [
		{"type": "action", "key": "copies", "label": "Game Copies", "value": _copies_summary(),
			"desc": "Where each game's disc images are: PAL and NTSC-J (NTSC-U later),\nand which one Play Offline uses."},
		{"type": "choice", "key": "aspect", "label": "Aspect ratio", "values": ["16:9", "21:9", "4:3"],
			"value": Settings.get_value("options", "aspect"),
			"desc": "16:9 and 21:9 fill your screen (21:9 widens the view on ultrawide screens;\nthe HUD is stretched). F3 switches to 4:3 and back during a game (not online)."},
		{"type": "number", "key": "music_volume", "label": "Music volume", "min": 0, "max": 10, "step": 1,
			"value": Settings.get_value("options", "music_volume"),
			"desc": "Menu music (0 = off). It fades out while you play\nand comes back when the game closes."},
		{"type": "action", "key": "menu_music", "label": "Menu Music",
			"desc": "Pick a song for each menu: the launcher's own, one of yours, or none."},
		{"type": "number", "key": "sfx_volume", "label": "Sound effects", "min": 0, "max": 10, "step": 1,
			"value": Settings.get_value("options", "sfx_volume"),
			"desc": "Menu sounds: moving, selecting, players joining and leaving,\nmessages, a game starting (0 = off)."},
		{"type": "toggle", "key": "hud_health", "label": "Health %", "value": Settings.get_value("options", "hud_health"),
			"desc": "Both fighters' health as a percentage, in the top corners."},
		{"type": "toggle", "key": "hud", "label": "Match HUD offline", "value": Settings.get_value("options", "hud"),
			"desc": "Round score with player names on top of the game in offline play.\nDRAGON NET matches always show it, with the connection info."},
		{"type": "toggle", "key": "battle_hud", "label": "Battle HUD offline", "value": Settings.get_value("options", "battle_hud"),
			"disabled": not Settings.battle_hud_available(),
			"desc": "The game's own battle HUD (life bars, timer, gauges) in offline play.\nOff hides it (Tenkaichi 3 PAL). DRAGON NET matches always show it."},
		{"type": "choice", "key": "hud_names", "label": "Player names", "values": ["score", "bars"],
			"names": ["Next to the score", "Under the health bars"], "value": Settings.get_value("options", "hud_names"),
			"desc": "Where the match HUD shows the player names (Tenkaichi 3). The win counter stays\nat the top in the middle either way."},
		{"type": "toggle", "key": "input_display", "label": "Your input history", "value": Settings.get_value("options", "input_display"),
			"desc": "Your inputs down the side of the game, like a fighting game's training mode:\nframes held, direction (dot = neutral), buttons. Buffer Training has its own switch."},
		{"type": "toggle", "key": "input_display_other", "label": "P2 input history", "value": Settings.get_value("options", "input_display_other"),
			"desc": "Player 2's inputs down the right side, offline only.\nNever shown in online matches."},
		{"type": "toggle", "key": "show_fps", "label": "FPS counter", "value": Settings.get_value("options", "show_fps"),
			"desc": "Show frames per second in the top-left corner."},
		{"type": "toggle", "key": "minimize_while_playing", "label": "Hide menu while playing",
			"value": Settings.get_value("options", "minimize_while_playing"),
			"desc": "Minimise this window while a game runs.\nHold Select in game for the in-game menu."},
		{"type": "choice", "key": "language", "label": "Language", "values": Lang.LANGUAGES,
			"names": Lang.LANGUAGES.map(func(c): return Lang.NAMES[c]), "value": Lang.current() if Lang.chosen() else "en",
			"desc": "The menus' language. Changes right away."},
		{"type": "toggle", "key": "discord", "label": "Discord status", "value": Settings.get_value("options", "discord"),
			"desc": "Show what you're doing on your Discord profile (menus, lobby, match).\nFriends can join a public lobby you host from there."},
		{"type": "choice", "key": "profile", "label": "Profile", "values": ["user", "user2"],
			"names": ["user (primary)", "user2 (secondary)"], "value": Settings.get_value("paths", "profile"),
			"desc": "Primary and secondary user profiles for online play.\nOnly change to user2 for LAN testing."},
		{"type": "action", "key": "textures", "label": "Enhanced textures", "value": _textures_summary(),
			"desc": "The HD texture pack: an optional download, not part of the updates.\nDownload it, check it or remove it."},
		{"type": "action", "key": "updates", "label": "Updates", "value": Updater.summary(),
			"desc": "Check for a newer build now (it also checks at every start).\nUpdates need a DRAGON NET login."},
		{"type": "action", "key": "back", "label": "Back", "desc": "Back to the main menu."},
	]


func _copies_summary() -> String:
	var parts := PackedStringArray()
	for key in Settings.GAME_ORDER:
		var n := Settings.owned_versions(key).size()
		if n > 0:
			parts.append("%s ×%d" % [Settings.GAMES[key]["glyph"], n])
	return "  ".join(parts) if not parts.is_empty() else tr("None")


## The texture pack's state for its row (a download in progress: how far).
func _textures_summary() -> String:
	if Updater.pack_job == Updater.TEXTURES_PACK and Updater.busy():
		return "%d%%" % (100 * Updater.done_bytes / maxi(Updater.total_bytes, 1)) \
			if Updater.state == "downloading" else tr("Checking...")
	var info := Updater.pack_info(Updater.TEXTURES_PACK)
	if info["installed"] or (not info["known"] and info["wanted"]):
		return tr("Installed")
	if info["known"] and int(info["present"]) > 0:
		return tr("Partly here")
	return tr("Not installed") if info["known"] else tr("Download")


func on_enter() -> void:
	super()
	Updater.changed.connect(_on_updater)


func _exit_tree() -> void:
	if Updater.changed.is_connected(_on_updater):
		Updater.changed.disconnect(_on_updater)


func _on_updater() -> void:
	if is_inside_tree() and list:
		list.update_row("textures", {"value": _textures_summary()})


func on_press(key: String) -> void:
	if key == "menu_music":
		app.push(load("res://scripts/screens/menu_music.gd").new())
		return
	if key == "textures":
		app.push(load("res://scripts/screens/textures_pack.gd").new())
		return
	if key == "updates":
		if Updater.state == "available":
			app.push(load("res://scripts/screens/update.gd").new())
			return
		list.update_row("updates", {"value": tr("Checking...")})
		await Updater.check(false)   # found -> Main opens the update screen
		if is_inside_tree():
			list.update_row("updates", {"value": Updater.summary()})
			if Updater.state != "available":
				app.toast(Updater.result_text(), 4.0)
		return
	if key == "copies":
		var items: Array = []
		for k in Settings.GAME_ORDER:
			var g: Dictionary = Settings.GAMES[k]
			items.append({"label": g["title"], "glyph": g["glyph"], "color": g["color"],
				"desc": func():
					var owned := Settings.owned_versions(k)
					return tr("%s copies: %s.\nPlay Offline uses %s.") % [g["short"],
						", ".join(owned.map(func(v): return Settings.version_name(k, v))) if not owned.is_empty() else tr("none yet"),
						Settings.version_name(k, Settings.offline_version(k)) if not owned.is_empty() else "-"],
				"action": func(): app.push(load("res://scripts/screens/game_copies.gd").new().setup(k))})
		items.append({"label": "Back", "glyph": "B", "color": "#8a9bb0", "back": true, "desc": "Back to Options."})
		var m: Control = app.menu("Game Copies", items, "main_menu")
		m.notices = false
		app.push(m)
		return
	super(key)


func on_value(key: String, value: Variant) -> void:
	if key == "profile":
		Settings.set_value("paths", "profile", value)
		return
	if key == "language":
		app.choose_language(String(value), "options")
		return
	Settings.set_value("options", key, value)
	if key == "hud_names" and Dolphin.is_running():
		Dolphin.send("hud_names " + String(value))   # a game on: moves right away
	if key == "music_volume":
		Music.apply_volume()
	elif key == "sfx_volume":
		Sfx.play("move")
