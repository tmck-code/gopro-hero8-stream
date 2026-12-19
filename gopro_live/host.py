'Host machine seam: local IP address and RTMP listener peers.'

from __future__ import annotations

import http.client
import json
import socket
import subprocess
import sys
import urllib.request
from typing import Any, Protocol

from .errors import GoProError
from .protocol import RTMP_PORT


class Host(Protocol):
    'Local machine details used to build and verify RTMP stream URLs.'

    def ip(self) -> str: ...

    def rtmp_peers(self) -> list[str]: ...


def _host_of(addr: str) -> str:
    'Extract the host part from an IPv4 or IPv6 address, with or without a port.'
    addr = addr.strip()
    if addr.startswith('['):
        end = addr.find(']')
        if end != -1:
            return addr[1:end]
    if addr.count(':') == 1:
        return addr.rsplit(':', 1)[0]
    return addr


def _linux_interface_ip(iface: str) -> str | None:
    'Read the IPv4 address of a Linux interface via iproute2, or None.'
    try:
        result = subprocess.run(
            ['ip', '-4', '-o', 'addr', 'show', 'dev', iface],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    for line in result.stdout.splitlines():
        parts = line.split()
        for index, token in enumerate(parts):
            if token == 'inet' and index + 1 < len(parts):
                ip = parts[index + 1].split('/', 1)[0]
                if ip:
                    return ip
    return None


class LocalHost:
    'Host implementation backed by OS network commands and the default route.'

    def __init__(self, interface: str | None = None, rtmp_port: int = RTMP_PORT) -> None:
        self.interface = interface
        self.rtmp_port = rtmp_port

    def ip(self) -> str:
        if self.interface:
            ip = self._interface_ip(self.interface)
            if ip:
                return ip
        return self._default_route_ip()

    def _interface_ip(self, iface: str) -> str | None:
        if sys.platform == 'darwin':
            try:
                out = subprocess.run(
                    ['ipconfig', 'getifaddr', iface],
                    capture_output=True,
                    text=True,
                    check=False,
                ).stdout.strip()
            except OSError:
                return None
            return out or None
        return _linux_interface_ip(iface)

    def _default_route_ip(self) -> str:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(('10.255.255.255', 1))
            ip = str(sock.getsockname()[0])
        except OSError as exc:
            raise GoProError('could not determine local IP; pass --url explicitly') from exc
        finally:
            sock.close()
        if not ip:
            raise GoProError('could not determine local IP; pass --url explicitly')
        return ip

    def rtmp_peers(self, port: int | None = None) -> list[str]:
        'Remote addresses with an ESTABLISHED TCP connection to our local RTMP port.'
        rtmp_port = self.rtmp_port if port is None else port
        out = subprocess.run(
            ['lsof', '-nP', f'-iTCP:{rtmp_port}', '-sTCP:ESTABLISHED', '-Fn'],
            capture_output=True,
            text=True,
            check=False,
        ).stdout
        peers: list[str] = []
        for line in out.splitlines():
            local, _, remote = line[1:].partition('->')
            if line.startswith('n') and local.endswith(f':{rtmp_port}'):
                peers.append(remote.rsplit(':', 1)[0])
        return peers


class MediaMtxHost(LocalHost):
    'Host that discovers RTMP publishers through the MediaMTX HTTP API.'

    def __init__(
        self,
        api_url: str = 'http://127.0.0.1:9997',
        path: str = 'live/gopro',
        interface: str | None = None,
        timeout: float = 2.0,
    ) -> None:
        super().__init__(interface)
        self.api_url = api_url.rstrip('/')
        self.path = path.strip('/')
        self.timeout = timeout

    def rtmp_peers(self, port: int | None = None) -> list[str]:
        del port
        url = f'{self.api_url}/v3/rtmp/conns/list'
        try:
            with urllib.request.urlopen(url, timeout=self.timeout) as response:
                payload: Any = json.loads(response.read().decode('utf-8'))
        except (OSError, ValueError, http.client.HTTPException):
            return []
        if not isinstance(payload, dict):
            return []
        items = payload.get('items')
        if not isinstance(items, list):
            return []
        peers: list[str] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get('state') != 'publish':
                continue
            item_path = str(item.get('path') or '').strip('/')
            if item_path != self.path:
                continue
            remote = item.get('remoteAddr')
            if not isinstance(remote, str):
                continue
            host = _host_of(remote)
            if host:
                peers.append(host)
        return peers
