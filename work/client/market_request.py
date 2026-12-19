"""Handle desktop chart requests, extensible source catalog, and DingTalk webhook pushes.
Credentials stay strictly on the Python side under ~/.config/klinechart/ (0600)."""
import base64
import hashlib
import hmac
import json
import math
import os
import re
import sys
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus, urlparse
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))
from feeds import (
    FeedError, _fetch_text, credentials, fetch_crypto_index_quotes, get_json,
    health_is_open, health_rank, health_record, load,
    load_custom_registry, load_source_prefs, normalize_crypto_index_symbol,
    normalize_crypto_symbol, normalize_forex_symbol, normalize_metal_symbol, supports_chart_period,
)
import ai_research
import market_earnings
import market_overview
import strategy_engine

CONFIG_DIR = Path.home() / ".config" / "klinechart"
DINGTALK_PREFIX = "https://oapi.dingtalk.com/robot/send"

_CACHE_LOCK = threading.Lock()
_ALPACA_LOCK = threading.RLock()
_ALPACA_ENV_FILE = os.environ.get("KLINE_ALPACA_FILE")
_BAR_CACHE = OrderedDict()
_INFLIGHT = {}
_CACHE_MAX = 160
_PERIOD_TTL = {"1m": 10.0, "5m": 15.0, "15m": 25.0, "30m": 30.0, "1h": 30.0, "4h": 40.0, "8h": 40.0, "12M": 60.0, "1d": 45.0, "1w": 60.0, "1M": 60.0}

BUILTIN_CATALOG = [
    {"id": "binance", "name": "币安现货", "shortName": "币安", "kind": "binance", "group": "crypto",
     "zone": "UTC", "tickers": ["ETH/USDT", "BTC/USDT", "ETH/BTC", "SOL/USDT"],
     "periods": ["1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w", "1M", "3M", "12M"], "enabled": True, "builtin": True, "config": {}},
    {"id": "okx", "name": "OKX 现货", "shortName": "OKX", "kind": "okx", "group": "crypto",
     "zone": "UTC", "tickers": ["ETH/USDT", "BTC/USDT", "ETH/BTC", "SOL/USDT"],
     "periods": ["1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w", "1M", "3M", "12M"], "enabled": True, "builtin": True, "config": {}},
    {"id": "kraken", "name": "Kraken 现货", "shortName": "Kraken", "kind": "kraken", "group": "crypto",
     "zone": "UTC", "tickers": ["ETH/USD", "BTC/USD", "SOL/USD"],
     "periods": ["1m", "5m", "15m", "30m", "1h", "4h", "8h", "1d", "1w"], "enabled": True, "builtin": True, "config": {}},
    {"id": "alpaca", "name": "美股 · Alpaca IEX", "shortName": "美股", "kind": "alpaca", "group": "us",
     "zone": "America/New_York", "tickers": ["AAPL", "NVDA", "TSLA", "SPY"],
     "periods": ["1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w", "1M", "3M", "12M"], "enabled": True, "builtin": True, "config": {}},
    {"id": "ashare", "name": "沪深 A 股", "shortName": "A 股", "kind": "ashare", "group": "cn",
     "zone": "Asia/Shanghai", "tickers": ["SH000001"],
     "periods": ["1m", "5m", "15m", "30m", "1h", "2h", "1d", "1w", "1M", "3M", "12M"], "enabled": True, "builtin": True, "config": {}},
    {"id": "hkstock", "name": "港股 · 腾讯行情", "shortName": "港股", "kind": "hkstock", "group": "hk",
     "zone": "Asia/Hong_Kong", "tickers": ["HSI"],
     "periods": ["1d", "1w", "1M", "3M", "12M"], "enabled": True, "builtin": True, "config": {"fqt": "qfq"}},
    {"id": "forex", "name": "外汇 · 实时汇率", "shortName": "外汇", "kind": "forex", "group": "forex",
     "zone": "Asia/Shanghai", "tickers": ["USDCNY", "JPYCNY", "HKDCNY", "EURUSD", "USDJPY"],
     "periods": ["5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d", "3d", "1w", "1M", "3M", "12M"], "enabled": True, "builtin": True, "config": {}},
    {"id": "metal", "name": "贵金属 / 期货", "shortName": "贵金属", "kind": "metal", "group": "metal",
     "zone": "Asia/Shanghai", "tickers": ["GOLD", "XAGUSD", "AU0", "AG0", "GC", "SI", "CL"],
     "periods": ["5m", "15m", "30m", "1h", "2h", "4h", "8h", "1d", "1w", "1M", "3M", "12M"], "enabled": True, "builtin": True, "config": {}},
    {"id": "yahoo", "name": "Yahoo Finance 全球", "shortName": "Yahoo", "kind": "yahoo", "group": "us",
     "zone": "America/New_York", "tickers": ["^GSPC", "^NDX", "^IXIC", "AAPL", "NVDA", "0700.HK"],
     "periods": ["1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w", "1M", "3M"], "enabled": True, "builtin": True, "config": {}},
    {"id": "crypto_index", "name": "加密市占率 / 指数", "shortName": "市占率", "kind": "crypto_index", "group": "index",
     "zone": "UTC", "tickers": ["BTC.D", "ETH.D", "TOTAL", "TOTAL3", "STABLE.C", "STABLE.C.D"],
     "periods": ["1h", "4h", "1d", "1w", "1M", "12M"], "enabled": True, "builtin": True, "config": {}},
]


def _write_secure_json(path, payload):
    CONFIG_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    os.replace(tmp, path)


