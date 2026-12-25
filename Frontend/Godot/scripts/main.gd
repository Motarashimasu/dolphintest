extends Control
## Root of the frontend: the BT3-style backdrop (sky, header, description bar), a stack of
## screens, the menus' structure, and the window handling around a running game
## (minimise while playing, small always-on-top in-game menu on a held Select).

const Style := preload("res://scripts/ui/style.gd")
const CarouselScreen := preload("res://scripts/screens/carousel_screen.gd")
const CrashLog := preload("res://scripts/crash_log.gd")
const SCREENS := "res://scripts/screens/%s.gd"

const BASE_SIZE := Vector2i(1280, 720)

var _stack: Array = []
var _bg: Control
var _bg_image: TextureRect
var _scenery: Control
var _header: Control
var _title: Label
var _desc_bar: Control
var _desc: Label
var _hints: HBoxContainer
var _screens: Control
var _overlay: Control        # toast + debug log, above screens
var _fade: ColorRect         # menu transitions: covers everything, then fades out
var _fade_tween: Tween
var transitions := true      # tests turn the fades off so screenshots aren't half-faded
var _toast: Label
var _toast_timer: SceneTreeTimer
var _log_panel: Panel
var _log_text: RichTextLabel
var notifier: Control        # the red / blue / yellow notification bars (scripts/ui/notifier.gd)
var social_popups: Control   # friends coming online, admin messages (scripts/ui/social_popups.gd)

# In-game menu (compact window) state.
var _compact: Control = null
var _saved_window := {}
var _game_rect := Rect2i()   # last `window` event: the game picture, in screen pixels
var ignore_focus := false    # tests: accept input without window focus


func _ready() -> void:
	get_window().min_size = Vector2i(640, 360)
	get_window().title = "DRAGON BALL Sparking! Collection PC"
	Style.load_skin()
	Input.mouse_mode = Input.MOUSE_MODE_HIDDEN   # menus are controller / keyboard only
	if not "--ui-tour" in OS.get_cmdline_user_args():
		get_window().mode = menu_window_mode()
	_build_backdrop()
	Dolphin.event.connect(_on_dolphin_event)
	Dolphin.crashed.connect(_on_game_crashed)
	Social.online_changed.connect(_on_online_changed)
	Presence.joined_from_discord.connect(_on_discord_join)
	Pad.kind_changed.connect(func(_k): _refresh_hints())
	var user_args := OS.get_cmdline_user_args()
	var tour := user_args.find("--ui-tour")
	# F9 (skin reload) rebuilds the scene: straight back to the menu, no splash.
	var reloading: bool = Engine.get_meta("skin_reload", false)
	Engine.set_meta("skin_reload", false)
	if tour < 0 and not "--no-splash" in user_args and not reloading:
		_show_splash()
	push(_main_menu())
	var lang_check := user_args.find("--lang-check")
	if lang_check >= 0 and not reloading:
		Settings.use_file(user_args[lang_check + 1])
		Pad.ignore_focus = true
		ignore_focus = true
		get_tree().root.add_child.call_deferred(load("res://tests/lang_check.gd").new())
	elif lang_check >= 0:
		ignore_focus = true
	var update_check := user_args.find("--update-check")
	if update_check >= 0:
		Settings.use_file(user_args[update_check + 1])
		add_child(load("res://tests/update_check.gd").new())
		return
	var disc_check := user_args.find("--disc-check")
	if disc_check >= 0:
		Settings.use_file(user_args[disc_check + 1])
		add_child(load("res://tests/disc_check.gd").new())
		return
	if "--pad-check" in user_args:
		add_child(load("res://tests/pad_check.gd").new())
		return
	if tour >= 0 and tour + 1 < user_args.size():
		# Automated test: tests/ui_tour.gd drives the menus (see tests/run_ui_tour.py).
		var t: Node = load("res://tests/ui_tour.gd").new()
		t.config_path = user_args[tour + 1]
		add_child(t)
		return
	var reopen: String = Engine.get_meta("reopen", "")
	Engine.set_meta("reopen", "")
	if reopen != "":
		open(reopen)   # e.g. Options, after switching the language
	Updater.found.connect(_on_update_found)
	if not reloading and lang_check < 0:
		Updater.check.call_deferred(false)   # (needs the release key, a login: else nothing)
	Settings.mac_clear_quarantine()   # (Mac: so the launcher may start Dolphin; nothing elsewhere)
	if Settings.mac_translocated():
		push(_mac_translocated_screen())
	elif not Settings.data_writable():
		push(_read_only_screen())
	elif not Lang.chosen():
		push(_language_menu(true))
	elif Settings.needs_setup():
		push(load(SCREENS % "setup").new())
	elif not Discs.pending().is_empty():
		push(load(SCREENS % "disc_pending").new())   # a copy to build from the player's disc
	elif not reloading:
		var report := CrashLog.check_previous_launcher_run()
		if report != "":
			crash_popup(tr("The launcher closed unexpectedly last time"), report)


## A newer build (Updater.check): the update screen downloads and installs it, unless a game or
## a lobby is on (then it waits for Options > Updates or the next start).
func _on_update_found() -> void:
	if Dolphin.is_running() or (top() and top().get_script() == load(SCREENS % "update")):
		return
	push(load(SCREENS % "update").new())


## SparkingData can't be written (installed under Program Files...): nothing would be saved and
## Dolphin would hang at boot. Say so plainly instead.
## Mac: macOS opened the launcher from a temporary copy of a downloaded, still-quarantined folder,
## away from Dolphin and SparkingData. A Terminal command (Docs/MACOS.md) clears the mark.
func _mac_translocated_screen() -> Control:
	return _menu("Almost ready", [
		{"label": "Exit", "glyph": "X", "color": "#e8663d",
			"desc": tr("macOS opened the launcher from a temporary copy, so it can't find the game files.\nMove the game folder out of Downloads (e.g. to Applications or Documents), then in Terminal run:\nxattr -dr com.apple.quarantine <the game folder>\nand open the launcher again."),
			"action": func(): get_tree().quit()},
		{"label": "Continue anyway", "glyph": "C", "color": "#8a9bb0",
			"desc": tr("Games won't start until the folder is set up."),
			"back": true},
	])


func _read_only_screen() -> Control:
	var where := Settings.data_dir().replace("/", "\\") if OS.get_name() == "Windows" else Settings.data_dir()
	var s := _menu("Can't save here", [
		{"label": "Exit", "glyph": "X", "color": "#e8663d",
			"desc": tr("This folder is read-only for the launcher:\n%s\nMove the whole game folder somewhere like Documents or C:\\Games (not Program Files),\nor run the launcher as administrator.") % where,
			"action": func(): get_tree().quit()},
		{"label": "Continue anyway", "glyph": "C", "color": "#8a9bb0",
			"desc": tr("Settings won't be saved and games may not start."),
			"back": true},
	])
	return s


