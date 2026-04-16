import json
import os
import re
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv

# Load .env from project root
load_dotenv(Path(__file__).resolve().parents[2] / ".env")

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
MODEL = os.getenv("MODEL", "gpt-4o")
BASE_URL = os.getenv("BASE_URL", "https://api.openai.com/v1")


async def chat(messages: list[dict[str, str]]) -> str:
    """
    Send messages to OpenAI-compatible API and return assistant content.
    Uses HTTPX for async requests.
    """
    if not OPENAI_API_KEY:
        raise ValueError("OPENAI_API_KEY is not set")

    url = f"{BASE_URL.rstrip('/')}/chat/completions"
    payload = {
        "model": MODEL,
        "messages": messages,
        "temperature": 0.7,
    }

    async with httpx.AsyncClient(timeout=120.0) as client:
        response = await client.post(
            url,
            json=payload,
            headers={
                "Authorization": f"Bearer {OPENAI_API_KEY}",
                "Content-Type": "application/json",
            },
        )
        response.raise_for_status()
        data = response.json()
        content = data["choices"][0]["message"]["content"]
        # Handle content as array (OpenAI API can return array of content parts)
        if isinstance(content, list):
            text_parts = [
                p.get("text", "") for p in content
                if isinstance(p, dict) and p.get("type") == "text"
            ]
            content = "".join(text_parts) if text_parts else None
        return content


def _try_parse(s: str) -> dict[str, Any] | None:
    """Try to parse JSON, optionally fixing trailing commas."""
    s = s.strip()
    if not s:
        return None
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass
    # Fix trailing commas before ] or }
    fixed = re.sub(r",\s*([}\]])", r"\1", s)
    try:
        return json.loads(fixed)
    except json.JSONDecodeError:
        return None


def extract_json_from_response(text: str) -> Any:
    """
    Extract JSON from model output. Handles markdown code blocks, raw JSON,
    and common LLM formatting issues.
    """
    if not text or not isinstance(text, str):
        raise ValueError("Empty or invalid response")

    text = text.strip()

    # Try direct parse first
    result = _try_parse(text)
    if result is not None:
        return result

    # Try to extract from ```json ... ``` or ``` ... ``` block
    match = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    if match:
        result = _try_parse(match.group(1))
        if result is not None:
            return result

    # Try to find JSON object in text (match balanced braces)
    match = re.search(r"\{[\s\S]*\}", text)
    if match:
        result = _try_parse(match.group(0))
        if result is not None:
            return result

    raise ValueError("Could not extract valid JSON from response")
