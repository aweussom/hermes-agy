"""hermes-agy: a Hermes model-provider plugin that runs Hermes on Google's
Antigravity CLI (`agy acp`) as one persistent process.

Hermes' tools are served to agy over MCP; each agy tool call is held open
while Hermes runs the tool, so a Hermes conversation stays one agy session
and only new input is sent. See README.md.

Install: copy or link this directory to
$HERMES_HOME/plugins/model-providers/agy-acp/
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

from providers import register_provider
from providers.base import ProviderProfile

# The oauth model list as agy reported it on 2026-12-05 (`agy models`);
# the live list comes from session/new.
FALLBACK_MODELS = ("gemini-4-neon", "gemini-4-carbon", "gemini-4-hydrogen",
                   "claude-sonnet-5-5", "claude-opus-5-5")
EFFORTS = ("low", "medium", "high")


class AgyACPProfile(ProviderProfile):
    def create_client(self, **client_kwargs: Any) -> Any:
        try:
            from .client import HermesAgyClient
        except ImportError:
            from client import HermesAgyClient
        return HermesAgyClient(**client_kwargs)

    def discover_models(self, **kwargs: Any) -> list[dict[str, Any]] | None:
        """The account's live list from `agy models`, by base model."""
        try:
            from .models import fetch_models
        except ImportError:
            from models import fetch_models
        return fetch_models()

    def fetch_models(self, *, api_key: str | None = None, base_url: str | None = None,
                     timeout: float = 30.0) -> list[str] | None:
        found = self.discover_models()
        return [m["id"] for m in found] if found else None

    def fetch_account_usage(self, *, base_url: str | None = None, api_key: str | None = None):
        """Hermes /usage: the Google plan's quota windows from `agy usage --json`."""
        if os.environ.get("HERMES_AGY_AUTH", "oauth") != "oauth":
            return None             # api-key billing has no plan windows
        try:
            from .usage import fetch_usage
        except ImportError:
            from usage import fetch_usage
        windows = fetch_usage()
        if not windows:
            return None
        from agent.account_usage import AccountUsageSnapshot, AccountUsageWindow
        return AccountUsageSnapshot(
            provider=self.name, source="agy_usage", fetched_at=datetime.now(timezone.utc),
            windows=tuple(AccountUsageWindow(label=f"{group} {window}", used_percent=100 - left,
                                             reset_at=reset, detail=f"{left}% left", scope="model")
                          for group, window, left, reset in windows),
            raw={"windows": [(g, w, l, r.isoformat() if r else None) for g, w, l, r in windows]})

    def supported_reasoning_efforts(self, model: str | None) -> tuple[str, ...] | None:
        return EFFORTS

    def build_api_kwargs_extras(self, *, reasoning_config: dict | None = None,
                                **context: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        top: dict[str, Any] = {}
        session_id = context.get("session_id")
        if isinstance(session_id, str) and session_id:
            top["_hagy_session_id"] = session_id
        if isinstance(reasoning_config, dict):
            if reasoning_config.get("enabled") is False:
                top["_hagy_effort"] = "low"
            elif reasoning_config.get("effort"):
                top["_hagy_effort"] = str(reasoning_config["effort"])
        return {}, top


profile = AgyACPProfile(
    name="agy-acp",
    aliases=("hermes-agy",),
    display_name="Google Antigravity (agy acp, persistent)",
    description="Gemini on your Google AI plan through one persistent agy process; "
                "Hermes' tools served over MCP",
    signup_url="https://antigravity.google/cli",
    base_url="agy-acp://local",
    api_mode="chat_completions",
    auth_type="external_process",
    process_command="agy",
    process_args=("acp",),
    process_command_env_vars=("HERMES_AGY_COMMAND", "AGY_CLI_PATH"),
    default_aux_model="",
    fallback_models=FALLBACK_MODELS,
    supports_vision=True,
    supports_streaming=True,     # create(stream=True) yields text as agy produces it
)

register_provider(profile)