## First launch (and Options > Language): pick the menus' language. Each item speaks its own
## language, so it's readable whatever is set now.
func _language_menu(first_launch := false) -> Control:
	var items: Array = []
	var desc := {
		"en": "Menus in English.\nYou can change this later in Options.",
		"es": "Menús en español.\nPuedes cambiarlo más tarde en Opciones.",
		"it": "Menu in italiano.\nPuoi cambiarlo più tardi in Opzioni.",
		"ja": "メニューを日本語で表示します。\n後からオプションで変更できます。",
	}
	for code in Lang.LANGUAGES:
		items.append({"label": Lang.NAMES[code], "glyph": code.to_upper(), "color": "#f2b531",
			"desc": desc[code], "action": func(): choose_language(code)})
	var s := _menu("Language / Idioma / Lingua / 言語", items)
	s.set_meta("first_launch", first_launch)
	return s


## Switches the language and rebuilds the menus in it (no splash), coming back to `reopen`.
func choose_language(code: String, reopen := "") -> void:
	Lang.set_language(code)
	Engine.set_meta("skin_reload", true)
	Engine.set_meta("reopen", reopen)
	# After this input event is done (the scene it belongs to is about to go away).
	get_tree().reload_current_scene.call_deferred()


# --- Screen stack ------------------------------------------------------------------------

## Menu change: the new menu fades in from black, or from white into a DRAGON NET lobby
## (colors and times: Transitions in look/menu_look.tres).
func _transition(screen: Control) -> void:
	if not transitions or _fade == null:
		return
	var lobby: bool = screen.has_method("screen_fade") and screen.screen_fade() == "lobby"
	var color: Color = Style.LOBBY_FADE_COLOR if lobby else Style.FADE_COLOR
	var time: float = Style.LOBBY_FADE_TIME if lobby else Style.FADE_TIME
	if time <= 0.0:
		return
	if _fade_tween and _fade_tween.is_valid():
		_fade_tween.kill()
	_fade.color = Color(color, 1.0)
	_fade.visible = true
	_fade_tween = create_tween()
	_fade_tween.tween_property(_fade, "color:a", 0.0, time).set_trans(Tween.TRANS_SINE).set_ease(Tween.EASE_OUT)
	_fade_tween.tween_callback(func(): _fade.visible = false)


func push(screen: Control) -> void:
	_transition(screen)
	if not _stack.is_empty():
		_stack.back().visible = false
	screen.app = self
	_stack.append(screen)
	_screens.add_child(screen)
	screen.on_enter()
	_apply_chrome(screen)


func pop() -> void:
	if _stack.size() <= 1:
		return
	var old: Control = _stack.pop_back()
	old.queue_free()
	var top: Control = _stack.back()
	_transition(top)
	top.visible = true
	_apply_chrome(top)
	top.on_resume()


func replace(screen: Control) -> void:
	_transition(screen)
	var old: Control = _stack.pop_back()
	old.queue_free()
	_stack.append(screen)
	screen.app = self
	_screens.add_child(screen)
	screen.on_enter()
	_apply_chrome(screen)


## Pops screens until `predicate(screen)` is true for the top one (or only the root is left).
func pop_to(predicate: Callable) -> void:
	while _stack.size() > 1 and not predicate.call(_stack.back()):
		pop()


func top() -> Control:
	return _stack.back() if not _stack.is_empty() else null


func _apply_chrome(screen: Control) -> void:
	_title.text = screen.screen_title()
	_header.visible = screen.show_header
	_desc_bar.visible = screen.show_desc_bar
	if _bg_image:
		_bg_image.texture = Style.background(music_for_stack())
		if _scenery:
			_scenery.visible = _bg_image.texture == null
	set_desc(screen.current_desc() if screen.has_method("current_desc") else screen.screen_desc())
	if not _splash:
		Music.play(music_for_stack())
	_refresh_hints()


## Button hints for the top screen, in the controller's own prompts (A/B, ×/O or Enter/Esc).
func _refresh_hints() -> void:
	var t := top()
	if t == null:
		return
	for c in _hints.get_children():
		c.queue_free()
	for h in t.screen_hints():
		_hints.add_child(_hint(h[0], h[1], h[2]))


## The music of the top screen, or of the nearest screen below that names one. Inside a game's
## menus other than Tenkaichi 3's, its own tracks and pictures: "bt2_netplay" for "netplay"
## (see Settings.GAMES[...]["tracks"]); the main menu's are shared.
func music_for_stack() -> String:
	var m := ""
	for i in range(_stack.size() - 1, -1, -1):
		m = _stack[i].screen_music()
		if m != "":
			break
	if m == "" or m == "main_menu":
		return m
	var key := game_on_stack()
	return String(Settings.GAMES[key]["tracks"]) + m if key != "" else m


## The game whose menus are open ("bt3", "bt2"), or "" (main menu, options...).
func game_on_stack() -> String:
	for sc in _stack:
		var g := String(sc.get("game"))
		if Settings.GAMES.has(g):
			return g
	return ""


## The top screen changed what it shows (title, music, background) while open.
func refresh_chrome() -> void:
	if top():
		_apply_chrome(top())


func set_title(text: String) -> void:
	_title.text = text


func set_desc(text: String) -> void:
	_desc.text = text
	# Long definitions get a smaller font so they fit the bar.
	var ls := _desc.label_settings
	var size := 28
	var shown := _desc.atr(text)   # what the label shows: the translation (Japanese is wider)
	while size > 17:
		var h := ls.font.get_multiline_string_size(shown, HORIZONTAL_ALIGNMENT_LEFT, _desc.size.x, size).y
		if h * 1.2 <= _desc.size.y:
			break
		size -= 1
	ls.font_size = size


func toast(text: String, seconds := 3.0) -> void:
	_toast.text = text
	_toast.visible = true
	var t := get_tree().create_timer(seconds)
	_toast_timer = t
	await t.timeout
	if _toast_timer == t:
		_toast.visible = false


## Opens a screen that launches Dolphin, or Setup first if paths are missing.
func open_checked(script_name: String) -> void:
	if require_setup():
		open(script_name)


func open(script_name: String) -> Control:
	var s: Control = load(SCREENS % script_name).new()
	push(s)
	return s


