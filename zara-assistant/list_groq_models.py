import os
import requests
from dotenv import load_dotenv

load_dotenv()
key = os.getenv("GROQ_API_KEY", "")

res = requests.get(
    "https://api.groq.com/openai/v1/models",
    headers={"Authorization": f"Bearer {key}"}
)

if res.status_code == 200:
    models = [m["id"] for m in res.json().get("data", [])]
    print("Available Groq Models:")
    for m in sorted(models):
        print(f" - {m}")
else:
    print(f"Failed ({res.status_code}):", res.text)