def _read_json(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _mask(value, head=3, tail=4):
    if not isinstance(value, str) or not value:
        return ""
    if len(value) <= head + tail:
        return "•" * len(value)
    return value[:head] + "••••" + value[-tail:]


def use_local_paper_key(*, require_unique=True):
    if _ALPACA_ENV_FILE or (os.environ.get("APCA_API_KEY_ID") and os.environ.get("APCA_API_SECRET_KEY")):
        return
    # 只尊重启动时明确指定的环境路径，不把本进程自动发现的旧文件当成固定配置。
    with _ALPACA_LOCK:
        custom = CONFIG_DIR / "alpaca.json"
        if custom.is_file():
            os.environ["KLINE_ALPACA_FILE"] = str(custom)
            return
        keys = sorted(CONFIG_DIR.glob("paper-*.json"))
        if len(keys) == 1:
            os.environ["KLINE_ALPACA_FILE"] = str(keys[0])
        else:
            os.environ.pop("KLINE_ALPACA_FILE", None)
            if require_unique and len(keys) > 1:
                raise FeedError("找到多份模拟账户密钥，请在「工作台设置 → 数据源」中保存要使用的密钥。")


def _alpaca_status():
    if os.environ.get("APCA_API_KEY_ID") and os.environ.get("APCA_API_SECRET_KEY"):
        return {"configured": True, "origin": "环境变量", "keyMask": _mask(os.environ["APCA_API_KEY_ID"]), "custom": False}
    if _ALPACA_ENV_FILE:
        data = _read_json(Path(_ALPACA_ENV_FILE))
        valid = bool(data.get("key_id") and data.get("secret_key"))
        return {"configured": valid, "origin": "环境变量指定文件", "keyMask": _mask(data.get("key_id")), "custom": False}
    custom = CONFIG_DIR / "alpaca.json"
    if custom.is_file():
        data = _read_json(custom)
        if data.get("key_id") and data.get("secret_key"):
            return {"configured": True, "origin": "自定义配置 (alpaca.json)", "keyMask": _mask(data["key_id"]), "custom": True}
    keys = sorted(CONFIG_DIR.glob("paper-*.json"))
    if len(keys) == 1:
        data = _read_json(keys[0])
        if data.get("key_id") and data.get("secret_key"):
            return {"configured": True, "origin": f"本机默认 ({keys[0].name})", "keyMask": _mask(data["key_id"]), "custom": False}
    return {"configured": False, "origin": "未配置", "keyMask": "", "custom": False}


def _dingtalk_status():
    data = _read_json(CONFIG_DIR / "dingtalk.json")
    hook = data.get("webhook") or ""
    sec = data.get("secret") or ""
    token = ""
    if "access_token=" in hook:
        token = hook.split("access_token=", 1)[1].split("&", 1)[0]
    return {
        "enabled": bool(data.get("enabled")),
        "hasWebhook": hook.startswith(DINGTALK_PREFIX),
        "webhookMask": ("…access_token=" + _mask(token, 4, 4)) if token else "",
        "hasSecret": bool(sec),
        "keyword": str(data.get("keyword") or ""),
    }


def _sanitize_catalog_item(item):
    out = dict(item)
    # An old custom adapter may still advertise a period removed from its template.
    if isinstance(item.get("periods"), list):
        out["periods"] = [p for p in item["periods"] if supports_chart_period(item.get("kind"), p)] or ["1d"]
    cfg = dict(item.get("config") or {})
    if "headers" in cfg and isinstance(cfg["headers"], dict):
        out["hasHeaders"] = bool(cfg["headers"])
        out["headerKeys"] = list(cfg["headers"].keys())
        cfg.pop("headers", None)
    else:
        out["hasHeaders"] = False
        out["headerKeys"] = []
    api_key = cfg.pop("apiKey", None)
    if isinstance(api_key, str) and api_key:
        out["hasApiKey"] = True
        out["apiKeyMask"] = _mask(api_key)
    else:
        out["hasApiKey"] = False
        out["apiKeyMask"] = ""
    out["config"] = cfg
    return out


def _effective_catalog():
    reg = _read_json(CONFIG_DIR / "custom-sources.json")
    removed = set(reg.get("removedBuiltins") or [])
    overrides = reg.get("items") if isinstance(reg.get("items"), dict) else {}
    catalog = []
    seen = set()
    for base in BUILTIN_CATALOG:
        sid = base["id"]
        if sid in removed:
            continue
        merged = {**base, **(overrides.get(sid) or {}), "id": sid, "builtin": True}
        # 内置源始终沿用最新支持周期列表，避免旧本地覆盖文件遮蔽新增周期
        merged["periods"] = list(base["periods"])
        if isinstance(base.get("config"), dict) and isinstance(merged.get("config"), dict):
            merged["config"] = {**base["config"], **merged["config"]}
        catalog.append(_sanitize_catalog_item(merged))
        seen.add(sid)
    for sid, item in overrides.items():
        if sid in seen or not isinstance(item, dict):
            continue
        catalog.append(_sanitize_catalog_item({**item, "id": sid, "builtin": False}))
    return catalog, sorted(removed)


def _get_settings():
    prefs = load_source_prefs()
    catalog, removed = _effective_catalog()
    return {
        "sources": {
            "alpaca_feed": prefs.get("alpaca_feed") if prefs.get("alpaca_feed") in ("iex", "sip") else "iex",
            "alpaca_adjustment": prefs.get("alpaca_adjustment") if prefs.get("alpaca_adjustment") in ("raw", "split", "all") else "raw",
            "ashare_provider": prefs.get("ashare_provider") if prefs.get("ashare_provider") in ("auto", "tencent", "sina", "eastmoney") else "auto",
            "ashare_fqt": prefs.get("ashare_fqt") if prefs.get("ashare_fqt") in (0, 1, 2) else 0,
        },
        "catalog": catalog,
        "removedBuiltins": removed,
        "alpaca": _alpaca_status(),
        "dingtalk": _dingtalk_status(),
    }


def _save_sources(args):
    with _ALPACA_LOCK:
        return _save_source_preferences(args)


def _save_source_preferences(args):
    key_id = str(args.get("alpacaKeyId") or "").strip()
    secret_key = str(args.get("alpacaSecretKey") or "").strip()
    if not args.get("clearAlpacaCustom") and bool(key_id) != bool(secret_key):
        raise ValueError("更新 Alpaca 密钥时，请同时填写 Key ID 和 Secret Key")
    prefs = load_source_prefs()
    if args.get("alpaca_feed") in ("iex", "sip"):
        prefs["alpaca_feed"] = args["alpaca_feed"]
    if args.get("alpaca_adjustment") in ("raw", "split", "all"):
        prefs["alpaca_adjustment"] = args["alpaca_adjustment"]
    if args.get("ashare_provider") in ("auto", "tencent", "sina", "eastmoney"):
        prefs["ashare_provider"] = args["ashare_provider"]
    if args.get("ashare_fqt") in (0, 1, 2):
        prefs["ashare_fqt"] = args["ashare_fqt"]
    _write_secure_json(CONFIG_DIR / "sources.json", prefs)

    custom = CONFIG_DIR / "alpaca.json"
    if args.get("clearAlpacaCustom"):
        try:
            custom.unlink()
        except FileNotFoundError:
            pass
    elif key_id:
        _write_secure_json(custom, {"key_id": key_id, "secret_key": secret_key})
    if args.get("clearAlpacaCustom") or key_id:
        # 直接调用 feeds.credentials() 的任务也应立即使用新账户。
        use_local_paper_key(require_unique=False)
    return {"ok": True, **_get_settings()}


def _save_source_item(args):
    reg = _read_json(CONFIG_DIR / "custom-sources.json")
    items = reg.get("items") if isinstance(reg.get("items"), dict) else {}
    removed = [x for x in (reg.get("removedBuiltins") or []) if isinstance(x, str)]

    sid = str(args.get("id") or "").strip().lower()
    if not re.fullmatch(r"[a-z][a-z0-9_-]{1,24}", sid):
        raise ValueError("数据源 ID 需以字母开头，2-25 位字母/数字/下划线/短横线")
    name = str(args.get("name") or "").strip()[:30]
    if not name:
        raise ValueError("请输入数据源显示名称")
    short_name = str(args.get("shortName") or name[:6]).strip()[:12]
    kind = str(args.get("kind") or "").strip()
    if kind not in ("binance", "okx", "kraken", "coinbase", "alpaca", "ashare", "hkstock", "forex", "metal", "crypto_index", "yahoo", "naver", "tencent", "sina", "custom_json"):
        raise ValueError("不支持的适配器类型")
    group = args.get("group") if args.get("group") in ("crypto", "us", "cn", "hk", "forex", "metal", "index", "custom") else "custom"
    zone = str(args.get("zone") or "Asia/Shanghai").strip()[:40]
    raw_tickers = args.get("tickers")
    if isinstance(raw_tickers, str):
        tickers = [t.strip().upper() for t in re.split(r"[,，\s]+", raw_tickers) if t.strip()][:12]
    elif isinstance(raw_tickers, list):
        tickers = [str(t).strip().upper() for t in raw_tickers if str(t).strip()][:12]
    else:
        tickers = []
    if not tickers:
        raise ValueError("请至少填写一个默认标的代码")

    allowed_periods = ["1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w", "1M", "3M", "12M"]
    default_periods = {
        "tencent": ["1d", "1w", "1M", "3M", "12M"],
        "hkstock": ["1d", "1w", "1M", "3M", "12M"],
        "naver": ["1d", "1w", "1M", "12M"],
        "sina": ["1m", "5m", "15m", "30m", "1h", "2h", "1d", "1w", "1M", "3M", "12M"],
        "ashare": ["1m", "5m", "15m", "30m", "1h", "2h", "1d", "1w", "1M", "3M", "12M"],
        "metal": ["5m", "15m", "30m", "1h", "2h", "4h", "8h", "1d", "1w", "1M", "3M", "12M"],
        "forex": ["5m", "15m", "30m", "1h", "2h", "4h", "6h", "12h", "1d", "3d", "1w", "1M", "3M", "12M"],
        "crypto_index": ["1h", "4h", "1d", "1w", "1M", "12M"],
        "coinbase": ["1m", "5m", "15m", "1h", "8h", "1d", "12M"],
        "kraken": ["1m", "5m", "15m", "30m", "1h", "4h", "8h", "1d", "1w"],
    }.get(kind, allowed_periods)
    default_periods = [p for p in default_periods if supports_chart_period(kind, p)]
    periods = args.get("periods")
    if isinstance(periods, list):
        periods = [p for p in periods if p in allowed_periods and supports_chart_period(kind, p)] or default_periods
    else:
        periods = default_periods

    prev = items.get(sid) if isinstance(items.get(sid), dict) else {}
    prev_cfg = prev.get("config") if isinstance(prev.get("config"), dict) else {}
    new_cfg = dict(args.get("config") or {}) if isinstance(args.get("config"), dict) else {}

    if kind == "custom_json":
        url = str(new_cfg.get("url") or "").strip()
        if not (url.startswith("https://") or url.startswith("http://127.0.0.1") or url.startswith("http://localhost")):
            raise ValueError("自定义接口 URL 需以 https:// 或 http://127.0.0.1 / localhost 开头")
        mode = str(new_cfg.get("apiKeyMode") or "header_bearer")
        new_cfg["apiKeyMode"] = mode if mode in ("none", "header_bearer", "header_x_api_key", "query_apikey") else "header_bearer"
        if args.get("clearApiKey"):
            new_cfg.pop("apiKey", None)
        elif isinstance(new_cfg.get("apiKey"), str) and new_cfg["apiKey"].strip():
            new_cfg["apiKey"] = new_cfg["apiKey"].strip()
        elif prev_cfg.get("apiKey"):
            new_cfg["apiKey"] = prev_cfg["apiKey"]
        else:
            new_cfg.pop("apiKey", None)
        if args.get("clearHeaders"):
            new_cfg.pop("headers", None)
        elif not new_cfg.get("headers") and prev_cfg.get("headers"):
            new_cfg["headers"] = prev_cfg["headers"]

    enabled = bool(args.get("enabled", True))
    if not enabled:
        catalog, _ = _effective_catalog()
        if not any(c["id"] != sid and c.get("enabled", True) for c in catalog):
            raise ValueError("至少需要保留一个启用的数据源")
    items[sid] = {
        "id": sid, "name": name, "shortName": short_name, "kind": kind,
        "group": group, "zone": zone, "tickers": tickers, "periods": periods,
        "enabled": enabled, "config": new_cfg,
    }
    if sid in removed:
        removed.remove(sid)
    _write_secure_json(CONFIG_DIR / "custom-sources.json", {"items": items, "removedBuiltins": removed})
    return {"ok": True, **_get_settings()}


def _delete_source_item(args):
    sid = str(args.get("id") or "").strip().lower()
    catalog, _ = _effective_catalog()
    remaining = [c for c in catalog if c["id"] != sid and c.get("enabled", True)]
    if not remaining:
        raise ValueError("至少需要保留一个启用的数据源")
    reg = _read_json(CONFIG_DIR / "custom-sources.json")
    items = reg.get("items") if isinstance(reg.get("items"), dict) else {}
    removed = [x for x in (reg.get("removedBuiltins") or []) if isinstance(x, str)]
    builtin_ids = {b["id"] for b in BUILTIN_CATALOG}
    items.pop(sid, None)
    if sid in builtin_ids and sid not in removed:
        removed.append(sid)
    _write_secure_json(CONFIG_DIR / "custom-sources.json", {"items": items, "removedBuiltins": removed})
    return {"ok": True, **_get_settings()}


def _restore_builtin_sources():
    reg = _read_json(CONFIG_DIR / "custom-sources.json")
    items = reg.get("items") if isinstance(reg.get("items"), dict) else {}
    builtin_ids = {b["id"] for b in BUILTIN_CATALOG}
    for bid in builtin_ids.intersection(reg.get("removedBuiltins") or []):
        items.pop(bid, None)
    _write_secure_json(CONFIG_DIR / "custom-sources.json", {"items": items, "removedBuiltins": []})
    return {"ok": True, **_get_settings()}


def _save_dingtalk(args):
    path = CONFIG_DIR / "dingtalk.json"
    if args.get("clearDingtalk"):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return {"ok": True, **_get_settings()}
    _write_secure_json(path, _dingtalk_candidate(args))
    return {"ok": True, **_get_settings()}


def _dingtalk_candidate(args):
    """Validate the form without touching the live alert destination."""
    current = _read_json(CONFIG_DIR / "dingtalk.json")
    webhook = str(args.get("webhook") or "").strip()
    if webhook:
        parsed = urlparse(webhook)
        if parsed.scheme != "https" or parsed.netloc != "oapi.dingtalk.com" or not parsed.path.startswith("/robot/send"):
            raise ValueError("Webhook 必须为钉钉官方地址（https://oapi.dingtalk.com/robot/send?...）")
    else:
        webhook = current.get("webhook") or ""

    if args.get("clearSecret"):
        secret = ""
    else:
        new_sec = str(args.get("secret") or "").strip()
        secret = new_sec if new_sec else (current.get("secret") or "")

    enabled = bool(args.get("enabled", current.get("enabled")))
    if enabled and not webhook:
        raise ValueError("启用钉钉推送前，请先填写机器人 Webhook 地址")

    keyword = str(args.get("keyword", current.get("keyword")) or "").strip()[:40]
    return {"enabled": enabled, "webhook": webhook, "secret": secret, "keyword": keyword}


def _send_dingtalk_message(title, markdown_text, require_enabled=False, cfg=None):
    if cfg is None:
        cfg = _read_json(CONFIG_DIR / "dingtalk.json")
    webhook = str(cfg.get("webhook") or "").strip()
    if require_enabled and not cfg.get("enabled"):
        return {"ok": False, "skipped": True}
    if not webhook.startswith(DINGTALK_PREFIX):
        raise FeedError("请先在「工作台设置 → 钉钉推送」中配置机器人 Webhook 地址")
    keyword = str(cfg.get("keyword") or "").strip()
    if keyword and keyword not in title and keyword not in markdown_text:
        title = f"[{keyword}] {title}"
        markdown_text = f"**[{keyword}]**\n\n{markdown_text}"

    url = webhook
    secret = str(cfg.get("secret") or "").strip()
    if secret:
        ts = str(int(time.time() * 1000))
        to_sign = f"{ts}\n{secret}".encode("utf-8")
        digest = hmac.new(secret.encode("utf-8"), to_sign, digestmod=hashlib.sha256).digest()
        sign = quote_plus(base64.b64encode(digest).decode("utf-8"))
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}timestamp={ts}&sign={sign}"

    body = json.dumps({
        "msgtype": "markdown",
        "markdown": {"title": title[:80], "text": markdown_text[:2000]},
    }, ensure_ascii=False).encode("utf-8")
    req = Request(url, data=body, headers={"Content-Type": "application/json; charset=utf-8"}, method="POST")
    try:
        with urlopen(req, timeout=8) as resp:
            reply = json.load(resp)
    except (HTTPError, URLError, TimeoutError, ValueError, OSError):
        raise FeedError("钉钉接口连接失败，请检查网络与 Webhook 地址") from None
    if reply.get("errcode") != 0:
        raise FeedError("钉钉返回错误：" + str(reply.get("errmsg") or reply.get("errcode"))[:120])
    return {"ok": True}


