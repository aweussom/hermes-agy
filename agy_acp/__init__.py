"""hermes-agy: a Hermes model-provider plugin that runs Hermes on Google's
Antigravity CLI (`agy acp`) as one persistent process.

Hermes' tools are served to agy over MCP; each agy tool call is held open
while Hermes runs the tool, so a Hermes conversation stays one agy session
and only new input is sent. See README.md.

Install: copy or link this directory to
$HERMES_HOME/plugins/model-providers/agy-acp/
"""
from __future__ import annotations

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
