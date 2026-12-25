extends Node
## Menu background music. Each screen names a track (screen_music(); "" = same as the screen
## below it). A track is a file named after it, looked up in:
##   <SparkingData>/music/<name>.ogg|.mp3      (your own, no re-export needed)
##   res://music/<name>.ogg|.mp3|.wav          (shipped with the frontend)
## A missing track falls back to its parent (TRACK_PARENT), then "main_menu"; no file at all =
## silence. Budokai Tenkaichi 2's menus have their own tracks: bt2_game_menu, bt2_netplay,
## bt2_lobby, bt2_battle_lounge, bt2_ranked (falling back the same way, never to Tenkaichi 3's).
## The music fades out while a game runs (Dolphin's window is up) and picks up where it left off
## when the game closes. Options > Menu Music picks a song for each track (any file in
## SparkingData/music) or silence; its choice comes before all of the above.

const Style := preload("res://scripts/ui/style.gd")
const FALLBACK := "main_menu"
## Tracks that are a variant of another: without their own file they play the other one.
const TRACK_PARENT := {"battle_lounge": "lobby", "ranked": "lobby"}
const FADE := 0.6
const EXTENSIONS := ["ogg", "mp3"]
## Options > Menu Music: the tracks a player can set, in menu order, with their names.
const TRACKS := [["main_menu", "Main Menu"], ["game_menu", "Tenkaichi 3 menus"],
	["netplay", "DRAGON NET menus"], ["lobby", "Lobby"], ["battle_lounge", "Battle Lounge"],
	["ranked", "Ranked Match"], ["terminology", "Tenkaichi Terminology"],
	["bt2_game_menu", "Tenkaichi 2 menus"], ["bt2_netplay", "Tenkaichi 2: DRAGON NET"],
	["bt2_lobby", "Tenkaichi 2: Lobby"], ["bt2_battle_lounge", "Tenkaichi 2: Battle Lounge"],
	["bt2_ranked", "Tenkaichi 2: Ranked Match"]]
const SILENT_DB := -60.0

var _player: AudioStreamPlayer
var _old: AudioStreamPlayer       # the track fading out during a change
var _track := ""                  # requested track
var _current: AudioStream = null  # stream actually playing
var _game_running := false
var _cache := {}                  # name -> AudioStream (or null when missing)
var _tween: Tween
var _force := false               # refresh(): play again even if it's the same (e.g. now silence)


func _ready() -> void:
	process_mode = Node.PROCESS_MODE_ALWAYS
	_player = AudioStreamPlayer.new()
	add_child(_player)
	_old = AudioStreamPlayer.new()
	add_child(_old)
	Dolphin.event.connect(_on_dolphin_event)


func volume_db() -> float:
	var v := float(Settings.get_value("options", "music_volume")) / 10.0
	return SILENT_DB if v <= 0.0 else linear_to_db(v)


## Called by Main whenever the screen on top changes.
func play(track: String) -> void:
	if track == "":
		track = FALLBACK
	_track = track
	var stream: AudioStream = null
	var choice := chosen(track)
	if choice == "":   # the default: files named after the track, then its parent, the main menu's
		stream = _find(track)
		var parent := Style.track_parent(track, TRACK_PARENT)   # (also a game's own: bt2_ranked -> bt2_lobby)
		if stream == null and parent != "":
			stream = _find(parent)
		if stream == null and track != FALLBACK:
			stream = _find(FALLBACK)
	elif choice != "off":
		stream = _load_song(choice)
	if stream == _current and not _force:
		return   # same music on this screen too: keep it going
	_force = false
	_current = stream
	# Crossfade: the current track moves to the fading player.
	if _player.playing:
		var tmp := _old
		_old = _player
		_player = tmp
		var t := create_tween()
		t.tween_property(_old, "volume_db", SILENT_DB, FADE)
		t.tween_callback(_old.stop)
	_player.stop()
	_player.stream = stream
	if stream == null:
		return
	_player.volume_db = SILENT_DB
	_player.play()
	_player.stream_paused = _game_running
	if not _game_running:
		_fade_to(volume_db())


## Options > Music volume changed.
func apply_volume() -> void:
	if not _game_running and _player.playing:
		_fade_to(volume_db(), 0.15)