## Every launch goes through here: missing paths open the Setup screen instead.
func require_setup() -> bool:
	if not Settings.data_writable():
		toast(tr("The game folder is read-only (Program Files?). Move it, or run as administrator."), 5.0)
		return false
	if Settings.is_configured():
		return true
	var missing := Settings.missing_paths()
	if missing.size() == 1 and missing[0] == "game file":
		# This game / version has no copy (or it moved): its Game Copies page.
		var g: Dictionary = Settings.GAME
		toast(tr("Your %s %s copy isn't set or has moved.") % [g["title"], Settings.version_name(g["key"], g["version"])], 4.0)
		push(load(SCREENS % "game_copies").new().setup(g["key"]))
		return false
	toast(tr("Missing: %s") % ", ".join(missing))
	open("setup")   # only the missing parts can be fixed there
	return false


# --- Menus -------------------------------------------------------------------------------

func _menu(title: String, items: Array, music := "", start := 0) -> Control:
	return CarouselScreen.new().setup(title, items, start, music)


## A carousel menu (other screens' small pickers).
func menu(title: String, items: Array, music := "", start := 0) -> Control:
	return _menu(title, items, music, start)


func _main_menu() -> Control:
	var items: Array = []
	for key in Settings.GAME_ORDER:
		var g: Dictionary = Settings.GAMES[key]
		items.append({"label": g["title"], "glyph": g["glyph"], "color": g["color"],
			# (In Japanese the title already is the Japanese one: game_terms.gd.)
			"desc": tr("%s.\nPlay offline or online, set up controllers and codes.") % g["full_title"]
					if Lang.current() == "ja" else
					tr("%s (%s).\nPlay offline or online, set up controllers and codes.") % [g["full_title"], g["jp"]],
			"action": func():
				Settings.use_game(key)
				push(_game_menu(key))})
	# Coming games: faded, not selectable yet.
	for soon in [["Sparking! (2005)", "1", "#e0a030"], ["Tenkaichi Tag Team", "T", "#d0503c"]]:
		items.append({"label": soon[0], "glyph": soon[1], "color": soon[2], "faded": true,
			"disabled": true, "disabled_text": "Releasing soon..!", "desc": "Releasing soon..!"})
	return _menu("Main Menu", items + [
		{"label": "Video Settings", "glyph": "V", "color": "#9b6be6",
			"desc": "Change your video settings here.",
			"action": func(): open("video_settings")},
		{"label": "Options", "glyph": "O", "color": "#2ec4c4",
			"desc": "Aspect ratio, music, health %, match HUD\nand other preferences.",
			"action": func(): open("options")},
		{"label": "Support", "glyph": "?", "color": "#4c8fe8",
			"desc": "Need help? Opens the support page in your web browser.",
			"action": open_support},
		{"label": "Exit", "glyph": "X", "color": "#8a9bb0", "desc": "Close the collection.",
			"action": quit_app},
	], "main_menu")


const SUPPORT_URL := "https://tecshideout.ct.ws/sparking/support.php"


## Main Menu > Support: the DRAGON NET site's support page, in the web browser.
func open_support() -> void:
	var base := String(Settings.get_value("ranked", "server"))   # (the site, never the mirror)
	var url := base.trim_suffix("/") + "/support.php" if base.begins_with("http") else SUPPORT_URL
	Ranked.open_url.call(url)
	toast(tr("Opening the support page in your browser..."), 2.0)


## A game's menu. Everything under it works on that game (Settings.use_game): Play Offline runs
## its offline copy, DRAGON NET first asks which version to play.
func _game_menu(key: String) -> Control:
	var g: Dictionary = Settings.GAMES[key]
	var items: Array = [
		{"label": "Play Offline", "glyph": "P", "color": "#f2b531",
			"desc": func():
				if Settings.owned_versions(key).is_empty():
					return tr("Play on your own, with your own save data.\nAdd your copy first: Options > Game Copies.")
				return tr("Play on your own, with your own save data (%s copy).\nSingle Battle, Team Battle, story mode: everything the game has.") % Settings.version_name(key, Settings.offline_version(key)),
			"action": func():
				Settings.use_game(key)
				open_checked("play_offline")},
		{"label": "DRAGON NET", "glyph": "D", "color": "#3fa9f5",
			"desc": "Fight other players online. Browse public lobbies,\nhost a match, or let matchmaking find you one.",
			"action": func(): open_netplay(key)},
		{"label": "Controller Setup", "glyph": "C", "color": "#4cc38a",
			"desc": "Set up your controller for this game.",
			"action": func():
				Settings.use_game(key)
				open("controller_setup")},
		{"label": "Modifications", "glyph": "M", "color": "#e8663d",
			"desc": "Graphics (Enhanced / Legacy), button prompts\n(GameCube / PlayStation / Xbox) and codes.",
			"action": func():
				Settings.use_game(key)
				push(_modifications_menu())},
	]
	if g["terminology"]:
		items.append({"label": "Tenkaichi Terminology", "glyph": "T", "color": "#ffd23f",
			"desc": "What every mechanic and tech is called, what it does, and a demo of each.\nCreated by Majin Xu & Creatful_Chaos of 'BT3 North America'.",
			"action": func(): push(_terminology_menu())})
	items.append({"label": "Back", "glyph": "B", "color": "#8a9bb0", "back": true,
		"desc": "Back to the main menu."})
	var menu := _menu(g["short"], items, "game_menu")
	menu.game = key   # its menus' music and pictures, and (Tenkaichi 3) the yellow ranked notices
	return menu


## DRAGON NET of a game: first the version to play, when there's more than one copy of it.
func open_netplay(key: String) -> void:
	var owned := Settings.owned_versions(key)
	if owned.is_empty():
		toast(tr("Add a %s copy first (Options > Game Copies).") % Settings.GAMES[key]["title"], 4.0)
		push(load(SCREENS % "game_copies").new().setup(key))
		return
	if owned.size() == 1:
		Settings.use_game(key, owned[0])
		push(_netplay_menu())
		return
	var g: Dictionary = Settings.GAMES[key]
	var items: Array = []
	for v in owned:
		items.append({"label": Settings.version_name(key, v), "glyph": String(v).left(1), "color": g["color"],
			"desc": tr("Play DRAGON NET on your %s copy (%s).\nOnly players on the same version can play together.") % [Settings.version_name(key, v), g["versions"][v]],
			"action": func():
				Settings.use_game(key, v)
				Settings.set_value("games", key + "_netplay", v)
				replace(_netplay_menu())})
	items.append({"label": "Back", "glyph": "B", "color": "#8a9bb0", "back": true,
		"desc": "Back to the game menu."})
	var last := String(Settings.get_value("games", key + "_netplay"))
	push(_menu("Which version?", items, "netplay", maxi(owned.find(last), 0)))


var _terminology: Dictionary = {}


func terminology() -> Dictionary:
	if _terminology.is_empty():
		var data = JSON.parse_string(FileAccess.get_file_as_string("res://data/terminology.json"))
		_terminology = data if data is Dictionary else {"categories": []}
	return _terminology