def _clear_bar_cache():
    with _CACHE_LOCK:
        _BAR_CACHE.clear()


def _cached_load(source, symbol, period, before, refresh):
    key = (source, symbol, period, before)
    ttl = 600.0 if before is not None else _PERIOD_TTL.get(period, 30.0)
    if not refresh:
        now = time.monotonic()
        with _CACHE_LOCK:
            hit = _BAR_CACHE.get(key)
            if hit and now - hit[0] < ttl:
                _BAR_CACHE.move_to_end(key)
                return hit[1]
            inflight = _INFLIGHT.get(key)
            if inflight is None:
                ev = threading.Event()
                inflight = [ev, None, None]
                _INFLIGHT[key] = inflight
                leader = True
            else:
                leader = False
        if not leader:
            inflight[0].wait(timeout=15.0)
            if inflight[2] is not None:
                raise inflight[2]
            if inflight[1] is not None:
                return inflight[1]
            return load(source, symbol, period, before, False)
        try:
            res = load(source, symbol, period, before, False)
            with _CACHE_LOCK:
                _BAR_CACHE[key] = (time.monotonic(), res)
                _BAR_CACHE.move_to_end(key)
                while len(_BAR_CACHE) > _CACHE_MAX:
                    _BAR_CACHE.popitem(last=False)
                inflight[1] = res
            return res
        except Exception as exc:
            inflight[2] = exc
            raise
        finally:
            with _CACHE_LOCK:
                _INFLIGHT.pop(key, None)
            inflight[0].set()

    res = load(source, symbol, period, before, True)
    # 局部刷新返回最新 1~3 根 K 线时，顺手回填主缓存尾部，保持后续整图读取既快又新
    full_key = (source, symbol, period, None)
    new_bars = res.get("bars") or []
    if new_bars:
        with _CACHE_LOCK:
            hit = _BAR_CACHE.get(full_key)
            if hit and isinstance(hit[1], dict) and hit[1].get("bars"):
                merged = {b["timestamp"]: b for b in hit[1]["bars"]}
                for nb in new_bars:
                    merged[nb["timestamp"]] = nb
                bars_sorted = [merged[t] for t in sorted(merged)][-600:]
                _BAR_CACHE[full_key] = (time.monotonic(), {**hit[1], "bars": bars_sorted})
                _BAR_CACHE.move_to_end(full_key)
    return res


_FX_CACHE = {"ts": 0.0, "rates": {"USD": 1.0, "CNY": 7.20, "HKD": 7.78}}
_FX_LOCK = threading.Lock()


def _get_fx_rates():
    """Return live FX rates relative to 1 USD (cached 60s via Sina Forex)."""
    now_m = time.monotonic()
    with _FX_LOCK:
        if now_m - _FX_CACHE["ts"] < 60.0 and _FX_CACHE["ts"] > 0:
            return dict(_FX_CACHE["rates"])
    rates = dict(_FX_CACHE["rates"])
    try:
        txt = _fetch_text(
            "https://hq.sinajs.cn/list=fx_susdcny,fx_shkdcny",
            {"Referer": "https://finance.sina.com.cn/"},
            encoding="gbk",
        )
        usdcny = None
        hkdcny = None
        for line in txt.splitlines():
            if '="' not in line:
                continue
            lhs, rhs = line.split('="', 1)
            parts = rhs.rstrip('"; \r\n').split(",")
            if len(parts) < 9:
                continue
            try:
                px = float(parts[8]) if float(parts[8]) > 0 else float(parts[1])
            except (TypeError, ValueError):
                continue
            if px <= 0:
                continue
            if "usdcny" in lhs:
                usdcny = px
            elif "hkdcny" in lhs:
                hkdcny = px
        if usdcny and 4.0 < usdcny < 12.0:
            rates["CNY"] = round(usdcny, 4)
            if hkdcny and 0.5 < hkdcny < 1.5:
                rates["HKD"] = round(usdcny / hkdcny, 4)
        with _FX_LOCK:
            _FX_CACHE["ts"] = now_m
            _FX_CACHE["rates"] = dict(rates)
    except Exception:
        with _FX_LOCK:
            _FX_CACHE["ts"] = now_m - 45.0  # retry soon
    return rates


_AUCTION_TRACE = {}
_AUCTION_TRACE_DAY = ""
_AUCTION_LOCK = threading.Lock()
_QT_META_CACHE = {}  # qt_code -> (name, pre_close)


def _record_auction_point(code, day_str, hhmm, prev_px, price):
    global _AUCTION_TRACE_DAY
    with _AUCTION_LOCK:
        if _AUCTION_TRACE_DAY != day_str:
            _AUCTION_TRACE.clear()
            _AUCTION_TRACE_DAY = day_str
        pts = _AUCTION_TRACE.setdefault(code, [])
        if pts and pts[-1][0] == hhmm:
            pts[-1] = (hhmm, price)
        else:
            pts.append((hhmm, price))
            if len(pts) > 30:
                del pts[:-30]
        spark = ([prev_px] if prev_px > 0 else []) + [p for _, p in pts]
        return spark


def _get_auction_trace(code):
    today = datetime.now().strftime("%Y%m%d")
    with _AUCTION_LOCK:
        if _AUCTION_TRACE_DAY != today:
            return []
        return list(_AUCTION_TRACE.get(code) or [])


def _batch_quotes(args):
    """Sequential chunks bound provider request sizes without creating an extra worker pool."""
    raw_items = args.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        return {"quotes": {}, "ts": int(time.time() * 1000)}

    reg = load_custom_registry()
    custom_items = reg.get("items") if isinstance(reg.get("items"), dict) else {}
    prefs = load_source_prefs()
    crypto_mode = "24h" if str(args.get("cryptoChangeMode") or "utc0").strip().lower() == "24h" else "utc0"
    quotes = {}
    chunk_size = 80
    for offset in range(0, len(raw_items), chunk_size):
        quotes.update(_quote_chunk(raw_items[offset:offset + chunk_size], custom_items, prefs, crypto_mode))
    return {"quotes": quotes, "fxRates": _get_fx_rates(), "ts": int(time.time() * 1000)}


_EARNINGS_US_KINDS = {"alpaca"}
_EARNINGS_CN_KINDS = {"ashare", "sina", "tencent"}


def _earnings_dates(args):
    """Next earnings date for watchlist stocks. Only US and A-share sources are looked up."""
    raw_items = args.get("items")
    if not isinstance(raw_items, list):
        raise ValueError("自选列表格式无效")
    reg = load_custom_registry()
    custom_items = reg.get("items") if isinstance(reg.get("items"), dict) else {}
    entries = []
    for raw in raw_items[:market_earnings.MAX_SYMBOLS]:
        if not isinstance(raw, dict):
            continue
        key, source, symbol = raw.get("key"), raw.get("source"), raw.get("symbol")
        if not all(isinstance(v, str) and 0 < len(v) <= 80 for v in (key, source, symbol)):
            continue
        item = custom_items.get(source)
        kind = item.get("kind") if isinstance(item, dict) else source
        sym = symbol.strip().upper()
        if kind in _EARNINGS_US_KINDS or (kind == "yahoo" and re.fullmatch(r"[A-Z]{1,5}(?:[.-][A-Z])?", sym)):
            entries.append((key, "us", sym.replace("-", ".")))
        elif kind in _EARNINGS_CN_KINDS and re.fullmatch(r"(?:SH|SZ|BJ)?\d{6}", sym):
            if sym in ("SH000001", "SZ399001", "SZ399006", "SH000300", "SH000688"):
                continue  # indices have no earnings
            entries.append((key, "cn", sym))
    return market_earnings.for_symbols(entries)


def _finite_quote_number(value, default=None):
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return default
    return number if math.isfinite(number) else default


def _local_quote_time(value, zone):
    digits = re.sub(r"[^0-9]","",str(value or ""))
    if len(digits) != 14:
        return None
    try:
        return int(datetime.strptime(digits, "%Y%m%d%H%M%S").replace(tzinfo=ZoneInfo(zone)).timestamp()*1000)
    except (OverflowError, ValueError):
        return None


def _stock_print(parts, mainland):
    """Only use a dated trade for fills. Indicative prices, bids and prior closes are display-only."""
    ts = _local_quote_time(parts[30] if len(parts)>30 else "", "Asia/Shanghai" if mainland else "Asia/Hong_Kong")
    info = {"exchangeAt":ts, "printType":"indicative"}
    if not ts:
        return info
    if mainland and len(parts)>48:
        lo, ref, hi = (_finite_quote_number(parts[i],0) for i in (48,4,47))
        if 0 < lo < ref < hi:
            info.update(lower=str(lo),upper=str(hi))
    if not (_finite_quote_number(parts[3],0)>0 and _finite_quote_number(parts[6],0)>0):
        return info
    info["printType"] = "trade"
    if mainland:
        minute = int(parts[30][8:12]) if parts[30][:14].isdigit() else 0
        opening = _finite_quote_number(parts[5],0)
        if 925 <= minute < 930 and opening>0:
            info.update(printType="openPrint", printPrice=opening)
        elif minute == 1500:
            info.update(printType="closePrint")
        elif minute < 930 or minute >= 1457:
            info.update(printType="indicative")
    return info


