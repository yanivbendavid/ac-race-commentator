# Installing Race Commentator

Live spoken race commentary for Assetto Corsa: overtakes, battles, lap times, slides, crashes,
the start and the finish, called by a natural human-sounding voice (Qwen3-TTS) that runs on
your own PC. Free and offline once installed.

## What you need

- Windows 10 or 11, Assetto Corsa (Content Manager recommended, Custom Shaders Patch optional)
- An **NVIDIA graphics card** (RTX, 8 GB or more recommended) - the voice runs on it
- About **10 GB** of free disk space on the drive where Assetto Corsa is installed
- An internet connection for the one-time setup (about 5.5 GB to download)

## Install

1. **Download** `RaceCommentator-vX.Y.Z.zip` from the
   [latest release](../../releases/latest) (Assets section).
2. **Extract** it anywhere, for example on the desktop (right-click > Extract All).
3. Close Assetto Corsa, open the extracted `RaceCommentator` folder and **double-click
   `Install.bat`**.

That's all. The installer finds Assetto Corsa, copies the app into it, turns it on, and sets up the
voice inside the app folder: a private copy of Python, the voice packages, and the voice model.
It takes 10-30 minutes depending on your connection. If anything is interrupted, just run it again:
finished steps are skipped. Windows may ask whether to run it - choose "More info > Run anyway"
(it is a plain script; open `install.ps1` and `install_voice.ps1` in Notepad to read it).

**Updating** works the same way: run `Install.bat` from the new zip. Your `config.ini` and voices
are kept, and the voice isn't downloaded again.

### By hand

1. Extract the zip into `...\steamapps\common\assettocorsa\apps\python\`, so you end up with
   `...\apps\python\RaceCommentator\RaceCommentator.py`.
2. Double-click `Install-Voice.bat` in that folder.
3. Tick **RaceCommentator** in the list of Python apps - in Content Manager under *Settings >
   Assetto Corsa > Python apps*, or in the original launcher under *Options > General > UI Modules*.

## First session

Start a race or qualifying session. The voice needs about 15-50 seconds to load (longer
in VR), then the commentary starts. In the game you can open the app window from the apps bar on the right side
of the screen: it shows the lines as they are spoken and has buttons at the bottom:
**Voice** (on / off), **Live** (off = only recordings), **Radio** (the engineer: CUT / OVER / OFF), **Engineer ear** and
**Chatty** (1 = key moments only, 2 = normal, 3 = almost non-stop, the default).

## Downloading the model yourself

The voice model is too big for the release zip (about 2.3 GB), so the installer downloads it.
If you prefer to download it yourself (another PC, a download manager, a slow connection):

1. Open <https://huggingface.co/Qwen/Qwen3-TTS-12Hz-0.6B-Base/tree/main>
2. Download **every file**, including the ones inside the `speech_tokenizer` folder:
   ```
   config.json  generation_config.json  merges.txt  model.safetensors
   preprocessor_config.json  tokenizer_config.json  vocab.json
   speech_tokenizer\config.json  speech_tokenizer\configuration.json
   speech_tokenizer\model.safetensors  speech_tokenizer\preprocessor_config.json
   ```
3. Put them in this folder (create it), keeping the `speech_tokenizer` subfolder:
   ```
   RaceCommentator\qwen\models\Qwen3-TTS-12Hz-0.6B-Base\
   ```
   so that `...\Qwen3-TTS-12Hz-0.6B-Base\config.json` and
   `...\Qwen3-TTS-12Hz-0.6B-Base\speech_tokenizer\model.safetensors` exist.
4. Run `Install-Voice.bat` in the app folder - it sees the model is already there and only sets up the rest.

## Settings

Edit `config.ini` in the app folder (then restart the session):

| Setting | What it does |
|---|---|
| `engine = qwen` | The voice. `qwen` (natural, GPU), `kokoro`, `piper` or `windows` (built-in, robotic) |
| `pace = 1.0` | Speaking speed: `0.9` calmer, `1.1` faster |
| `analyst = 1` | The second voice that explains the race: 1 = on, 0 = off |
| `live_share = 30` | Percent of the talk made live on the graphics card; the rest is ready-made recordings |
| `recordings_only = 0` | 1 = only recordings: Qwen is loaded only for a moment, to record a driver's name it has never heard (the in-game **Live** button too) |
| `chattiness = 3` | 1 = key moments only, 2 = normal, 3 = almost non-stop |
| `[engineer] enabled = 1` | The race engineer on team radio (the in-game **Radio** button too) |
| `[engineer] talk_over = 0` | 0 = he cuts the commentator off, 1 = he talks over him (the **Radio** button: CUT / OVER / OFF) |
| `[engineer] ear = both` | Where he is heard: `both`, `left` or `right` ear (the **Engineer ear** button too) |
| `detail = 3` | How much detail in calls (order rundowns, lap info) |
| `[ai] enabled = 0` | Optional: Claude rewrites the lines (needs an Anthropic API key) |

To change the voice itself, replace `qwen\voices\commentator.wav` with a clean 5-15 second
recording of the voice you want and put the exact words spoken in it in `commentator.txt`.

## If something goes wrong

- **No voice, only text in the app window**: open `voice_log.txt` in the app folder; it says what
  happened (for example "Qwen not found" means the voice setup did not finish - run `Install-Voice.bat` again).
- **The voice switched to a different (Kokoro or Windows) voice during a race**: the graphics card
  was too busy to keep up with the game. Lower the Chatty level with the in-game button, or
  lower some graphics settings.
- **The installer fails**: run it again (it resumes). If it keeps failing, check that the drive
  has enough free space and that python.org, pypi.org, download.pytorch.org and huggingface.co
  are reachable.
- **Uninstall**: delete the `RaceCommentator` folder. Nothing else was installed.