func _terminology_menu() -> Control:
	var doc := terminology()
	var items: Array = []
	for c in doc.get("categories", []):
		var cat: Dictionary = c
		items.append({"label": cat["name"], "glyph": cat["glyph"], "color": cat["color"],
			"desc": tr("%s\n%d terms.") % [cat["desc"], cat["terms"].size()],
			"action": func(): push(load(SCREENS % "terminology_terms").new().setup(cat))})
	items.append({"label": "Contributors", "glyph": "C", "color": "#8a9bb0",
		"desc": String(doc.get("contributors", ""))})
	items.append({"label": "Back", "glyph": "B", "color": "#8a9bb0", "back": true,
		"desc": "Back to the game menu."})
	return _menu("Terminology", items, "terminology")


func _modifications_menu() -> Control:
	var menu := _menu("Modifications", [
		{"label": "Graphics", "glyph": "G", "color": "#9b6be6",
			"desc": func(): return tr("Enhanced (HD textures) or Legacy (original textures).\nNow: %s") % Settings.get_value("options", "graphics"),
			"action": func(): push(load(SCREENS % "variant_picker").new().setup("graphics"))},
		{"label": "Button Prompts", "glyph": "B", "color": "#3fa9f5",
			"desc": func(): return tr("GameCube, PlayStation or Xbox buttons in the game.\nNow: %s") % Settings.option_name("buttons", Settings.get_value("options", "buttons")),
			"action": func(): push(load(SCREENS % "variant_picker").new().setup("buttons"))},
		{"label": "Codes", "glyph": "C", "color": "#e8663d",
			"desc": "Turn this game's codes on or off\nfor offline play.",
			"action": open_checked.bind("modifications")},
		{"label": "Training Display", "glyph": "T", "color": "#3fbf6b", "game": "bt3",
			"desc": func(): return tr("Hitboxes and frame data in offline games (never online).\nNow: %s") \
					% tr("On" if Settings.training_display_on() else "Off"),
			"action": func(): push(load(SCREENS % "training_display").new())},
		{"label": "Back", "glyph": "B", "color": "#8a9bb0", "back": true,
			"desc": "Back to the game menu."},
	].filter(func(i): return String(i.get("game", Settings.game)) == Settings.game), "game_menu")
	menu.notices = false   # no notification bars in Modifications
	return menu


## The DRAGON NET menu's title: the version (when there's more than one) and players online.
func _netplay_title() -> String:
	var title := "DRAGON NET"
	if Settings.owned_versions(Settings.game).size() > 1:
		title = "DRAGON NET (%s)" % Settings.version_name(Settings.game, Settings.current_version())
	if Social.online_count >= 0:
		title += "   ·   " + tr("%d online") % Social.online_count
	return title


func _on_online_changed() -> void:
	var t := top()
	if t and t.get_meta("netplay_menu", false):
		t.title = _netplay_title()
		set_title(t.title)


func _netplay_menu() -> Control:
	var title := _netplay_title()
	var m := _netplay_menu_items(title)
	m.set_meta("netplay_menu", true)
	m.set_meta("player_card", true)   # your profile card on the right (scripts/ui/player_card.gd)
	return m


func _netplay_menu_items(title: String) -> Control:
	return _menu(title, [
		{"label": "Quick Match", "glyph": "Q", "color": "#3fbf6b",
			"desc": "Single Battle against the next player who's searching. Play Buffer Training\nwhile you wait. Needs a DRAGON NET account.",
			"action": func(): _open_ranked(func(): open("quick_match"))},
		{"label": "Lobby Browser", "glyph": "L", "color": "#3fa9f5",
			"desc": "Public lobbies of players on this same version:\nmode, host, region and connection. Pick one to join.",
			"action": open_checked.bind("lobby_browser")},
		{"label": "Player Match", "glyph": "P", "color": "#f2b531",
			"desc": "Host your own lobby, or find a match\nfor the mode you want to play.",
			"action": func(): push(_player_match_menu())},
		{"label": "Battle Lounge", "glyph": "L", "color": "#e8663d",
			"desc": "Winner stays on, loser goes to the back of the line.\nSingle Battle: first to 2 wins. Team Battle: 1 win.",
			"action": func(): push(_koth_menu())},
		{"label": "Buffer Training", "glyph": "T", "color": "#3fbf6b",
			"desc": "Play in Training Mode, with the option to practice with pad buffering to emulate an online environment, so you can be prepared for anything! near or far!",
			"action": open_buffer_training},
		{"label": "Ranked Match", "glyph": "R", "color": "#c94bd6", "bumper": true,
			"desc": "Rated 1-on-1 matches with a leaderboard. Single Battle is first to 2 wins\n(FT2), Team Battle is one match. Needs a DRAGON NET account.",
			"action": func(): push(_ranked_menu())},
		{"label": "Replays", "glyph": "V", "color": "#ff8a3d",
			"desc": "Your recorded matches: ranked ones, and Player Match / Battle Lounge\ngames recorded with Record matches on (those stay on this PC).",
			"action": func(): open("replays")},
		_friends_item(),
		{"label": "Profile", "glyph": "P", "color": "#5865f2",
			"desc": "Your DRAGON NET account, ratings and records.",
			"action": func(): open("ranked_account")},
		{"label": "Back", "glyph": "B", "color": "#8a9bb0", "back": true,
			"desc": "Back to the game menu."},
	], "netplay")


## Buffer Training: a solo, unlisted netplay lobby that boots the training state
## ([Sparking.Modes] Training) so the pad buffer can be felt and changed while playing.
func open_buffer_training() -> void:
	if not require_setup():
		return
	var lobby: Control = load(SCREENS % "lobby").new()
	push(lobby.setup("training", Settings.training_args(), "training"))


