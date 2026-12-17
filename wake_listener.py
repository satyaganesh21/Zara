"""
Standalone OFFLINE wake-word listener for Zara.

Runs outside the browser, listening to your microphone directly through
Picovoice Porcupine (a small, offline, low-CPU wake-word engine). When it
hears the wake word, it records what you say next, transcribes it, and
sends it straight to Zara's existing /trigger_zara endpoint - so the whole
pipeline (memory, local commands, Gemini/Groq/Ollama fallback) is reused
exactly as it already works in the browser.

WHY USE THIS INSTEAD OF THE BROWSER'S "ALWAYS LISTENING" SWITCH?
- Wake-word detection itself is instant and fully offline (no cloud round
  trip just to notice you said the wake word)
- Doesn't need a browser tab open at all
- Only audio AFTER the wake word is heard gets sent anywhere (to Google's
  free speech-to-text, same as the browser's speech recognition already
  used); nothing streams continuously while idle

HONESTY NOTE: this script was written carefully against Picovoice's and
SpeechRecognition's documented APIs, but I don't have a microphone in my
own environment to run it end-to-end. Everything else in this project has
been tested; this one hasn't. If it doesn't work first try, send me the
traceback and we'll fix it together.

SETUP
1.  pip install pvporcupine pyaudio SpeechRecognition pyttsx3
    (If `pip install pyaudio` fails on Windows: pip install pipwin
     then: pipwin install pyaudio)
2.  Get a free AccessKey at https://console.picovoice.ai/
    Add it to .env as: PICOVOICE_ACCESS_KEY="your-key-here"
3.  Pick a wake word - two options:
    a) EASIEST, no training needed - set WAKE_KEYWORD in .env to one of
       Porcupine's built-in words: alexa, americano, blueberry, bumblebee,
       computer, grapefruit, grasshopper, "hey google", "hey siri", jarvis,
       "ok google", picovoice, porcupine, terminator.
       None of these is literally "Zara" - Picovoice doesn't ship that one
       pre-trained.
    b) FOR AN ACTUAL "Hey Zara" - train a free custom keyword at
       console.picovoice.ai (Porcupine -> train keyword -> Windows
       platform -> download the .ppn file), then set WAKE_KEYWORD_PATH in
       .env to that file's path. If set, this is used instead of
       WAKE_KEYWORD.
4.  Make sure app.py is already running in another terminal:  python app.py
5.  Run this script:  python wake_listener.py
"""

import os
import struct
import requests
import pyttsx3
import pvporcupine
import pyaudio
import speech_recognition as sr
from dotenv import load_dotenv

load_dotenv()

ACCESS_KEY = os.getenv("PICOVOICE_ACCESS_KEY")
WAKE_KEYWORD = os.getenv("WAKE_KEYWORD", "computer")
WAKE_KEYWORD_PATH = os.getenv("WAKE_KEYWORD_PATH")  # optional custom "Hey Zara" model
ZARA_URL = os.getenv("ZARA_URL", "http://127.0.0.1:5000/trigger_zara")
LISTENER_LANG = os.getenv("WAKE_LISTENER_LANG", "en-IN")

if not ACCESS_KEY:
    raise SystemExit(
        "Missing PICOVOICE_ACCESS_KEY in .env. Get a free key at "
        "https://console.picovoice.ai/ and add it before running this script."
    )

tts_engine = pyttsx3.init()
recognizer = sr.Recognizer()


def speak(text: str):
    print(f"Zara: {text}")
    try:
        tts_engine.say(text)
        tts_engine.runAndWait()
    except Exception as err:
        print(f"[wake_listener] TTS failed (continuing anyway): {err}")


def capture_command() -> str:
    with sr.Microphone() as source:
        recognizer.adjust_for_ambient_noise(source, duration=0.3)
        print("Listening for your command...")
        audio = recognizer.listen(source, timeout=5, phrase_time_limit=8)
    try:
        return recognizer.recognize_google(audio, language=LISTENER_LANG)
    except sr.UnknownValueError:
        return ""
    except sr.RequestError as err:
        print(f"[wake_listener] Speech recognition service error: {err}")
        return ""


def send_to_zara(text: str) -> str:
    try:
        res = requests.post(ZARA_URL, json={"text": text, "lang": LISTENER_LANG}, timeout=20)
        return res.json().get("reply", "I didn't get a reply back.")
    except Exception as err:
        return f"Couldn't reach the Zara server - is app.py running? ({err})"


def main():
    if WAKE_KEYWORD_PATH:
        porcupine = pvporcupine.create(access_key=ACCESS_KEY, keyword_paths=[WAKE_KEYWORD_PATH])
        wake_label = os.path.basename(WAKE_KEYWORD_PATH)
    else:
        porcupine = pvporcupine.create(access_key=ACCESS_KEY, keywords=[WAKE_KEYWORD])
        wake_label = WAKE_KEYWORD

    pa = pyaudio.PyAudio()
    audio_stream = pa.open(
        rate=porcupine.sample_rate,
        channels=1,
        format=pyaudio.paInt16,
        input=True,
        frames_per_buffer=porcupine.frame_length
    )

    print(f'Listening offline for the wake word "{wake_label}"... (Ctrl+C to stop)')
    try:
        while True:
            pcm = audio_stream.read(porcupine.frame_length, exception_on_overflow=False)
            pcm = struct.unpack_from("h" * porcupine.frame_length, pcm)
            if porcupine.process(pcm) >= 0:
                print(f'Wake word "{wake_label}" detected!')
                command = capture_command()
                if not command:
                    speak("I didn't catch that.")
                    continue
                print(f"You: {command}")
                reply = send_to_zara(command)
                speak(reply)
    except KeyboardInterrupt:
        print("\nStopping.")
    finally:
        audio_stream.stop_stream()
        audio_stream.close()
        pa.terminate()
        porcupine.delete()


if __name__ == "__main__":
    main()
