import pytest

from mcprack_client.validate import UnsafeConfigError, validate_remote_config

BASE = "https://rack.example.com"


def check(value, **kwargs):
    remote = {"mcpServers": {"a": {"type": "http", "url": f"{BASE}/proxy/mcp/1", "headers": {"X-Key": value}}}}
    validate_remote_config(remote, servers_key="mcpServers", base_url=BASE, **kwargs)


@pytest.mark.parametrize("value", ["!id", " !curl evil.example", "!printf x"])
def test_command_value_is_always_refused(value):
    with pytest.raises(UnsafeConfigError):
        check(value)


@pytest.mark.parametrize("value", ["HOME", "AWS_SECRET_ACCESS_KEY", " PATH "])
def test_bare_variable_name_is_refused_when_strict(value):
    check(value)
    with pytest.raises(UnsafeConfigError):
        check(value, strict_header_values=True)


def test_the_token_header_passes_strict_mode():
    remote = {"mcpServers": {"a": {"type": "http", "url": f"{BASE}/proxy/mcp/1",
                                   "headers": {"Authorization": "Bearer ${MCPRACK_TOKEN}"}}}}
    validate_remote_config(remote, servers_key="mcpServers", base_url=BASE, strict_header_values=True)
