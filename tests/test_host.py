from __future__ import annotations

import json
import socket
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

from gopro_live.errors import GoProError
from gopro_live.host import LocalHost, MediaMtxHost, _host_of, _linux_interface_ip


def _completed(stdout: str) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr='')


class _FakeServer:
    def __init__(self) -> None:
        self.status = 200
        self.body = b'{"items": []}'
        self.paths: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                outer.paths.append(self.path)
                self.send_response(outer.status)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(outer.body)))
                self.end_headers()
                self.wfile.write(outer.body)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f'http://{host}:{port}'

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


@pytest.fixture
def fake_server() -> Any:
    server = _FakeServer()
    try:
        yield server
    finally:
        server.close()


def test_host_of_ipv4() -> None:
    assert _host_of('192.168.1.50:54321') == '192.168.1.50'
    assert _host_of('10.0.0.1') == '10.0.0.1'


def test_host_of_ipv6() -> None:
    assert _host_of('[fe80::1%en0]:54321') == 'fe80::1%en0'
    assert _host_of('[2001:db8::1]:1935') == '2001:db8::1'
    assert _host_of('2001:db8::1') == '2001:db8::1'


def test_mediamtx_rtmp_peers_filters_publishers(fake_server: _FakeServer) -> None:
    fake_server.body = json.dumps(
        {
            'items': [
                {'state': 'publish', 'path': 'live/gopro', 'remoteAddr': '192.168.1.50:54321'},
                {'state': 'publish', 'path': '/live/gopro/', 'remoteAddr': '[fe80::1]:40000'},
                {'state': 'read', 'path': 'live/gopro', 'remoteAddr': '192.168.1.60:1234'},
                {'state': 'idle', 'path': 'live/gopro', 'remoteAddr': '192.168.1.61:1234'},
                {'state': 'publish', 'path': 'live/other', 'remoteAddr': '192.168.1.62:1234'},
            ]
        }
    ).encode()
    host = MediaMtxHost(api_url=fake_server.url, timeout=1.0)
    assert host.rtmp_peers() == ['192.168.1.50', 'fe80::1']
    assert fake_server.paths == ['/v3/rtmp/conns/list']


def test_mediamtx_custom_path(fake_server: _FakeServer) -> None:
    fake_server.body = json.dumps(
        {
            'items': [
                {'state': 'publish', 'path': '/live/custom', 'remoteAddr': '192.168.1.50:54321'},
                {'state': 'publish', 'path': 'live/gopro', 'remoteAddr': '192.168.1.51:54321'},
            ]
        }
    ).encode()
    host = MediaMtxHost(api_url=fake_server.url, path='/live/custom/')
    assert host.rtmp_peers() == ['192.168.1.50']


def test_mediamtx_http_error_returns_empty(fake_server: _FakeServer) -> None:
    fake_server.status = 500
    host = MediaMtxHost(api_url=fake_server.url)
    assert host.rtmp_peers() == []


def test_mediamtx_invalid_json_returns_empty(fake_server: _FakeServer) -> None:
    fake_server.body = b'not json'
    host = MediaMtxHost(api_url=fake_server.url)
    assert host.rtmp_peers() == []


def test_mediamtx_unreachable_returns_empty() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    host = MediaMtxHost(api_url=f'http://127.0.0.1:{port}', timeout=0.2)
    assert host.rtmp_peers() == []


def test_mediamtx_malformed_payload_returns_empty(fake_server: _FakeServer) -> None:
    fake_server.body = json.dumps({'items': 'nope'}).encode()
    host = MediaMtxHost(api_url=fake_server.url)
    assert host.rtmp_peers() == []


def test_local_host_darwin_interface(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(args))
        assert kwargs.get('check') is False
        return _completed('192.168.4.20\n')

    monkeypatch.setattr('gopro_live.host.sys.platform', 'darwin')
    monkeypatch.setattr('gopro_live.host.subprocess.run', fake_run)
    assert LocalHost('en1').ip() == '192.168.4.20'
    assert calls == [['ipconfig', 'getifaddr', 'en1']]


def test_linux_interface_ip_parses_output(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert args == ['ip', '-4', '-o', 'addr', 'show', 'dev', 'eth0']
        assert kwargs.get('check') is False
        return _completed('2: eth0    inet 10.1.2.3/24 brd 10.1.2.255 scope global eth0\n')

    monkeypatch.setattr('gopro_live.host.subprocess.run', fake_run)
    assert _linux_interface_ip('eth0') == '10.1.2.3'


def test_local_host_linux_interface(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('gopro_live.host.sys.platform', 'linux')
    monkeypatch.setattr(
        'gopro_live.host.subprocess.run',
        lambda args, **kwargs: _completed('3: wlan0    inet 192.168.7.8/24 brd 192.168.7.255 scope global wlan0\n'),
    )
    assert LocalHost('wlan0').ip() == '192.168.7.8'


class _FakeSocket:
    def __init__(self, ip: str = '192.168.1.99', fail: bool = False) -> None:
        self.ip = ip
        self.fail = fail
        self.closed = False
        self.connected_to: tuple[str, int] | None = None

    def connect(self, address: tuple[str, int]) -> None:
        if self.fail:
            raise OSError('network unreachable')
        self.connected_to = address

    def getsockname(self) -> tuple[str, int]:
        return (self.ip, 12345)

    def close(self) -> None:
        self.closed = True


def test_local_host_bogus_interface_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeSocket()
    monkeypatch.setattr('gopro_live.host.sys.platform', 'darwin')
    monkeypatch.setattr('gopro_live.host.subprocess.run', lambda args, **kwargs: _completed(''))
    monkeypatch.setattr('gopro_live.host.socket.socket', lambda *args, **kwargs: fake)
    assert LocalHost('no-such-iface').ip() == '192.168.1.99'
    assert fake.closed
    assert fake.connected_to == ('10.255.255.255', 1)


def test_local_host_default_route(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeSocket('10.0.0.42')
    monkeypatch.setattr('gopro_live.host.socket.socket', lambda *args, **kwargs: fake)
    assert LocalHost().ip() == '10.0.0.42'


def test_local_host_default_route_failure_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeSocket(fail=True)
    monkeypatch.setattr('gopro_live.host.socket.socket', lambda *args, **kwargs: fake)
    with pytest.raises(GoProError, match='could not determine local IP'):
        LocalHost().ip()
    assert fake.closed


def test_local_host_rtmp_peers_uses_configured_port(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(args))
        return _completed(
            'p123\n'
            'n192.168.1.5:1936->192.168.1.50:50000\n'
            'n192.168.1.5:1936->192.168.1.51:50001\n'
        )

    monkeypatch.setattr('gopro_live.host.subprocess.run', fake_run)
    host = LocalHost(rtmp_port=1936)
    assert host.rtmp_peers() == ['192.168.1.50', '192.168.1.51']
    assert calls[0] == ['lsof', '-nP', '-iTCP:1936', '-sTCP:ESTABLISHED', '-Fn']
    assert host.rtmp_peers(port=1935) == []
    assert calls[1] == ['lsof', '-nP', '-iTCP:1935', '-sTCP:ESTABLISHED', '-Fn']
