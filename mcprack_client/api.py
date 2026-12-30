"""HTTP client for mcprack's /api/v1/me/config/<client> and /api/v1/me/agent endpoints."""

from __future__ import annotations

import http.client
import json
import re
import urllib.error
import urllib.request
import urllib.parse
from typing import Any

from .validate import SKILL_ID, transport_is_acceptable

# A rendered client config is a few kilobytes. A server (or whoever sits on the
# path) that answers with gigabytes should not be able to exhaust the memory of
# a workstation that merely wanted to sync.
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
_CLIENT_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")  # used with fullmatch(): `$` would accept a trailing newline


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """urllib re-sends the Authorization header when it follows a redirect -
    also to another host. The token goes where the user configured it and
    nowhere else, so a redirect is reported, never followed."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


def _printable(text: str, limit: int = 300) -> str:
    """Text from the server, made safe to show: no control characters (terminal
    escape sequences), bounded length."""
    return re.sub(r"[^\x20-\x7e\u00a0-\uffff]", "?", text)[:limit]


class McprackApiError(RuntimeError):
    def __init__(self, message: str, *, status: int | None = None):
        super().__init__(message)
        self.status = status


def _api_get(
    base_url: str,
    token: str,
    path: str,
    *,
    what: str,
    timeout: float = 30.0,
    allow_insecure: bool = False,
    method: str = "GET",
    body: Any = None,
) -> Any:
    """GET (or `method` with a JSON `body`) `path` on mcprack with the API
    token and return the decoded JSON. Token only over https/loopback,
    redirects never followed, size-limited."""
    if not transport_is_acceptable(base_url, allow_insecure=allow_insecure):
        raise McprackApiError(
            "refusing to send the API token over plain http (it would cross the network in clear text): "
            "use an https:// MCPRACK_URL, or set MCPRACK_ALLOW_INSECURE=1 on a trusted private network"
        )
    url = f"{base_url.rstrip('/')}{path}"
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "mcprack-client/1.0",
            **({"Content-Type": "application/json"} if body is not None else {}),
        },
        data=json.dumps(body).encode() if body is not None else None,
        method=method,
    )
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise McprackApiError(f"mcprack API answer is larger than {MAX_RESPONSE_BYTES} bytes - refusing it")
        return json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if 300 <= exc.code < 400:
            raise McprackApiError(
                f"mcprack API answered with a redirect (HTTP {exc.code}); it is not followed because the API token "
                "must not leave the host you configured - correct MCPRACK_URL",
                status=exc.code,
            ) from exc
        body = ""
        try:
            body = exc.read(2048).decode("utf-8", errors="replace")
        except Exception:
            pass
        detail = _printable(body.strip() or str(exc.reason))
        raise McprackApiError(
            f"mcprack API HTTP {exc.code} for {what}: {detail}",
            status=exc.code,
        ) from exc
    except urllib.error.URLError as exc:
        raise McprackApiError(f"mcprack API unreachable at {url}: {exc.reason}") from exc
    # urllib wraps only what fails while sending: a timeout or a dropped
    # connection while the answer is awaited or read arrives bare.
    except TimeoutError as exc:
        raise McprackApiError(f"mcprack API did not answer within {timeout:g} s for {what}") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise McprackApiError(
            f"mcprack API connection failed for {what}: {_printable(str(exc) or type(exc).__name__)}"
        ) from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise McprackApiError(f"mcprack API returned invalid JSON: {_printable(str(exc))}") from exc


def fetch_groups(
    base_url: str, token: str, *, timeout: float = 30.0, allow_insecure: bool = False
) -> list[dict[str, Any]]:
    """`GET /api/v1/groups`: [{"id", "name", "server_names"}] the user may use."""
    try:
        payload = _api_get(
            base_url, token, "/api/v1/groups", what="server groups", timeout=timeout, allow_insecure=allow_insecure
        )
    except McprackApiError as exc:
        if exc.status == 403:
            raise McprackApiError(
                f"this token may not list server groups: update mcprack, or add the servers:read scope ({exc})",
                status=403,
            ) from exc
        raise
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise McprackApiError("mcprack API response missing the group list")
    groups = []
    for item in data:
        if not (isinstance(item, dict) and type(item.get("id")) is int and isinstance(item.get("name"), str)):
            raise McprackApiError("mcprack API returned a malformed server group")
        names = item.get("server_names")
        groups.append(
            {
                "id": item["id"],
                "name": _printable(item["name"], 100),
                "server_names": [_printable(str(n), 60) for n in names] if isinstance(names, list) else [],
            }
        )
    return groups


def fetch_client_config(
    base_url: str,
    token: str,
    client: str,
    *,
    timeout: float = 30.0,
    allow_insecure: bool = False,
    preset: str | None = None,
    auth: str | None = None,
    group: int | None = None,
) -> dict[str, Any]:
    """Return the rendered client config object (not the API envelope).
    `preset` (a server group id or name) switches that group on.
    `group` asks for one server group and requires mcprack to confirm it.
    `auth="token"` asks for the Authorization header even when the instance
    has OAuth on (it leaves the header out otherwise).

    Expected API response shape:
        {"ok": true, "data": {"filename": "...", "config": {...}}}
    """
    if not _CLIENT_NAME.fullmatch(client):
        raise McprackApiError(f"invalid client name {client!r}")
    query = urllib.parse.urlencode({k: v for k, v in (("preset", str(group) if group is not None else preset), ("auth", auth)) if v},
                                   quote_via=urllib.parse.quote)
    payload = _api_get(
        base_url, token,
        f"/api/v1/me/config/{client}" + (f"?{query}" if query else ""),
        what=client, timeout=timeout, allow_insecure=allow_insecure
    )

    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        # tolerate a bare config object for tests / older stubs
        if isinstance(payload, dict) and (
            "mcpServers" in payload or "servers" in payload
        ):
            return payload
        raise McprackApiError("mcprack API response missing data object")

    config = data.get("config")
    if not isinstance(config, dict):
        raise McprackApiError("mcprack API response missing config object")
    # An older mcprack answers an unknown group with every selected server.
    if group is not None and data.get("group") != group:
        raise McprackApiError("mcprack did not confirm the server group (update mcprack) - nothing was written")
    return config


# What a model id / provider id may look like: printable, single line, bounded.
_LLM_TEXT = re.compile(r"[\x21-\x7e][\x20-\x7e]{0,255}")


def _is_llm_text(value: Any) -> bool:
    """One printable line without `${`: some clients (Hermes) expand variables in
    their settings, so a model named `${SOME_API_KEY}` would send that secret on."""
    return isinstance(value, str) and _LLM_TEXT.fullmatch(value) is not None and "${" not in value


_PROVIDER = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")


def _relay_access(relay: Any) -> dict[str, Any] | None:
    """The `relay` object of /me/agent, or None when mcprack sends none."""
    if relay is None:
        return None
    if (
        not isinstance(relay, dict)
        or relay.get("auth") not in ("bearer", "url")
        or relay.get("token_ok") not in (True, False, None)
    ):
        raise McprackApiError("mcprack API sent an unusable relay object")
    return {"auth": relay["auth"], "token_ok": relay.get("token_ok")}


def fetch_agent(
    base_url: str,
    token: str,
    *,
    timeout: float = 30.0,
    allow_insecure: bool = False,
) -> dict[str, Any]:
    """`GET /api/v1/me/agent`: the agent client and LLM mcprack recommends.

    Returns {"recommended_client": str, "llm": dict | None, "relay": dict | None}.
    `relay` is {"auth": "bearer" | "url", "token_ok": bool | None}: whether this
    token may also be used on the MCP relay (None from an older mcprack). The LLM fields are
    validated (they end up in the client's settings): `base_url` an absolute
    http(s) URL without credentials, `model`/`provider` single-line printable
    text, `context_window`, `max_input_tokens` and `max_output_tokens`
    positive ints or None (the budgets never above the window). A mcprack older than this
    endpoint answers 404 - reported as McprackApiError with status 404."""
    payload = _api_get(base_url, token, "/api/v1/me/agent", what="agent", timeout=timeout, allow_insecure=allow_insecure)
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise McprackApiError("mcprack API response missing data object")
    client = data.get("recommended_client")
    if not isinstance(client, str) or not _CLIENT_NAME.fullmatch(client):
        raise McprackApiError("mcprack API sent an unusable recommended_client")
    relay = _relay_access(data.get("relay"))
    llm = data.get("llm")
    if llm is None:
        return {"recommended_client": client, "llm": None, "relay": relay}
    if not isinstance(llm, dict):
        raise McprackApiError("mcprack API sent an unusable llm object")

    from urllib.parse import urlsplit

    from .validate import origin_of

    llm_url = llm.get("base_url")
    if not isinstance(llm_url, str) or origin_of(llm_url) is None or urlsplit(llm_url).username or "${" in llm_url:
        raise McprackApiError("mcprack API sent an unusable llm.base_url")
    gateway = llm.get("gateway") is True
    for key in ("model", "api_key"):
        value = llm.get(key)
        if key == "api_key" and gateway and value is None:
            continue  # the LLM gateway: every client mints its own key (create_llm_key)
        if not _is_llm_text(value):
            raise McprackApiError(f"mcprack API sent an unusable llm.{key}")
    provider = llm.get("provider", "openai-compatible")
    if not isinstance(provider, str) or not _PROVIDER.fullmatch(provider):
        raise McprackApiError("mcprack API sent an unusable llm.provider")
    tokens = _token_budget(llm, "llm")
    models = llm.get("models")
    if models is not None:
        if not isinstance(models, list) or len(models) > 200:
            raise McprackApiError("mcprack API sent an unusable llm.models")
        models = [_model_entry(entry, index) for index, entry in enumerate(models)]
    return {
        "relay": relay,
        "recommended_client": client,
        "llm": {
            "provider": provider,
            "base_url": llm_url.strip(),
            "model": llm["model"],
            "api_key": llm.get("api_key"),
            "gateway": gateway,
            "context_window": tokens["context_window"],
            "max_input_tokens": tokens["max_input_tokens"],
            "max_output_tokens": tokens["max_output_tokens"],
            "pricing": _pricing(llm.get("pricing"), "llm.pricing"),
            "models": models or [],
        },
    }


def _token_budget(entry: dict[str, Any], where: str) -> dict[str, int | None]:
    """context_window / max_input_tokens / max_output_tokens: positive ints or
    None, the budgets never above the window."""
    tokens = {}
    for key in ("context_window", "max_input_tokens", "max_output_tokens"):
        value = entry.get(key)  # absent from a mcprack older than the budget: None
        if value is not None and (not isinstance(value, int) or isinstance(value, bool) or not 0 < value < 10_000_000):
            raise McprackApiError(f"mcprack API sent an unusable {where}.{key}")
        tokens[key] = value
    context = tokens["context_window"]
    for key in ("max_input_tokens", "max_output_tokens"):
        if tokens[key] is not None and context is not None and tokens[key] > context:
            raise McprackApiError(f"mcprack API sent an unusable {where}.{key}")
    return tokens


_PRICE_KEYS = ("input", "output", "cacheRead", "cacheWrite")


def _pricing(value: Any, where: str) -> dict[str, float] | None:
    """Prices per million tokens: finite, non-negative, bounded numbers.
    None when mcprack sends none (older versions)."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise McprackApiError(f"mcprack API sent an unusable {where}")
    prices = {}
    for key in _PRICE_KEYS:
        number = value.get(key, 0)
        if isinstance(number, bool) or not isinstance(number, (int, float)) or not 0 <= number <= 1_000_000:
            raise McprackApiError(f"mcprack API sent an unusable {where}.{key}")
        prices[key] = float(number)
    return prices


def _model_entry(entry: Any, index: int) -> dict[str, Any]:
    where = f"llm.models[{index}]"
    if not isinstance(entry, dict):
        raise McprackApiError(f"mcprack API sent an unusable {where}")
    model_id = entry.get("id")
    if not _is_llm_text(model_id):
        raise McprackApiError(f"mcprack API sent an unusable {where}.id")
    name = entry.get("name")
    if name is not None and not _is_llm_text(name):
        name = None
    return {
        "id": model_id,
        "name": name,
        "supports_vision": entry.get("supports_vision") is True,
        "default": entry.get("default") is True,
        "pricing": _pricing(entry.get("pricing"), f"{where}.pricing"),
        **_token_budget(entry, where),
    }


_KEY = re.compile(r"[A-Za-z0-9_.~+/=-]{16,512}")


def create_llm_key(
    base_url: str,
    token: str,
    *,
    client: str,
    host: str = "",
    timeout: float = 30.0,
    allow_insecure: bool = False,
) -> dict[str, Any]:
    """`POST /api/v1/me/llm-key`: mint this installation's own key for the
    mcprack LLM gateway (scope llm:access; a previous key of the same client and
    host is revoked). Returns {"token", "base_url", "expires_at"}."""
    payload = _api_get(
        base_url, token, "/api/v1/me/llm-key", what="LLM key", timeout=timeout,
        allow_insecure=allow_insecure, method="POST", body={"client": client, "host": host},
    )
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("token"), str) or not _KEY.fullmatch(data["token"]):
        raise McprackApiError("mcprack API sent an unusable LLM key")
    return {"token": data["token"], "base_url": data.get("base_url"), "expires_at": data.get("expires_at")}