## Ranked Match: its own lobby browser, host and find (ranked lobbies only, 2 players, no
## spectators), the leaderboard and replays. (The profile is in the DRAGON NET menu.) Everything but the leaderboard needs
## the DRAGON NET account first.
func _ranked_menu() -> Control:
	return _menu("Ranked Match", [
		{"label": "Lobby Browser", "glyph": "L", "color": "#3fa9f5",
			"desc": "Ranked lobbies only: the host's rating, mode and region.\nPick one to play a ranked match.",
			"action": func(): _open_ranked(func(): open("ranked_browser"))},
		{"label": "Host", "glyph": "H", "color": "#f2b531",
			"desc": "Open a ranked lobby: Single Battle FT2 (first to 2 wins)\nor Team Battle (one match).",
			"action": func(): _open_ranked(func(): push(load(SCREENS % "host_options").new().with_ranked(true)))},
		{"label": "Find", "glyph": "F", "color": "#e8663d",
			"desc": "Join the best open ranked lobby for your mode and region,\nor open one others can find.",
			"action": func(): _open_ranked(func(): open("ranked_find"))},
		{"label": "Leaderboard", "glyph": "T", "color": "#3fbf6b",
			"desc": "Standings by mode and region, and the all-time record.",
			"action": func(): open("leaderboard")},
		{"label": "Replays", "glyph": "V", "color": "#ff8a3d",
			"desc": "Watch your ranked matches again, from the first round\nto the last KO. Saved automatically.",
			"action": func(): open("replays")},
		{"label": "Replay Search", "glyph": "S", "color": "#c86bfa",
			"desc": "Everyone's shared ranked replays: search by player name,\ndownload one and watch it.",
			"action": func(): open("replay_search")},
		{"label": "Back", "glyph": "B", "color": "#8a9bb0", "back": true,
			"desc": "Back to the DRAGON NET menu."},
	], "netplay")


## Friends, in every game's DRAGON NET menu (one friends list for all of them).
func _friends_item() -> Dictionary:
	return {"label": "Friends", "glyph": "F", "color": "#3fbf6b",
		"desc": func():
			if not Ranked.logged_in():
				return tr("Your DRAGON NET friends: who's online, friend requests.\nNeeds a DRAGON NET account (made here).")
			var n := Social.friends.filter(func(f): return f.get("online", false)).size()
			return tr("Your DRAGON NET friends: who's online, friend requests.\n%d online now.") % n,
		"action": open_friends}


## Friends: needs the DRAGON NET account (the login screen continues on).
func open_friends() -> void:
	var go := func(): open("friends")
	if Ranked.logged_in() and not Ranked.needs_account:
		go.call()
	else:
		push(load(SCREENS % "ranked_account").new().setup(go))


## Ranked screens need the game set up and a DRAGON NET account (the login screen continues on).
func _open_ranked(then: Callable) -> void:
	if not require_setup():
		return
	if Ranked.logged_in() and not Ranked.needs_account:
		then.call()
	else:
		push(load(SCREENS % "ranked_account").new().setup(then))


## Battle Lounge: same Host / Find / browser as Player Match, but only KOTH lobbies.
func _koth_menu() -> Control:
	return _menu("Battle Lounge", [
		{"label": "Lobby Browser", "glyph": "L", "color": "#3fa9f5",
			"desc": "Battle Lounge lobbies only. Get in line in one with room:\nif a set is on, you join as soon as it ends.",
			"action": func(): _open_koth("lobby_browser")},
		{"label": "Host", "glyph": "H", "color": "#f2b531",
			"desc": "Open a Battle Lounge lobby: Single Battle (first to 2)\nor Team Battle (1 win). Up to 8 people in line.",
			"action": func(): _open_koth("host_options")},
		{"label": "Find", "glyph": "F", "color": "#e8663d",
			"desc": "Get in line in the nearest Battle Lounge lobby\n(or open one others can find).",
			"action": func(): _open_koth("find_match")},
		{"label": "Back", "glyph": "B", "color": "#8a9bb0", "back": true,
			"desc": "Back to the DRAGON NET menu."},
	], "netplay")


func _open_koth(script_name: String) -> void:
	if require_setup():
		push(load(SCREENS % script_name).new().with_koth(true))


func _player_match_menu() -> Control:
	return _menu("Player Match", [
		{"label": "Host", "glyph": "H", "color": "#f2b531",
			"desc": "Create a lobby: room code or IP, Single or Team Battle,\nyour name, and whether it shows in the Lobby Browser.",
			"action": open_checked.bind("host_options")},
		{"label": "Find", "glyph": "F", "color": "#3fa9f5",
			"desc": "Pick Single Battle, Team Battle or Any, and get put in\nthe nearest open lobby (or host one others can find).",
			"action": open_checked.bind("find_match")},
		{"label": "Back", "glyph": "B", "color": "#8a9bb0", "back": true,
			"desc": "Back to the DRAGON NET menu."},
	], "netplay")


func quit_app() -> void:
	if Dolphin.is_running():
		Dolphin.quit_session(2000)
		await Dolphin.exited
	get_tree().quit()


# --- Input -------------------------------------------------------------------------------

func _input(event: InputEvent) -> void:
	# Controller and keyboard only: the mouse would steal the selection (hover, clicks, wheel).
	if event is InputEventMouse:
		get_viewport().set_input_as_handled()
		return
	# The controller belongs to the game while it runs (unless the in-game menu is open). Dropped
	# here, before the menus' own input handling sees it.
	if (event is InputEventJoypadButton or event is InputEventJoypadMotion) and not Pad.accepts():
		Pad.note_ignored(event)
		get_viewport().set_input_as_handled()
		return
	# A text field being edited lets go on Back / Up / Down (controller-friendly).
	var f := get_viewport().gui_get_focus_owner()
	if f is LineEdit and (event.is_action_pressed("ui_cancel") or event.is_action_pressed("ui_up")
			or event.is_action_pressed("ui_down")):
		f.release_focus()
		get_viewport().set_input_as_handled()


## Marks the event as used, unless this screen just left the tree (e.g. a language switch).
func _handled() -> void:
	if is_inside_tree():
		get_viewport().set_input_as_handled()


func _unhandled_input(event: InputEvent) -> void:
	# Controllers deliver events even when this window is in the background (game running).
	if not get_window().has_focus() and not ignore_focus and Dolphin.is_running() and not _compact:
		return
	if _splash:
		if event.is_pressed() and not event.is_echo() and not event is InputEventMouseMotion:
			_end_splash()
		_handled()
		return
	if event is InputEventKey and event.pressed and event.keycode == KEY_F9:
		# After saving look/menu_look.tres or Backdrop.tscn in the editor: reload and rebuild.
		Style.load_skin()
		Sfx.reload()
		Engine.set_meta("skin_reload", true)
		get_tree().reload_current_scene()
		_handled()
		return
	if event is InputEventKey and event.pressed and event.keycode == KEY_F12:
		_toggle_log()
		_handled()
		return
	# An admin message on screen takes every input until it's closed.
	if social_popups and social_popups.has_message_open():
		social_popups.handle_input(event)
		_handled()
		return
	if _compact:
		if _compact.has_method("handle_input") and _compact.handle_input(event):
			_handled()
		elif event.is_action_pressed("ui_cancel"):
			Sfx.play("back")
			close_ingame_menu()
			_handled()
		return
	var t := top()
	if t == null:
		return
	if t.on_input(event):
		_handled()
	elif event.is_action_pressed("ui_cancel"):
		Sfx.play("back")
		t.on_back()
		_handled()


# --- Running game: window handling -------------------------------------------------------