def _us_quote_time(value):
    try:
        stamp = datetime.fromisoformat(str(value or "")[:26].replace("Z","+00:00"))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=ZoneInfo("UTC"))
        return int(stamp.timestamp()*1000)
    except (ValueError,OverflowError):
        return None


def _quote_chunk(raw_items, custom_items, prefs, crypto_mode):

    qt_codes = {}      # qt_code -> list of "source:symbol"
    alpaca_syms = {}   # sym -> list of "source:symbol"
    binance_syms = {}  # BTCUSDT -> list of "source:symbol"
    okx_syms = {}      # ETH-USDT -> list of "source:symbol"
    kraken_syms = {}   # XBTUSD -> list of "source:symbol"
    coinbase_syms = {} # BTC-USD -> list of "source:symbol"
    sina_fx = {}       # fx_susdcny -> list of "source:symbol"
    sina_metal = {}    # hf_XAU / nf_AU0 -> list of "source:symbol"
    ci_syms = {}       # BTC.D -> list of "source:symbol"

    for entry in raw_items:
        if not isinstance(entry, dict):
            continue
        src = str(entry.get("source") or "").strip()
        sym = str(entry.get("symbol") or "").strip().upper()
        if not src or not sym:
            continue
        key = f"{src}:{sym}"
        item_cfg = custom_items.get(src) if isinstance(custom_items.get(src), dict) else None
        kind = item_cfg.get("kind") if item_cfg else src

        if kind in ("ashare", "sina", "tencent"):
            if re.fullmatch(r"\d{6}", sym):
                mkt = "sh" if sym.startswith("6") else "sz" if sym[0] in "023" else None
                if mkt:
                    qt_codes.setdefault(mkt + sym, []).append(key)
            elif re.fullmatch(r"(SH|SZ)\d{6}", sym):
                qt_codes.setdefault(sym.lower(), []).append(key)
        elif kind == "hkstock":
            s = sym.replace(".HK", "")
            code = ("hk" + s.zfill(5)) if s.isdigit() and len(s) <= 5 else ("hk" + s if s in ("HSI", "HSCEI", "HSTECH") else None)
            if code:
                qt_codes.setdefault(code, []).append(key)
        elif kind == "alpaca":
            if re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,11}", sym):
                alpaca_syms.setdefault(sym, []).append(key)
        elif kind == "forex":
            pair = normalize_forex_symbol(sym)
            if re.fullmatch(r"[A-Z]{6}", pair):
                sina_fx.setdefault("fx_s" + pair.lower(), []).append(key)
        elif kind == "metal":
            msym = normalize_metal_symbol(sym)
            if re.fullmatch(r"[A-Z]{1,2}\d{1,4}", msym):
                sina_metal.setdefault("nf_" + msym, []).append(key)
            elif re.fullmatch(r"[A-Z]{1,4}", msym):
                sina_metal.setdefault("hf_" + msym, []).append(key)
        elif kind == "crypto_index":
            csym = normalize_crypto_index_symbol(sym)
            if csym in ("BTC.D", "ETH.D", "TOTAL", "TOTAL2", "TOTAL3", "STABLE.C", "STABLE.C.D"):
                ci_syms.setdefault(csym, []).append(key)
        elif kind == "binance":
            nsym = normalize_crypto_symbol(sym)
            if "/" in nsym:
                base, quote = nsym.split("/", 1)
                binance_syms.setdefault(base + quote, []).append(key)
        elif kind == "okx":
            nsym = normalize_crypto_symbol(sym)
            if "/" in nsym:
                base, quote = nsym.split("/", 1)
                okx_syms.setdefault(f"{base}-{quote}", []).append(key)
        elif kind == "kraken":
            nsym = normalize_crypto_symbol(sym)
            if "/" in nsym:
                base, quote = nsym.split("/", 1)
                pair = ("XBT" if base == "BTC" else base) + quote
                kraken_syms.setdefault(pair, []).append(key)
        elif kind == "coinbase":
            nsym = normalize_crypto_symbol(sym)
            if "/" in nsym:
                coinbase_syms.setdefault(nsym.replace("/", "-"), []).append(key)

    quotes = {}
    q_lock = threading.Lock()

    def put(keys, price, prev=None, pct=None, name=None, session=None, reg_price=None, reg_pct=None, auction=None, auction_spark=None, stock=None):
        p = _finite_quote_number(price)
        if p is None or p <= 0:
            return
        pv = _finite_quote_number(prev)
        pc = _finite_quote_number(pct)
        rec = {"price": p}
        if stock:
            rec.update(stock)
        if pv is not None and pv > 0:
            rec["prev"] = pv
            if pc is None:
                pc = _finite_quote_number((p / pv - 1.0) * 100.0)
        if pc is not None:
            rec["pct"] = pc
        if name:
            rec["name"] = name
        # 始终显式下发 session（正常开盘后下发空串 ""），避免前端残留「待开 / 竞价 / 盘前」旧标签
        rec["session"] = session or ""
        if auction:
            rec["auction"] = auction
        if auction_spark:
            rec["auctionSpark"] = auction_spark
        rp = _finite_quote_number(reg_price)
        if rp is not None and rp > 0:
            rec["regPrice"] = rp
        rpc = _finite_quote_number(reg_pct)
        if rpc is not None:
            rec["regPct"] = rpc
        with q_lock:
            for k in keys:
                quotes[k] = rec

    def _fnum(val):
        return _finite_quote_number(val, 0.0)

    def fetch_qt():
        if not qt_codes:
            return
        try:
            url = "https://qt.gtimg.cn/q=" + ",".join(qt_codes.keys())
            txt = _fetch_text(url, {"Referer": "https://gu.qq.com/"}, encoding="gbk")
            for line in txt.splitlines():
                if '="' not in line:
                    continue
                lhs, rhs = line.split('="', 1)
                code = lhs.split("_")[-1].strip()
                keys = qt_codes.get(code)
                if not keys:
                    continue
                parts = rhs.rstrip('"; \r\n').split("~")
                cname = re.sub(r"\s+", "", parts[1]) if len(parts) > 1 and parts[1] else None
                if len(parts) <= 4:
                    continue
                now_px = _fnum(parts[3])
                prev_px = _fnum(parts[4])
                open_px = _fnum(parts[5]) if len(parts) > 5 else 0.0
                bid1 = _fnum(parts[9]) if len(parts) > 9 else 0.0
                bid1v = int(_fnum(parts[10])) if len(parts) > 10 else 0
                bid2v = int(_fnum(parts[12])) if len(parts) > 12 else 0
                ask1 = _fnum(parts[19]) if len(parts) > 19 else 0.0
                ask2v = int(_fnum(parts[22])) if len(parts) > 22 else 0
                ts_raw = parts[30] if len(parts) > 30 else ""
                pct_raw = parts[32] if len(parts) > 32 else None

                session = ""
                auction = None
                auction_spark = None
                is_cn_code = code.startswith(("sh", "sz", "bj"))
                eff_px = now_px if now_px > 0 else (bid1 if bid1 > 0 else (ask1 if ask1 > 0 else prev_px))
                if is_cn_code and len(ts_raw) >= 14 and ts_raw[:14].isdigit():
                    day_str = ts_raw[:8]
                    hhmmss = int(ts_raw[8:14])
                    t_fmt = f"{ts_raw[8:10]}:{ts_raw[10:12]}:{ts_raw[12:14]}"
                    if 90000 <= hhmmss < 91500 and open_px <= 0:
                        session = "待竞价"
                    elif 91500 <= hhmmss < 92500 or (91500 <= hhmmss < 93000 and open_px <= 0):
                        session = "竞价"
                    elif 92500 <= hhmmss < 93000 and open_px > 0:
                        session = "待开"
                    elif 145700 <= hhmmss < 150000:
                        session = "尾盘竞价"
                    if session in ("竞价", "待开", "尾盘竞价"):
                        auction = {
                            "matchedVol": bid1v,
                            "unmatchedBid": bid2v,
                            "unmatchedAsk": ask2v,
                            "bid1": bid1,
                            "ask1": ask1,
                            "time": t_fmt,
                        }
                        if eff_px > 0:
                            auction_spark = _record_auction_point(code, day_str, t_fmt[:5], prev_px, eff_px)
                eff_pct = ((eff_px / prev_px - 1.0) * 100.0) if (session and eff_px > 0 and prev_px > 0) else pct_raw
                if prev_px > 0:
                    _QT_META_CACHE[code] = (cname or "", prev_px)
                put(keys, eff_px, prev_px if prev_px > 0 else None, eff_pct, name=cname, session=session, auction=auction, auction_spark=auction_spark, stock=_stock_print(parts, is_cn_code))
        except Exception:
            pass

    def _parse_us_ext_label(ext_time_str):
        """Infer 盘前 / 盘后 / 夜盘 from Sina EST/EDT timestamp like 'Dec 07 10:15PM EST'."""
        m = re.search(r"(\d{1,2}):(\d{2})\s*(AM|PM)", str(ext_time_str or ""), re.I)
        if not m:
            return "盘外"
        h = int(m.group(1)) % 12
        if m.group(3).upper() == "PM":
            h += 12
        mins = h * 60 + int(m.group(2))
        if 4 * 60 <= mins < 9 * 60 + 30:
            return "盘前"
        if 16 * 60 <= mins < 20 * 60:
            return "盘后"
        return "夜盘"

    def _parse_us_ts_minutes(ts_str):
        m = re.search(r"([A-Za-z]{3})\s+(\d{1,2})\s+(\d{1,2}):(\d{2})\s*(AM|PM)", str(ts_str or ""), re.I)
        if not m:
            return None
        months = {"JAN": 1, "FEB": 2, "MAR": 3, "APR": 4, "MAY": 5, "JUN": 6,
                  "JUL": 7, "AUG": 8, "SEP": 9, "OCT": 10, "NOV": 11, "DEC": 12}
        mon = months.get(m.group(1).upper())
        if not mon:
            return None
        day = int(m.group(2))
        h = int(m.group(3)) % 12 + (12 if m.group(5).upper() == "PM" else 0)
        return (mon, day, h * 60 + int(m.group(4)))

    def fetch_alpaca():
        if not alpaca_syms:
            return
        covered = set()
        # 优先使用新浪美股批量接口：1 次请求 ~50ms，完整包含盘前/盘后/夜盘实时成交价
        try:
            sina_list = ",".join("gb_" + s.lower().replace(".", "$") for s in alpaca_syms.keys())
            txt = _fetch_text("https://hq.sinajs.cn/list=" + sina_list, {"Referer": "https://finance.sina.com.cn/"}, encoding="gbk")
            for line in txt.splitlines():
                if '="' not in line:
                    continue
                lhs, rhs = line.split('="', 1)
                raw_code = lhs.split("gb_")[-1].strip().upper().replace("$", ".")
                keys = alpaca_syms.get(raw_code)
                if not keys:
                    continue
                parts = rhs.rstrip('"; \r\n').split(",")
                if len(parts) < 27:
                    continue
                reg_p = parts[1]
                reg_pct = parts[2]
                prev_c = parts[26]
                ext_p = parts[21]
                ext_pct = parts[22]
                ext_t = parts[24]
                reg_t = parts[25]
                try:
                    ext_val = float(ext_p)
                    reg_val = float(reg_p)
                except (TypeError, ValueError):
                    continue
                if reg_val <= 0:
                    continue
                t_ext = _parse_us_ts_minutes(ext_t)
                t_reg = _parse_us_ts_minutes(reg_t)
                use_ext = ext_val > 0 and bool(t_ext) and (not t_reg or t_ext > t_reg)
                if use_ext:
                    sess = _parse_us_ext_label(ext_t)
                    put(keys, ext_val, reg_val, ext_pct, session=sess, reg_price=reg_val, reg_pct=reg_pct)
                else:
                    ts = None
                    if t_reg:
                        zone = ZoneInfo("America/New_York")
                        month, day, minute = t_reg
                        try:
                            ts = int(datetime(datetime.now(zone).year,month,day,minute//60,minute%60,tzinfo=zone).timestamp()*1000)
                        except ValueError:
                            pass
                    put(keys, reg_val, prev_c, reg_pct, session="",stock={"exchangeAt":ts,"printType":"trade"})
                covered.add(raw_code)
        except Exception:
            pass

        missing = {sym: keys for sym, keys in alpaca_syms.items() if sym not in covered}
        if not missing:
            return
        try:
            use_local_paper_key()
            api_key, secret = credentials()
            feed = prefs.get("alpaca_feed") if prefs.get("alpaca_feed") in ("iex", "sip") else "iex"
            snap = get_json(
                "https://data.alpaca.markets/v2/stocks/snapshots",
                {"symbols": ",".join(missing.keys()), "feed": feed},
                {"APCA-API-KEY-ID": api_key, "APCA-API-SECRET-KEY": secret},
            )
            if isinstance(snap, dict):
                for sym, keys in missing.items():
                    d = snap.get(sym)
                    if not isinstance(d, dict):
                        continue
                    price = (d.get("latestTrade") or {}).get("p") or (d.get("dailyBar") or {}).get("c")
                    prev = (d.get("prevDailyBar") or {}).get("c")
                    trade = d.get("latestTrade") or {}
                    put(keys, price, prev, None, stock={"exchangeAt":_us_quote_time(trade.get("t")),
                                                       "printType":"trade" if trade.get("p") else "indicative"})
        except Exception:
            pass

    def fetch_binance():
        if not binance_syms:
            return
        try:
            payload = json.dumps(list(binance_syms.keys()), separators=(",", ":"))
            endpoint = "24hr" if crypto_mode == "24h" else "tradingDay"
            arr = get_json(f"https://data-api.binance.vision/api/v3/ticker/{endpoint}", {"symbols": payload})
            if isinstance(arr, list):
                for r in arr:
                    keys = binance_syms.get(r.get("symbol"))
                    if keys:
                        put(keys, r.get("lastPrice"), r.get("openPrice"), r.get("priceChangePercent"))
        except Exception:
            pass

    def fetch_okx():
        open_key = "open24h" if crypto_mode == "24h" else "sodUtc0"
        for inst_id, keys in okx_syms.items():
            try:
                raw = get_json("https://www.okx.com/api/v5/market/ticker", {"instId": inst_id})
                row = (raw.get("data") or [None])[0]
                if isinstance(row, dict):
                    put(keys, row.get("last"), row.get(open_key) or row.get("open24h"), None)
            except Exception:
                pass

    def fetch_kraken():
        if not kraken_syms:
            return
        try:
            raw = get_json("https://api.kraken.com/0/public/Ticker", {"pair": ",".join(kraken_syms.keys())})
            res = raw.get("result") or {}
            for k_pair, row in res.items():
                if not isinstance(row, dict):
                    continue
                price = (row.get("c") or [None])[0]
                prev = row.get("o")
                norm = k_pair.replace("XXBT", "XBT").replace("XETH", "ETH").replace("ZUSD", "USD")
                keys = kraken_syms.get(k_pair) or kraken_syms.get(norm)
                if keys:
                    put(keys, price, prev, None)
        except Exception:
            pass

    def fetch_coinbase():
        for prod, keys in coinbase_syms.items():
            try:
                raw = get_json(f"https://api.exchange.coinbase.com/products/{prod}/ticker", {})
                if isinstance(raw, dict):
                    put(keys, raw.get("price"), None, None)
            except Exception:
                pass

    def fetch_sina_fx_metal():
        all_codes = list(sina_fx.keys()) + list(sina_metal.keys())
        if not all_codes:
            return
        try:
            txt = _fetch_text("https://hq.sinajs.cn/list=" + ",".join(all_codes),
                              {"Referer": "https://finance.sina.com.cn/"}, encoding="gbk")
            for line in txt.splitlines():
                if '="' not in line:
                    continue
                lhs, rhs = line.split('="', 1)
                code = lhs.split("hq_str_")[-1].strip()
                parts = rhs.rstrip('"; \r\n').split(",")
                if code in sina_fx and len(parts) >= 11:
                    # fx_s: [time, bid, ask, prev_close, ..., last(8), name(9), pct(10)]
                    p = parts[8] if parts[8] else parts[1]
                    put(sina_fx[code], p, parts[3], parts[10])
                elif code in sina_metal:
                    if code.startswith("hf_") and len(parts) >= 8:
                        # hf_: [last(0), ..., prev_close(7)]
                        put(sina_metal[code], parts[0], parts[7], None)
                    elif code.startswith("nf_") and len(parts) >= 11:
                        # nf_: [name(0), ..., last(8), ..., prev_settle(10)]
                        put(sina_metal[code], parts[8], parts[10], None)
        except Exception:
            pass

    def fetch_crypto_index():
        if not ci_syms:
            return
        try:
            data = fetch_crypto_index_quotes()
            for csym, keys in ci_syms.items():
                row = data.get(csym)
                if isinstance(row, dict):
                    put(keys, row.get("price"), row.get("prev"), None)
        except Exception:
            pass

    tasks = [fn for fn, active in (
        (fetch_qt, bool(qt_codes)),
        (fetch_alpaca, bool(alpaca_syms)),
        (fetch_binance, bool(binance_syms)),
        (fetch_okx, bool(okx_syms)),
        (fetch_kraken, bool(kraken_syms)),
        (fetch_coinbase, bool(coinbase_syms)),
        (fetch_sina_fx_metal, bool(sina_fx) or bool(sina_metal)),
        (fetch_crypto_index, bool(ci_syms)),
    ) if active]

    if len(tasks) == 1:
        tasks[0]()
    elif tasks:
        with ThreadPoolExecutor(max_workers=len(tasks)) as ex:
            futs = [ex.submit(fn) for fn in tasks]
            for f in futs:
                try:
                    f.result(timeout=6.0)
                except Exception:
                    pass

    return quotes


# Only market-wide requests. User symbols, watchlists and holdings never enter a ranking.
_CAP_FILTERS = {
    "ashare": "m:0 t:6,m:0 t:80,m:1 t:2,m:1 t:23",
    "hkstock": "m:128 t:3,m:128 t:4,m:128 t:1,m:128 t:2",
}
_CAP_LOCKS = {key: threading.Lock() for key in _CAP_FILTERS}
_CAP_CACHE = {}
_CAP_TTL = 300
_CAP_MAX_AGE = 86400


def _cap_rows(market, rows, provider):
    """Rank one provider's market-cap column. Never mix providers, currencies or units."""
    if isinstance(rows, dict):
        rows = list(rows.values())
    if not isinstance(rows, list):
        return []
    cn = market == "ashare"
    unique = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        if provider == "eastmoney":
            symbol, name, value = row.get("f12"), row.get("f14"), row.get("f20")
        else:
            symbol = row.get("code") if cn else row.get("symbol")
            name = row.get("cname") or row.get("name")
            value = row.get("mktcap" if cn else "market_value")
        code = str(symbol or "").strip()
        if not cn and re.fullmatch(r'[0-9]{1,5}', code):
            code = code.zfill(5)
        pattern = r'(?:60[0135]|688|00[0-3]|30[01])[0-9]{3}' if cn else r'[0-9]{5}'
        if not re.fullmatch(pattern,code) or code == '00000':
            continue
        cap = _finite_quote_number(value)
        if not cap or cap <= 0 or isinstance(value,bool) or not isinstance(name,str):
            continue
        name = name.strip()
        if not name or name in ("-", "--", code):
            continue
        if code not in unique or cap > unique[code][0]:
            unique[code] = (cap, name[:60])
    # Some backup endpoints silently ignore an unsupported sort column. Reject such a sample.
    if provider == "sina":
        caps = [v[0] for v in unique.values()]
        if any(a < b for a,b in zip(caps, caps[1:])):
            return []
    codes = sorted(unique, key=lambda k: (-unique[k][0], k))[:10]
    return [{"source":market, "symbol":k, "name":unique[k][1],
             "exchange":("上交所" if k.startswith("6") else "深交所") if cn else "港交所"}
            for k in codes]


def _fetch_cap_ranking(market, provider):
    if provider == "eastmoney":
        data = get_json("https://push2.eastmoney.com/api/qt/clist/get", {
            "pn":1, "pz":50, "po":1, "np":1, "fltt":2, "invt":2, "fid":"f20",
            "fs":_CAP_FILTERS[market], "fields":"f12,f13,f14,f20",
            "ut":"bd1d9ddb04089700cf9c27f6f7426281",
        }, {"Referer":"https://quote.eastmoney.com/"}, timeout=3)
        items = data.get("data") if isinstance(data,dict) else None
        rows = items.get("diff") if isinstance(items,dict) else []
    else:
        cn = market == "ashare"
        endpoint = "getHQNodeData" if cn else "getHKStockData"
        rows = get_json("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center."+endpoint, {
            "page":1, "num":50, "sort":"mktcap" if cn else "market_value",
            "asc":0, "node":"hs_a" if cn else "qbgg_hk",
        }, {"Referer":"https://finance.sina.com.cn/"}, timeout=3, fallback_encoding="gb18030")
    return _cap_rows(market, rows, provider)


def _stock_ranking(args):
    market = args.get("market")
    if not isinstance(market,str) or market not in _CAP_FILTERS:
        raise ValueError("不支持的股票市场")
    with _CAP_LOCKS[market]:
        saved_at, saved = _CAP_CACHE.get(market, (0, None))
        if saved and time.monotonic()-saved_at < _CAP_TTL:
            return saved
        for provider, label in (("eastmoney","东方财富"),("sina","新浪财经")):
            try:
                items = _fetch_cap_ranking(market,provider)
            except (FeedError,ValueError,OSError):
                continue
            if not items:
                continue
            result = {"items":items, "provider":label, "fetchedAt":int(time.time()*1000), "stale":False}
            _CAP_CACHE[market] = (time.monotonic(),result)
            return result
        if saved and time.monotonic()-saved_at <= _CAP_MAX_AGE:
            return dict(saved, stale=True)
        return {"items":[]}


def _search_ashare(args):
    """Search沪深 A-share stocks by Chinese name, pinyin initials, or 6-digit code (~85ms via Tencent Smartbox)."""
    q = str(args.get("q") or "").strip()[:32]
    if not q:
        return {"items": []}
    url = "https://smartbox.gtimg.cn/s3/?v=2&t=gp&c=1&q=" + quote_plus(q)
    try:
        txt = _fetch_text(url, {"Referer": "https://gu.qq.com/"})
    except FeedError:
        return {"items": []}
    m = re.search(r'v_hint="(.*)"', txt, re.S)
    if not m or not m.group(1) or m.group(1) == "N":
        return {"items": []}
    try:
        decoded = json.loads('"' + m.group(1).replace("\\'", "'") + '"')
    except ValueError:
        decoded = m.group(1)
    items = []
    seen = set()
    for row in decoded.split("^"):
        parts = row.split("~")
        if len(parts) < 5:
            continue
        mkt, code, name, pinyin, kind = parts[0].lower(), parts[1].strip(), parts[2].strip(), parts[3].strip(), parts[4].strip()
        if mkt not in ("sh", "sz") or not re.fullmatch(r"\d{6}", code) or code[0] not in "0236":
            continue
        if not kind.upper().startswith("GP"):
            continue
        if code in seen:
            continue
        seen.add(code)
        items.append({
            "symbol": code,
            "name": name,
            "pinyin": pinyin,
            "exchange": "上交所" if mkt == "sh" else "深交所",
        })
        if len(items) >= 10:
            break
    return {"items": items}


_CRYPTO_DIR_LOCK = threading.Lock()
_CRYPTO_DIR_CACHE = {}  # exchange -> (monotonic_ts, list of (base, quote, pair))
_CRYPTO_CN_NAMES = {
    "BTC": "比特币 Bitcoin", "ETH": "以太坊 Ethereum", "SOL": "Solana", "BNB": "币安币 BNB",
    "XRP": "瑞波币 Ripple", "DOGE": "狗狗币 Dogecoin", "ADA": "艾达币 Cardano", "TRX": "波场 TRON",
    "AVAX": "雪崩 Avalanche", "LINK": "Chainlink", "DOT": "波卡 Polkadot", "TON": "Toncoin",
    "SHIB": "柴犬币 Shiba", "SUI": "Sui", "PEPE": "Pepe", "LTC": "莱特币 Litecoin",
    "BCH": "比特现金", "UNI": "Uniswap", "NEAR": "NEAR", "APT": "Aptos", "FIL": "Filecoin",
    "ARB": "Arbitrum", "OP": "Optimism", "AAVE": "Aave", "ATOM": "Cosmos", "ZEC": "大零币 Zcash",
    "TAO": "Bittensor", "WLD": "Worldcoin", "ENA": "Ethena", "ONDO": "Ondo", "TIA": "Celestia",
    "INJ": "Injective", "SEI": "Sei", "RENDER": "Render", "FET": "Fetch.ai", "TRUMP": "TRUMP",
    "HYPE": "Hyperliquid", "XLM": "恒星币 Stellar", "HBAR": "Hedera", "ETC": "以太经典",
}
_QUOTE_PRIORITY = {"USDT": 0, "USDC": 1, "USD": 2, "FDUSD": 3, "BTC": 4, "ETH": 5, "BNB": 6}
_STATIC_SEARCH_CATALOG = [
    ("forex", "USDCNY", "美元兑人民币 USD/CNY", "外汇", "usdcny 美元人民币 离岸人民币 汇率"),
    ("forex", "USDCNH", "美元兑离岸人民币 USD/CNH", "外汇", "usdcnh 离岸人民币 汇率"),
    ("forex", "JPYCNY", "日元兑人民币 JPY/CNY", "外汇", "jpycny 日元人民币 汇率"),
    ("forex", "HKDCNY", "港币兑人民币 HKD/CNY", "外汇", "hkdcny 港币人民币 港元 汇率"),
    ("forex", "EURCNY", "欧元兑人民币 EUR/CNY", "外汇", "eurcny 欧元人民币 汇率"),
    ("forex", "GBPCNY", "英镑兑人民币 GBP/CNY", "外汇", "gbpcny 英镑人民币 汇率"),
    ("forex", "AUDCNY", "澳元兑人民币 AUD/CNY", "外汇", "audcny 澳元人民币 汇率"),
    ("forex", "EURUSD", "欧元兑美元 EUR/USD", "外汇", "eurusd 欧元美元"),
    ("forex", "USDJPY", "美元兑日元 USD/JPY", "外汇", "usdjpy 美元日元"),
    ("forex", "GBPUSD", "英镑兑美元 GBP/USD", "外汇", "gbpusd 英镑美元"),
    ("metal", "GOLD", "现货黄金 · 伦敦金", "贵金属", "gold xau xauusd 黄金 现货黄金 伦敦金"),
    ("metal", "XAGUSD", "现货白银 · 伦敦银", "贵金属", "silver xag xagusd 白银 现货白银 伦敦银"),
    ("metal", "CL", "WTI 国际原油", "商品期货", "cl wti usoil crude 原油 美原油 国际原油"),
    ("metal", "OIL", "布伦特原油 Brent", "商品期货", "oil brent ukoil 布伦特原油 布油 原油"),
    ("metal", "SC0", "上海原油主连", "国内期货", "sc0 上海原油 国内原油 原油期货"),
    ("metal", "AU0", "沪金主连", "国内期货", "au0 沪金 黄金期货"),
    ("metal", "AG0", "沪银主连", "国内期货", "ag0 沪银 白银期货"),
    ("metal", "GC", "COMEX 纽约黄金", "商品期货", "gc comex 纽约黄金 黄金期货"),
    ("metal", "SI", "COMEX 纽约白银", "商品期货", "si comex 纽约白银 白银期货"),
    ("metal", "HG", "COMEX 铜", "商品期货", "hg copper 铜 纽约铜"),
    ("metal", "CU0", "沪铜主连", "国内期货", "cu0 沪铜 铜期货"),
    ("metal", "NG", "天然气期货", "商品期货", "ng natgas 天然气"),
    ("crypto_index", "BTC.D", "比特币市占率", "加密指数", "btcd btc.d 比特币市占率"),
    ("crypto_index", "ETH.D", "以太坊市占率", "加密指数", "ethd eth.d 以太坊市占率"),
    ("crypto_index", "TOTAL", "加密货币总市值", "加密指数", "total 加密总市值"),
    ("crypto_index", "TOTAL2", "加密总市值（除 BTC）", "加密指数", "total2 山寨总市值"),
    ("crypto_index", "TOTAL3", "山寨币总市值（除 BTC/ETH）", "加密指数", "total3 山寨总市值"),
    ("crypto_index", "STABLE.C", "稳定币总市值", "加密指数", "stable stable.c 稳定币市值"),
    ("crypto_index", "STABLE.C.D", "稳定币市占率", "加密指数", "stable.d stable.c.d 稳定币占比"),
]


def _get_crypto_directory(exchange):
    now_m = time.monotonic()
    with _CRYPTO_DIR_LOCK:
        hit = _CRYPTO_DIR_CACHE.get(exchange)
        if hit and now_m - hit[0] < 900.0 and hit[1]:
            return hit[1]
    pairs = []
    try:
        if exchange == "binance":
            arr = get_json("https://data-api.binance.vision/api/v3/ticker/price", {})
            if isinstance(arr, list):
                for r in arr:
                    raw_sym = str(r.get("symbol") or "").upper()
                    norm = normalize_crypto_symbol(raw_sym)
                    if "/" in norm:
                        base, quote = norm.split("/", 1)
                        pairs.append((base, quote, norm))
        elif exchange == "okx":
            raw = get_json("https://www.okx.com/api/v5/public/instruments", {"instType": "SPOT"})
            for r in (raw.get("data") or []):
                if r.get("state") not in (None, "live"):
                    continue
                base = str(r.get("baseCcy") or "").upper()
                quote = str(r.get("quoteCcy") or "").upper()
                if base and quote:
                    pairs.append((base, quote, f"{base}/{quote}"))
    except Exception:
        with _CRYPTO_DIR_LOCK:
            old = _CRYPTO_DIR_CACHE.get(exchange)
            return old[1] if old else []
    if pairs:
        with _CRYPTO_DIR_LOCK:
            _CRYPTO_DIR_CACHE[exchange] = (now_m, pairs)
    return pairs


def _search_symbols(args):
    """Unified TradingView-style symbol search across Crypto (Binance/OKX), A-share, HK, US, Forex, Metals."""
    q_raw = str(args.get("q") or "").strip()[:32]
    market = str(args.get("market") or "all").strip().lower()
    if not q_raw:
        return {"items": []}

    q_low = q_raw.lower()
    q_up = q_raw.upper().replace("-", "/").replace("_", "/")
    q_flat = re.sub(r"[/.\-\s]", "", q_up)
    has_cjk = bool(re.search(r"[\u4e00-\u9fff]", q_raw))

    want_binance = market in ("all", "binance")
    want_okx = market in ("all", "okx")
    want_smartbox = market in ("all", "ashare", "hkstock", "alpaca", "yahoo", "tencent", "sina")
    want_static = market in ("all", "forex", "metal", "crypto_index")

    crypto_hits = []
    stock_hits = []
    static_hits = []

    def _run_crypto(exch):
        out = []
        pairs = _get_crypto_directory(exch)
        ex_label = "币安现货" if exch == "binance" else "OKX 现货"
        # 支持按中文名搜加密币（如「以太坊」「比特币」「狗狗币」「大零币」）
        cjk_bases = {b for b, nm in _CRYPTO_CN_NAMES.items() if q_low in nm.lower()} if has_cjk else set()
        for base, quote, pair in pairs:
            q_prio = _QUOTE_PRIORITY.get(quote, 9)
            score = None
            if has_cjk:
                if base in cjk_bases:
                    score = (0, q_prio, base)
            else:
                pair_flat = base + quote
                if "/" in q_up:
                    if pair == q_up:
                        score = (0, q_prio, base)
                    elif pair.startswith(q_up):
                        score = (1, q_prio, base)
                else:
                    if base == q_flat:
                        score = (0, q_prio, base)
                    elif pair_flat == q_flat:
                        score = (0, q_prio, base)
                    elif base.startswith(q_flat):
                        score = (2, q_prio, len(base), base)
                    elif len(q_flat) >= 3 and q_flat in pair_flat:
                        score = (4, q_prio, len(base), base)
            if score is not None:
                out.append((score, {
                    "source": exch,
                    "symbol": pair,
                    "name": _CRYPTO_CN_NAMES.get(base, f"{base} / {quote}"),
                    "exchange": ex_label,
                    "tag": "加密",
                }))
        out.sort(key=lambda x: x[0])
        return out[: (14 if market == exch else 6)]

    def _run_smartbox():
        out = []
        url = "https://smartbox.gtimg.cn/s3/?v=2&t=all&q=" + quote_plus(q_raw)
        try:
            txt = _fetch_text(url, {"Referer": "https://gu.qq.com/"})
        except FeedError:
            return out
        m = re.search(r'v_hint="(.*)"', txt, re.S)
        if not m or not m.group(1) or m.group(1) == "N":
            return out
        try:
            decoded = json.loads('"' + m.group(1).replace("\\'", "'") + '"')
        except ValueError:
            decoded = m.group(1)
        seen = set()
        for idx, row in enumerate(decoded.split("^")):
            parts = row.split("~")
            if len(parts) < 5:
                continue
            mkt, code, name, _py, kind = parts[0].lower(), parts[1].strip(), parts[2].strip(), parts[3].strip(), parts[4].strip().upper()
            if not kind.startswith("GP"):
                continue
            if mkt in ("sh", "sz") and re.fullmatch(r"\d{6}", code) and code[0] in "0236":
                if market not in ("all", "ashare", "tencent", "sina"):
                    continue
                src = market if market in ("tencent", "sina") else "ashare"
                if (src, code) in seen:
                    continue
                seen.add((src, code))
                exact = 0 if (code == q_up or name == q_raw) else 1
                out.append(((exact, idx), {
                    "source": src,
                    "symbol": code,
                    "name": name,
                    "exchange": ("上交所" if mkt == "sh" else "深交所") + " · A 股",
                    "tag": "A 股",
                }))
            elif mkt == "hk" and re.fullmatch(r"\d{5}", code):
                if market not in ("all", "hkstock"):
                    continue
                if ("hkstock", code) in seen:
                    continue
                seen.add(("hkstock", code))
                exact = 0 if (code == q_up.zfill(5) or name == q_raw) else 2
                out.append(((exact, idx), {
                    "source": "hkstock",
                    "symbol": code,
                    "name": name,
                    "exchange": "港交所 · 港股",
                    "tag": "港股",
                }))
            elif mkt == "us":
                if market not in ("all", "alpaca", "yahoo"):
                    continue
                # 过滤场外粉单 (.ps)，保留主流美股 (.oq / .n / .am)
                if code.lower().endswith(".ps"):
                    continue
                ticker = re.sub(r"\.[A-Za-z]+$", "", code).upper()
                if not re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,11}", ticker):
                    continue
                src = "yahoo" if market == "yahoo" else "alpaca"
                if (src, ticker) in seen:
                    continue
                seen.add((src, ticker))
                exact = 0 if (ticker == q_up or name == q_raw) else 1
                out.append(((exact, idx), {
                    "source": src,
                    "symbol": ticker,
                    "name": name,
                    "exchange": "美股 · " + ("Yahoo" if src == "yahoo" else "Alpaca"),
                    "tag": "美股",
                }))
        return out[:14]

    def _run_static():
        out = []
        for src, sym, nm, ex_lbl, kw in _STATIC_SEARCH_CATALOG:
            if market != "all" and src != market:
                continue
            hay = f"{sym} {nm} {kw}".lower()
            if q_low in hay or (len(q_flat) >= 2 and q_flat.lower() in sym.replace(".", "").lower()):
                exact = 0 if (sym.upper() == q_up or q_low in sym.lower()) else 1
                out.append(((exact, sym), {
                    "source": src,
                    "symbol": sym,
                    "name": nm,
                    "exchange": ex_lbl,
                    "tag": ex_lbl,
                }))
        return out[:8]

    tasks = {}
    with ThreadPoolExecutor(max_workers=4) as ex:
        if want_binance:
            tasks["binance"] = ex.submit(_run_crypto, "binance")
        if want_okx:
            tasks["okx"] = ex.submit(_run_crypto, "okx")
        if want_smartbox:
            tasks["smartbox"] = ex.submit(_run_smartbox)
        if want_static:
            tasks["static"] = ex.submit(_run_static)
        for k, fut in tasks.items():
            try:
                res = fut.result(timeout=4.0)
                if k in ("binance", "okx"):
                    crypto_hits.extend(res)
                elif k == "smartbox":
                    stock_hits.extend(res)
                else:
                    static_hits.extend(res)
            except Exception:
                pass

    # 合并排序：精确匹配置顶（英文搜币时加密现货与美股并列靠前，中文/数字搜股时 A 股/港股/贵金属靠前）
    crypto_hits.sort(key=lambda x: x[0])
    stock_hits.sort(key=lambda x: x[0])
    static_hits.sort(key=lambda x: x[0])

    merged = []
    seen_keys = set()

    def _push(seq, limit):
        cnt = 0
        for _, it in seq:
            k = (it["source"], it["symbol"])
            if k in seen_keys:
                continue
            seen_keys.add(k)
            merged.append(it)
            cnt += 1
            if cnt >= limit:
                break

    if has_cjk or re.fullmatch(r"\d{3,6}", q_raw):
        _push(static_hits, 6)
        _push(stock_hits, 14)
        _push(crypto_hits, 6)
    else:
        # 英文代码搜索：完全命中的加密（如 FIL -> FIL/USDT）与美股精确命中优先
        exact_crypto = [x for x in crypto_hits if x[0][0] == 0]
        exact_stock = [x for x in stock_hits if x[0][0] == 0]
        exact_static = [x for x in static_hits if x[0][0] == 0]
        _push(exact_crypto, 6)
        _push(exact_stock, 6)
        _push(exact_static, 4)
        _push(crypto_hits, 12)
        _push(stock_hits, 10)
        _push(static_hits, 6)

    return {"items": merged[:24]}


_TS_CACHE = {}
_TS_LOCK = threading.Lock()


def _fetch_ashare_timeshare(symbol):
    """Fetch A-share intraday timeshare (EastMoney iscr=1 with automatic Tencent minute/query fallback)."""
    raw = str(symbol or "").strip().upper()
    if raw.startswith("SH") and len(raw) == 8 and raw[2:].isdigit():
        mkt_num, qt_code = "1", "sh" + raw[2:]
    elif raw.startswith("SZ") and len(raw) == 8 and raw[2:].isdigit():
        mkt_num, qt_code = "0", "sz" + raw[2:]
    else:
        code = re.sub(r"\D", "", raw)[:6]
        if len(code) != 6:
            raise ValueError("请输入合法的 6 位 A 股代码")
        if code.startswith(("6", "9")):
            mkt_num, qt_code = "1", "sh" + code
        elif code.startswith(("4", "8")):
            mkt_num, qt_code = "0", "bj" + code
        else:
            mkt_num, qt_code = "0", "sz" + code
    secid = f"{mkt_num}.{qt_code[2:]}"

    now_m = time.monotonic()
    with _TS_LOCK:
        hit = _TS_CACHE.get(secid)
        if hit and now_m - hit[0] < 3.0:
            return hit[1]

    now_cn = datetime.now()
    hhmm_now = now_cn.hour * 100 + now_cn.minute
    is_pre_auction_win = 900 <= hhmm_now < 915
    is_call_auction_win = 915 <= hhmm_now <= 930

    def _fetch_em_ts():
        t0 = time.monotonic()
        try:
            url = (
                "https://push2.eastmoney.com/api/qt/stock/trends2/get"
                f"?fields1=f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13"
                f"&fields2=f51,f52,f53,f54,f55,f56,f57,f58&ndays=1&iscr=1&secid={secid}"
            )
            req = Request(url, headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
                "Referer": "https://quote.eastmoney.com/",
            })
            with urlopen(req, timeout=2.5) as r:
                payload = json.loads(r.read().decode("utf-8", errors="replace"))
            data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data, dict):
                raise FeedError("东财分时为空")
            pre_close = float(data.get("preClose") or 0)
            points = []
            for row in (data.get("trends") or []):
                cols = str(row).split(",")
                if len(cols) < 8:
                    continue
                hhmm = cols[0].strip().split(" ")[-1][:5]
                try:
                    px, vol, avg = float(cols[2]), float(cols[5]), float(cols[7])
                except (TypeError, ValueError):
                    continue
                if px <= 0:
                    continue
                points.append({
                    "time": hhmm, "price": px, "avg": avg if avg > 0 else px,
                    "volume": vol, "isAuction": "09:15" <= hhmm <= "09:25",
                })
            health_record("em_ts", True, (time.monotonic() - t0) * 1000.0)
            return {
                "symbol": raw,
                "name": str(data.get("name") or ""),
                "preClose": pre_close if pre_close > 0 else (points[0]["price"] if points else 0),
                "points": points,
                "phase": "pre_auction" if (is_pre_auction_win and not points) else "",
            }
        except Exception:
            health_record("em_ts", False)
            return None

    def _fetch_tx_ts():
        t0 = time.monotonic()
        try:
            url_tx = f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={qt_code}"
            txt = _fetch_text(url_tx, {"Referer": "https://gu.qq.com/"}, encoding="utf-8")
            payload = json.loads(txt)
            node = ((payload.get("data") or {}).get(qt_code)) or {}
            qt_arr = ((node.get("qt") or {}).get(qt_code)) or []
            cname = str(qt_arr[1]).strip() if len(qt_arr) > 1 else ""
            pre_close = float(qt_arr[4]) if (len(qt_arr) > 4 and qt_arr[4]) else 0.0
            raw_rows = ((node.get("data") or {}).get("data")) or []
            points = []
            for hhmm, apx in _get_auction_trace(qt_code):
                points.append({"time": hhmm, "price": apx, "avg": pre_close or apx, "volume": 0.0, "isAuction": True})
            for row in raw_rows:
                cols = str(row).strip().split()
                if len(cols) < 4:
                    continue
                hh = cols[0]
                if len(hh) != 4 or not hh.isdigit():
                    continue
                try:
                    px, vol, amt = float(cols[1]), float(cols[2]), float(cols[3])
                except (TypeError, ValueError):
                    continue
                if px <= 0:
                    continue
                if hh == "0930" and vol == 0 and hhmm_now < 930:
                    continue
                avg_px = (amt / (vol * 100.0)) if (vol > 0 and amt > 0) else px
                if pre_close > 0 and not (pre_close * 0.5 <= avg_px <= pre_close * 1.5):
                    avg_px = px
                points.append({
                    "time": f"{hh[:2]}:{hh[2:]}", "price": px, "avg": avg_px,
                    "volume": vol, "isAuction": False,
                })
            health_record("tx_ts", True, (time.monotonic() - t0) * 1000.0)
            return {
                "symbol": raw,
                "name": cname,
                "preClose": pre_close if pre_close > 0 else (points[0]["price"] if points else 0),
                "points": points,
                "phase": "pre_auction" if (is_pre_auction_win and not points) else "",
            }
        except Exception:
            health_record("tx_ts", False)
            return None

    def _fetch_sina_ts():
        t0 = time.monotonic()
        try:
            url_sn = f"https://cn.finance.sina.com.cn/minline/getMinlineData?symbol={qt_code}&version=7.11.0&dpc=1"
            txt = _fetch_text(url_sn, {"Referer": "https://finance.sina.com.cn/"}, encoding="utf-8")
            payload = json.loads(txt)
            arr = ((payload.get("result") or {}).get("data")) or []
            if not isinstance(arr, list):
                raise FeedError("新浪分时格式异常")
            cname, pre_close = _QT_META_CACHE.get(qt_code, ("", 0.0))
            if pre_close <= 0:
                try:
                    qtxt = _fetch_text(f"https://qt.gtimg.cn/q={qt_code}", {"Referer": "https://gu.qq.com/"}, encoding="gbk")
                    if '="' in qtxt:
                        parts = qtxt.split('="', 1)[1].rstrip('"; \r\n').split("~")
                        if len(parts) > 4:
                            cname = re.sub(r"\s+", "", parts[1]) if parts[1] else cname
                            pre_close = float(parts[4]) if parts[4] else 0.0
                            if pre_close > 0:
                                _QT_META_CACHE[qt_code] = (cname, pre_close)
                except Exception:
                    pass
            points = []
            for hhmm, apx in _get_auction_trace(qt_code):
                points.append({"time": hhmm, "price": apx, "avg": pre_close or apx, "volume": 0.0, "isAuction": True})
            for row in arr:
                if not isinstance(row, dict):
                    continue
                tm = str(row.get("m") or "").strip()
                if len(tm) < 5:
                    continue
                try:
                    px = float(row.get("p") or 0)
                    avg_px = float(row.get("avg_p") or px)
                    vol = float(row.get("v") or 0)
                except (TypeError, ValueError):
                    continue
                if px <= 0:
                    continue
                points.append({
                    "time": tm[:5], "price": px, "avg": avg_px if avg_px > 0 else px,
                    "volume": vol, "isAuction": False,
                })
            if not points and not is_pre_auction_win and not is_call_auction_win:
                raise FeedError("新浪分时暂无数据")
            health_record("sina_ts", True, (time.monotonic() - t0) * 1000.0)
            return {
                "symbol": raw,
                "name": cname,
                "preClose": pre_close if pre_close > 0 else (points[0]["price"] if points else 0),
                "points": points,
                "phase": "pre_auction" if (is_pre_auction_win and not points) else "",
            }
        except Exception:
            health_record("sina_ts", False)
            return None

    # 三源熔断择优：按实时延迟与健康度在 新浪分时 / 腾讯分时 / 东财分时 间自动切换
    # 09:15-09:30 竞价窗口优先东财补齐历史竞价，其余时段优先新浪/腾讯最快的健康源
    ts_fetchers = {"sina_ts": _fetch_sina_ts, "tx_ts": _fetch_tx_ts, "em_ts": _fetch_em_ts}
    order = ["em_ts", "sina_ts", "tx_ts"] if is_call_auction_win else ["sina_ts", "tx_ts", "em_ts"]
    ranked = health_rank(order)
    res = None
    for name in ranked:
        if health_is_open(name):
            continue
        res = ts_fetchers[name]()
        if res is not None:
            break
    if res is None:
        # 全部熔断时做一次兜底重试，防止瞬时网络抖动后永久空图
        for name in order:
            res = ts_fetchers[name]()
            if res is not None:
                break
    if res is None:
        raise FeedError("新浪/腾讯/东方财富分时接口均暂不可用，请稍后重试")

    with _TS_LOCK:
        _TS_CACHE[secid] = (now_m, res)
    return res


