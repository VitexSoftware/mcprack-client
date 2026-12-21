from mcprack_client.merge import merge_mcp_config


def merge(old, new, managed=("a",)):
    return merge_mcp_config({"mcpServers": {"a": old}}, {"mcpServers": {"a": new}},
                            servers_key="mcpServers", previously_managed=list(managed)).config["mcpServers"]["a"]


OLD = {"url": "https://m/proxy/mcp/1", "headers": {"Authorization": "x"}, "auth": {"type": "oauth"}}


def test_kept_when_server_sends_none():
    assert merge(OLD, {"url": OLD["url"]}) == OLD


def test_dropped_when_address_changes():
    assert merge(OLD, {"url": "https://m/proxy/mcp/2"}) == {"url": "https://m/proxy/mcp/2"}


def test_server_headers_win():
    new = {"url": OLD["url"], "headers": {"Authorization": "y"}}
    assert merge(OLD, new) == new


def test_users_own_entry_lends_nothing():
    assert merge(OLD, {"url": OLD["url"]}, managed=()) == {"url": OLD["url"]}
