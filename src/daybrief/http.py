"""공용 HTTP 클라이언트: 타임아웃, 재시도, 호스트별 요청 간격, 비밀값 가리기."""
from __future__ import annotations

import os
import re
import socket
import time
from urllib.parse import urlparse

import httpx

USER_AGENT = "daybrief/0.1 (personal research digest; +https://github.com/)"
_last_hit: dict[str, float] = {}

OPENALEX_HOST = "api.openalex.org"
# 2026-02부터 OpenAlex는 키 없는 요청을 IP당 하루 소액 예산으로만 받고, cursor 페이지 넘김엔 키를 요구한다 → 401.
# 무료 키(openalex.org/settings/api)를 사용자 환경변수 OPENALEX_API_KEY에 두면 모든 OpenAlex 호출에 붙인다.
OPENALEX_KEY_ENV = "OPENALEX_API_KEY"
_RETRYABLE = (429, 500, 502, 503, 504)
# 오류 문구(바탕화면 상단·로그)에 URL이 그대로 찍히므로 키 파라미터 값을 가린다
_SECRET = re.compile(r"((?:api_key|serviceKey)=)[^&'\"\s]+", re.IGNORECASE)


def scrub(text: str) -> str:
    return _SECRET.sub(r"\1***", text)


def _with_keys(host: str, params: dict | None) -> dict | None:
    if host == OPENALEX_HOST and (key := os.environ.get(OPENALEX_KEY_ENV, "").strip()):
        return {**(params or {}), "api_key": key}
    return params


def _status_error(r: httpx.Response) -> httpx.HTTPStatusError:
    msg = f"HTTP {r.status_code} {r.reason_phrase} for {scrub(str(r.request.url))}"
    if r.request.url.host == OPENALEX_HOST and r.status_code in (401, 403):
        msg += (f" — OpenAlex API 키 필요/거부: openalex.org/settings/api 에서 무료 키를 받아"
                f" 사용자 환경변수 {OPENALEX_KEY_ENV}에 넣을 것")
    return httpx.HTTPStatusError(msg, request=r.request, response=r)


def get(url: str, *, params: dict | None = None, min_interval: float = 1.0,
        retries: int = 3, timeout: float = 20.0, headers: dict[str, str] | None = None) -> httpx.Response:
    host = urlparse(url).netloc
    params = _with_keys(host, params)
    wait = _last_hit.get(host, 0) + min_interval - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            r = httpx.get(url, params=params, timeout=timeout, follow_redirects=True,
                          headers={"User-Agent": USER_AGENT, **(headers or {})})
        except httpx.TransportError as e:
            last_exc = e
            time.sleep(2 ** attempt)
            continue
        _last_hit[host] = time.monotonic()
        if r.status_code < 400:
            return r
        last_exc = _status_error(r)
        if r.status_code not in _RETRYABLE:
            raise last_exc  # 404 등 나머지 4xx는 재시도해도 같으므로 바로 던진다
        time.sleep(2 ** attempt)
    assert last_exc is not None
    raise last_exc


def wait_for_network(hosts: tuple[str, ...] = (OPENALEX_HOST, "github.com"), *, timeout: float = 120.0,
                     interval: float = 5.0) -> bool:
    """로그온 직후 실행되면 Wi-Fi가 아직 안 붙어 DNS가 실패한다 (getaddrinfo failed).
    hosts 중 하나라도 이름이 풀릴 때까지 기다린다. timeout 안에 안 되면 False (그래도 실행은 계속, 실패는 상단 표시)."""
    deadline = time.monotonic() + timeout
    while True:
        for h in hosts:
            try:
                socket.getaddrinfo(h, 443)
                return True
            except OSError:
                continue
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval)
