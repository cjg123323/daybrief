"""http.wait_for_network: 로그온 직후 DNS가 안 될 때 기다린다. 네트워크 없음."""
import socket

from daybrief import http


def test_waits_until_dns_resolves(monkeypatch):
    calls = []

    def fake(host, port):
        calls.append(host)
        if len(calls) < 5:
            raise socket.gaierror(11001, "getaddrinfo failed")
        return [()]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    assert http.wait_for_network(("a", "b"), timeout=60) is True and len(calls) == 5


def test_gives_up_after_timeout(monkeypatch):
    def fail(host, port):
        raise socket.gaierror(11001, "getaddrinfo failed")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    assert http.wait_for_network(("a",), timeout=0) is False
