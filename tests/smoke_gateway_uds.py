"""Exercise the real gateway over a Unix socket, with a synthetic device and no API key."""

import asyncio
import json
import os
import secrets
import socket
import sys
import tempfile
from pathlib import Path

import httpx
from websockets.asyncio.client import unix_connect


async def smoke() -> None:
    if socket.if_nameindex() != [(1, "lo")] or os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError("Run only inside the isolated test network, with no OpenAI key")
    with tempfile.TemporaryDirectory() as work:
        uds = str(Path(work) / "gateway.sock")
        token = secrets.token_hex(24)
        env = dict(os.environ, DEVICE_TOKEN=token, UI_TOKEN=secrets.token_hex(24),
                   OPENAI_API_KEY="", DATABASE_PATH=str(Path(work) / "test.db"),
                   FFVA_MIC_CAPTURE_ENABLED="false")
        server = await asyncio.create_subprocess_exec(
            sys.executable, "-S", "-m", "uvicorn", "gateway.app:app",
            "--uds", uds, "--ws", "websockets-sansio", "--no-access-log", env=env,
        )
        try:
            async with asyncio.timeout(10):
                async with httpx.AsyncClient(
                    transport=httpx.AsyncHTTPTransport(uds=uds), base_url="http://localhost",
                ) as client:
                    while True:
                        if server.returncode is not None:
                            raise RuntimeError(f"Gateway exited: {server.returncode}")
                        try:
                            health = await client.get("/health")
                        except httpx.ConnectError:
                            await asyncio.sleep(0.05)
                            continue
                        health.raise_for_status()
                        assert health.json()["status"] == "ok"
                        break
                    assert (await client.get("/api/projects")).status_code == 401
                async with unix_connect(uds, uri="ws://localhost/ws/device") as connection:
                    await connection.send(json.dumps({
                        "type": "auth", "v": 1, "token": token, "device_id": "sandbox-smoke",
                    }))
                    auth = json.loads(await connection.recv())
                    assert auth["type"] == "auth.ok"
                    assert auth["audio"] == {
                        "format": "pcm_s16le", "sample_rate": 24_000, "channels": 1, "frame_ms": 20,
                    }
                    await connection.send(json.dumps({"type": "heartbeat", "v": 1, "monotonic_ms": 1}))
                    heartbeat = json.loads(await connection.recv())
                    assert heartbeat == {
                        "type": "heartbeat.ack", "v": 1, "monotonic_ms": 1, "device_id": "sandbox-smoke",
                    }
        finally:
            if server.returncode is None:
                server.terminate()
                try:
                    await asyncio.wait_for(server.wait(), 5)
                except TimeoutError:
                    server.kill()
                    await server.wait()
        print("PASS: /health; UI requires authentication; device auth, PCM contract and heartbeat; no OpenAI key")


if __name__ == "__main__":
    asyncio.run(smoke())
