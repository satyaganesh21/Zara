import re
import sys
from pathlib import Path
import requests
import pyttsx3
import sounddevice as sd
import numpy as np
import io
from scipy.io import wavfile
import speech_recognition as sr
from bs4 import BeautifulSoup

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from desktop_tools import APP_ALIASES, dispatch_tool

# --- 1. LOCAL TTS ENGINE (Offline) ---
tts_engine = pyttsx3.init()
tts_engine.setProperty('rate', 170)

def speak(text: str):
    print(f"\nZara: {text}")
    tts_engine.say(text)
    tts_engine.runAndWait()

# --- 2. AUDIO INPUT ---
recognizer = sr.Recognizer()
SAMPLE_RATE = 16000
RECORD_SECONDS = 10

def listen_and_transcribe() -> str:
    print(f"\n[Listening for {RECORD_SECONDS}s... Speak now]")
    try:
        recording = sd.rec(int(RECORD_SECONDS * SAMPLE_RATE), samplerate=SAMPLE_RATE, channels=1, dtype='int16')
        sd.wait()
        
        wav_io = io.BytesIO()
        wavfile.write(wav_io, SAMPLE_RATE, recording)
        wav_io.seek(0)
        
        with sr.AudioFile(wav_io) as source:
            audio_data = recognizer.record(source)
            print("[Processing speech...]")
            text = recognizer.recognize_google(audio_data)
            return text
    except sr.UnknownValueError:
        print("Could not understand audio.")
        return ""
    except Exception as e:
        print(f"Mic error: {e}")
        return ""

# --- 3. TOOLS (AUTOMATION + WEATHER + LIVE SEARCH) ---
def open_application(app_name: str) -> str:
    requested = re.sub(r"^(?:open|launch|start)\s+", "", (app_name or "").strip().lower())
    requested = re.sub(r"^(?:the|my)\s+", "", requested)
    application = APP_ALIASES.get(requested)
    if not application:
        return "That application is not in Zara's allowlist."

    result = dispatch_tool("launch_application", {"application": application})
    if not result["success"]:
        return result["error"]
    return f"{application.replace('_', ' ').title()} opened."

def get_weather(location: str) -> str:
    """Gets real-time temperature and weather conditions directly."""
    try:
        clean_loc = location.replace("weather", "").replace("update", "").replace("today", "").strip()
        url = f"https://wttr.in/{clean_loc}?format=%l:+%C+%t+with+humidity+%h+and+wind+%w"
        res = requests.get(url, headers={'User-Agent': 'curl/7.68.0'}, timeout=5)
        if res.status_code == 200 and "Unknown location" not in res.text:
            return res.text.strip()
        return f"Could not retrieve weather for {location}."
    except Exception as e:
        return f"Weather lookup error: {str(e)}"

def live_web_search(query: str) -> str:
    """Scrapes Google directly for text answers without API keys."""
    try:
        headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}
        res = requests.get(f"https://www.google.com/search?q={query}", headers=headers, timeout=5)
        soup = BeautifulSoup(res.text, 'html.parser')
        
        # Check for Google answer card/featured snippets
        snippet = soup.find('div', class_='BNeawe iBp4i AP7Wnd')
        if snippet:
            return snippet.get_text()
            
        # Fallback to paragraph snippets
        descriptions = [div.get_text() for div in soup.find_all('div', class_='BNeawe s3v9rd AP7Wnd')]
        if descriptions:
            return " ".join(descriptions[:2])
            
        return "No clear results found."
    except Exception as e:
        return f"Search error: {str(e)}"

# --- 4. TOOL SCHEMAS FOR OLLAMA ---
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "open_application",
            "description": "Opens desktop programs like calculator, notepad, explorer, whatsapp, chrome, store, or terminal",
            "parameters": {
                "type": "object",
                "properties": {"app_name": {"type": "string"}},
                "required": ["app_name"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Retrieves the current weather, temperature, and conditions for any city or region",
            "parameters": {
                "type": "object",
                "properties": {"location": {"type": "string"}},
                "required": ["location"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "live_web_search",
            "description": "Searches Google for live news, sports, current events, or general factual queries",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"]
            }
        }
    }
]

SYSTEM_PROMPT = """You are Zara, a fast and smart local voice assistant.
STRICT GUIDELINES:
1. For weather or temperature queries, YOU MUST ALWAYS execute `get_weather`.
2. For opening programs, folders, or WhatsApp, YOU MUST call `open_application`.
3. For live current events, scores, or facts, YOU MUST call `live_web_search`.
4. Keep all spoken responses natural, brief, and under 2 sentences."""

def query_local_zara(prompt: str):
    payload = {
        "model": "llama3.2:3b",
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt}
        ],
        "tools": TOOLS,
        "stream": False
    }

    try:
        res = requests.post("http://localhost:11434/api/chat", json=payload).json()
        message = res.get("message", {})

        if "tool_calls" in message and message["tool_calls"]:
            for tool in message["tool_calls"]:
                func_name = tool["function"]["name"]
                args = tool["function"]["arguments"]

                if func_name == "open_application":
                    result = open_application(args.get("app_name", ""))
                    speak(result)

                elif func_name == "get_weather":
                    loc = args.get("location", prompt)
                    print(f"[Fetching weather for: {loc}]")
                    weather_info = get_weather(loc)
                    summary = requests.post("http://localhost:11434/api/chat", json={
                        "model": "llama3.2:3b",
                        "messages": [
                            {"role": "system", "content": "Tell the user the current weather in one natural sentence."},
                            {"role": "user", "content": f"Location: {loc}. Raw data: {weather_info}"}
                        ],
                        "stream": False
                    }).json()
                    speak(summary["message"]["content"])

                elif func_name == "live_web_search":
                    query_term = args.get("query", prompt)
                    print(f"[Searching web for: {query_term}]")
                    search_info = live_web_search(query_term)
                    summary = requests.post("http://localhost:11434/api/chat", json={
                        "model": "llama3.2:3b",
                        "messages": [
                            {"role": "system", "content": "Answer the question directly in 1 short sentence using the info provided."},
                            {"role": "user", "content": f"Question: {prompt}\nWeb findings: {search_info}"}
                        ],
                        "stream": False
                    }).json()
                    speak(summary["message"]["content"])
        else:
            speak(message.get("content", "I am standing by."))
    except Exception as err:
        speak(f"Error: {err}")

# --- 5. MAIN LOOP ---
if __name__ == "__main__":
    print("=== LOCAL ZARA READY (VOICE + APPS + WEATHER + SEARCH) ===")
    while True:
        try:
            input("\nPress ENTER to speak...")
            query = listen_and_transcribe()
            if not query:
                continue
            print(f"You: {query}")
            query_local_zara(query)
        except KeyboardInterrupt:
            print("\nExiting Zara. Goodbye!")
            break