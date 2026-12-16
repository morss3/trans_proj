"""Настройки подключения к OpenCode."""

import os
from pathlib import Path

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI

ROOT = Path(__file__).resolve().parent

# OPENCODE_BASE_URL = "https://opencode.ai/inference/openai/v1"
# OPENCODE_MODEL = "deepseek-v4.1-flash-free"
DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-flash"

def create_opencode_model() -> ChatOpenAI:
    """Создать LangChain-модель для OpenAI-совместимого OpenCode API."""
    load_dotenv(ROOT / "../../.env", override=False)

    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not api_key or api_key == "put_your_key_here":
        raise RuntimeError("Добавьте DEEPSEEK_API_KEY в файл .env.")

    base_url = os.getenv("DEEPSEEK_BASE_URL", DEEPSEEK_BASE_URL).strip()
    base_url = base_url.removesuffix("/chat/completions").removesuffix("/")
    model = os.getenv("DEEPSEEK_MODEL", DEEPSEEK_MODEL).strip()

    return ChatOpenAI(
        model=model,
        api_key=api_key,
        base_url=base_url,
        use_responses_api=False,
        temperature=0,
        timeout=180.0,
        max_retries=2,
    )