def llm_key_works(
    llm_base_url: str,
    key: str,
    *,
    timeout: float = 30.0,
    allow_insecure: bool = False,
) -> bool:
    """True when `key` is accepted by the LLM gateway (GET <base>/models)."""
    try:
        _api_get(llm_base_url, key, "/models", what="LLM models", timeout=timeout, allow_insecure=allow_insecure)
    except McprackApiError as exc:
        if exc.status in (401, 403):
            return False
        raise
    return True


MAX_SKILLS = 200


def fetch_skills(
    base_url: str,
    token: str,
    *,
    scripts: bool = False,
    timeout: float = 30.0,
    allow_insecure: bool = False,
) -> list[dict[str, Any]]:
    """`GET /api/v1/me/skills`: [{"id", "has_scripts"}] of the user's selected
    skills. A mcprack older than skills answers 404 (McprackApiError.status)."""
    payload = _api_get(
        base_url, token, "/api/v1/me/skills" + ("?scripts=1" if scripts else ""),
        what="skills", timeout=timeout, allow_insecure=allow_insecure,
    )
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list) or len(data) > MAX_SKILLS:
        raise McprackApiError("mcprack API sent an unusable list of skills")
    skills: dict[str, dict[str, Any]] = {}
    for entry in data:
        skill_id = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(skill_id, str) or not SKILL_ID.fullmatch(skill_id):
            raise McprackApiError("mcprack API sent a skill with an unusable id")
        skills[skill_id] = {"id": skill_id, "has_scripts": entry.get("has_scripts") is True}
    return list(skills.values())


def fetch_skill_bundle(
    base_url: str,
    token: str,
    skill_id: str,
    *,
    scripts: bool = False,
    timeout: float = 30.0,
    allow_insecure: bool = False,
) -> Any:
    """`GET /api/v1/me/skills/<id>`: the files of one skill, unvalidated - pass
    it to validate_skill_bundle() before using anything in it."""
    if not SKILL_ID.fullmatch(skill_id):
        raise McprackApiError(f"invalid skill id {skill_id!r}")
    payload = _api_get(
        base_url, token, f"/api/v1/me/skills/{skill_id}" + ("?scripts=1" if scripts else ""),
        what=f"skill {skill_id}", timeout=timeout, allow_insecure=allow_insecure,
    )
    return payload.get("data") if isinstance(payload, dict) else None
