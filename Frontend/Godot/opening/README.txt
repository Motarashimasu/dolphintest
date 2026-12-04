The launcher's opening: put one video here, as Ogg Theora (.ogv), and it plays before the main
menu at startup (any button skips it). Empty (only this file): straight to the menu.
A player's own video in SparkingData/opening/ plays instead of this one.

Convert:  ffmpeg -i opening.mp4 -c:v libtheora -q:v 8 -c:a libvorbis -q:a 6 opening.ogv
