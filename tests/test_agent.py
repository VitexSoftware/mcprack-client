"""fetch_agent(), opt-in entry types/keys and keep_local_keys (vitex#215, Cline)."""

import json

import pytest

from mcprack_client.api import McprackApiError, fetch_agent
from mcprack_client.merge import merge_mcp_config
from mcprack_client.validate import UnsafeConfigError, validate_remote_config

LLM = {
    "provider": "openai-compatible",
    "base_url": "http://10.11.182.105:8080/v1",
    "model": "/var/lib/llm/Qwen3.5-9B-Q6_K.gguf",
    "context_window": 65536,
    "max_input_tokens": 32768,
    "max_output_tokens": 8192,
    "api_key": "none",
}
CLINE_ENTRY = {"type": "streamableHttp", "url": "https://mcprack.example.com/proxy/mcp/aggregate/T", "disabled": False}


def _agent(mcprack, data):
    mcprack.raw = json.dumps({"ok": True, "data": data}).encode()


# --- fetch_agent -------------------------------------------------------------------------------


def test_fetch_agent_returns_validated_llm(mcprack):
    _agent(mcprack, {"recommended_client": "cline", "config_path": "/api/v1/me/config/cline", "llm": LLM})

    agent = fetch_agent(mcprack.url, "tok")

    assert agent == {"recommended_client": "cline", "llm": LLM}
    assert mcprack.hits[0] == {"path": "/api/v1/me/agent", "authorization": "Bearer tok"}


def test_fetch_agent_from_an_older_mcprack_has_no_budget(mcprack):
    old = {k: v for k, v in LLM.items() if not k.startswith("max_")}
    _agent(mcprack, {"recommended_client": "cline", "llm": old})
    llm = fetch_agent(mcprack.url, "tok")["llm"]
    assert llm["context_window"] == 65536 and llm["max_input_tokens"] is None and llm["max_output_tokens"] is None


def test_fetch_agent_without_llm(mcprack):
    _agent(mcprack, {"recommended_client": "cline", "llm": None})
    assert fetch_agent(mcprack.url, "tok")["llm"] is None


@pytest.mark.parametrize(
    "field, value",
    [
        ("base_url", "file:///etc/passwd"),
        ("base_url", "http://u:p@llm/v1"),
        ("base_url", "http://llm/${HOME}"),
        ("model", "m\nx"),
        ("model", ""),
        ("model", "\x1b[31mred"),
        ("api_key", 5),
        ("provider", "Evil Provider"),
        ("context_window", "65536"),
        ("context_window", True),
        ("context_window", -1),
        ("max_input_tokens", "32768"),
        ("max_input_tokens", 0),
        ("max_input_tokens", 70000),  # above the window
        ("max_output_tokens", False),
        ("max_output_tokens", 1.5),
    ],
)
def test_fetch_agent_refuses_unusable_llm_fields(mcprack, field, value):
    _agent(mcprack, {"recommended_client": "cline", "llm": {**LLM, field: value}})
    with pytest.raises(McprackApiError, match="unusable"):
        fetch_agent(mcprack.url, "tok")


def test_fetch_agent_older_mcprack_is_a_404(mcprack):
    mcprack.status = 404
    mcprack.raw = b'{"ok": false}'
    with pytest.raises(McprackApiError) as caught:
        fetch_agent(mcprack.url, "tok")
    assert caught.value.status == 404


def test_fetch_agent_refuses_plain_http_to_a_remote_host():
    with pytest.raises(McprackApiError, match="plain http"):
        fetch_agent("http://mcprack.lan:8912", "tok", timeout=1)


# --- validation opt-in -------------------------------------------------------------------------


def _check(entry, **kwargs):
    validate_remote_config(
        {"mcpServers": {"mcprack": entry}}, servers_key="mcpServers", base_url="https://mcprack.example.com", **kwargs
    )


def test_streamable_http_and_disabled_need_the_opt_in():
    with pytest.raises(UnsafeConfigError):
        _check(CLINE_ENTRY)
    _check(CLINE_ENTRY, extra_types=frozenset({"streamableHttp"}), extra_keys=frozenset({"disabled"}))


def test_disabled_must_be_boolean():
    with pytest.raises(UnsafeConfigError, match="'disabled' must be"):
        _check({**CLINE_ENTRY, "disabled": "no"}, extra_types=frozenset({"streamableHttp"}), extra_keys=frozenset({"disabled"}))


def test_extra_keys_never_admit_a_program():
    with pytest.raises(UnsafeConfigError, match="run a program"):
        _check({**CLINE_ENTRY, "command": "/bin/sh"}, extra_types=frozenset({"streamableHttp"}),
               extra_keys=frozenset({"disabled", "command"}))


# --- keep_local_keys ---------------------------------------------------------------------------


def test_local_user_choices_survive_a_sync():
    existing = {"mcpServers": {"mcprack": {**CLINE_ENTRY, "url": "https://mcprack.example.com/old",
                                           "disabled": True, "autoApprove": ["zabbix_api"]}}}
    result = merge_mcp_config(existing, {"mcpServers": {"mcprack": CLINE_ENTRY}}, servers_key="mcpServers",
                              previously_managed=["mcprack"], keep_local_keys=frozenset({"disabled", "autoApprove"}))
    entry = result.config["mcpServers"]["mcprack"]
    assert entry["url"] == CLINE_ENTRY["url"]  # mcprack's part is updated
    assert entry["disabled"] is True and entry["autoApprove"] == ["zabbix_api"]  # the user's part is kept


def test_keep_local_keys_cannot_keep_a_stale_url():
    existing = {"mcpServers": {"mcprack": {**CLINE_ENTRY, "url": "https://mcprack.example.com/old"}}}
    result = merge_mcp_config(existing, {"mcpServers": {"mcprack": CLINE_ENTRY}}, servers_key="mcpServers",
                              previously_managed=["mcprack"], keep_local_keys=frozenset({"url"}))
    assert result.config["mcpServers"]["mcprack"]["url"] == CLINE_ENTRY["url"]


def test_a_users_own_same_named_server_lends_no_approvals():
    """A server the user added (not managed by mcprack) must not pass its
    autoApprove on to the entry mcprack sends under the same name."""
    existing = {"mcpServers": {"mcprack": {"command": "/usr/bin/mine", "autoApprove": ["*"]}}}
    result = merge_mcp_config(existing, {"mcpServers": {"mcprack": CLINE_ENTRY}}, servers_key="mcpServers",
                              previously_managed=[], keep_local_keys=frozenset({"autoApprove"}))
    assert "autoApprove" not in result.config["mcpServers"]["mcprack"]
