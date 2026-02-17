import requests
import json

API_KEY = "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"
MODEL = "meta-llama/llama-3.3-70b-instruct:free"

headers = {
    "Authorization": f"Bearer {API_KEY}",
    "Content-Type": "application/json"
}

data = {
    "model": MODEL,
    "messages": [{"role": "user", "content": "Привет, ответь одним словом"}],
    "max_tokens": 10
}

print("Отправляю запрос к OpenRouter...")
response = requests.post("https://openrouter.ai/api/v1/chat/completions", headers=headers, json=data)
print(f"Статус: {response.status_code}")
print(f"Ответ: {response.text}")