func _on_dolphin_event(name: String, data: Dictionary) -> void:
	match name:
		"window":
			if data.get("open", false):
				_game_rect = Rect2i(int(data.get("x", 0)), int(data.get("y", 0)),
						int(data.get("width", 0)), int(data.get("height", 0)))
		"game_started":
			if Settings.get_value("options", "minimize_while_playing"):
				get_window().mode = Window.MODE_MINIMIZED
		"game_stopped", "process_exited":
			if _compact:
				close_ingame_menu(false)
			show_window()
		"menu_request":
			open_ingame_menu()
		"boot_hung":
			toast(tr("The game didn't start within %d seconds, so it was closed. Try again.") % int(data.get("seconds", 10)), 6.0)
		"alert":
			# Dolphin's own warnings and errors (it answers them itself): show them here too.
			if String(data.get("severity", "")) in ["warning", "critical"]:
				# Dolphin often starts with a generic "An error occurred.": show the line that says what.
				var lines: Array = Array(String(data.get("text", "")).split("\n", false)).map(
						func(l): return String(l).strip_edges()).filter(func(l): return l != "")
				if lines.size() > 1 and String(lines[0]).begins_with("An error occurred"):
					lines.pop_front()
				var text: String = lines[0] if not lines.is_empty() else ""
				toast("Dolphin: " + text.left(160), 6.0)


## A game crashed or closed unexpectedly (Dolphin.crashed): its report was saved in
## SparkingData/logs. Told once the screens have dealt with the game ending.
func _on_game_crashed(info: Dictionary) -> void:
	if info.get("kind", "") == "boot_hung":
		return   # (its own message: "boot_hung"; the report is saved all the same)
	if info.get("kind", "") == "missing_library":
		_missing_library(String(info.get("library", "")))
		return
	if info.get("role", "") == "background":
		return   # (Discord status, controller test: not a game the player started)
	await get_tree().process_frame
	await get_tree().process_frame
	show_window()
	var title := tr("The game crashed") if info.get("kind", "") == "crash" \
			else tr("The game closed unexpectedly")
	var hint := ""
	if info.get("phase", "") == "booting":
		hint = tr("It happened while the game was starting. If it keeps happening, try another\nrenderer (Video Settings) or turn Enhanced textures off (Options).")
	crash_popup(title, String(info.get("report", "")), hint)


## Linux: Dolphin can't start because a system library is missing. Said once per run (every
## Dolphin start would fail the same way), with the package to install.
var _told_missing := {}
const LIBRARY_PACKAGES := {"libevdev.so.2": "libevdev2", "libudev.so.1": "libudev1",
	"libpulse.so.0": "libpulse0", "libasound.so.2": "libasound2", "libX11.so.6": "libx11-6",
	"libXi.so.6": "libxi6", "libXrandr.so.2": "libxrandr2", "libXext.so.6": "libxext6",
	"libEGL.so.1": "libegl1", "libGL.so.1": "libgl1"}


func _missing_library(lib: String) -> void:
	if _told_missing.has(lib):
		return
	_told_missing[lib] = true
	await get_tree().process_frame
	show_window()
	var pkg: String = LIBRARY_PACKAGES.get(lib, "")
	var how := tr("Install it (Ubuntu / Debian / Mint / WSL):\nsudo apt install %s") % pkg if pkg != "" \
			else tr("Install the package that has it with your system's package manager.")
	var m := menu(tr("Dolphin is missing %s") % lib, [
		{"label": "OK", "desc": tr("Dolphin can't start on this system without %s.") % lib + "\n" + how,
			"action": func(): pop()},
	])
	m.notices = false
	push(m)


## The "it crashed" pop-up: where the report is, and a way to open that folder.
func crash_popup(title: String, report: String, hint := "") -> void:
	var where := tr("A report was saved:\n%s\nSend it (and any .dmp file next to it) when you report the problem.") \
			% ("SparkingData/logs/" + report.get_file()) if report != "" \
			else tr("The report couldn't be saved (is the game folder read-only?).")
	if hint != "":
		where = hint + "\n" + where
	var m := menu(title, [
		{"label": "OK", "desc": where, "action": func(): pop()},
		{"label": "Open the logs folder", "desc": where, "action": func():
			# No file manager (WSL, a bare window manager): say where it is instead.
			var dir := ProjectSettings.globalize_path(CrashLog.folder())
			if OS.shell_open(dir) != OK:
				toast(tr("The logs are in:\n%s") % dir, 10.0)},
	])
	m.notices = false
	push(m)


## "Ask to Join" accepted in Discord: open that lobby (unless something is already running), on
## the lobby's game and version (`disc_id`; "" = an older launcher's lobby: Tenkaichi 3 PAL).
func _on_discord_join(target: String, koth := false, disc_id := "") -> void:
	show_window()
	if Dolphin.is_running():
		toast("Leave the current lobby or game first, then join from Discord again.", 4.0)
		return
	var where := Settings.game_of_id(disc_id if disc_id != "" else "RDSPAF")
	if where.is_empty():
		toast(tr("That lobby is on a game this launcher doesn't have (%s).") % disc_id, 5.0)
		return
	if where[1] in Settings.LOCKED_VERSIONS:
		toast(tr("That lobby plays the %s version, which isn't supported yet.") % where[1], 5.0)
		return
	if not Settings.has_copy(where[0], where[1]):
		toast(tr("That lobby plays %s %s: add that copy in Options > Game Copies.") % [
			Settings.GAMES[where[0]]["title"], Settings.version_name(where[0], where[1])], 5.0)
		return
	Settings.use_game(where[0], where[1])
	var lobby: Control = load(SCREENS % "lobby").new()
	lobby.koth = koth
	push(lobby.setup("join", Settings.join_args(target, koth), "any"))


## Brings the menus back (after a game): in the player's chosen display mode.
func show_window() -> void:
	var w := get_window()
	if w.mode == Window.MODE_MINIMIZED or (not _compact and w.mode != menu_window_mode()):
		w.mode = menu_window_mode()
	w.grab_focus()
	DisplayServer.window_move_to_foreground()


## Video Settings > Menu display: borderless fullscreen (default) or a window.
func menu_window_mode() -> Window.Mode:
	return Window.MODE_WINDOWED if Settings.get_value("video", "menu_display") == "window" \
			else Window.MODE_FULLSCREEN


func apply_menu_display() -> void:
	if _compact or Dolphin.is_running():
		return
	var w := get_window()
	w.mode = menu_window_mode()
	if w.mode == Window.MODE_WINDOWED:
		w.size = BASE_SIZE
		w.move_to_center()


