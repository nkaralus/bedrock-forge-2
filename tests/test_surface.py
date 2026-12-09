import asyncio

from bedrock_forge_2.server import mcp


def tools():
    return asyncio.run(mcp.list_tools())


def test_at_most_ten_tools_each_with_when_and_do_not_use():
    ts = tools()
    assert 1 <= len(ts) <= 10
    for t in ts:
        assert "WHEN TO USE" in t.description and "DO NOT USE" in t.description, t.name


def test_every_parameter_is_described():
    for t in tools():
        for name, prop in t.input_schema.get("properties", {}).items():
            assert prop.get("description"), f"{t.name}.{name} has no description"
