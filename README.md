# Race Commentator for Assetto Corsa

A Python app for Assetto Corsa (Content Manager / Custom Shaders Patch) that commentates
races and qualifying out loud, live, from the game's telemetry, with a natural human voice
(Qwen3-TTS). Most of the talk is ready-made recordings; the rest is made live on your own NVIDIA graphics card, and you can
switch that part off. What changed in each version is [at the end](#what-changed-in-each-version).

**Install: download the zip from the [latest release](../../releases/latest) and follow
[INSTALL.md](INSTALL.md)** - extract, double-click
`Install.bat`, race.

- Talks almost non-stop like a TV commentator: names across the whole field, lap times, gaps
  growing and shrinking, live "up on the best" calls on qualifying laps, slides and lock-ups.
- Overtakes, battles, lead changes, pit stops, lap and finish calls, qualifying improvements and timesheets.
- **Where** it happens: corner names from the track's `data/sections.ini`, or "Turn N" detected from
  the AI racing line (`ai/fast_lane.ai`). For example: "Norris takes the lead into Remus!"
- **Incidents**: spins, offs, contact between cars, cars stopped on track, rejoins and positions lost,
  yellow flags. Detected by comparing each car's speed with the expected racing speed at that point.
- **Race engineer on team radio**: an American engineer talks to you about your own car - the
  start, positions gained and lost, lap times, gaps ahead and behind and whether they are
  shrinking, fuel, laps to go, spins, pit exit, the last lap and the finish - with a radio sound,
  cutting in like TV cutting to team radio, or talking over the commentator, who gets quieter. In-game **Radio**
  button: CUT, OVER or OFF. **Engineer ear** button: both ears, left or right (the commentators are always in both).
  He also calls blue flags (naming the car lapping you), a car stopped or spun on the track ahead
  ("Yellow flag at Turn 5, Norris has stopped"), track limits, penalties, damage after contact
  (light, some or heavy, and where), "push now" when the car ahead is struggling, "defend" when the
  one behind is quicker, and "box this lap" when the fuel won't last. While you wait in the pits in
  practice and qualifying: your position, the time to beat, time left, traffic and fuel.
- **Corner coaching**: the engineer times every corner of your laps and tells you where you lose
  time and what you did differently on your best one ("You're losing two tenths at Canada Corner.
  Brake a bit later there."), and when it got better. Needs three clean laps; laps in traffic,
  off the track or with a spin don't count.
- **Race review**: about ten seconds after the flag, a short summary from the engineer: places gained or lost,
  best lap, what cost the most time and one thing to work on.
- **Championship story**: when the race is a round of a season made in the AC Lap Matcher app, the
  commentator knows the standings, what you need today and how the points look as the cars run.
  It only reads the season files, and says nothing about it in other races.
- **Big moments at once**: overtakes, spins, lead changes and fights are always recordings with the driver's name,
  heard the moment they happen: they cut off calm talk. Qwen makes only the calm talk live.
- **Race analyst**: a second, very lively voice reacts to what the commentator just called, and tells how the race is
  going. Only ready-made lines, so it costs no graphics card time. Off with `analyst = 0`.
- **No silence while the voice loads**: ready-made lines welcome you until the live voice is ready.
- **Live button**: ON makes about 30% of the talk live with Qwen, OFF plays only recordings and leaves the voice model out of
  graphics memory. New driver names are still recorded (see `recordings_only` below).
- **Works online too**: other players' nicknames are cleaned up, recorded once and spoken.
- **Thousands of different lines**: about 5,000 recordings, and recent ones are avoided, so it rarely repeats itself.
- **Lines start almost at once**: the Qwen voice plays a line while it is still making the rest
  of it. With a free graphics card the first words come about 0.2 s after the event; in VR, when
  the card is busy, the engine waits just long enough that the line never stops mid-sentence.
- Full driver names on first mention, then surnames.
- A tone for every kind of event: a warm welcome, an explosive start, tense battles, thrilled
  overtakes, alarmed crashes and spins, an electric final lap and a jubilant win.
- Optional AI mode: Claude writes each line from the race situation (needs an Anthropic API key).

## Files

| File | What it is |
|---|---|
| `RaceCommentator.py` | The AC app (runs on AC's embedded Python 3.3). Reads telemetry, decides what to say. |
| `engineer.py` | The race engineer: what he says to you on team radio, and when. |
| `coach.py` | Corner times of your own laps, for the coaching and the race review. |
| `championship.py` | The championship story: finds the season and round, works out standings and what is needed. |
| `phrases.py` | Extra ways to say things, for the commentator and the engineer: about 1,500 whole lines, plus openings and endings that combine into about 1,900 more. Add your own here. |
| `trackmap.py` | Corner detection and naming from the track's AI line and sections. |
| `speaker.ps1` | Voice helper process: makes the speech and plays it, at low priority, pipelined. |
| `qwen_engine.py` | Qwen3-TTS neural voice (default, most natural), runs on the GPU. Goes in `qwen/`. |
| `qwen/voices/commentator.wav` + `.txt` | The commentator's voice and the words spoken in it. Made once with Qwen's VoiceDesign model from the description "a male British motorsport TV commentator in his forties; warm, clear, energetic and quick, like a live Formula One broadcast". |
| `chatterbox_engine.py` | Chatterbox (Turbo) neural voice, runs on the GPU. Goes in `chatterbox/`. |
| `pace.py` | Speeds speech up to race-commentator pace without changing pitch, and trims dead air. Goes in `chatterbox/` and `qwen/`. |
| `kokoro_engine.py` | Kokoro neural voice, runs on the CPU. Goes in `kokoro/`. |
| `chatterbox/voices/lead.wav` | Reference clip of the commentator's voice (male, made with Chatterbox's built-in voice). Replace it with another clean 10-20 s recording to change the voice. |
| `qwen/voices/engineer.wav` + `.txt` | The race engineer's voice (American), made with VoiceDesign the same way. |
| `qwen/voices/analyst.wav` + `.txt` | The race analyst's voice (an energetic Australian man), made with VoiceDesign. Only used to record the lines, never during a race. |
| `field.py` | What is true about each driver and about the race right now, for the ready-made lines. |
| `library.py` | Finds the recordings that make up a line, and joins a driver's name on. |
| `ready.py` | Lines written to be recorded beforehand (used with the fitting ones from `phrases.py`). |
| `qwen/library/*.ogg` | About 5,000 ready-made recordings, in the release zip. Made by `tools/make_library.py`. |
| `qwen/names/*` | Driver names, recorded once on your own PC the first time you race them. |
| `qwen/clips/*.wav` | The ready-made lines heard while the voice loads (texts in `phrases.CLIPS`). |
| `config.ini` | Settings: voice engine, detail level, chattiness, championship, AI mode, race engineer, coaching, review. |
| `install.ps1`, `Install.bat` | One-click installer and updater: finds the game, copies the app, turns it on, sets up the voice. |
| `install_voice.ps1`, `Install-Voice.bat` | One-click setup of the Qwen voice (Python, packages, model) inside the app folder. |
| `qwen/requirements.txt` | The exact package versions the Qwen voice is tested with. |
| `tools/build_release.ps1` | Builds the release zip. |
| `tools/make_library.py` | Records the ready-made lines, and driver names (`--seasons`, `--names`, `--manager-names` for the ones Content Manager gives to computer drivers). Run it again after changing the voice, or set `live_share = 100`. |
| `tools/make_clips.py` | Makes the ready-made lines again, for example after changing the voice. |

The game never waits on the voice: all communication with the helper happens on a background thread.
When the voice is switched off or the game closes, it goes silent at once and the voice engine ends by
itself after the piece it is working on, instead of being killed in the middle of its work on the graphics card.

## Manual install (from the source)

The release zip and [INSTALL.md](INSTALL.md) are the easy way. From the source, the layout is:
`qwen_engine.py` and `pace.py` go in `qwen/`, `chatterbox_engine.py` and `pace.py` in
`chatterbox/`, `kokoro_engine.py` in `kokoro/` (`tools/build_release.ps1` builds that layout).

1. Copy this folder to `assettocorsa/apps/python/RaceCommentator/`.
2. Enable it: in `Documents/Assetto Corsa/cfg/python.ini` add
   ```ini
   [RACECOMMENTATOR]
   ACTIVE=1
   ```
   (or tick it in Content Manager's Python apps settings).
3. Install a voice engine (not in this repository because of size):
   - **Qwen3-TTS** (default, most natural, NVIDIA GPU): run `install_voice.ps1`. It puts a
     portable Python 3.12 in `qwen/python` with the packages in `qwen/requirements.txt`
     (PyTorch 2.6 CUDA 12.4, `faster-qwen3-tts`, `transformers==5.15.1` - newer releases break
     Qwen's audio codec), and the model `Qwen/Qwen3-TTS-12Hz-0.6B-Base` (~2.3 GB) in
     `qwen/models/Qwen3-TTS-12Hz-0.6B-Base`.
   - **Chatterbox Turbo** (first fallback, NVIDIA GPU): a portable Python 3.12 in
     `chatterbox/python` with `torch==2.6.0`/`torchaudio==2.6.0` (CUDA 12.4 build) and
     `chatterbox-tts==0.1.7`. The model (`ResembleAI/chatterbox-turbo`, ~3.8 GB) downloads to
     `chatterbox/hf` on first run with `HF_HOME` set there.
   - **Kokoro** (CPU fallback): a portable Python 3.12 in `kokoro/python` with `kokoro-onnx`, and
     `kokoro-v1.0.int8.onnx` plus `voices-v1.0.bin` in `kokoro/model`.
   - Without either, it falls back to the Windows voice.

If Qwen won't start it uses Chatterbox. If the GPU voice can't keep up during a race (the game
shares the GPU), it switches itself to Kokoro
and notes it in `voice_log.txt`.

## Settings (config.ini)

- `engine` = `qwen` | `chatterbox` | `kokoro` | `piper` | `windows`
- `chatterbox_model` = `turbo` (keeps up in-game) | `standard` (emotion dial, too slow in-game)
- `pace` = speaking speed (1.0 default, 0.9 calmer, 1.1 faster)
- `live_share` = 30: percent of the talk the voice model makes live. The rest is played from ready-made
  recordings, with the driver's name joined on, and costs the graphics card nothing. 100 = everything live.
- `recordings_only` = 0 or 1: 1 never loads the voice model. Only recordings are played, no graphics memory and no
  graphics work. Exact times are left out. Only when a driver's name was never recorded is Qwen loaded for a
  moment to record it (kept for good), and closed again; until then it's "the driver in seventh". The **Live**
  button in the app window switches it and remembers it.
- `detail` = 1–3 (3 = the whole field), `chattiness` = 1–3 (3 = almost non-stop, the default)
- `colour_commentator` = 0 or 1 (second voice reacting; best left 0 with Chatterbox)
- `championship` = 0 or 1 (the season story)
- `analyst` = 0 or 1 (the second voice that reacts to the commentator)
- `[engineer] enabled`, `coaching`, `review` = 0 or 1
- `[engineer] talk_over` = 0 (cuts the commentator off) or 1 (talks over him); `ear` = `both`, `left` or `right`
- `[ai] enabled` = 1 for Claude-written lines (uses the `ANTHROPIC_API_KEY` environment variable)

## What changed in each version

### v1.4.0 - ready-made voices, a second commentator and more control over the engineer (2026-12-27)

- **About 5,000 ready-made recordings** come with the app: 3,722 for the commentator, 911 for the engineer and 417 for
  the race analyst. By default Qwen makes only about 30% of the talk live (`live_share`), so the graphics card has less to do.
- **Live button** (`recordings_only`): with Live OFF the voice model isn't loaded, so the voice uses no graphics
  memory during the race.
- **Driver names are recorded once** on your own PC, kept, and joined onto the recordings. With Live OFF, Qwen is loaded
  only for as long as it takes to record a name it has never heard, and closed again. Online nicknames are cleaned up
  before they are spoken.
- **Big moments at once**: overtakes, spins, lead changes, the start and the last lap are recordings that cut off calm talk.
  An overtake is called once the new order has held for half a second (a full second before).
- **Race analyst**: a second voice, an energetic Australian man, reacts to the commentator and explains the race.
  Recordings only.
- **More about the drivers, less filler**: most of the talk is now about drivers across the whole field, with fewer very short
  lines, and the voices follow each other without long pauses.
- **Hundreds of new lines for race events**: the fight for the lead, three cars together, places taken straight back, two cars
  passed at once, the leader in trouble or in the pits, the last lap, close and easy wins, damage, penalties and leaving the pits.
- **Radio button: CUT / OVER / OFF** (`talk_over`): the engineer cuts the commentator off, or talks over him while the
  commentator gets quieter. The two commentators never talk over each other.
- **Engineer ear button** (`ear`): hear the engineer in both ears, only the left or only the right.
- **App window**: the buttons moved to the bottom, so they no longer cover the title.
- Fixed: the calls for the start and for pole position could come late.

### v1.3.0 - corner coaching and championship story (2026-12-27)

- **Corner coaching**: the engineer times every corner of your laps and says where you lose time, and why.
- **Race review**: a short summary from the engineer after the flag.
- **Championship story**: the standings and what you need today, for seasons made in the AC Lap Matcher app.
- **Welcome lines** are heard while the voice loads.
- **Gentler shutdown**: the voice engine goes silent at once and closes itself, instead of being killed in the middle of its work.

### v1.2.0 - one-click installer (2026-12-20)

- **`Install.bat`** finds the game, copies the app, turns it on and sets up the voice. Updates keep your settings.
- **Faster voice**: a line starts playing while the rest of it is still being made.
- **The engineer says more**: blue and yellow flags, track limits, penalties, damage, "push now", "defend" and "box this lap".
- **The engineer talks in the pits** in practice and qualifying.
- **About 3,900 different lines**, up from about 440, with recently used ones avoided.
- Fixed: the voice could stay silent for the whole session when it took longer than about 30 seconds to load.

### v1.1.0 - race engineer (2026-12-14)

- **An American race engineer on team radio** talks to you about your own car: positions, lap times, gaps, tyres, fuel, spins,
  the last lap and the finish. In-game **Radio** button.

### v1.0.1 - stability (2026-12-13)

- **Lighter on the CPU**: Kokoro is no longer used as a backup unless you allow it (`slow_switch = 1`).
- **Voice OFF frees the graphics card**: about 4 GB of graphics memory at once.
- The game's functions are no longer called from background threads, a possible cause of random crashes.
- Crash diagnostics in `voice_log.txt` and `crash_trace.txt`.

### v1.0.0 - first release (2026-12-13)

- Live spoken commentary with the Qwen3-TTS voice: overtakes, battles, lap times, slides, spins, crashes, pit stops, the start
  and the finish, across the whole field and with corner names.
- Qualifying calls, a tone for every kind of event, and the **Chatty** button.
