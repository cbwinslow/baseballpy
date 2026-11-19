"""Probe the Kalshi websocket (read-only) and write evidence (task market-recorder 2.2).

Runs on the owner's machine with the owner's key. The key id and private key come from the environment (see
``KalshiAuthConfig``; ``BASEBALLPY_ENV_FILE`` may name a dotenv file). **No key value, signature or header is printed or
saved**: only message shapes, counts and the server's own answers are written to ``docs/kalshi_ws_probe.json`` and a few
sanitized market messages to ``tests/fixtures/market_ws/``. The script only subscribes (read-only commands).

    uv run python scripts/probe_kalshi_ws.py --seconds 40
"""

import argparse
import asyncio
import json
import time
from collections import Counter
from pathlib import Path
from typing import Any

import httpx

from baseballpy.core.ws import ConnectionClosed, WebSocketException, message_bytes, open_socket
from baseballpy.sources.kalshi.signing import KalshiSigner

ROOT = Path(__file__).resolve().parents[1]
WS_URL = "wss://api.elections.kalshi.com/trade-api/ws/v2"
REST = "https://api.elections.kalshi.com/trade-api/v2"


def busy_tickers(count: int) -> list[str]:
    """Open market tickers with the most 24 h volume among the first open markets (public REST, unsigned)."""
    rows = (
        httpx.get(
            f"{REST}/markets",
            params={"status": "open", "limit": 1000, "mve_filter": "exclude"},
            timeout=60,
        )
        .json()
        .get("markets", [])
    )
    rows = [m for m in rows if not m.get("mve_collection_ticker")]  # multivariate combos are quiet
    rows.sort(key=lambda m: float(m.get("volume_24h_fp") or m.get("volume_24h") or 0), reverse=True)
    return [m["ticker"] for m in rows[:count]]


async def exchange(
    commands: list[dict[str, Any]], seconds: float, signer: KalshiSigner
) -> tuple[list[tuple[float, bytes]], str | None]:
    """Connect (signed), send the read-only commands, collect frames for ``seconds``; return (frames, close note)."""
    got: list[tuple[float, bytes]] = []
    note: str | None = None
    start = time.monotonic()
    try:
        async with open_socket(WS_URL, headers=signer.headers("GET", "/trade-api/ws/v2")) as socket:
            for command in commands:
                await socket.send(json.dumps(command))
            while time.monotonic() - start < seconds:
                try:
                    message = await asyncio.wait_for(socket.recv(), 5)
                except TimeoutError:
                    continue
                got.append((time.monotonic() - start, message_bytes(message)))
    except (ConnectionClosed, WebSocketException, OSError) as exc:
        note = type(exc).__name__
    return got, note


def summarize(frames: list[tuple[float, bytes]]) -> dict[str, Any]:
    """Message types, key sets and one example of each type (no secrets can be in server frames)."""
    kinds: Counter[str] = Counter()
    keys: dict[str, set[str]] = {}
    examples: dict[str, Any] = {}
    for _, raw in frames:
        try:
            decoded = json.loads(raw)
        except ValueError:
            kinds["non_json"] += 1
            continue
        kind = str(decoded.get("type", "?")) if isinstance(decoded, dict) else "other"
        kinds[kind] += 1
        if isinstance(decoded, dict):
            keys.setdefault(kind, set()).update(decoded)
            msg = decoded.get("msg")
            if isinstance(msg, dict):
                keys.setdefault(kind + ".msg", set()).update(msg)
            examples.setdefault(kind, decoded)
    return {
        "frames": len(frames),
        "types": dict(kinds),
        "keys": {k: sorted(v) for k, v in keys.items()},
        "has_seq": any("seq" in v for v in keys.values()),
        "has_sid": any("sid" in v for v in keys.values()),
        "_examples": examples,
    }


async def main() -> None:
    """Run the probe: one socket per channel group so a refused channel does not hide the others."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=40.0)
    args = parser.parse_args()
    signer = KalshiSigner.from_config()
    if signer is None:
        raise SystemExit(
            "no Kalshi key configured (key id and private key file in the environment)"
        )
    tickers = busy_tickers(5)
    probes = {
        "ticker": [
            {
                "id": 1,
                "cmd": "subscribe",
                "params": {"channels": ["ticker"], "market_tickers": tickers},
            }
        ],
        "trade": [
            {
                "id": 1,
                "cmd": "subscribe",
                "params": {"channels": ["trade"], "market_tickers": tickers},
            }
        ],
        "orderbook_delta": [
            {
                "id": 1,
                "cmd": "subscribe",
                "params": {"channels": ["orderbook_delta"], "market_tickers": tickers[:2]},
            }
        ],
        "list_subscriptions": [
            {
                "id": 1,
                "cmd": "subscribe",
                "params": {"channels": ["ticker"], "market_tickers": tickers[:1]},
            },
            {"id": 2, "cmd": "list_subscriptions"},
        ],
    }
    report: dict[str, Any] = {
        "probed_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "url": WS_URL,
        "tickers_subscribed": len(tickers),
        "channels": {},
    }
    fixtures: list[str] = []
    for name, commands in probes.items():
        frames, note = await exchange(
            commands, args.seconds if name != "list_subscriptions" else 8.0, signer
        )
        info = summarize(frames)
        examples = info.pop("_examples")
        info["commands_sent"] = [
            {k: v for k, v in c.items() if k != "params"}
            | {"params_keys": sorted(c.get("params", {}))}
            for c in commands
        ]
        info["close_note"] = note
        report["channels"][name] = info
        for kind, example in examples.items():
            if kind not in ("ok", "subscribed") or name == "list_subscriptions":
                fixtures.append(json.dumps({"probe": name, "type": kind, "frame": example}))
    (ROOT / "docs" / "kalshi_ws_probe.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    fixture_dir = ROOT / "tests" / "fixtures" / "market_ws"
    fixture_dir.mkdir(parents=True, exist_ok=True)
    (fixture_dir / "kalshi_examples.jsonl").write_text("\n".join(fixtures) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                k: {
                    kk: vv
                    for kk, vv in v.items()
                    if kk in ("frames", "types", "has_seq", "close_note")
                }
                for k, v in report["channels"].items()
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
