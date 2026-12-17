import os
import requests
from dotenv import load_dotenv

load_dotenv()

groq_key = os.getenv("GROQ_API_KEY", "")
groq_model = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")

print("=" * 40)
print("1. TESTING GROQ API")
print(f"Key Found: {'Yes' if groq_key else 'NO (Missing)'}")
print(f"Model: {groq_model}")

if groq_key:
    try:
        headers = {
            "Authorization": f"Bearer {groq_key}",
            "Content-Type": "application/json"
        }
        payload = {
            "model": groq_model,
            "messages": [{"role": "user", "content": "hi"}],
            "max_tokens": 10
        }
        res = requests.post("https://api.groq.com/openai/v1/chat/completions", headers=headers, json=payload, timeout=10)
        print(f"Status Code: {res.status_code}")
        print(f"Raw Output: {res.text[:300]}")
    except Exception as e:
        print(f"Connection Exception: {e}")

print("=" * 40)
print("2. TESTING LOCAL OLLAMA")
try:
    ollama_res = requests.get("http://localhost:11434/", timeout=3)
    print(f"Ollama Status: {ollama_res.status_code} ({ollama_res.text.strip()})")
except Exception as e:
    print(f"Ollama is NOT running: {e}")
print("=" * 40)
