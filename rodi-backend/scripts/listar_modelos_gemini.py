"""Comprueba que la clave de Gemini funciona y lista los modelos Flash disponibles.

  python scripts/listar_modelos_gemini.py
"""
from dotenv import load_dotenv
from google import genai

load_dotenv()
client = genai.Client()  # lee GEMINI_API_KEY del .env
print("Clave OK. Modelos Flash disponibles:")
for m in client.models.list():
    if "flash" in m.name and "image" not in m.name and "tts" not in m.name and "live" not in m.name:
        print("  ", m.name.removeprefix("models/"))
