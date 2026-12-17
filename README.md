# Zara

A multilingual (English / Telugu / Hindi / Tamil / Kannada) voice assistant
that runs locally on your machine: a Flask backend, a reusable web frontend,
local app automation, persistent memory, reminders, and a Gemini → Groq →
Ollama fallback chain for the AI brain. `zara-app` is the Tauri 2 native client.

## Project structure

```
zara-assistant/
├── .env                    # API keys and config - keep this private
├── requirements.txt        # core dependencies (always required)
├── app.py                  # Flask backend - the whole brain lives here
├── templates/
│   └── index.html          # the UI (dial, transcript, wake word, etc.)
├── wake_listener.py         # OPTIONAL: offline wake-word add-on
├── tray.py                  # OPTIONAL: run as a background tray app
├── start_zara.vbs           # OPTIONAL: silent auto-start launcher
└── zara_memory.db           # created automatically on first run
```

## Python backend and browser

From the workspace root, install dependencies into the existing project virtual
environment and start the backend with:

```powershell
.\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
.\.venv\Scripts\python.exe .\zara-assistant\app.py
```

If the environment does not exist yet, create it first with
`py -m venv .venv`. Keep API keys in `zara-assistant/.env`; use
`zara-assistant/.env.example` as the non-secret configuration template.
Gemini and Groq keys are optional; Zara falls back to the local Ollama endpoint
at `OLLAMA_BASE_URL` using `OLLAMA_MODEL`. The default Groq model is
`llama-3.3-70b-versatile`, and English/Telugu Edge voices default to
`en-IN-NeerjaNeural` and `te-IN-ShrutiNeural`.

System monitoring can be tuned with `BATTERY_THRESHOLD`, `CPU_THRESHOLD`,
`CPU_PERSISTENCE_CHECKS`, and `MONITOR_INTERVAL`. The monitor sends a low-battery
alert once per low-battery episode and waits for multiple consecutive high CPU
checks before alerting. Alerts are delivered while Zara's UI is open; the page
speaks them and can show a browser notification if notification permission has
been granted.

Desktop tools are explicit and allowlisted. App paths can be overridden with
`ZARA_VSCODE_PATH`, `ZARA_SPOTIFY_PATH`, `ZARA_CHROME_PATH`, or
`ZARA_EDGE_PATH`. Screenshots are saved under `zara-assistant/screenshots` by
default (`ZARA_SCREENSHOT_DIR` can change this); Zara currently captures the
image but does not perform OCR or visual recognition.

Open `http://127.0.0.1:5000` in a browser to use the web interface.

## Tauri desktop client

Install Node.js/npm, Rust with the MSVC toolchain, and the Microsoft Edge
WebView2 Runtime. Then run:

```powershell
cd zara-app
npm install
npm run tauri dev
```

Tauri starts the existing Flask backend for development and opens the same UI
in a native desktop window. See [zara-app/README.md](zara-app/README.md) for
build notes and [zara-app/ANDROID.md](zara-app/ANDROID.md) for Android setup.

## What it can do

**Talk to it** - tap the dial to speak once, or flip "Always listening" on
and say "Hey Zara" (English is the most reliable trigger; native-script
phrases for Hindi/Telugu/Tamil/Kannada are best-effort - edit `WAKE_PHRASES`
near the top of `index.html`'s `<script>` if your language doesn't catch).

**Local commands** - project file/folder operations, reminders, memory,
weather, and code/image generation. Supported system actions are listed below;
unsupported launch targets are not sent to the shell.

**Desktop tools** - battery/system/CPU process status, screenshots, master
volume read/set/mute, and allowlisted launches for VS Code, Spotify, Chrome,
Edge, Command Prompt, File Explorer, Notepad, Calculator, Task Manager, and
the project folder. Unsupported applications are rejected rather than passed
to a shell. Screenshot contents are not interpreted yet.

**Weather** - "what's the weather" (defaults to Bhimavaram; say a city name
to check elsewhere).

**Memory** - "remember that I like extra spicy food", "what do you
remember", "forget everything". It also auto-remembers things you mention
in normal conversation when the AI judges them worth keeping - no need to
say "remember" every time.

**Reminders** - "remind me to drink water in 20 minutes", "remind me to
call mom at 6 pm". The page checks for due reminders every 20 seconds while
open and announces them.

**Daily briefing** - a "Get today's briefing" chip appears once a day;
tapping it reads out the weather and how many reminders are pending. You
can also just say "briefing" or "good morning" any time.

**Conversation history** - persists in `zara_memory.db` and reloads into
the transcript every time you open the page.

## Debugging a failed reply

If Gemini/Groq/Ollama all fail, you'll see a red line in the transcript
like `gemini: ... · groq: ... · ollama: ...` with the real error from each,
plus the same detail printed in the terminal running `python app.py`. Paste
either one back to me and I can tell you exactly what's wrong.

## Optional add-on: offline wake word

The browser's "Always listening" switch streams audio to a cloud speech
service continuously while it's on. `wake_listener.py` is a separate,
optional script that listens **offline** via Picovoice Porcupine and only
sends audio anywhere after it hears the wake word. Full setup instructions
are in the comment block at the top of that file - short version:

```powershell
pip install pvporcupine pyaudio SpeechRecognition pyttsx3
```

Get a free AccessKey at https://console.picovoice.ai/, add it to `.env` as
`PICOVOICE_ACCESS_KEY`, then run `python wake_listener.py` alongside
`python app.py`. Picovoice doesn't ship a built-in "Zara" keyword - either
use one of their stock words (`computer`, `jarvis`, etc. - set via
`WAKE_KEYWORD` in `.env`) or train a free custom "Hey Zara" keyword on
their console and point `WAKE_KEYWORD_PATH` at the downloaded file.

**I haven't been able to test this end-to-end** (no microphone in my
environment) - it's built correctly against the documented APIs, but if it
misbehaves, send me the traceback.

## Windows desktop app and startup

The legacy Python desktop launcher is `tray.py`; the native Tauri development
client is started with `npm run tauri dev` from `zara-app`.

To launch Zara automatically when you sign in, press Win+R, enter
`shell:startup`, and put a shortcut to `start_zara.vbs` in that folder. The
desktop window uses Microsoft Edge WebView2 Runtime, which is included with
most current Windows installations.

`start_zara.vbs` launches `.venv\Scripts\pythonw.exe tray.py`, so normal
startup does not open a console window. Both the direct Flask entry point and
the tray-hosted backend start the proactive monitor.

## Tests

Run the backend regression suite from the workspace root:

```powershell
.\.venv\Scripts\python.exe -m pytest .\test_zara_features.py -q
```

## Known limitations, honestly

- Native-script wake words (Telugu/Hindi/Tamil/Kannada) are best-effort
  transliterations, not verified against real speech recognition output.
- Groq (the fast fallback) covers English/Hindi well but wasn't trained
  specifically on Telugu/Tamil/Kannada the way Gemini was - if a reply
  comes back in English when you spoke Telugu, that's Groq answering.
- `pyttsx3` (used by `wake_listener.py`) speaks through Windows' installed
  SAPI voices, which have limited support for Indian languages compared to
  ElevenLabs.
- Volume control needs `pycaw` + `comtypes`; without them it just tells you
  so instead of failing silently.
