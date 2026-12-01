#!/usr/bin/env python3
"""Read (and optionally write) the HaOS Lovelace dashboard configuration.

The REST API has no Lovelace endpoints; this talks the same WebSocket API the
frontend uses. Stdlib only, since the Hermes venv has no ``websockets``.

Usage:
    ha_lovelace.py list                     # dashboards + their mode
    ha_lovelace.py get [url_path]           # dump a dashboard config as JSON
    ha_lovelace.py save <url_path> <file>   # write a config back (JSON file)
    ha_lovelace.py resources                # lovelace resources
"""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import sys
from pathlib import Path

HOST = os.environ.get("HA_HOST", "192.168.87.196")
PORT = int(os.environ.get("HA_PORT", "8123"))
TOKEN_PATH = Path(os.environ.get("HA_TOKEN", Path.home() / ".hermes/secrets/homeassistant.token"))


class WS:
    """Just enough RFC 6455 for Home Assistant's WebSocket API."""

    def __init__(self, host: str, port: int, token: str) -> None:
        self.sock = socket.create_connection((host, port), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        handshake = (
            f"GET /api/websocket HTTP/1.1\r\nHost: {host}:{port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(handshake.encode())
        response = b""
        while b"\r\n\r\n" not in response:
            response += self.sock.recv(4096)
        if b"101" not in response.split(b"\r\n")[0]:
            raise SystemExit(f"WebSocket handshake failed: {response[:120]!r}")
        self._id = 0
        self.auth_ok = self._authenticate(token)

    # -- framing ------------------------------------------------------
    def _recv_exact(self, n: int) -> bytes:
        data = b""
        while len(data) < n:
            chunk = self.sock.recv(n - len(data))
            if not chunk:
                raise SystemExit("WebSocket closed")
            data += chunk
        return data

    def recv(self) -> dict:
        """Read one text frame (fragmentation is not used by HA for these)."""
        while True:
            header = self._recv_exact(2)
            fin = header[0] & 0x80
            opcode = header[0] & 0x0F
            masked = header[1] & 0x80
            length = header[1] & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else None
            payload = self._recv_exact(length)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise SystemExit("WebSocket closed by server")
            if opcode in (0x1, 0x0):
                try:
                    return json.loads(payload.decode())
                except json.JSONDecodeError:
                    continue
            if opcode == 0x9:  # ping
                self._send_frame(payload, opcode=0xA)
            if fin == 0:
                continue

    def _send_frame(self, payload: bytes, opcode: int = 0x1) -> None:
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        length = len(payload)
        frame = bytearray([0x80 | opcode])
        if length < 126:
            frame.append(0x80 | length)
        elif length < 65536:
            frame.append(0x80 | 126)
            frame += struct.pack(">H", length)
        else:
            frame.append(0x80 | 127)
            frame += struct.pack(">Q", length)
        frame += mask + masked
        self.sock.sendall(bytes(frame))

    def send(self, payload: dict) -> None:
        self._send_frame(json.dumps(payload).encode())

    def _authenticate(self, token: str) -> bool:
        hello = self.recv()
        if hello.get("type") != "auth_required":
            raise SystemExit(f"unexpected first message: {hello.get('type')}")
        self.send({"type": "auth", "access_token": token})
        return self.recv().get("type") == "auth_ok"

    def call(self, **payload) -> dict:
        self._id += 1
        payload["id"] = self._id
        self.send(payload)
        while True:
            message = self.recv()
            if message.get("id") == self._id and message.get("type") == "result":
                return message


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    command = sys.argv[1]
    token = TOKEN_PATH.read_text().strip()
    ws = WS(HOST, PORT, token)
    if not ws.auth_ok:
        print("authentication failed")
        return 1

    if command == "list":
        result = ws.call(type="lovelace/dashboards/list")
        print(json.dumps(result.get("result"), indent=2))

    elif command == "get":
        url_path = sys.argv[2] if len(sys.argv) > 2 else None
        result = ws.call(type="lovelace/config", url_path=url_path)
        if not result.get("success"):
            print(json.dumps(result), file=sys.stderr)
            return 1
        print(json.dumps(result["result"], indent=2))

    elif command == "save":
        url_path = sys.argv[2]
        config = json.loads(Path(sys.argv[3]).read_text())
        result = ws.call(type="lovelace/config/save", url_path=url_path, config=config)
        print("saved" if result.get("success") else json.dumps(result))
        if not result.get("success"):
            return 1

    elif command == "resources":
        result = ws.call(type="lovelace/resources")
        print(json.dumps(result.get("result"), indent=2))

    else:
        print(f"unknown command {command}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