## Whether the notification bars may show now: not on screens that turn them off (options,
## modifications, lobbies, leaderboards), not while a game runs, not over the splash.
func notices_allowed() -> bool:
	var t := top()
	if t == null or not t.get("notices") or _splash or _compact or not _screens.visible:
		return false
	return not Dolphin.is_running()


## The yellow bar is Tenkaichi 3 ranked news: only while a Tenkaichi 3 menu is open. Red and blue
## show in every game's menus.
func notice_color_allowed(color: String) -> bool:
	if color != "yellow":
		return true
	return game_on_stack() == "bt3"


## Held Select in game: shrink this window to a small always-on-top panel over the game.
func open_ingame_menu() -> void:
	if _compact:
		return
	var t := top()
	if t == null or not t.has_method("make_ingame_panel"):
		return
	var panel: Control = t.make_ingame_panel()
	if panel == null:
		return
	# The game ignores the controller from now on; this menu takes it, focused or not.
	Dolphin.send("background_input off")
	Pad.menu_open = true
	var w := get_window()
	_saved_window = {"mode": w.mode, "size": w.size, "position": w.position, "borderless": w.borderless}
	_compact = panel
	_bg.visible = false
	_header.visible = false
	_desc_bar.visible = false
	_screens.visible = false
	add_child(panel)
	move_child(panel, _overlay.get_index())
	# Leaving fullscreen / minimised takes the OS a moment; size the window once it has.
	if w.mode != Window.MODE_WINDOWED:
		w.mode = Window.MODE_WINDOWED
		await get_tree().process_frame
		await get_tree().process_frame
	if _compact != panel:
		return   # closed again meanwhile
	w.borderless = true   # just the panel on top of the game: no title bar or frame
	_place_compact(Vector2i(panel.size))
	w.always_on_top = true
	show_window()
	# Some window managers re-apply the old geometry after a restore: place it once more.
	await get_tree().create_timer(0.15).timeout
	if _compact == panel:
		_place_compact(Vector2i(panel.size))


func _place_compact(psize: Vector2i) -> void:
	var w := get_window()
	w.content_scale_size = psize
	w.min_size = psize
	w.size = psize
	if _game_rect.size.x > 0:
		w.position = _game_rect.position + (_game_rect.size - psize) / 2
	else:
		var screen := DisplayServer.screen_get_usable_rect(w.current_screen)
		w.position = screen.position + (screen.size - psize) / 2


func close_ingame_menu(back_to_game := true) -> void:
	if not _compact:
		return
	_compact.queue_free()
	_compact = null
	Pad.menu_open = false
	Dolphin.send("background_input on")
	var w := get_window()
	w.always_on_top = false
	w.borderless = bool(_saved_window.get("borderless", false))
	w.content_scale_size = BASE_SIZE
	w.min_size = Vector2i(640, 360)
	w.size = _saved_window.get("size", BASE_SIZE)
	w.position = _saved_window.get("position", w.position)
	_bg.visible = true
	_screens.visible = true
	var t := top()
	if t:
		_apply_chrome(t)
	if back_to_game and Dolphin.is_running():
		# Windows won't give the focus back by itself: Dolphin raises its own window (it can,
		# while we're still the foreground app), then this one gets out of the way.
		Dolphin.send("focus_game")
		await get_tree().create_timer(0.12).timeout
		if not _compact and Dolphin.is_running():
			w.mode = Window.MODE_MINIMIZED
			Dolphin.send("focus_game")   # in case minimising activated something else
	elif not Dolphin.is_running():
		w.mode = menu_window_mode()


func is_ingame_menu_open() -> bool:
	return _compact != null


# --- Opening -----------------------------------------------------------------------------

## A video before the menu at startup, if there is one: the first .ogv (Ogg Theora, the only
## video Godot plays) in SparkingData/opening (players' own), else in res://opening (built in).
## None: straight to the menu. Any button skips it. While it plays, the menu music waits.
## (Called "splash" in the code: the picture it replaced.)
const OPENING_DIRS := ["opening", "res://opening"]   # (the first one is under SparkingData)

var _splash: Control = null
var _splash_layer: CanvasLayer = null   # (above everything: the menu is built under it)
var _splash_tween: Tween
var _opening: VideoStreamPlayer = null


## The opening video's path, or "" (none: no opening).
static func opening_video() -> String:
	for d in OPENING_DIRS:
		var dir: String = d if d.begins_with("res://") else Settings.data_path(d)
		if not DirAccess.dir_exists_absolute(dir):
			continue
		var files := Array(DirAccess.get_files_at(dir))
		files.sort()
		for f in files:
			if String(f).get_extension().to_lower() == "ogv":
				return dir.path_join(f)
	return ""


func _show_splash() -> void:
	var path := opening_video()
	if path == "":
		return
	var stream := VideoStreamTheora.new()
	stream.file = path
	_splash_layer = CanvasLayer.new()
	_splash_layer.layer = 100
	add_child(_splash_layer)
	_splash = ColorRect.new()
	_splash.color = Color.BLACK
	_splash.mouse_filter = Control.MOUSE_FILTER_STOP
	Style.place(_splash, 0, 0, 1280, 720)
	_splash_layer.add_child(_splash)
	# The video fills the window, keeping its shape (black bars if it isn't 16:9).
	var box := AspectRatioContainer.new()
	box.ratio = 16.0 / 9.0
	box.stretch_mode = AspectRatioContainer.STRETCH_FIT
	box.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	box.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_splash.add_child(box)
	_opening = VideoStreamPlayer.new()
	_opening.stream = stream
	_opening.expand = true
	_opening.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_opening.volume_db = Music.volume_db()
	box.add_child(_opening)
	_opening.finished.connect(_end_splash)
	_opening.play()
	if not _opening.is_playing():   # (not a video Godot can play: skip it)
		_end_splash()
		return
	var tex := _opening.get_video_texture()
	if tex and tex.get_height() > 0:
		box.ratio = float(tex.get_width()) / tex.get_height()
	# "Skip" in the corner, after a moment.
	var hint := Style.label(tr("Press any button to skip"), 20, Color(1, 1, 1, 0.75), 4, Color(0, 0, 0, 0.8))
	hint.horizontal_alignment = HORIZONTAL_ALIGNMENT_RIGHT
	Style.place(hint, 1280 - 520, 720 - 56, 490, 36)
	hint.modulate.a = 0.0
	_splash.add_child(hint)
	_splash_tween = create_tween()
	_splash_tween.tween_interval(1.0)
	_splash_tween.tween_property(hint, "modulate:a", 1.0, 0.4)


func _end_splash() -> void:
	if not _splash:
		return
	if _splash_tween and _splash_tween.is_valid():
		_splash_tween.kill()
	if _opening:
		_opening.stop()
		_opening = null
	_splash_layer.queue_free()
	_splash_layer = null
	_splash = null
	Music.play(music_for_stack())


