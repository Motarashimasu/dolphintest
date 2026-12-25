extends "res://scripts/screens/form_screen.gd"
## Options > Menu Music: a song for each menu track. Default (the launcher's music, or a file in
## SparkingData/music named after the track), Off, or any ogg / mp3 in SparkingData/music
## ("Open music folder" opens it; the list updates when you come back). Changing a track plays it.

const Music := preload("res://scripts/music.gd")


func screen_music() -> String:
	return "main_menu"


func screen_title() -> String:
	return "Menu Music"


func screen_desc() -> String:
	return "A song for each menu."


func build_rows() -> Array:
	var songs: Array = _music().songs()
	var values: Array = ["", "off"] + songs
	var names: Array = [tr("Default"), tr("Off")]
	for s in songs:
		names.append(String(s).get_basename())
	var rows: Array = []
	for t in Music.TRACKS:
		var track: String = t[0]
		var value: String = _music().chosen(track)
		var vals := values.duplicate()
		var nms := names.duplicate()
		if not value in vals:   # a song chosen before that isn't in the folder anymore
			vals.append(value)
			nms.append(tr("%s (missing)") % value.get_basename())
		rows.append({"type": "choice", "key": track, "label": String(t[1]), "values": vals, "names": nms,
			"value": value,
			"desc": tr("Default: the launcher's own music. Off: silence. Or one of your songs\n(ogg or mp3 in SparkingData\\music: Open music folder below).")})
	rows.append({"type": "action", "key": "folder", "label": "Open music folder",
		"value": tr("%d songs") % songs.size() if songs.size() != 1 else tr("1 song"),
		"desc": "Put your songs here (ogg or mp3), then come back: they show up in the lists above."})
	rows.append({"type": "action", "key": "reset", "label": "All back to default",
		"desc": "Every menu plays the launcher's own music again."})
	rows.append({"type": "action", "key": "back", "label": "Back", "desc": "Back to Options."})
	return rows


## The Music autoload (the script above is only for its constants).
func _music() -> Node:
	return get_node("/root/Music")


func on_value(key: String, value: Variant) -> void:
	Settings.set_value("music", key, String(value))
	_music().refresh(key)   # hear it


func on_press(key: String) -> void:
	match key:
		"folder":
			OS.shell_open(_music().music_dir())
		"reset":
			for t in Music.TRACKS:
				Settings.set_value("music", String(t[0]), "")
			list.set_rows(build_rows(), "reset")
			_music().refresh("main_menu")
			app.toast(tr("Menu music back to default"), 1.5)
		"back":
			on_back()


func on_resume() -> void:
	super()   # (songs added to the folder meanwhile show up)


func on_back() -> void:
	_music().refresh("main_menu")
	super()
