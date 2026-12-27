# Race Commentator for Assetto Corsa

A Python app for Assetto Corsa (Content Manager / Custom Shaders Patch) that commentates
races and qualifying out loud, live, from the game's telemetry, with a natural human voice
(Qwen3-TTS) that runs on your own NVIDIA graphics card.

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
  cutting in over the commentator like TV cutting to team radio. In-game **Radio** button to mute him.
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
- **No silence while the voice loads**: ready-made lines welcome you until the live voice is ready.
- **Thousands of different lines**: about 4,000, and recent ones are avoided, so it rarely repeats itself.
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
| `qwen/clips/*.wav` | The ready-made lines heard while the voice loads (texts in `phrases.CLIPS`). |
| `config.ini` | Settings: voice engine, detail level, chattiness, championship, AI mode, race engineer, coaching, review. |
| `install.ps1`, `Install.bat` | One-click installer and updater: finds the game, copies the app, turns it on, sets up the voice. |
| `install_voice.ps1`, `Install-Voice.bat` | One-click setup of the Qwen voice (Python, packages, model) inside the app folder. |
| `qwen/requirements.txt` | The exact package versions the Qwen voice is tested with. |
| `tools/build_release.ps1` | Builds the release zip. |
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
- `detail` = 1–3 (3 = the whole field), `chattiness` = 1–3 (3 = almost non-stop, the default)
- `colour_commentator` = 0 or 1 (second voice reacting; best left 0 with Chatterbox)
- `championship` = 0 or 1 (the season story)
- `[engineer] enabled`, `coaching`, `review` = 0 or 1
- `[ai] enabled` = 1 for Claude-written lines (uses the `ANTHROPIC_API_KEY` environment variable)