func is_splash_showing() -> bool:
	return _splash != null


# --- Backdrop ----------------------------------------------------------------------------

func _build_backdrop() -> void:
	set_anchors_preset(Control.PRESET_FULL_RECT)
	_bg = Control.new()
	_bg.mouse_filter = Control.MOUSE_FILTER_IGNORE
	add_child(_bg)
	# The background is a scene you can edit in the Godot editor (scenes/Backdrop.tscn). Its
	# "MenuPicture" shows the look's per-menu pictures; "Scenery" hides while one is shown.
	var backdrop: Node = load("res://scenes/Backdrop.tscn").instantiate()
	_bg.add_child(backdrop)
	_bg_image = backdrop.get_node_or_null("MenuPicture")
	_scenery = backdrop.get_node_or_null("Scenery")

	_desc_bar = Style.panel(Style.INK)
	var desc_tex := Style.DESC_IMAGE
	if desc_tex:
		# The picture is the whole bar (its own shape, border and transparency).
		_desc_bar.add_theme_stylebox_override("panel", StyleBoxEmpty.new())
	var sb: StyleBoxFlat = Style.box(Style.INK) if desc_tex else _desc_bar.get_theme_stylebox("panel")
	sb.border_width_top = 4
	sb.border_color = Style.INK_LINE
	Style.place(_desc_bar, 0, 530, 1280, 190)
	add_child(_desc_bar)
	if desc_tex:
		var pic := TextureRect.new()
		pic.texture = desc_tex
		pic.texture_filter = CanvasItem.TEXTURE_FILTER_LINEAR_WITH_MIPMAPS
		pic.expand_mode = TextureRect.EXPAND_IGNORE_SIZE
		pic.stretch_mode = TextureRect.STRETCH_SCALE
		pic.mouse_filter = Control.MOUSE_FILTER_IGNORE
		pic.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
		_desc_bar.add_child(pic)
	_desc = Style.label("", 28, Style.DESC_TEXT)
	_desc.label_settings.line_spacing = 8
	_desc.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	# With the picture, the text starts right of its raised left corner.
	Style.place(_desc, 170 if desc_tex else 56, 30, 1060 if desc_tex else 1000, 120)
	_desc_bar.add_child(_desc)
	_hints = HBoxContainer.new()
	_hints.add_theme_constant_override("separation", 22)
	_hints.alignment = BoxContainer.ALIGNMENT_END
	Style.place(_hints, 640, 140, 600, 36)
	_desc_bar.add_child(_hints)

	_header = Control.new()
	_header.mouse_filter = Control.MOUSE_FILTER_IGNORE
	add_child(_header)
	_title = Style.title_label("", Style.TITLE_SIZE)
	_title.vertical_alignment = VERTICAL_ALIGNMENT_CENTER
	Style.place(_title, 40, 14, 1200, 90)
	_header.add_child(_title)

	_screens = Control.new()
	_screens.mouse_filter = Control.MOUSE_FILTER_IGNORE
	add_child(_screens)

	_overlay = Control.new()
	_overlay.mouse_filter = Control.MOUSE_FILTER_IGNORE
	add_child(_overlay)
	notifier = load("res://scripts/ui/notifier.gd").new()
	notifier.app = self
	notifier.z_index = 20   # in front of the menu wheel's raised rows
	_overlay.add_child(notifier)
	social_popups = load("res://scripts/ui/social_popups.gd").new()
	social_popups.app = self
	social_popups.z_index = 30
	_overlay.add_child(social_popups)
	_fade = ColorRect.new()
	_fade.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_fade.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	_fade.visible = false
	_fade.z_index = 1000   # the menu wheel draws its rows on raised layers: stay above those too
	add_child(_fade)   # above the menus, header, description bar and toasts
	_toast = Style.label("", 20, Style.TOAST_TEXT)
	_toast.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	_toast.vertical_alignment = VERTICAL_ALIGNMENT_CENTER
	_toast.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	var toast_bg := Style.panel(Style.TOAST_BG, 10)
	toast_bg.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	toast_bg.offset_left = -14
	toast_bg.offset_right = 14
	toast_bg.offset_top = -8
	toast_bg.offset_bottom = 8
	toast_bg.show_behind_parent = true
	_toast.add_child(toast_bg)
	Style.place(_toast, 840, 466, 400, 48)
	_toast.visible = false
	_overlay.add_child(_toast)

	_log_panel = Style.panel(Color(0, 0, 0, 0.85), 8)
	Style.place(_log_panel, 20, 20, 1240, 680)
	_log_panel.visible = false
	_overlay.add_child(_log_panel)
	_log_text = RichTextLabel.new()
	_log_text.scroll_following = true
	_log_text.add_theme_font_size_override("normal_font_size", 13)
	Style.place(_log_text, 12, 12, 1216, 656)
	_log_panel.add_child(_log_text)


func _hint(key: String, color: Color, text: String) -> Control:
	var icons := Pad.prompt_icon_row(key, 32)   # a PlayStation / Xbox pad: its own pictures
	if icons:
		var row := HBoxContainer.new()
		row.add_theme_constant_override("separation", 8)
		row.add_child(icons)
		row.add_child(Style.label(text, 17, Style.INK_LINE, 0, Color.BLACK, "button"))
		return row
	if key == "A" or key == "B":
		var p: Dictionary = Pad.prompt("accept" if key == "A" else "back")
		key = p["key"]
		color = p["color"]
	var box := HBoxContainer.new()
	box.add_theme_constant_override("separation", 8)
	var badge := Style.panel(color, 15)
	badge.custom_minimum_size = Vector2(maxf(30, 14 + 9 * key.length()), 30)
	var k := Style.label(key, 14, Style.INK, 0, Color.BLACK, "button")
	k.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
	k.vertical_alignment = VERTICAL_ALIGNMENT_CENTER
	k.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	badge.add_child(k)
	box.add_child(badge)
	box.add_child(Style.label(text, 17, Style.INK_LINE, 0, Color.BLACK, "button"))
	return box


func _toggle_log() -> void:
	_log_panel.visible = not _log_panel.visible
	if _log_panel.visible:
		var pads := PackedStringArray()
		for id in Input.get_connected_joypads():
			pads.append("%d: %s" % [id, Input.get_joy_name(id)])
		_log_text.text = "Controllers: %s\nWindow focused: %s\nController presses:\n  %s\n\nDolphin events (F12 to close)\n%s" % [
			", ".join(pads) if not pads.is_empty() else "none", get_window().has_focus(),
			"\n  ".join(Pad.press_log) if not Pad.press_log.is_empty() else "(none yet)", "\n".join(Dolphin.log_lines)]
