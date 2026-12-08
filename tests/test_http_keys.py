"""http.get: OpenAlex 키 자동 부착, 오류 문구에서 키 가리기. 네트워크 없음 (httpx.get을 가짜로)."""
import httpx
import pytest

from daybrief import http


@pytest.fixture
def fake_get(monkeypatch):
    sent: list[httpx.Request] = []
    status = {"code": 200}

    def fake(url, *, params=None, **kw):
        req = httpx.Request("GET", url, params=params)
        sent.append(req)
        return httpx.Response(status["code"], request=req, content=b"{}")

    monkeypatch.setattr(http.httpx, "get", fake)
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    return sent, status


def test_openalex_key_added_only_to_openalex(fake_get, monkeypatch):
    sent, _ = fake_get
    monkeypatch.setenv(http.OPENALEX_KEY_ENV, "  k123\n")  # 붙여 넣을 때 딸려 온 공백·줄바꿈 제거
    http.get("https://api.openalex.org/works", params={"filter": "x"}, min_interval=0)
    http.get("https://example.org/x", params={"a": "1"}, min_interval=0)
    assert sent[0].url.params["api_key"] == "k123" and sent[0].url.params["filter"] == "x"
    assert "api_key" not in sent[1].url.params


def test_no_key_env_sends_no_key(fake_get, monkeypatch):
    sent, _ = fake_get
    monkeypatch.delenv(http.OPENALEX_KEY_ENV, raising=False)
    http.get("https://api.openalex.org/works", min_interval=0)
    assert "api_key" not in sent[0].url.params


def test_401_message_hides_key_and_says_what_to_do(fake_get, monkeypatch):
    _, status = fake_get
    status["code"] = 401
    monkeypatch.setenv(http.OPENALEX_KEY_ENV, "secretkey")
    with pytest.raises(httpx.HTTPStatusError) as ei:
        http.get("https://api.openalex.org/works", params={"cursor": "*"}, min_interval=0)
    msg = str(ei.value)
    assert "secretkey" not in msg and "api_key=***" in msg and "OPENALEX_API_KEY" in msg
    assert ei.value.response.status_code == 401


def test_scrub_hides_data_go_kr_service_key():
    assert http.scrub("https://apis.data.go.kr/x?serviceKey=AbC%2B1&pageNo=1") == \
        "https://apis.data.go.kr/x?serviceKey=***&pageNo=1"
