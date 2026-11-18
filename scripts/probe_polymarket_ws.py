"""Probe the Polymarket websockets (market channel and sports channel) and write evidence.

Task market-recorder 2.1. Public data, no key. Writes ``docs/polymarket_ws_probe.json`` and a few real messages to
``tests/fixtures/market_ws/``. The ``websockets`` package is not a project dependency yet (task 3.2), so run:

    uv run --with websockets python scripts/probe_polymarket_ws.py --seconds 60
"""

import argparse
import asyncio
import json
import time
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
import websockets

ROOT = Path(__file__).resolve().parents[1]
MARKET_WS = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
SPORTS_WS = "wss://sports-api.polymarket.com/ws"
GAMMA = "https://gamma-api.polymarket.com/markets"
BOOK = "https://clob.polymarket.com/book"


def busy_tokens(count: int) -> list[str]:
    """Token ids of the most traded open markets (the busiest case) from the public Gamma API."""
    rows = httpx.get(
        GAMMA,
        params={
            "active": "true",
            "closed": "false",
            "limit": 50,
            "order": "volume24hr",
            "ascending": "false",
        },
        timeout=30,
    ).json()
    tokens: list[str] = []
    for row in rows:
        ids = row.get("clobTokenIds")
        ids = json.loads(ids) if isinstance(ids, str) else ids
        tokens += list(ids or [])
    return tokens[:count]


def thin_token() -> str:
    """A token of a low-volume open market (the quiet case)."""
    rows = httpx.get(
        GAMMA,
        params={
            "active": "true",
            "closed": "false",
            "limit": 50,
            "order": "volume24hr",
            "ascending": "true",
        },
        timeout=30,
    ).json()
    for row in rows:
        ids = row.get("clobTokenIds")
        ids = json.loads(ids) if isinstance(ids, str) else ids
        if ids:
            return str(ids[0])
    raise RuntimeError("no open market with token ids")


async def capture(
    url: str, subscribe: dict[str, Any] | None, seconds: float
) -> list[tuple[float, str]]:
    """Receive for ``seconds`` seconds; keep (monotonic receive time, raw text). Sends ``PING`` after 10 s silence."""
    got: list[tuple[float, str]] = []
    start = time.monotonic()
    async with websockets.connect(url, ping_interval=None, max_size=None) as ws:
        if subscribe is not None:
            await ws.send(json.dumps(subscribe))
        while time.monotonic() - start < seconds:
            try:
                message = await asyncio.wait_for(ws.recv(), 10)
            except TimeoutError:
                await ws.send("PING")
                continue
            got.append(
                (time.monotonic() - start, message if isinstance(message, str) else message.hex())
            )
    return got


def split(messages: list[tuple[float, str]]) -> tuple[Counter[str], dict[str, Any], list[str]]:
    """Count message kinds; keep one example of each and the non-JSON texts (for example ``PONG``)."""
    kinds: Counter[str] = Counter()
    examples: dict[str, Any] = {}
    plain: list[str] = []
    for _, text in messages:
        try:
            decoded = json.loads(text)
        except ValueError:
            plain.append(text)
            continue
        for item in decoded if isinstance(decoded, list) else [decoded]:
            kind = item.get("event_type", "?") if isinstance(item, dict) else "other"
            kinds[kind] += 1
            examples.setdefault(kind, item)
    return kinds, examples, plain


async def main() -> None:
    """Run the probe and write the evidence files."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=60.0)
    args = parser.parse_args()

    busy = busy_tokens(6)
    market = await capture(MARKET_WS, {"assets_ids": busy, "type": "market"}, args.seconds)
    kinds, examples, plain = split(market)
    thin = thin_token()
    quiet = await capture(MARKET_WS, {"assets_ids": [thin], "type": "market"}, 25)
    quiet_kinds, _, quiet_plain = split(quiet)
    sports = await capture(SPORTS_WS, None, 45)
    sports_rows = [json.loads(text) for _, text in sports if text.startswith("{")]
    book = httpx.get(BOOK, params={"token_id": busy[0]}, timeout=30)
    book_json = book.json()
    stamps = [
        int(m["timestamp"])
        for m in (json.loads(t) for _, t in market if t.startswith("{"))
        if "timestamp" in m
    ]

    seconds = market[-1][0] - market[0][0] if len(market) > 1 else 0.0
    report = {
        "probed_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "market_channel": {
            "url": MARKET_WS,
            "subscribe_message": {"assets_ids": ["<token id>", "..."], "type": "market"},
            "tokens_subscribed": len(busy),
            "seconds": round(seconds, 1),
            "messages": len(market),
            "messages_per_second": round(len(market) / seconds, 1) if seconds else None,
            "bytes": sum(len(t) for _, t in market),
            "event_types": dict(kinds),
            "example_keys": {k: sorted(v) for k, v in examples.items() if isinstance(v, dict)},
            "frame_is_json_list": any(t.startswith("[") for _, t in market),
            "non_json_texts": sorted(set(plain)),
            "provider_timestamp_unit_digits": sorted({len(str(s)) for s in stamps}),
            "quiet_market": {
                "seconds": 25,
                "messages": len(quiet),
                "event_types": dict(quiet_kinds),
                "non_json_texts": sorted(set(quiet_plain)),
            },
        },
        "sports_channel": {
            "url": SPORTS_WS,
            "subscribe_message": None,
            "seconds": 45,
            "messages": len(sports),
            "keys": sorted({k for row in sports_rows for k in row}),
            "leagues": sorted({str(row.get("leagueAbbreviation")) for row in sports_rows}),
            "has_provider_timestamp": any("timestamp" in row for row in sports_rows),
        },
        "rest_book_snapshot": {
            "url": BOOK + "?token_id=<token id>",
            "status": book.status_code,
            "keys": sorted(book_json) if isinstance(book_json, dict) else None,
        },
    }
    (ROOT / "docs" / "polymarket_ws_probe.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )

    fixtures = ROOT / "tests" / "fixtures" / "market_ws"
    fixtures.mkdir(parents=True, exist_ok=True)
    picked: list[str] = []
    seen: Counter[str] = Counter()
    for _, text in market:
        try:
            decoded = json.loads(text)
        except ValueError:
            continue
        first = decoded[0] if isinstance(decoded, list) else decoded
        kind = first.get("event_type", "?") if isinstance(first, dict) else "other"
        if seen[kind] < 2:
            seen[kind] += 1
            picked.append(text)
    (fixtures / "polymarket_market.jsonl").write_text("\n".join(picked) + "\n", encoding="utf-8")
    (fixtures / "polymarket_sports.jsonl").write_text(
        "\n".join(text for _, text in sports[:6]) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, indent=2)[:3000])


if __name__ == "__main__":
    asyncio.run(main())
