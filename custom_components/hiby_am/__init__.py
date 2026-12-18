"""HiBy 面板的 Apple Music 搜索代理 + 点歌转发。

为什么要服务端代理（已实测）
----------------------------
- `amp-api.music.apple.com` 的 CORS 只放行 `Origin: https://music.apple.com`；
  带其他 Origin 时**不返回** `access-control-allow-origin`，浏览器直接拦掉。
  所以面板（http://<ha>:8123）不能自己调 Apple 的搜索接口。
- Apple 的 developer token 内嵌在 music.apple.com 的 JS bundle 里（`kid=WebPlayKid`），
  常年可用但会随网页发版轮换，需要能自动重抓。
- 大陆网络直连 music.apple.com 与 amp-api 均可达（实测 browse 2.6s、JS 1.4s、amp-api 0.35s），
  所以本组件不走代理。

端点（挂在 HA 自己的 origin 下，面板同源调用，无 CORS 问题）
--------------------------------------------------------
- GET  /api/hiby_am/search?q=<关键词>&limit=12
       -> {"ok":true,"items":[{id,title,artist,album,durationMs,art,url}],"artists":[...]}
- POST /api/hiby_am/play
       mode=psearch|search|artist + title/artist/q，或 url=<music.apple.com 深链>
       -> 转发到 R4 桥接 /psearch、/search 或 /open；
          psearch 等 2.5s 核对实际在播曲目，不符则带歌手名重试
- GET  /api/hiby_am/health
       -> {"ok":true,"token_len":<n>,"bridge":"...","storefront":"cn"}

安全
----
搜索/点歌这两条路把桥接的 X-Secret 只保存在本组件（服务端）；
面板直连桥接用的 config.js 也只存在局域网浏览器侧。
端点本身不做 HA 认证，与 `/local/*` 静态面板同等暴露级别：仅限内网，不要直接映射到公网。
"""
from __future__ import annotations

import asyncio
import logging
import base64
import json
import re
import time
from typing import Any

import aiohttp
import voluptuous as vol
from aiohttp import web

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

DOMAIN = "hiby_am"
DEPENDENCIES = ["http"]
AFTER_DEPENDENCIES = ["frontend"]

CONFIG_SCHEMA = vol.Schema(
    {
        vol.Optional(DOMAIN): vol.Any(
            None,
            vol.Schema(
                {
                    vol.Optional("bridge", default="http://hiby-r4.local:8765"): str,
                    vol.Optional("secret", default="changeme"): str,
                    vol.Optional("storefront", default="cn"): str,
                }
            ),
        )
    },
    extra=vol.ALLOW_EXTRA,
)

_LOGGER = logging.getLogger(__name__)

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
)
WEB_ROOT = "https://music.apple.com"
AMP_ROOT = "https://amp-api.music.apple.com"
JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}")


def _kid(token: str) -> str:
    """读 JWT 头部的 kid。实测 bundle 里有 3 条：WebPlayKid（可用）、LT2ZDZSXNQ、97DQU9QUD6。"""
    head = token.split(".")[0]
    head += "=" * (-len(head) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(head)).get("kid", "")
    except Exception:  # noqa: BLE001 - 解析失败就当未知
        return ""

# 简单内存缓存：token 6 小时过期；失败后 10 分钟内不再重试，避免被刷
TOKEN_TTL = 6 * 3600
TOKEN_RETRY_AFTER_FAIL = 600


