#!/usr/bin/env python3
import os
import socket
from typing import Any

from pydantic_settings import BaseSettings, SettingsConfigDict

from yani_engine.core.llm_provider import (
    AbstractLLMProvider,
    AnthropicProvider,
    AntigravityProvider,
    GeminiProvider,
    LocalProvider,
)

DEFAULT_GEMINI_FAST = "gemini-3.6-flash"
DEFAULT_GEMINI_HEAVY = "gemini-3.1-pro-preview"
DEFAULT_ANTHROPIC_FAST = "claude-haiku-4-5"
DEFAULT_ANTHROPIC_HEAVY = "claude-sonnet-4-5"


def _is_local_alive(port: int = 11434) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.2)
        return s.connect_ex(("127.0.0.1", port)) == 0


# [FIX]: Global cache keyed by effective provider/key tuple to prevent leaking httpx connections
# while automatically invalidating when provider or API keys change in CLI/tests.
_GLOBAL_PROVIDER_CACHE: dict[str, AbstractLLMProvider] | None = None
_GLOBAL_PROVIDER_CACHE_KEY: tuple[Any, ...] | None = None


def reset_provider_cache() -> None:
    global _GLOBAL_PROVIDER_CACHE, _GLOBAL_PROVIDER_CACHE_KEY
    _GLOBAL_PROVIDER_CACHE = None
    _GLOBAL_PROVIDER_CACHE_KEY = None


class AppConfig(BaseSettings):
    # Provider selection ("auto", "gemini", "anthropic", "agy", "local")
    provider: str = "auto"

    # API Keys & Auth
    gemini_api_key: str | None = None
    google_api_key: str | None = None
    anthropic_api_key: str | None = None

    # Explicit CLI Model Override
    model: str | None = None
    model_overridden: bool = False

    # Execution Settings
    start_at_index: int = 1
    verbose: bool = False

    # Vendor-Agnostic Model Tiers
    model_fast: str = DEFAULT_GEMINI_FAST
    model_heavy: str = DEFAULT_GEMINI_HEAVY

    # Budget Defaults
    budget_limit: int = 50000000
    budget_threshold_pct: int = 80

    # Telemetry & Observability
    enable_telemetry: bool = False
    otlp_endpoint: str = "http://localhost:4318/v1/traces"
    log_format: str = "console"  # "console" or "json"

    # Durable Session Journal (ADR-003)
    journal_enabled: bool = True
    journal_max_blob_mb: int = 50
    journal_retention_days: int = 30
    journal_heartbeat_seconds: int = 900
    force_resume: bool = False

    # FastMCP Facade Server (Phase 5)
    mcp_transport: str | None = None
    mcp_host: str | None = None
    mcp_port: int | None = None
    mcp_socket_path: str | None = None
    mcp_expose_gated_execute: bool | None = None
    mcp_workspace_allowlist: list[str] | None = None
    mcp_audit_in_sandbox: bool | None = None

    model_config = SettingsConfigDict(
        env_file=(os.path.expanduser("~/.gemini/config/plugins/yani-engine/.env"), ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    def _apply_anthropic_default_models(self) -> None:
        if self.model_fast == DEFAULT_GEMINI_FAST:
            self.model_fast = DEFAULT_ANTHROPIC_FAST
        if self.model_heavy == DEFAULT_GEMINI_HEAVY:
            self.model_heavy = DEFAULT_ANTHROPIC_HEAVY

    @property
    def providers(self) -> dict[str, AbstractLLMProvider]:
        global _GLOBAL_PROVIDER_CACHE, _GLOBAL_PROVIDER_CACHE_KEY

        eff_provider = (os.getenv("YANI_PROVIDER") or self.provider or "auto").strip().lower()
        gem_key = (
            self.gemini_api_key
            or self.google_api_key
            or os.getenv("GEMINI_API_KEY")
            or os.getenv("GOOGLE_API_KEY")
        )
        anth_key = self.anthropic_api_key or os.getenv("ANTHROPIC_API_KEY")

        cache_key = (eff_provider, gem_key, anth_key)
        if _GLOBAL_PROVIDER_CACHE is not None and _GLOBAL_PROVIDER_CACHE_KEY == cache_key:
            return _GLOBAL_PROVIDER_CACHE

        provs: dict[str, AbstractLLMProvider] = {}

        if eff_provider == "anthropic":
            if not anth_key:
                raise RuntimeError(
                    "CRITICAL: provider='anthropic' selected but ANTHROPIC_API_KEY is not configured."
                )
            provs["cloud"] = AnthropicProvider(api_key=anth_key)
            self._apply_anthropic_default_models()
        elif eff_provider == "gemini":
            if not gem_key:
                raise RuntimeError(
                    "CRITICAL: provider='gemini' selected but GEMINI_API_KEY/GOOGLE_API_KEY is not configured."
                )
            provs["cloud"] = GeminiProvider(api_key=gem_key)
        elif eff_provider == "agy":
            provs["cloud"] = AntigravityProvider()
        elif eff_provider == "local":
            provs["local"] = LocalProvider(base_url="http://localhost:11434/v1")
        else:
            # "auto": agy -> Gemini -> Anthropic
            try:
                import agy  # noqa: F401

                provs["cloud"] = AntigravityProvider()
            except (ImportError, RuntimeError):
                if gem_key:
                    provs["cloud"] = GeminiProvider(api_key=gem_key)
                elif anth_key:
                    provs["cloud"] = AnthropicProvider(api_key=anth_key)
                    self._apply_anthropic_default_models()

        if "local" not in provs and _is_local_alive():
            provs["local"] = LocalProvider(base_url="http://localhost:11434/v1")

        if not provs:
            raise RuntimeError("CRITICAL: No LLM providers could be initialized. Check API keys.")

        _GLOBAL_PROVIDER_CACHE = provs
        _GLOBAL_PROVIDER_CACHE_KEY = cache_key
        return provs

    def build_fastmcp_config(self, repo_root: Any = None) -> Any:
        from dataclasses import replace

        from yani_engine.core.mcp_authz import FastMcpServerConfig

        base = FastMcpServerConfig.from_repo(repo_root)
        return replace(
            base,
            transport=self.mcp_transport if self.mcp_transport is not None else base.transport,
            host=self.mcp_host if self.mcp_host is not None else base.host,
            port=self.mcp_port if self.mcp_port is not None else base.port,
            socket_path=self.mcp_socket_path if self.mcp_socket_path is not None else base.socket_path,
            expose_gated_execute=(
                self.mcp_expose_gated_execute
                if self.mcp_expose_gated_execute is not None
                else base.expose_gated_execute
            ),
            workspace_allowlist=(
                tuple(self.mcp_workspace_allowlist)
                if self.mcp_workspace_allowlist is not None
                else base.workspace_allowlist
            ),
            audit_in_sandbox=(
                self.mcp_audit_in_sandbox
                if self.mcp_audit_in_sandbox is not None
                else base.audit_in_sandbox
            ),
        )


# Global Singleton instance
config = AppConfig()