def request(args):
    op = args.get("op")
    if isinstance(op, str) and op.startswith("paper_"):
        import paper
        return paper.request(args)
    if op == "batch_quotes":
        return _batch_quotes(args)
    if op == "earnings_dates":
        return _earnings_dates(args)
    if op == "ashare_timeshare":
        return _fetch_ashare_timeshare(args.get("symbol") or "")
    if op == "market_overview":
        if args.get('only') == 'movers':
            source = market_overview.BOARD_SOURCES.get(str(args.get('moverMarket')))
            catalog, _ = _effective_catalog()
            if not any(x['id']==source and x['builtin'] and x['enabled'] for x in catalog):
                raise FeedError('对应行情源未启用，请检查数据源设置')
        return market_overview.get_overview(args,board_cache_dir=(
            Path.home() / 'Library' / 'Caches' / 'KLineChart Local' / 'movers-v2'))
    if op == "ai_plugin_status":
        return ai_research.get_plugin_status()
    if op == "ai_plugin_update":
        return ai_research.update_plugin()
    if op == "ai_plugin_rollback":
        return ai_research.rollback_plugin()
    if op == "ai_save_config":
        return ai_research.save_ai_config(args)
    if op == "ai_list_models":
        return ai_research.list_ai_models(args)
    if op == "ai_test_config":
        return ai_research.test_ai_config(args)
    if op == "ai_pack_context":
        return ai_research.pack_context(args)
    if op == "ai_run_tool":
        return ai_research.run_tool(args)
    if op == "ai_start_task":
        return ai_research.start_ai_task(args)
    if op == "ai_poll_task":
        return ai_research.poll_ai_task(args)
    if op == "ai_cancel_task":
        return ai_research.cancel_ai_task(args)
    if op == "ai_list_reports":
        return ai_research.list_ai_reports(args)
    if op == "ai_read_report":
        return ai_research.read_ai_report(args)
    if op == "ai_delete_report":
        return ai_research.delete_ai_report(args)
    if op == "search_ashare":
        return _search_ashare(args)
    if op == "stock_ranking":
        return _stock_ranking(args)
    if op == "search_symbols":
        return _search_symbols(args)
    if op == "list_scripts":
        return strategy_engine.list_scripts()
    if op == "save_script":
        return strategy_engine.save_script(args)
    if op == "delete_script":
        return strategy_engine.delete_script(args)
    if op == "run_script":
        def _loader(src, sym, per, before, refresh):
            reg = load_custom_registry()
            item = (reg.get("items") or {}).get(src) if isinstance(reg.get("items"), dict) else None
            kind = item.get("kind") if isinstance(item, dict) else src
            if kind == "alpaca":
                use_local_paper_key()
            return _cached_load(src, sym, per, before, refresh)
        return strategy_engine.execute_script(args, _loader)
    if op == "get_settings":
        return _get_settings()
    if op == "save_sources":
        _clear_bar_cache()
        return _save_sources(args)
    if op == "save_source_item":
        _clear_bar_cache()
        return _save_source_item(args)
    if op == "delete_source_item":
        _clear_bar_cache()
        return _delete_source_item(args)
    if op == "restore_builtin_sources":
        _clear_bar_cache()
        return _restore_builtin_sources()
    if op == "save_dingtalk":
        return _save_dingtalk(args)
    if op == "test_dingtalk":
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        return _send_dingtalk_message(
            "Klync 钉钉推送测试",
            f"### Klync 价格预警测试\n\n- 状态：钉钉机器人连接正常\n- 时间：{now}",
            require_enabled=False,
            cfg=_dingtalk_candidate(args),
        )
    if op == "push_dingtalk":
        title = str(args.get("title") or "Klync 价格预警")
        text = str(args.get("text") or "")
        return _send_dingtalk_message(title, text, require_enabled=True)

    reg = load_custom_registry()
    item = (reg.get("items") or {}).get(args.get("source")) if isinstance(reg.get("items"), dict) else None
    kind = item.get("kind") if isinstance(item, dict) else args.get("source")
    if kind == "alpaca":
        use_local_paper_key()
    before = int(args["before"]) if args.get("before") else None
    if before is not None and not 1 <= before <= int(time.time() * 1000) + 86400000:
        raise ValueError("日期范围无效")
    return _cached_load(args["source"], args["symbol"], args["period"], before, args.get("refresh") == "1")