class TokenCache:
    """抓取并缓存 Apple Music 网页版内置的 developer token。"""

    def __init__(self) -> None:
        self.token: str | None = None
        self.expires_at: float = 0.0
        self.last_fail: float = 0.0

    async def get(self, session: aiohttp.ClientSession, force: bool = False) -> str | None:
        now = time.time()
        if not force:
            if self.token and now < self.expires_at:
                return self.token
            if now - self.last_fail < TOKEN_RETRY_AFTER_FAIL:
                return self.token  # 上次刚失败，先把旧 token 交出去
        try:
            token = await self._fetch(session)
        except Exception as err:  # noqa: BLE001 - 网络异常一律降级
            self.last_fail = now
            _LOGGER.warning("抓取 Apple Music token 失败：%s", err)
            return self.token
        if token:
            self.token = token
            self.expires_at = now + TOKEN_TTL
            _LOGGER.info("Apple Music token 已更新（长度 %d）", len(token))
        return self.token

    async def _fetch(self, session: aiohttp.ClientSession) -> str | None:
        async with session.get(WEB_ROOT + "/cn/browse", headers={"User-Agent": UA}) as resp:
            html = await resp.text()
        # 首页可能直接内联 token，也可能只给 JS 入口
        direct = JWT_RE.findall(html)
        if direct:
            return max(direct, key=len)
        m = re.search(r'src="(/assets/[^"]*index~[^"]+\.js)"', html)
        if not m:
            _LOGGER.warning("未在网页里找到 JS 入口（html %d 字节）", len(html))
            return None
        async with session.get(WEB_ROOT + m.group(1), headers={"User-Agent": UA}) as resp:
            js = await resp.text()
        tokens = JWT_RE.findall(js)
        if not tokens:
            _LOGGER.warning("JS bundle 里没有 JWT（%d 字节）", len(js))
            return None
        # 实测 bundle 内共 3 条 JWT，只有 kid=WebPlayKid 那条能查目录，其余是别的用途
        for t in tokens:
            if _kid(t) == "WebPlayKid":
                return t
        _LOGGER.warning("未找到 kid=WebPlayKid 的 token，退而取第一条")
        return tokens[0]


TOKENS = TokenCache()


def _slim(song: dict[str, Any]) -> dict[str, Any]:
    a = song.get("attributes", {})
    art = (a.get("artwork") or {}).get("url") or ""
    return {
        "id": song.get("id"),
        "title": a.get("name"),
        "artist": a.get("artistName"),
        "album": a.get("albumName"),
        "durationMs": a.get("durationInMillis"),
        "art": art.replace("{w}", "200").replace("{h}", "200"),
        "url": a.get("url"),
        "explicit": a.get("contentRating") == "explicit",
    }


def _slim_artist(artist: dict[str, Any]) -> dict[str, Any]:
    """艺人条目：只留面板要用的字段（头像、名字、Apple 页链接）。"""
    a = artist.get("attributes", {})
    art = (a.get("artwork") or {}).get("url") or ""
    return {
        "id": artist.get("id"),
        "name": a.get("name"),
        "art": art.replace("{w}", "200").replace("{h}", "200"),
        "url": a.get("url"),
    }


async def _amp_search(
    session: aiohttp.ClientSession,
    token: str,
    term: str,
    storefront: str,
    limit: int,
    with_artists: bool = False,
) -> tuple[int, list[dict[str, Any]], list[dict[str, Any]]]:
    url = f"{AMP_ROOT}/v1/catalog/{storefront}/search"
    params = {
        "term": term,
        "types": "songs,artists" if with_artists else "songs",
        "limit": str(limit),
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Origin": WEB_ROOT,
        "Referer": WEB_ROOT + "/",
        "User-Agent": UA,
    }
    async with session.get(url, params=params, headers=headers) as resp:
        status = resp.status
        body = await resp.text()
    if status != 200:
        return status, [], []
    try:
        data = json.loads(body)
    except ValueError:
        return 500, [], []
    results = data.get("results") or {}
    songs = (results.get("songs") or {}).get("data") or []
    artists = (results.get("artists") or {}).get("data") or []
    return 200, [_slim(s) for s in songs], [_slim_artist(a) for a in artists]


def _json(payload: dict[str, Any], status: int = 200) -> web.Response:
    return web.json_response(payload, status=status, headers={"Cache-Control": "no-store"})


