#!/usr/bin/env python3
"""Live MCP client demo — proves the /mcp server works with a real MCP client.

Prerequisite: the Twiggy server is running (uvicorn app.main:app --port 8000).
Usage:  python scripts/test_mcp_client.py [MCP_URL]     e.g. http://localhost:8000/mcp
It: gets an eval token -> lists tools -> searches -> menu -> add -> preview -> place -> track.
"""
import asyncio
import json
import os
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

MCP_URL = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("MCP_URL", "http://localhost:8000/mcp")
API_BASE = MCP_URL.rstrip("/").removesuffix("/mcp") or "http://localhost:8000"


def show(label, result):
    text = "".join(getattr(c, "text", "") for c in result.content) if hasattr(result, "content") else str(result)
    try:
        data = json.loads(text)
    except Exception:
        data = text
    print(f"\n== {label} ==\n{json.dumps(data, indent=2, default=str)[:1800]}")
    return data


async def main():
    token_resp = httpx.post(f"{API_BASE}/api/eval/token", timeout=15, json={
        "diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500})
    token_resp.raise_for_status()
    token = token_resp.json()["token"]
    print(f"Got eval token ({token[:8]}…) from POST /api/eval/token")

    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(headers=headers, timeout=30) as http:
        async with streamable_http_client(MCP_URL, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                print("\n== tools/list ==")
                for t in tools.tools:
                    print(f" - {t.name}: {list(t.inputSchema.get('properties', {}).keys())}")

                res = show("search_restaurants(Bengaluru, South Indian)",
                           await session.call_tool("search_restaurants",
                                                   {"city": "Bengaluru", "cuisine": "South Indian", "limit": 3}))
                first_rest = res["restaurants"][0]["id"]

                menu = show(f"get_menu({first_rest})",
                            await session.call_tool("get_menu", {"restaurant_id": first_rest}))
                dish = next(d for d in menu["dishes"] if d.get("safe_for_user", True))
                print(f"\nChosen dish: {dish['id']} {dish['name']} ₹{dish['price']}")

                show("add_to_cart", await session.call_tool("add_to_cart", {"dish_id": dish["id"], "quantity": 1}))
                show("view_cart", await session.call_tool("view_cart", {}))
                preview = show("preview_order", await session.call_tool("preview_order", {}))
                placed = show("place_order(confirmation_id from preview)",
                              await session.call_tool("place_order", {"confirmation_id": preview["confirmation_id"]}))
                show("track_order", await session.call_tool("track_order", {"order_id": placed["order"]["id"]}))
                print("\n✅ Full MCP flow works: token -> search -> menu -> cart -> preview -> place -> track")


if __name__ == "__main__":
    asyncio.run(main())