def _safe_request(args):
    try:
        return request(args)
    except (ValueError, FeedError) as exc:
        return {"error": str(exc)}
    except (IndexError, KeyError, TypeError, OSError):
        return {"error": "行情或配置服务返回了无法识别的数据"}


def _run_daemon():
    write_lock = threading.Lock()
    pool = ThreadPoolExecutor(max_workers=12)

    def handle_one(req_id, payload):
        # 无论适配器还是编码器异常，都要结束本次 IPC。否则前端会一直等待原请求。
        try:
            res = _safe_request(payload)
            line = json.dumps({"id": req_id, "res": res}, ensure_ascii=False, allow_nan=False) + "\n"
        except Exception:
            line = json.dumps({"id": req_id, "res": {"error": "行情服务返回异常，请重试"}}) + "\n"
        with write_lock:
            try:
                sys.stdout.write(line)
                sys.stdout.flush()
            except BrokenPipeError:
                pass

    try:
        for raw_line in sys.stdin:
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            try:
                msg = json.loads(raw_line)
                if not isinstance(msg, dict):
                    continue
                req_id = msg.get("id")
                payload = msg.get("req")
                if not isinstance(req_id, (str, int)):
                    continue
            except ValueError:
                continue
            pool.submit(handle_one, req_id, payload)
    finally:
        pool.shutdown(wait=False)


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--daemon":
        _run_daemon()
    else:
        try:
            raw = sys.stdin.read() if (len(sys.argv) < 2 or sys.argv[1] == "--stdin") else sys.argv[1]
            result = _safe_request(json.loads(raw))
        except ValueError:
            result = {"error": "请求格式无效"}
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