def _norm(s: str | None) -> str:
    """标题归一化：去括号、去大小写、去标点空白，用于核对「Apple 到底播了哪首」。"""
    if not s:
        return ""
    s = re.sub(r"[\(（\[【].*?[\)）\]】]", "", s)
    s = s.lower()
    return re.sub(r"[\s\-_·,，.。!！?？'\"“”‘’:：&]+", "", s)


async def _now_info(session: aiohttp.ClientSession, bridge: str, secret: str) -> dict[str, Any]:
    """读桥接的 /nowplaying，返回完整信息（艺人核对要用 artist 字段）。"""
    try:
        async with session.get(
            bridge + "/nowplaying",
            headers={"X-Secret": secret},
            timeout=aiohttp.ClientTimeout(total=5),
        ) as resp:
            return await resp.json(content_type=None) or {}
    except Exception:  # noqa: BLE001
        return {}


async def _now_playing(session: aiohttp.ClientSession, bridge: str, secret: str) -> str:
    return (await _now_info(session, bridge, secret)).get("title") or ""


async def _hit_bridge(
    session: aiohttp.ClientSession, bridge: str, secret: str, path: str, payload: dict[str, str]
) -> tuple[bool, str]:
    try:
        async with session.post(
            bridge + path,
            params=payload,
            headers={"X-Secret": secret},
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            return resp.status == 200, await resp.text()
    except Exception as err:  # noqa: BLE001
        return False, str(err)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    conf = config.get(DOMAIN) or {}
    bridge = (conf.get("bridge") or "http://hiby-r4.local:8765").rstrip("/")
    secret = conf.get("secret") or "changeme"
    if secret in ("", "changeme"):
        _LOGGER.warning("hiby_am: 尚未在 configuration.yaml 设置桥接 secret（当前为默认值）")
    storefront = conf.get("storefront") or "cn"
    session = async_get_clientsession(hass)

    async def search(request: web.Request) -> web.Response:
        term = (request.query.get("q") or "").strip()
        if not term:
            return _json({"ok": False, "error": "empty q"}, 400)
        try:
            limit = min(max(int(request.query.get("limit", "12")), 1), 25)
        except ValueError:
            limit = 12

        token = await TOKENS.get(session)
        if not token:
            return _json({"ok": False, "error": "no token"}, 502)

        status, items, artists = await _amp_search(
            session, token, term, storefront, limit, with_artists=True
        )
        if status in (401, 403):  # token 轮换了，强制重抓一次
            _LOGGER.info("amp-api 返回 %s，重抓 token 后重试", status)
            token = await TOKENS.get(session, force=True)
            if token:
                status, items, artists = await _amp_search(
                    session, token, term, storefront, limit, with_artists=True
                )

        if status != 200:
            _LOGGER.warning("amp-api 搜索失败 status=%s q=%s", status, term)
            return _json({"ok": False, "error": f"amp-api {status}"}, 502)

        _LOGGER.info("Apple Music 搜索 %r -> %d 首 / %d 位艺人", term, len(items), len(artists))
        return _json({"ok": True, "items": items, "artists": artists})

    async def play(request: web.Request) -> web.Response:
        """点歌：url -> /open；title/artist + mode=psearch 会核对效果并按需重试。"""
        url = (request.query.get("url") or "").strip()
        q = (request.query.get("q") or "").strip()
        title = (request.query.get("title") or "").strip()
        artist = (request.query.get("artist") or "").strip()
        mode = (request.query.get("mode") or "psearch").strip().lower()

        if url:
            if not url.startswith("https://music.apple.com/"):
                return _json({"ok": False, "error": "url 必须为 music.apple.com 链接"}, 400)
            ok, detail = await _hit_bridge(session, bridge, secret, "/open", {"url": url})
            _LOGGER.info("点歌 open -> %s", "ok" if ok else detail[:80])
            return _json({"ok": ok, "detail": detail[:200]}, 200 if ok else 502)

        if not (title or q or artist):
            return _json({"ok": False, "error": "需要 url，或 title/artist（或 q）"}, 400)
        if mode not in ("psearch", "search", "artist"):
            return _json({"ok": False, "error": "mode 只支持 psearch / search / artist"}, 400)

        async def bridge_search(md: str, query: str) -> tuple[bool, str]:
            ok, detail = await _hit_bridge(session, bridge, secret, "/" + md, {"q": query})
            if not ok and "session" in detail.lower():
                _LOGGER.info("%s 无会话，先唤起 Apple Music 再重试", md)
                await _hit_bridge(session, bridge, secret, "/open", {"url": WEB_ROOT + "/"})
                await asyncio.sleep(2.5)
                ok, detail = await _hit_bridge(session, bridge, secret, "/" + md, {"q": query})
            return ok, detail

        # mode=artist：整个艺人一次播。Apple Music 收到纯艺人名时会把该艺人的热门歌曲
        # 排成队列连着播（实测），这正是「播放该歌手全部歌曲」最省事、也是最稳的做法。
        if mode == "artist":
            name = artist or q or title
            ok, detail = await bridge_search("psearch", name)
            if not ok:
                _LOGGER.info("艺人点播 %r -> 失败 %s", name, detail[:80])
                return _json({"ok": False, "error": detail[:200]}, 502)
            await asyncio.sleep(3.0)
            info = await _now_info(session, bridge, secret)
            na, want = _norm(info.get("artist")), _norm(name)
            hit = bool(want) and (want in na or na in want or want in _norm(info.get("title")))
            _LOGGER.info(
                "艺人点播 %r -> 实到 %r / %r（%s）",
                name, info.get("title"), info.get("artist"), "命中" if hit else "未命中",
            )
            return _json(
                {
                    "ok": True,
                    "query": name,
                    "artistHit": hit,
                    "nowTitle": info.get("title"),
                    "nowArtist": info.get("artist"),
                }
            )

        # 先只用歌名：实测「Magnetic」命中原版，而「Magnetic ILLIT」会被匹配到 (R&B Remix)
        first = title or q
        ok, detail = await bridge_search(mode, first)
        if not ok:
            _LOGGER.info("点歌 %s %r -> 失败 %s", mode, first, detail[:80])
            return _json({"ok": False, "error": detail[:200]}, 502)

        used = first
        if title and artist:
            want = _norm(title)
            await asyncio.sleep(2.5)
            got = _norm(await _now_playing(session, bridge, secret))
            if want and got != want:
                second = f"{title} {artist}"
                ok2, detail2 = await _hit_bridge(session, bridge, secret, "/" + mode, {"q": second})
                used = second
                _LOGGER.info(
                    "点歌核对不符（期望 %r，实到 %r），改用 %r 重试 -> %s",
                    title, got, second, "ok" if ok2 else detail2[:60],
                )
                if not ok2:
                    return _json({"ok": True, "query": first, "note": "retry_failed"}, 200)

        _LOGGER.info("点歌 %s 查询=%r -> ok", mode, used)
        return _json({"ok": True, "query": used})

    async def health(request: web.Request) -> web.Response:
        token = await TOKENS.get(session)
        return _json(
            {
                "ok": bool(token),
                "token_len": len(token) if token else 0,
                "bridge": bridge,
                "storefront": storefront,
            }
        )

    routes = (
        ("GET", "/api/hiby_am/search", search),
        ("POST", "/api/hiby_am/play", play),
        ("GET", "/api/hiby_am/health", health),
    )
    for method, path, handler in routes:
        try:
            hass.http.app.router.add_route(method, path, handler)
        except RuntimeError as err:
            _LOGGER.error("注册 %s 失败：%s", path, err)
            return False

    _LOGGER.info("hiby_am 已就绪：/api/hiby_am/*，桥接 %s，storefront %s", bridge, storefront)
    return True
