#!/usr/bin/env python3
"""Example: run several reads together with unifi_read.

unifi_read runs one read with `tool` and `arguments`, or up to 25 reads at once
with `calls`. The reads run together and the results come back in the order you
sent them. There are no job ids to poll.

unifi_change and unifi_disrupt run one change or one disruptive action at a
time. This example only reads.

The file keeps its old name so existing links to it still work.

Usage:
    python examples/python/use_async_jobs.py
"""

import asyncio
import json
import os
from typing import Any, Dict, List

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def parse(result: Any) -> Dict[str, Any]:
    """Return the JSON a tool call sent back."""
    content = result.content[0].text if hasattr(result, "content") else result
    if isinstance(content, str):
        content = json.loads(content)
    return content


async def read_one(session: ClientSession, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Run one read with unifi_read."""
    result = await session.call_tool("unifi_read", arguments={"tool": tool_name, "arguments": arguments})
    return parse(result)


async def read_many(session: ClientSession, calls: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Run several reads together with unifi_read. Results come back in the order of `calls`."""
    result = await session.call_tool("unifi_read", arguments={"calls": calls})
    content = parse(result)
    if not content.get("success"):
        raise RuntimeError(content.get("error", "unifi_read failed"))
    return content["data"]["results"]


async def main():
    """Run one read, then several together."""
    print("=" * 70)
    print("UniFi Network MCP - Several Reads With unifi_read")
    print("=" * 70)
    print()

    server_params = StdioServerParameters(
        command="unifi-network-mcp",
        args=[],
        # The MCP client passes only a few variables (HOME, PATH, ...) by default;
        # pass the environment so the server sees UNIFI_* and CONFIG_PATH.
        env=dict(os.environ),
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            # Example 1: one read
            print("Example 1: One read with unifi_read")
            print("-" * 70)

            try:
                result = await read_one(session, "unifi_list_clients", {"limit": 5})
                print(f"  Preview: {str(result)[:100]}...")
            except Exception as e:
                print(f"Error: {e}")

            print()

            # Example 2: several reads together
            print("Example 2: Several reads together with calls")
            print("-" * 70)

            try:
                calls = [
                    {"tool": "unifi_list_clients", "arguments": {"limit": 3}},
                    {"tool": "unifi_list_devices", "arguments": {}},
                    {"tool": "unifi_get_system_info", "arguments": {}},
                ]
                print(f"Running {len(calls)} reads together...")
                for item in await read_many(session, calls):
                    outcome = item["result"]
                    if outcome.get("success") is False or "error" in outcome:
                        print(f"  {item['tool']}: ERROR - {outcome.get('error')}")
                    else:
                        print(f"  {item['tool']}: {str(outcome)[:60]}...")
            except Exception as e:
                print(f"Error: {e}")

            print()

            # Example 3: a tool sent to the wrong dispatcher
            print("Example 3: A tool of another kind is refused")
            print("-" * 70)
            print("""
unifi_read runs reads only. Send it a tool that changes something and nothing is
sent to the console. The result says which tool to use instead:

  {"success": false, "refused": "wrong_tool", "run_with": "unifi_change", ...}

unifi_tool_index gives each tool a run_with field, so you can check first.
            """)

            print("=" * 70)
            print("Examples complete!")
            print("=" * 70)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n\nInterrupted by user")
    except Exception as e:
        print(f"\n Fatal error: {e}")
        import traceback

        traceback.print_exc()
        exit(1)
