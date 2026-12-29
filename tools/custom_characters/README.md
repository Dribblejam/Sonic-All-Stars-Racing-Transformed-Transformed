# Custom characters: Rouge, Cream, Silver, Blaze, Espio, Vector

(2026-12-26: Silver, Blaze and Espio took the places of Jet, Wave and Storm, whose entries stay in who.py: `ONLY='rou cre jet wav sto vec'`. Amy's and Shadow's
CrossWorlds vehicles are off, `KARTS='amy sha'` brings them back.)

Our own conversion scripts only. The models, textures, voices and renders are the owner's files (~/Downloads, ~/SAART/renders):
they and everything made from them stay out of the repository and the .ipa.

The scripts live here; `out/tmp/cc/*.py` and `*.sh` are links to them, and all results go to `out/tmp/cc/` (gitignored).

1. Scenes of one character: `CH=sil bash out/tmp/cc/py.sh out/tmp/cc/one.py [pic|only]` (rou cre sil bla esp vec; jet wav sto amy sha) -> `out/tmp/cc/<ch>/scenes.pkl`
2. Voice: `CH=sil bash out/tmp/cc/py.sh out/tmp/cc/voice.py` -> `voice.pkl`
3. Add-on: `bash out/tmp/cc/py.sh out/tmp/cc/slot.py [pic|dry]` puts all of them on top of `out/SAARTplus.zip` -> `out/tmp/cc/addon_slot.zip`. Locked until bought with stars; `FREE=1` = owned from the start, for testing.
4. Phone: `cp -c out/tmp/cc/addon_slot.zip out/tmp/cc/addon_send.zip`, then `bash out/tmp/cc/deploy_cc.sh`. The normal add-on copy removes these characters.

- `py.sh` uses `out/custom_venv` (Python with numpy, Pillow, meshoptimizer).
- `wind.py`: hair and ears in the wind.
- `arms.py`: hands onto the wheel for drivers with Ralph's animations. `cheese.py`: Cheese's flight. Both write tracks through `mina.py` (the game's animation format) and `pose.py`.
- `who.py`: every per-character number (skeleton, seat, size, colours, price). `mix.py`: driver of one racer with the vehicles of another.
- Rouge is built like the others since 2026-12-26 (`out/tmp/cc/rou/scenes.pkl`); `rouge_first/` is the record of the first version.
- Per character in slot.py: STATS (acceleration, speed, handling, boost), PLACE (who stands before them on the select screen), FRAME / ZOOM / CHIN (icons). In who.py: `stem` (colour of the neck), `lower` (head nearer to the shoulders).
- Traps (names, order of resources, bone lists): NOTES.md, 2026-12-25.
- `grid.py`: gestures on the starting grid (weak driveidle_fidget moves replaced; who.py `grid` = {fidget number: animation}). Tyres and steering wheel are never thinned (kart.py).
