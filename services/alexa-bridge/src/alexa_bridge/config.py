"""Settings loaded from env / .env."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Alexa
    alexa_skill_id: str = ""  # amzn1.ask.skill.xxx. If set, requests for other skills are rejected.
    alexa_verify_signature: bool = True  # NEVER disable on a public tunnel except for local curl tests.
    keep_session_open: bool = True  # Echo keeps listening after each answer (conversation mode).

    # Vision service (Contract 1). VISION_MOCK=true serves a fake UserState for dev without camera.
    vision_url: str = "http://127.0.0.1:8100"
    vision_mock: bool = False

    # LLM: any OpenAI-compatible /chat/completions endpoint (OpenAI, Gemini, Groq, Ollama...).
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = ""
    llm_max_tokens: int = 220

    # Alexa gives ~8 s total. We answer within answer_budget_s, and send a progressive
    # "thinking" response if the brain hasn't finished after progressive_after_s.
    answer_budget_s: float = 6.5
    progressive_after_s: float = 1.2

    # Friday (Friday-Voice / CallAssistant text chat API, WI-16). Empty FRIDAY_URL = disabled, local brain only.
    # Friday's own default port (8100) clashes with Oculus vision, so run Friday with PORT=8110.
    friday_url: str = ""
    friday_api_key: str = ""  # one of Friday's VP_API_KEYS (its default dev key is "dev-local-key")
    friday_assistant_id: str = "asst_friday"
    friday_timeout_s: float = 4.0  # leaves room for the local-brain fallback inside answer_budget_s

    # Voice Monkey (Echo announcements, Contract 3)
    voicemonkey_token: str = ""
    voicemonkey_device: str = ""
    announce_max_per_hour: int = 6
    quiet_hours: str = "23-7"  # local hours, "start-end"; empty = none. high priority ignores it.


@lru_cache
def get_settings() -> Settings:
    return Settings()