func is_audible() -> bool:
	return _player.stream != null and _player.playing and not _player.stream_paused


func is_muted_for_game() -> bool:
	return _game_running


func current_track() -> String:
	return _track


func _fade_to(db: float, time := FADE) -> void:
	if _tween and _tween.is_valid():
		_tween.kill()
	_tween = create_tween()
	_tween.tween_property(_player, "volume_db", db, time)


func set_game_running(running: bool) -> void:
	if running == _game_running:
		return
	_game_running = running
	if _player.stream == null:
		return
	if running:
		# Fade out, then pause (keeps the position for later).
		if _tween and _tween.is_valid():
			_tween.kill()
		_tween = create_tween()
		_tween.tween_property(_player, "volume_db", SILENT_DB, FADE)
		_tween.tween_callback(func(): _player.stream_paused = true)
		if _old.playing:
			_old.stop()
	else:
		_player.stream_paused = false
		if not _player.playing:
			_player.play()
		_fade_to(volume_db())


func _on_dolphin_event(name: String, _data: Dictionary) -> void:
	match name:
		"game_booting", "game_started":
			set_game_running(true)
		"game_stopped", "game_start_aborted", "process_exited":
			set_game_running(false)


## Options > Menu Music: the track's song ("" = default, "off" = silence, else a file name).
func chosen(track: String) -> String:
	var c = Settings.get_value("music", track)
	return String(c) if c != null else ""


## The songs a player can pick: every ogg / mp3 in SparkingData/music, sorted by name.
func songs() -> Array:
	var dir := Settings.data_path("music")
	if not DirAccess.dir_exists_absolute(dir):
		return []
	var out: Array = []
	for f in DirAccess.get_files_at(dir):
		if String(f).get_extension().to_lower() in EXTENSIONS:
			out.append(String(f))
	out.sort_custom(func(a, b): return a.naturalnocasecmp_to(b) < 0)
	return out


func music_dir() -> String:
	var dir := Settings.data_path("music")
	DirAccess.make_dir_recursive_absolute(dir)
	return dir


## A choice changed (or the folder's songs): forget what's loaded, play the track again.
func refresh(track := "") -> void:
	_cache.clear()
	_current = null
	_force = true
	play(track if track != "" else _track)


func _load_song(file: String) -> AudioStream:
	var key := "file:" + file
	if _cache.has(key):
		return _cache[key]
	var path := Settings.data_path("music").path_join(file)
	var stream: AudioStream = null
	if FileAccess.file_exists(path):
		match file.get_extension().to_lower():
			"ogg":
				stream = AudioStreamOggVorbis.load_from_file(path)
			"mp3":
				var mp3 := AudioStreamMP3.new()
				mp3.data = FileAccess.get_file_as_bytes(path)
				stream = mp3
	if stream and "loop" in stream:
		stream.loop = true
	_cache[key] = stream
	return stream


## The stream for a track name, or null. Your own files win over the shipped ones.
func _find(name: String) -> AudioStream:
	if _cache.has(name):
		return _cache[name]
	var stream: AudioStream = null
	var user := Settings.data_path("music").path_join(name)
	if FileAccess.file_exists(user + ".ogg"):
		stream = AudioStreamOggVorbis.load_from_file(user + ".ogg")
	elif FileAccess.file_exists(user + ".mp3"):
		var mp3 := AudioStreamMP3.new()
		mp3.data = FileAccess.get_file_as_bytes(user + ".mp3")
		stream = mp3
	if stream == null:
		for ext in ["ogg", "mp3", "wav"]:
			var path := "res://music/%s.%s" % [name, ext]
			if ResourceLoader.exists(path):
				stream = load(path)
				break
	if stream:
		if "loop" in stream:
			stream.loop = true
		elif stream is AudioStreamWAV:
			stream.loop_mode = AudioStreamWAV.LOOP_FORWARD
			stream.loop_end = int(stream.get_length() * stream.mix_rate)
	if stream:
		_cache[name] = stream   # misses aren't cached: a file may be added, or the data folder set
	return stream


## Forget loaded files (e.g. after new ones were dropped into the folder).
func rescan() -> void:
	_cache.clear()
	_current = null
	play(_track)
