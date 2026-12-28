"""HTTP 抓取層：httpx + SQLite 快取 + 逾時 + 重試 + 每個來源各自限速。

- 限速：同一個來源（twse / tpex / mops …）兩次請求至少間隔 Settings.min_intervals 秒。
- 重試：逾時、連線錯誤、HTTP 429 / 5xx 會重試（等待 1、2、4 秒…）；
  403、404 等不重試，直接回報清楚的錯誤（例如「TPEx 櫃買中心 回應 HTTP 403」）。
- 快取：只有「成功且內容有效」的回應才寫入快取（由呼叫端的 accept 函式判斷）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import ssl
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

import certifi
import httpx

from .cache import Cache, make_key
from .config import SOURCE_LABELS, Settings
from .errors import DataSourceError

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}
_META_CHARSET_RE = re.compile(rb"""<meta[^>]+charset=["']?([A-Za-z0-9_\-]+)""", re.I)


@dataclass
class FetchResult:
    text: str
    status: int
    url: str
    source: str
    from_cache: bool
    fetched_at: float

    def json(self) -> Any:
        try:
            return json.loads(self.text)
        except json.JSONDecodeError as exc:
            snippet = self.text[:120].replace("\n", " ")
            raise DataSourceError(
                f"{label(self.source)} 回應不是 JSON（可能被擋或網站改版）：{snippet!r}",
                source=self.source,
                url=self.url,
                status=self.status,
            ) from exc


def label(source: str) -> str:
    return SOURCE_LABELS.get(source, source)


def decode_html(content: bytes, header_charset: str | None) -> str:
    """MOPS 舊頁面常是 Big5，新頁面是 UTF-8；依 header → meta → 試 UTF-8 → cp950 的順序解碼。"""
    candidates: list[str] = []
    if header_charset:
        candidates.append(header_charset)
    m = _META_CHARSET_RE.search(content[:4096])
    if m:
        candidates.append(m.group(1).decode("ascii", "ignore"))
    candidates += ["utf-8", "cp950"]
    for enc in candidates:
        enc = enc.lower()
        if enc in ("big5", "big-5"):
            enc = "cp950"
        try:
            return content.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return content.decode("cp950", errors="replace")


def build_ssl_context(ca_bundle: str | None) -> ssl.SSLContext:
    """建立 SSL context（仍然完整驗證憑證）。

    Python 3.13 起預設開啟 VERIFY_X509_STRICT，部分台灣政府網站的憑證鏈會因此驗證失敗
    （錯誤訊息類似 "Missing Subject Key Identifier"）。這裡只關掉 strict 旗標，
    其餘驗證（憑證鏈、主機名稱、到期日）都照常。
    """
    ctx = ssl.create_default_context(cafile=ca_bundle or certifi.where())
    if hasattr(ssl, "VERIFY_X509_STRICT"):
        ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return ctx


class Fetcher:
    def __init__(
        self,
        settings: Settings,
        cache: Cache,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ):
        self.settings = settings
        self.cache = cache
        self._transport = transport
        self._sleep = sleep
        self._monotonic = monotonic
        self._locks: dict[str, asyncio.Lock] = {}
        self._last_request: dict[str, float] = {}
        self._client: httpx.AsyncClient | None = None
        self.network_requests = 0  # 給測試／smoke test 看實際打了幾次網路

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            kwargs: dict[str, Any] = {
                "timeout": httpx.Timeout(self.settings.timeout_seconds),
                "headers": {
                    "User-Agent": self.settings.user_agent,
                    "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
                    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.6",
                },
                "follow_redirects": True,
            }
            if self._transport is not None:
                kwargs["transport"] = self._transport
            else:
                kwargs["verify"] = build_ssl_context(self.settings.ca_bundle)
            self._client = httpx.AsyncClient(**kwargs)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _wait_rate_limit(self, source: str) -> None:
        interval = self.settings.min_intervals.get(source, 1.0)
        last = self._last_request.get(source)
        if last is not None:
            wait = interval - (self._monotonic() - last)
            if wait > 0:
                await self._sleep(wait)
        self._last_request[source] = self._monotonic()

    async def get(
        self,
        source: str,
        url: str,
        params: dict[str, Any] | None = None,
        *,
        ttl: float | None,
        accept: Callable[[FetchResult], bool] | None = None,
        html: bool = False,
        use_cache: bool = True,
    ) -> FetchResult:
        """GET 一個網址。先查快取；沒有才真的連線。

        ttl：快取秒數（None = 永久）。accept：判斷回應內容是否有效、可以寫入快取。
        html=True 時用 decode_html 處理 Big5/UTF-8。
        """
        key = make_key("GET", url, params)
        if use_cache:
            row = self.cache.get_response(key)
            if row is not None:
                return FetchResult(row["body"], row["status"], url, source, True, row["fetched_at"])

        lock = self._locks.setdefault(source, asyncio.Lock())
        attempts = self.settings.max_retries + 1
        last_error: str = ""
        async with lock:
            for attempt in range(attempts):
                if attempt > 0:
                    await self._sleep(self.settings.backoff_base_seconds * (2 ** (attempt - 1)))
                await self._wait_rate_limit(source)
                self.network_requests += 1
                try:
                    resp = await self._get_client().get(url, params=params)
                except httpx.TimeoutException:
                    last_error = f"{label(source)} 連線逾時（{self.settings.timeout_seconds:g} 秒）"
                    log.warning("%s，第 %d 次嘗試：%s", last_error, attempt + 1, url)
                    continue
                except httpx.TransportError as exc:
                    last_error = f"{label(source)} 無法連線：{type(exc).__name__}: {exc}"
                    log.warning("%s，第 %d 次嘗試：%s", last_error, attempt + 1, url)
                    continue

                if resp.status_code in RETRY_STATUS:
                    last_error = f"{label(source)} 回應 HTTP {resp.status_code}"
                    log.warning("%s，第 %d 次嘗試：%s", last_error, attempt + 1, url)
                    continue
                if resp.status_code >= 400:
                    hint = "（可能被網站擋下：IP、User-Agent 或請求太頻繁）" if resp.status_code == 403 else ""
                    if resp.status_code == 404:
                        hint = "（網址可能已改版，請檢查 config.py）"
                    raise DataSourceError(
                        f"{label(source)} 回應 HTTP {resp.status_code}{hint}：{resp.url}",
                        source=source,
                        url=str(resp.url),
                        status=resp.status_code,
                    )

                text = decode_html(resp.content, resp.charset_encoding) if html else resp.text
                result = FetchResult(text, resp.status_code, str(resp.url), source, False, time.time())
                if use_cache and (accept is None or accept(result)):
                    self.cache.put_response(key, source, str(resp.url), resp.status_code, text, ttl)
                return result

        raise DataSourceError(
            f"{last_error}，已重試 {self.settings.max_retries} 次仍失敗：{url}", source=source, url=url
        )
