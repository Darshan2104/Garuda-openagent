"""Whether a native model call has a usable credential, decided before any network call.

Garuda's own model loop (the ``litellm`` transport) authenticates in one of two ways: a
provider API key read from the environment, or an endpoint the user's trusted global
``settings.yaml`` names with a model alias's ``api_base`` (a local or self-hosted
OpenAI-compatible server). A subscription login (Claude, Codex, ChatGPT, Copilot) is never a
native-loop credential: this module does not look for one and refuses the LiteLLM providers
that would start one.

The rule is deliberately a static table, not ``litellm.validate_environment``: that call is
not side-effect free (for ``chatgpt/`` it starts a device-code login), and a readiness check
must never contact anything. A provider outside the table reads ``unknown`` and is not
refused — its credential may come from a cloud profile or default credentials this check
cannot see — so the table can only ever narrow, never invent, a refusal.

One rule for every caller: ``ModelFactory.build_spec`` refuses with
:class:`MissingCredentialError` before a client exists (``garuda run``, ``garuda chat``,
native roles, the SDK and the dashboard chat all build there), and the dashboard's Chat and
Providers pages show the same :func:`credential_status` per configured model.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from garuda.model.config import ConfigError

READY = "ready"
MISSING_KEY = "missing_key"
SUBSCRIPTION = "subscription"
UNKNOWN = "unknown"

#: Providers whose only credential is an API key in one of these environment variables
#: (any one of them). Names match LiteLLM's own lookups; ``tests/test_model_credentials.py``
#: cross-checks them. LiteLLM's module-level ``api_key``/``<provider>_key`` also count.
PROVIDER_KEY_ENV: dict[str, tuple[str, ...]] = {
    "openrouter": ("OPENROUTER_API_KEY", "OR_API_KEY"),
    "openai": ("OPENAI_API_KEY",),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "deepseek": ("DEEPSEEK_API_KEY",),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "groq": ("GROQ_API_KEY",),
    "mistral": ("MISTRAL_API_KEY",),
    "xai": ("XAI_API_KEY",),
    "cohere": ("COHERE_API_KEY",),
}

#: LiteLLM providers that authenticate with a subscription login (a device-code OAuth flow
#: on first use). The native loop never uses subscription-account material.
SUBSCRIPTION_PROVIDERS = frozenset({"chatgpt", "github_copilot"})

#: Sent as the API key to an alias's own ``api_base`` when the provider's key variable is
#: unset. Not a secret: a local OpenAI-compatible server ignores it, and LiteLLM's OpenAI
#: client refuses to send a request without some key.
LOCAL_ENDPOINT_KEY = "garuda-local-endpoint"


@dataclass(frozen=True)
class CredentialStatus:
    model: str
    #: ``ready``, ``missing_key``, ``subscription`` or ``unknown`` (cannot tell offline).
    state: str
    provider: str | None = None
    #: ``env`` (a key variable is set), ``api_base`` (a configured endpoint) or None.
    via: str | None = None
    #: The variables any one of which would make this model ready.
    key_env: tuple[str, ...] = ()
    #: ``scheme://host[:port]`` of a configured ``api_base``; never its path or userinfo.
    endpoint: str | None = None

    @property
    def ready(self) -> bool:
        """Whether a call may be attempted. ``unknown`` is not refused."""
        return self.state in (READY, UNKNOWN)

    def as_dict(self) -> dict:
        return {
            "model": self.model, "state": self.state, "ready": self.ready,
            "provider": self.provider, "via": self.via, "key_env": list(self.key_env),
            "endpoint": self.endpoint, "detail": describe(self),
        }


class MissingCredentialError(ConfigError):
    """The selected native model has no usable credential; raised before any network call."""

    code = "model.credential_missing"

    def __init__(self, status: CredentialStatus, *, role: str = "reasoning"):
        self.status = status
        self.role = role
        super().__init__(refusal_message(status, role=role))


def endpoint_label(api_base: str | None) -> str | None:
    """Where calls go, without credentials, path or query a URL might carry."""
    if not api_base:
        return None
    try:
        parts = urlsplit(str(api_base))
        host = parts.hostname
        port = parts.port
    except ValueError:
        return "custom endpoint"
    if not host:
        return "custom endpoint"
    netloc = f"[{host}]" if ":" in host else host
    return f"{parts.scheme or 'http'}://{netloc}{f':{port}' if port else ''}"


def provider_of(model: str) -> str | None:
    """The LiteLLM provider a model name routes to, read without calling LiteLLM.

    A ``provider/model`` name answers from its prefix. Only a bare name (``gpt-4o``)
    imports LiteLLM to read its pricing table, which is slow to import: the dashboard's
    readiness rows must not pay for that on every page load.
    """
    head = model.split("/", 1)[0] if "/" in model else None
    if head:
        return head
    try:
        import litellm

        entry = litellm.model_cost.get(model)
    except Exception:
        return None
    provider = entry.get("litellm_provider") if isinstance(entry, Mapping) else None
    return str(provider) if provider else None


def _litellm_key_set(provider: str) -> bool:
    """A key an SDK caller set on LiteLLM's module (``litellm.api_key``).

    Read only when LiteLLM is already imported: a caller who set one imported it, and
    importing it here would slow every readiness read by seconds."""
    litellm = sys.modules.get("litellm")
    if litellm is None:
        return False
    return bool(getattr(litellm, "api_key", None) or getattr(litellm, f"{provider}_key", None))


def credential_status(
    model: str, *, api_base: str | None = None, env: Mapping[str, str] | None = None
) -> CredentialStatus:
    """Whether ``model`` (with an alias's ``api_base``) can be called. Contacts nothing."""
    env = os.environ if env is None else env
    provider = provider_of(model)
    endpoint = endpoint_label(api_base)
    if provider in SUBSCRIPTION_PROVIDERS:
        return CredentialStatus(model, SUBSCRIPTION, provider, endpoint=endpoint)
    key_env = PROVIDER_KEY_ENV.get(provider or "", ())
    if key_env and (any(env.get(name) for name in key_env) or _litellm_key_set(provider)):
        return CredentialStatus(model, READY, provider, "env", key_env, endpoint)
    if api_base:
        return CredentialStatus(model, READY, provider, "api_base", key_env, endpoint)
    if key_env:
        return CredentialStatus(model, MISSING_KEY, provider, None, key_env)
    return CredentialStatus(model, UNKNOWN, provider)


def needs_local_endpoint_key(model: str, api_base: str | None) -> bool:
    """True when a call to ``api_base`` would otherwise fail locally for want of any key."""
    status = credential_status(model, api_base=api_base)
    return status.via == "api_base" and bool(status.key_env)


def describe(status: CredentialStatus) -> str:
    """One line for a model picker or a Providers row."""
    if status.state == READY and status.via == "api_base":
        return f"ready: calls {status.endpoint or 'the configured endpoint'}"
    if status.state == READY:
        return f"ready: {' or '.join(status.key_env)} is set" if status.key_env else "ready"
    if status.state == MISSING_KEY:
        return f"no credential: {' or '.join(status.key_env)} is not set"
    if status.state == SUBSCRIPTION:
        return "refused: a subscription login is not a native-loop credential"
    return "credential not checked: this provider is outside Garuda's key table"


def refusal_message(status: CredentialStatus, *, role: str = "reasoning") -> str:
    """The refusal every entry point prints: what is missing and every way out."""
    if status.state == SUBSCRIPTION:
        return (
            f"model.credential_missing: {role} model {status.model!r} uses the "
            f"{status.provider!r} provider, which signs in with a subscription account. "
            "Garuda's own model loop never uses subscription logins. Use a provider API key "
            "or a local model alias with `api_base`, or run the Claude or Codex harness as "
            "a role from Starters or Flows (`garuda run --role <role>`)."
        )
    names = " or ".join(status.key_env) or "a provider API key"
    return (
        f"model.credential_missing: {role} model {status.model!r} needs {names}, and it "
        "is not set; no request was sent. Either export "
        f"{status.key_env[0] if status.key_env else 'the provider key'} in the environment "
        "that runs Garuda; or configure a local or self-hosted OpenAI-compatible model as "
        "an alias with `api_base` in your global settings.yaml (`models:` plus a "
        "`model_bindings` default) and select it; or run a harness role (Claude, Codex) "
        "from Starters or Flows instead of the native loop. "
        "See docs/guides/configuration.md#local-openai-compatible-models."
    )


def require_credential(model: str, *, api_base: str | None = None, role: str = "reasoning") -> None:
    """Raise :class:`MissingCredentialError` when ``model`` cannot be called."""
    status = credential_status(model, api_base=api_base)
    if not status.ready:
        raise MissingCredentialError(status, role=role)
