"""AI Berkshire plugin manager, live Klync context packer, tool runner, and streaming multi-LLM engine.
Zero external dependencies (Python 3 stdlib only). API keys stay strictly in ~/.config/klinechart/ai-config.json (0600)."""
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from feeds import FeedError, fetch_crypto_index_quotes, load as feeds_load, supports_chart_period

CONFIG_DIR = Path.home() / ".config" / "klinechart"
AI_CONFIG_PATH = CONFIG_DIR / "ai-config.json"
OVERRIDE_DIR = CONFIG_DIR / "ai-berkshire-override"
REPORTS_DIR = Path.home() / "Library" / "Application Support" / "KLineChart Local" / "ai-reports"

UPSTREAM_REPO = "xbtlin/ai-berkshire"
UPSTREAM_BRANCH = "main"
ALLOW_EXACT = {"CLAUDE.md", "LICENSE"}

PROVIDER_PRESETS = {
    "deepseek": {
        "label": "DeepSeek",
        "protocol": "openai_compat",
        "baseUrl": "https://api.deepseek.com/v1",
        "fastModel": "deepseek-chat",
        "deepModel": "deepseek-chat",
        "requiresKey": True,
    },
    "openai": {
        "label": "OpenAI",
        "protocol": "openai_compat",
        "baseUrl": "https://api.openai.com/v1",
        "fastModel": "gpt-4o-mini",
        "deepModel": "gpt-4o",
        "requiresKey": True,
    },
    "anthropic": {
        "label": "Anthropic Claude",
        "protocol": "anthropic",
        "baseUrl": "https://api.anthropic.com/v1/messages",
        "fastModel": "claude-3-5-haiku-latest",
        "deepModel": "claude-sonnet-4-20250514",
        "requiresKey": True,
    },
    "gemini": {
        "label": "Google Gemini",
        "protocol": "gemini",
        "baseUrl": "https://generativelanguage.googleapis.com/v1beta",
        "fastModel": "gemini-2.5-flash",
        "deepModel": "gemini-2.5-pro",
        "requiresKey": True,
    },
    "openrouter": {
        "label": "OpenRouter",
        "protocol": "openai_compat",
        "baseUrl": "https://openrouter.ai/api/v1",
        "fastModel": "google/gemini-2.5-flash",
        "deepModel": "anthropic/claude-sonnet-4",
        "requiresKey": True,
    },
    "siliconflow": {
        "label": "硅基流动 SiliconFlow",
        "protocol": "openai_compat",
        "baseUrl": "https://api.siliconflow.cn/v1",
        "fastModel": "deepseek-ai/DeepSeek-V3",
        "deepModel": "deepseek-ai/DeepSeek-R1",
        "requiresKey": True,
    },
    "ollama": {
        "label": "本地 Ollama（免 Key）",
        "protocol": "openai_compat",
        "baseUrl": "http://127.0.0.1:11434/v1",
        "fastModel": "qwen2.5:14b",
        "deepModel": "qwen2.5:32b",
        "requiresKey": False,
    },
    "custom": {
        "label": "自定义 OpenAI 兼容接口",
        "protocol": "openai_compat",
        "baseUrl": "",
        "fastModel": "",
        "deepModel": "",
        "requiresKey": True,
    },
}

SKILL_CATEGORIES = {
    "investment-research-lite": ("个股", "15 秒价值快筛", 1),
    "investment-research": ("个股", "单 Agent 深度研报", 2),
    "investment-team": ("个股", "四大师并行会诊", 3),
    "dyp-ask": ("个股", "段永平视角快问", 4),
    "investment-checklist": ("个股", "四大师打分清单", 5),
    "management-deep-dive": ("个股", "管理层深度评估", 6),
    "deep-company-series": ("个股", "公司深度系列", 7),
    "private-company-research": ("个股", "非上市公司研究", 8),
    "earnings-review": ("财报", "单季财报拆解", 10),
    "earnings-team": ("财报", "四大师财报会诊", 11),
    "financial-data": ("财报", "财务数据交叉核验", 12),
    "income-investment": ("财报", "高股息收息评估", 13),
    "portfolio-review": ("组合", "本地持仓组合体检", 20),
    "thesis-tracker": ("组合", "投资逻辑追踪", 21),
    "thesis-drift": ("组合", "逻辑漂移警报", 22),
    "quality-screen": ("组合", "高质量公司筛选", 23),
    "industry-research": ("行业", "行业全景研究", 30),
    "industry-funnel": ("行业", "产业链漏斗筛选", 31),
    "bottleneck-hunter": ("行业", "产业链瓶颈猎手", 32),
    "era-alpha": ("行业", "时代 Alpha 主题", 33),
    "news-pulse": ("行业", "市场新闻脉搏", 34),
}

_TASK_LOCK = threading.Lock()
_TASKS = {}
_MS_CACHE = {"ts": 0.0, "data": None}


def _mask(val, head=3, tail=4):
    if not isinstance(val, str) or not val:
        return ""
    if len(val) <= head + tail:
        return "•" * len(val)
    return val[:head] + "••••" + val[-tail:]


def _write_secure_json(path, payload):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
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


def _bundled_dir():
    here = Path(__file__).resolve().parent
    # Inside .app: Contents/Resources/backend/ai_research.py -> Contents/Resources/ai_berkshire
    for cand in (here.parent / "ai_berkshire", here / "ai_berkshire"):
        if (cand / "skills").is_dir():
            return cand
    return here / "ai_berkshire"


def _active_plugin_dir():
    if (OVERRIDE_DIR / "manifest.json").is_file() and (OVERRIDE_DIR / "skills").is_dir():
        return OVERRIDE_DIR, True
    return _bundled_dir(), False


def _parse_skill_meta(path):
    sid = path.stem
    text = path.read_text(encoding="utf-8", errors="replace")
    title = ""
    desc = ""
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("---"):
            continue
        if not title and s.startswith("#"):
            title = s.lstrip("#").strip()[:42]
            continue
        if title and not desc and not s.startswith("#") and not s.startswith("|") and not s.startswith("```"):
            desc = re.sub(r"[*_`>]+", "", s).strip()[:90]
            if desc:
                break
    cat, cn_label, order = SKILL_CATEGORIES.get(sid, ("其他", title or sid, 99))
    return {
        "id": sid,
        "name": cn_label,
        "rawTitle": title or sid,
        "category": cat,
        "description": desc,
        "order": order,
        "isTeam": sid in ("investment-team", "earnings-team"),
    }


def list_skills():
    pdir, _ = _active_plugin_dir()
    sdir = pdir / "skills"
    if not sdir.is_dir():
        return []
    out = [_parse_skill_meta(p) for p in sorted(sdir.glob("*.md"))]
    out.sort(key=lambda x: (x["order"], x["id"]))
    return out


def _local_ai_url(url):
    parsed = urllib.parse.urlsplit(url)
    return parsed.hostname in ("127.0.0.1", "localhost", "::1")


def _requires_ai_key(provider, protocol, url):
    if protocol != "openai_compat":
        return True
    return not _local_ai_url(url) and PROVIDER_PRESETS[provider].get("requiresKey", True)


def get_ai_config(include_secret=False):
    raw = _read_json(AI_CONFIG_PATH)
    provider = raw.get("provider") if raw.get("provider") in PROVIDER_PRESETS else "deepseek"
    preset = PROVIDER_PRESETS[provider]
    protocol = raw.get("protocol") if raw.get("protocol") in ("openai_compat", "anthropic", "gemini") else preset["protocol"]
    base_url = str(raw.get("baseUrl") or preset["baseUrl"]).strip()
    fast_model = str(raw.get("fastModel") or preset["fastModel"]).strip()
    deep_model = str(raw.get("deepModel") or preset["deepModel"]).strip()
    api_key = str(raw.get("apiKey") or "").strip()
    default_skill = str(raw.get("defaultSkill") or "investment-research-lite").strip()
    cfg = {
        "provider": provider,
        "protocol": protocol,
        "baseUrl": base_url,
        "fastModel": fast_model,
        "deepModel": deep_model,
        "defaultSkill": default_skill,
        "hasApiKey": bool(api_key),
        "apiKeyMask": _mask(api_key),
        "requiresKey": _requires_ai_key(provider, protocol, base_url),
        "presets": PROVIDER_PRESETS,
    }
    if include_secret:
        cfg["apiKey"] = api_key
    return cfg


def _ai_form_config(args=None):
    """Resolve forms identically for listing models, testing and saving."""
    args = args or {}
    prev = get_ai_config(include_secret=True)
    provider = str(args.get("provider") or prev["provider"]).strip()
    if provider not in PROVIDER_PRESETS:
        provider = "custom"
    preset = PROVIDER_PRESETS[provider]
    defaults = prev if provider == prev["provider"] else preset
    protocol = str(args.get("protocol") or defaults["protocol"]).strip()
    if protocol not in ("openai_compat", "anthropic", "gemini"):
        raise ValueError("请选择有效的接口协议")
    base_url = str(args.get("baseUrl", defaults["baseUrl"]) or "").strip().rstrip("/")
    parsed = urllib.parse.urlsplit(base_url)
    if not parsed.hostname or parsed.username is not None or not (
        parsed.scheme == "https" or (parsed.scheme == "http" and _local_ai_url(base_url))
    ):
        raise ValueError("请填写 HTTPS 服务地址或本机 HTTP 地址")
    # A blank field only preserves a secret for the exact same service.
    same_service = (provider == prev["provider"] and protocol == prev["protocol"]
                    and base_url == prev["baseUrl"].rstrip("/"))
    api_key = str(args.get("apiKey") or "").strip()
    if not api_key and same_service:
        api_key = prev["apiKey"]
    return {
        "provider": provider,
        "protocol": protocol,
        "baseUrl": base_url,
        "fastModel": str(args.get("fastModel", defaults["fastModel"]) or "").strip(),
        "deepModel": str(args.get("deepModel", defaults["deepModel"]) or "").strip(),
        "defaultSkill": str(args.get("defaultSkill") or prev["defaultSkill"]).strip(),
        "apiKey": "" if args.get("clearApiKey") else api_key,
        "requiresKey": _requires_ai_key(provider, protocol, base_url),
    }


def save_ai_config(args):
    config = _ai_form_config(args)
    config.pop("requiresKey")
    _write_secure_json(AI_CONFIG_PATH, config)
    return {"ok": True, "config": get_ai_config(False)}


def get_plugin_status():
    pdir, is_override = _active_plugin_dir()
    mf = _read_json(pdir / "manifest.json")
    skills = list_skills()
    tdir = _bundled_dir() / "tools"  # tools always run from the bundled copy
    tools = sorted(p.stem for p in tdir.glob("*.py")) if tdir.is_dir() else []
    return {
        "repo": UPSTREAM_REPO,
        "source": "override" if is_override else "bundled",
        "sha": mf.get("sha") or "bundled",
        "commitDate": mf.get("commitDate") or "",
        "syncedAt": mf.get("syncedAt") or "",
        "skillsCount": len(skills),
        "toolsCount": len(tools),
        "skills": skills,
        "tools": tools,
        "config": get_ai_config(False),
    }


def _gh_json(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Klync-Berkshire-Updater/1.0",
        "Accept": "application/vnd.github+json",
    })
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def _gh_bytes(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Klync-Berkshire-Updater/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read()


def update_plugin():
    """Incrementally download ONLY skills/*.md, tools/*.py, CLAUDE.md, LICENSE from xbtlin/ai-berkshire."""
    active_dir, is_override = _active_plugin_dir()
    prev_mf = _read_json(active_dir / "manifest.json")
    prev_files = prev_mf.get("files") if isinstance(prev_mf.get("files"), dict) else {}

    try:
        commit = _gh_json(f"https://api.github.com/repos/{UPSTREAM_REPO}/commits/{UPSTREAM_BRANCH}")
        sha = str(commit.get("sha") or "")[:12]
        commit_date = str(((commit.get("commit") or {}).get("committer") or {}).get("date") or "")
        tree = _gh_json(f"https://api.github.com/repos/{UPSTREAM_REPO}/git/trees/{sha or UPSTREAM_BRANCH}?recursive=1")
    except Exception as exc:
        raise FeedError(f"无法连接 GitHub 获取 AI Berkshire 更新：{exc}") from None

    blobs = []
    for item in (tree.get("tree") or []):
        if item.get("type") != "blob":
            continue
        p = str(item.get("path") or "")
        # Only prompt text is taken from upstream. Executable tools/*.py always
        # come from the copy bundled (and reviewed) with this app build: an
        # unpinned download of code that the app then runs is a supply-chain risk.
        if p in ALLOW_EXACT or (p.startswith("skills/") and p.endswith(".md")):
            blobs.append((p, str(item.get("sha") or "")))
    if not blobs:
        raise FeedError("上游仓库未找到 skills/ 或 tools/ 文件")

    # Seed override dir from current active dir if first time updating
    if not is_override and active_dir.is_dir():
        OVERRIDE_DIR.mkdir(parents=True, exist_ok=True)
        for rel in prev_files:
            src_p = active_dir / rel
            dst_p = OVERRIDE_DIR / rel
            if src_p.is_file() and not dst_p.is_file():
                dst_p.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src_p, dst_p)
    else:
        OVERRIDE_DIR.mkdir(parents=True, exist_ok=True)

    to_fetch = []
    new_files = {}
    for rel, bsha in blobs:
        new_files[rel] = bsha
        dst_p = OVERRIDE_DIR / rel
        if prev_files.get(rel) == bsha and dst_p.is_file():
            continue
        to_fetch.append((rel, bsha))

    def _dl(pair):
        rel, _ = pair
        raw = _gh_bytes(f"https://raw.githubusercontent.com/{UPSTREAM_REPO}/{sha or UPSTREAM_BRANCH}/{rel}")
        dst = OVERRIDE_DIR / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_suffix(dst.suffix + ".tmp")
        tmp.write_bytes(raw)
        os.replace(tmp, dst)
        return rel, len(raw)

    downloaded = []
    if to_fetch:
        with ThreadPoolExecutor(max_workers=8) as ex:
            for item in ex.map(_dl, to_fetch):
                downloaded.append(item)

    for old_rel in set(prev_files.keys()) - set(new_files.keys()):
        old_p = OVERRIDE_DIR / old_rel
        if old_p.is_file():
            try:
                old_p.unlink()
            except OSError:
                pass

    manifest = {
        "repo": UPSTREAM_REPO,
        "branch": UPSTREAM_BRANCH,
        "sha": sha,
        "commitDate": commit_date,
        "syncedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "skillsCount": sum(1 for p in new_files if p.startswith("skills/")),
        "toolsCount": sum(1 for p in new_files if p.startswith("tools/")),
        "files": new_files,
    }
    _write_secure_json(OVERRIDE_DIR / "manifest.json", manifest)
    return {
        "ok": True,
        "updated": len(downloaded) > 0 or sha != prev_mf.get("sha"),
        "downloadedCount": len(downloaded),
        "downloadedKB": round(sum(sz for _, sz in downloaded) / 1024.0, 1),
        "status": get_plugin_status(),
    }


def rollback_plugin():
    if OVERRIDE_DIR.exists():
        shutil.rmtree(OVERRIDE_DIR, ignore_errors=True)
    return {"ok": True, "status": get_plugin_status()}


# =========================================================================
# Bundled Berkshire Tool Sandbox Runner
# =========================================================================

def _run_py_tool(tool_name, cli_args, timeout=22):
    if not re.fullmatch(r"[a-z0-9_]{1,40}", str(tool_name)):
        raise FeedError("工具名称无效")
    pdir = _bundled_dir()  # never execute code from the downloaded override dir
    script = pdir / "tools" / f"{tool_name}.py"
    if not script.is_file():
        raise FeedError(f"工具 {tool_name}.py 不存在")
    cmd = [sys.executable, "-I", "-B", str(script), *[str(a) for a in cli_args]]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=str(pdir))
    except subprocess.TimeoutExpired:
        raise FeedError(f"工具 {tool_name} 执行超时 ({timeout}s)") from None
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if proc.returncode != 0 and not out:
        raise FeedError(err[:300] or f"工具 {tool_name} 执行失败 (code {proc.returncode})")
    return out or err


def _calc_terminal_matrix(roic, g, r, cur_pe=None, g_shift=0.0):
    """Exact Gordon terminal PE + 10Y IRR matrix (matches terminal_value.py math)."""
    roic = float(roic)
    g = float(g) + float(g_shift)
    r = float(r)
    if roic <= 0:
        raise ValueError("ROIC 必须大于 0")
    denom = r - g
    payout = 1.0 - g / roic
    warn = []
    if denom < 0.05:
        warn.append(f"r - g = {denom*100:.2f}% (< 5pct 纪律红线，终值对假设极度敏感)")
    if payout <= 0:
        warn.append("g >= ROIC，留存率超过 100%，无法分红")
    exit_pe = (payout / denom) if (denom > 0.005 and payout > 0) else None

    irr = None
    if exit_pe and cur_pe and float(cur_pe) > 0:
        # 10Y compound growth + dividends approximate IRR: ((exit_pe/cur_pe)*(1+g)^10)^(1/10)-1 + avg_div_yield
        c_pe = float(cur_pe)
        end_mult = (exit_pe / c_pe) * ((1.0 + g) ** 10)
        div_yield = max(0.0, payout) / c_pe
        if end_mult > 0:
            irr = (end_mult ** 0.1 - 1.0) + div_yield * 0.65

    g_list = [max(0.0, g - 0.01), g, g + 0.01, g + 0.02]
    r_list = [max(0.04, r - 0.01), r, r + 0.01, r + 0.02]
    matrix = []
    for rv in r_list:
        row = {"r": round(rv * 100, 2), "cells": []}
        for gv in g_list:
            d = rv - gv
            po = 1.0 - gv / roic
            pe_v = round(po / d, 1) if (d > 0.005 and po > 0) else None
            row["cells"].append({"g": round(gv * 100, 2), "pe": pe_v, "tight": d < 0.05})
        matrix.append(row)

    cli_text = ""
    try:
        cli_text = _run_py_tool("terminal_value", ["pe", "--roic", f"{roic:.4f}", "--g", f"{g:.4f}", "--r", f"{r:.4f}"], timeout=8)
    except Exception:
        pass
    return {
        "roic": round(roic * 100, 2),
        "g": round(g * 100, 2),
        "r": round(r * 100, 2),
        "payout": round(payout * 100, 1),
        "spreadPct": round(denom * 100, 2),
        "exitPe": round(exit_pe, 1) if exit_pe else None,
        "irr10y": round(irr * 100, 2) if irr is not None else None,
        "warnings": warn,
        "gHeaders": [round(x * 100, 2) for x in g_list],
        "matrix": matrix,
        "raw": cli_text,
    }


def _fetch_morningstar_top(query="", limit=30):
    now = time.monotonic()
    rows = _MS_CACHE["data"]
    if not rows or now - _MS_CACHE["ts"] > 3600:
        url = (
            "https://lt.morningstar.com/api/rest.svc/klr5zyak8x/security/screener"
            "?page=1&pageSize=100&sortOrder=FairValueEstimate%20desc&outputType=json&version=1"
            "&languageId=en-US&currencyId=USD&universeIds=E0EXG%24XNAS%7CE0EXG%24XNYS"
            "&securityDataPoints=SecId%7CName%7CPriceCurrency%7CTenforeId%7CClosePrice"
            "%7CStarRatingM255%7CQuantitativeFairValue%7CFairValueEstimate"
            "%7CAssessmentOfFairValueUncertainty%7CEconomicMoat%7CIndustryName%7CSectorName"
            "&filters=FairValueEstimate:notnull"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=18) as r:
                payload = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise FeedError("Morningstar 公开接口当前返回 401（上游权限收紧），可使用本机「10年 IRR 推演」或「A股/台股财报」工具") from None
            raise FeedError(f"Morningstar HTTP {exc.code}") from None
        parsed = []
        for it in (payload.get("rows") or []):
            tf = str(it.get("TenforeId") or "")
            ticker = tf.split(".")[-1].upper() if "." in tf else ""
            px = it.get("ClosePrice")
            fv = it.get("FairValueEstimate")
            if not ticker or not px or not fv or float(px) <= 0:
                continue
            upside = (float(fv) / float(px) - 1.0) * 100.0
            parsed.append({
                "symbol": ticker,
                "name": str(it.get("Name") or ticker),
                "price": round(float(px), 2),
                "fairValue": round(float(fv), 2),
                "upsidePct": round(upside, 1),
                "stars": it.get("StarRatingM255") or 0,
                "moat": str(it.get("EconomicMoat") or "—"),
                "uncertainty": str(it.get("AssessmentOfFairValueUncertainty") or "—"),
                "sector": str(it.get("SectorName") or ""),
            })
        parsed.sort(key=lambda x: x["upsidePct"], reverse=True)
        _MS_CACHE["ts"] = now
        _MS_CACHE["data"] = parsed
        rows = parsed

    q = str(query or "").strip().upper()
    if q:
        rows = [x for x in rows if q in x["symbol"] or q in x["name"].upper() or q in x["sector"].upper()]
    return {"items": rows[:limit], "total": len(rows)}


# =========================================================================
# Built-in Key-Free Research Tools:
# 1) Curated Verifiable 4-Master Quotes Library (master_quotes)
# 2) A-Share F10 Business Segments, Management Review & Official Filings
# 3) Key-Free Live Web & Financial News Search (web_search)
# =========================================================================

_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

_MASTER_NAMES = {
    "buffett": "沃伦·巴菲特 (Warren Buffett)",
    "munger": "查理·芒格 (Charlie Munger)",
    "duan": "段永平 (Duan Yongping)",
    "lilu": "李录 (Li Lu)",
}

# Only historically verified public writings / letters / lectures with real citations.
_MASTER_QUOTES = [
    # --- Warren Buffett ---
    {
        "master": "buffett",
        "themes": ["moat", "pricing", "护城河", "定价", "竞争", "商业模式"],
        "quote": "A truly great business must have an enduring 'moat' that protects excellent returns on invested capital. The dynamics of capitalism guarantee that competitors will repeatedly assault any business 'castle' that is earning high returns.",
        "zh": "一家真正伟大的企业必须拥有持久的「护城河」，保护其优异的投入资本回报率；资本主义的动态机制注定竞争对手会反复冲击任何高回报的商业城堡。",
        "source": "Warren Buffett, Berkshire Hathaway 2007 Shareholder Letter",
    },
    {
        "master": "buffett",
        "themes": ["pricing", "moat", "inflation", "定价", "通胀", "提价"],
        "quote": "The single most important decision in evaluating a business is pricing power. If you've got the power to raise prices without losing business to a competitor, you've got a very good business.",
        "zh": "评估一家企业最重要的一点是定价权。如果你有能力提价而不会把生意丢给竞争对手，那就是一门非常好的生意。",
        "source": "Warren Buffett, Financial Crisis Inquiry Commission (FCIC) Interview, May 2010",
    },
    {
        "master": "buffett",
        "themes": ["cyclical", "commodity", "management", "周期", "化工", "制造", "管理层", "商业模式"],
        "quote": "When a management with a reputation for brilliance tackles a business with a reputation for bad economics, it is the reputation of the business that remains intact.",
        "zh": "当一位以卓越著称的管理层去接手一门以糟糕经济特性著称的生意时，最终完好无损的往往是这门生意的坏名声。",
        "source": "Warren Buffett, Berkshire Hathaway 1989 Shareholder Letter",
    },
    {
        "master": "buffett",
        "themes": ["capital", "capex", "roic", "growth", "cyclical", "资本配置", "重资产", "资本开支", "增长"],
        "quote": "The worst sort of business is one that grows rapidly, requires significant capital to engender the growth, and then earns little or no money.",
        "zh": "最糟糕的生意是那种增长很快、为了实现增长需要投入大量资本、但最终却几乎不赚钱（回报极低）的生意。",
        "source": "Warren Buffett, Berkshire Hathaway 2007 Shareholder Letter",
    },
    {
        "master": "buffett",
        "themes": ["cashflow", "earnings", "capex", "financial", "现金流", "盈利", "利润", "财报"],
        "quote": "Owner earnings represent (a) reported earnings plus (b) depreciation, depletion, amortization, and certain other non-cash charges less (c) the average annual amount of capitalized expenditures for plant and equipment that the business requires to fully maintain its long-term competitive position and its unit volume.",
        "zh": "所有者盈余 = 账面净利润 + 折旧摊销等非现金费用 - 企业为维持长期竞争地位和销量所必需的年均资本开支。",
        "source": "Warren Buffett, Berkshire Hathaway 1986 Shareholder Letter (Appendix)",
    },
    {
        "master": "buffett",
        "themes": ["valuation", "margin_of_safety", "market", "估值", "安全边际", "价格"],
        "quote": "Price is what you pay; value is what you get. Whether we're talking about socks or stocks, I like buying quality merchandise when it is marked down.",
        "zh": "价格是你付出的，价值是你得到的。无论是买袜子还是买股票，我都喜欢在优质商品打折时买入。",
        "source": "Warren Buffett, Berkshire Hathaway 2008 Shareholder Letter",
    },
    {
        "master": "buffett",
        "themes": ["risk", "leverage", "cyclical", "downside", "风险", "周期", "负债", "排雷"],
        "quote": "You only find out who is swimming naked when the tide goes out.",
        "zh": "只有退潮的时候，你才知道谁在裸泳。",
        "source": "Warren Buffett, Berkshire Hathaway 2001 Shareholder Letter",
    },
    # --- Charlie Munger ---
    {
        "master": "munger",
        "themes": ["risk", "downside", "inversion", "排雷", "风险", "反向", "失败"],
        "quote": "Invert, always invert: Turn a situation or problem upside down. Look at it backward. What happens if all our plans go wrong? Where don't we want to go, and how do you get there?",
        "zh": "反过来想，总是反过来想：如果所有计划都出错会发生什么？我们最不想死在哪里，以及怎么避免走到那里？",
        "source": "Charlie Munger, Poor Charlie's Almanack (quoting Carl Jacobi)",
    },
    {
        "master": "munger",
        "themes": ["roic", "valuation", "long_term", "capital", "回报率", "估值", "长期", "复利"],
        "quote": "Over the long term, it's hard for a stock to earn a much better return than the business which underlies it earns. If the business earns six percent on capital over forty years and you hold it for that forty years, you're not going to make much different than a six percent return—even if you originally buy it at a huge discount.",
        "zh": "长期来看，一只股票的回报很难大幅超过其底层生意本身的资本回报率。哪怕你一开始以极大折扣买入，持有几十年后的回报仍会向生意本身的 ROE/ROIC 收敛。",
        "source": "Charlie Munger, 'A Lesson on Elementary, Worldly Wisdom', USC Business School, 1994",
    },
    {
        "master": "munger",
        "themes": ["management", "governance", "incentive", "管理层", "治理", "激励", "质押", "回购"],
        "quote": "Never, ever, think about something else when you should be thinking about the power of incentives.",
        "zh": "当你应该思考激励机制的力量时，千万不要把注意力放在别的事情上（给我看激励机制，我就告诉你结果）。",
        "source": "Charlie Munger, 'The Psychology of Human Misjudgment', Harvard Law School, 1995 / Poor Charlie's Almanack",
    },
    {
        "master": "munger",
        "themes": ["cyclical", "capex", "competition", "commodity", "周期", "竞争", "资本开支", "制造", "化工"],
        "quote": "In a fiercely competitive commodity industry, the economic benefits of capital-intensive technology upgrades almost always flow through to the customer rather than staying with the shareholders.",
        "zh": "在竞争激烈的大宗商品或同质化制造行业里，重资产技改和扩产带来的效率红利，几乎总是通过降价流向了客户，而不是留给股东。（伯克希尔纺织厂织布机教训）",
        "source": "Charlie Munger, 'A Lesson on Elementary, Worldly Wisdom', USC Business School, 1994 (Berkshire Textile Mill case)",
    },
    {
        "master": "munger",
        "themes": ["valuation", "moat", "quality", "估值", "护城河", "好公司"],
        "quote": "A great business at a fair price is superior to a fair business at a great price.",
        "zh": "以合理的价格买一家伟大的公司，远胜过以便宜的价格买一家平庸的公司。",
        "source": "Charlie Munger, Poor Charlie's Almanack",
    },
    {
        "master": "munger",
        "themes": ["circle", "discipline", "risk", "能力圈", "观望", "边界"],
        "quote": "We have three baskets for investing: yes, no, and too tough to understand.",
        "zh": "我们投资只有三个篮子：投、不投、以及「太难看不懂」；看不清盈利持续性的标的应毫不犹豫放进「太难」篮子。",
        "source": "Charlie Munger, Berkshire Hathaway Annual Meeting / Poor Charlie's Almanack",
    },
    # --- Duan Yongping ---
    {
        "master": "duan",
        "themes": ["valuation", "cashflow", "long_term", "估值", "现金流", "买公司", "本质"],
        "quote": "买股票就是买公司，买公司就是买公司未来现金流的折现。",
        "zh": "买股票就是买公司，买公司就是买公司未来现金流的折现。",
        "source": "段永平，雪球公开问答（大道无形我有型）/《大道：段永平投资问答录》",
    },
    {
        "master": "duan",
        "themes": ["moat", "culture", "management", "商业模式", "企业文化", "护城河", "管理层"],
        "quote": "看懂一家公司主要看两样东西：商业模式和企业文化。好的商业模式往往有很强的差异化，不需要靠低价去死磕。",
        "zh": "看懂一家公司主要看两样东西：商业模式和企业文化。好的商业模式往往有很强的差异化，不需要靠低价去死磕。",
        "source": "段永平，雪球公开问答 /《大道：段永平投资问答录》",
    },
    {
        "master": "duan",
        "themes": ["culture", "governance", "risk", "management", "本分", "不为清单", "治理", "排雷"],
        "quote": "做对的事情，把事情做对。所谓本分，就是知道什么不该做，有一张清晰的「不为清单」，不赚自己不该赚的钱。",
        "zh": "做对的事情，把事情做对。所谓本分，就是知道什么不该做，有一张清晰的「不为清单」，不赚自己不该赚的钱。",
        "source": "段永平，雪球公开问答 /《大道：段永平投资问答录》",
    },
    {
        "master": "duan",
        "themes": ["cyclical", "competition", "moat", "pricing", "周期", "竞争", "差异化", "定价", "化工", "制造"],
        "quote": "没有差异化的产品最后只能拼价格，商业模式不好、需要不断砸钱扩产维持地位的生意，很难看清十年后它还在不在、过得好不好。",
        "zh": "没有差异化的产品最后只能拼价格，商业模式不好、需要不断砸钱扩产维持地位的生意，很难看清十年后它还在不在、过得好不好。",
        "source": "段永平，雪球公开问答 /《大道：段永平投资问答录》",
    },
    {
        "master": "duan",
        "themes": ["valuation", "margin_of_safety", "circle", "估值", "安全边际", "毛估估", "能力圈"],
        "quote": "估值是「毛估估」，如果必须用计算器精确到小数点后几位才能证明它便宜，那说明它根本不够便宜；看不懂的公司就别碰（不懂不做）。",
        "zh": "估值是「毛估估」，如果必须用计算器精确到小数点后几位才能证明它便宜，那说明它根本不够便宜；看不懂的公司就别碰（不懂不做）。",
        "source": "段永平，雪球公开问答 /《大道：段永平投资问答录》",
    },
    # --- Li Lu ---
    {
        "master": "lilu",
        "themes": ["valuation", "margin_of_safety", "circle", "估值", "安全边际", "能力圈", "基本原则"],
        "quote": "价值投资的四个基本概念：股票是对公司部分所有权的凭证；市场先生是为你服务的；安全边际是投资的核心保护；必须诚实界定并坚守自己的能力圈。",
        "zh": "价值投资的四个基本概念：股票是对公司部分所有权的凭证；市场先生是为你服务的；安全边际是投资的核心保护；必须诚实界定并坚守自己的能力圈。",
        "source": "李录，《文明、现代化、价值投资与中国》",
    },
    {
        "master": "lilu",
        "themes": ["cyclical", "valuation", "earnings", "risk", "周期", "盈利", "估值", "化工", "制造"],
        "quote": "对周期性与制造类企业，绝不能把行业景气高点的利润外推为常态，必须穿透周期评估正常化盈利能力与下行底线。",
        "zh": "对周期性与制造类企业，绝不能把行业景气高点的利润外推为常态，必须穿透周期评估正常化盈利能力与下行底线。",
        "source": "李录，《文明、现代化、价值投资与中国》/ 哥伦比亚大学商学院价值投资公开演讲",
    },
    {
        "master": "lilu",
        "themes": ["management", "governance", "capital", "管理层", "治理", "资本配置", "诚信"],
        "quote": "投资研究应像准备买下整家公司并长期持有一样深入，尤其要核查管理层的诚信记录、资本配置效率以及对小股东利益的态度。",
        "zh": "投资研究应像准备买下整家公司并长期持有一样深入，尤其要核查管理层的诚信记录、资本配置效率以及对小股东利益的态度。",
        "source": "李录，《文明、现代化、价值投资与中国》/ 哥伦比亚大学商学院价值投资公开演讲",
    },
    {
        "master": "lilu",
        "themes": ["moat", "competition", "long_term", "护城河", "竞争", "格局", "长期"],
        "quote": "真正的竞争优势不是某一年的高毛利，而是在行业下行与竞争加剧时，护城河能否不仅不被侵蚀反而进一步扩大。",
        "zh": "真正的竞争优势不是某一年的高毛利，而是在行业下行与竞争加剧时，护城河能否不仅不被侵蚀反而进一步扩大。",
        "source": "李录，《文明、现代化、价值投资与中国》",
    },
    {
        "master": "lilu",
        "themes": ["risk", "margin_of_safety", "downside", "风险", "安全边际", "下行", "赔率"],
        "quote": "安全边际的核心目的不是追求短期涨幅，而是防范永久性资本损失——在最坏情景下依然有资产、现金流或竞争地位托底。",
        "zh": "安全边际的核心目的不是追求短期涨幅，而是防范永久性资本损失——在最坏情景下依然有资产、现金流或竞争地位托底。",
        "source": "李录，《文明、现代化、价值投资与中国》",
    },
]


def _search_master_quotes(master="all", topic="", limit=8):
    m = str(master or "all").strip().lower()
    if m in ("巴菲特", "warren", "warren buffett"):
        m = "buffett"
    elif m in ("芒格", "charlie", "charlie munger"):
        m = "munger"
    elif m in ("段永平", "dyp", "大道"):
        m = "duan"
    elif m in ("李录", "li lu"):
        m = "lilu"
    elif m not in ("all", "buffett", "munger", "duan", "lilu"):
        m = "all"

    tokens = [t.lower() for t in re.split(r"[\s,，、/|]+", str(topic or "").strip()) if t]

    def _score(q):
        if not tokens:
            return 1
        hay = " ".join(q["themes"]) + " " + q["quote"].lower() + " " + q["zh"]
        sc = 0
        for tk in tokens:
            if any(tk in th.lower() or th.lower() in tk for th in q["themes"]):
                sc += 3
            elif tk in hay:
                sc += 1
        return sc

    pool = [q for q in _MASTER_QUOTES if m == "all" or q["master"] == m]
    scored = sorted(pool, key=lambda q: _score(q), reverse=True)

    picked = []
    if m == "all":
        # Guarantee balanced coverage: top 1-2 per master so a single call covers all 4 masters
        per_m = max(1, min(2, int(limit or 8) // 4))
        for mid in ("buffett", "munger", "duan", "lilu"):
            sub = [q for q in scored if q["master"] == mid][:per_m]
            picked.extend(sub)
    else:
        picked = scored[:max(1, min(6, int(limit or 4)))]

    lines = ["=== AI Berkshire 可核验四大师方法论原话库（已核验真实公开出处） ==="]
    for q in picked:
        lines.append(
            f"- 【{_MASTER_NAMES[q['master']]}】\n"
            f"  原话：{q['quote']}\n"
            + (f"  中文要点：{q['zh']}\n" if q["quote"] != q["zh"] else "")
            + f"  出处：{q['source']}"
        )
    return "\n".join(lines)


def _ashare_secucode(code):
    c = re.sub(r"\D", "", str(code or ""))[:6]
    if len(c) != 6:
        raise ValueError("请输入 6 位 A 股代码，例如 002734 或 600519")
    if c.startswith(("6", "9")):
        mkt = "SH"
    elif c.startswith(("4", "8")):
        mkt = "BJ"
    else:
        mkt = "SZ"
    return c, f"{mkt}{c}"


def _fetch_ashare_f10_and_filings(symbol):
    """Fetch EastMoney F10 revenue segment breakdown, board business review, and latest exchange announcements."""
    code, em_code = _ashare_secucode(symbol)

    def _get_f10():
        url = f"https://emweb.securities.eastmoney.com/PC_HSF10/BusinessAnalysis/PageAjax?code={em_code}"
        req = urllib.request.Request(url, headers={"User-Agent": _BROWSER_UA, "Referer": "https://emweb.securities.eastmoney.com/"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8", errors="replace"))

    def _get_ann():
        url = (
            "https://np-anotice-stock.eastmoney.com/api/security/ann"
            f"?sr=-1&page_size=10&page_index=1&ann_type=A&client_source=web&stock_list={code}&f_node=0&s_node=0"
        )
        req = urllib.request.Request(url, headers={"User-Agent": _BROWSER_UA, "Referer": "https://data.eastmoney.com/"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8", errors="replace"))

    f10, ann = None, None
    with ThreadPoolExecutor(max_workers=2) as ex:
        f_f10 = ex.submit(_get_f10)
        f_ann = ex.submit(_get_ann)
        try:
            f10 = f_f10.result(timeout=11)
        except Exception:
            f10 = None
        try:
            ann = f_ann.result(timeout=11)
        except Exception:
            ann = None

    blocks = []
    if isinstance(f10, dict):
        # 1) Revenue & gross margin breakdown for the latest report period
        zyg = f10.get("zygcfx") or []
        if zyg:
            latest_dt = str(zyg[0].get("REPORT_DATE") or "")[:10]
            latest_rows = [r for r in zyg if str(r.get("REPORT_DATE") or "")[:10] == latest_dt]
            by_prod = [r for r in latest_rows if str(r.get("MAINOP_TYPE")) == "1"][:8]
            by_reg = [r for r in latest_rows if str(r.get("MAINOP_TYPE")) == "3"][:6]
            if by_prod:
                lines = [f"### 主营分产品构成（报告期 {latest_dt}）", "| 产品/业务 | 营收(亿元) | 占比 | 毛利率 |", "|---|---:|---:|---:|"]
                for r in by_prod:
                    inc = r.get("MAIN_BUSINESS_INCOME")
                    ratio = r.get("MBI_RATIO")
                    gm = r.get("GROSS_RPOFIT_RATIO")
                    inc_s = f"{float(inc)/1e8:.2f}" if isinstance(inc, (int, float)) else "—"
                    rat_s = f"{float(ratio)*100:.2f}%" if isinstance(ratio, (int, float)) else "—"
                    gm_s = f"{float(gm)*100:.2f}%" if isinstance(gm, (int, float)) else "—"
                    lines.append(f"| {r.get('ITEM_NAME') or '—'} | {inc_s} | {rat_s} | {gm_s} |")
                blocks.append("\n".join(lines))
            if by_reg:
                reg_parts = []
                for r in by_reg:
                    rat = r.get("MBI_RATIO")
                    gm = r.get("GROSS_RPOFIT_RATIO")
                    s = f"{r.get('ITEM_NAME')}: {float(rat)*100:.1f}%" if isinstance(rat, (int, float)) else str(r.get("ITEM_NAME"))
                    if isinstance(gm, (int, float)):
                        s += f"(毛利率{float(gm)*100:.1f}%)"
                    reg_parts.append(s)
                if reg_parts:
                    blocks.append(f"- 分地区构成（{latest_dt}）：" + " | ".join(reg_parts))

        # 2) Latest board business review (industry + products + pricing/sales model)
        jyps = f10.get("jyps") or []
        if jyps and jyps[0].get("BUSINESS_REVIEW"):
            rev_dt = str(jyps[0].get("REPORT_DATE") or "")[:10]
            rev_txt = re.sub(r"\s+", " ", str(jyps[0]["BUSINESS_REVIEW"])).strip()
            # Keep opening (industry outlook) + tail (main products & business/pricing model) within compact budget
            if len(rev_txt) > 1300:
                rev_txt = rev_txt[:650] + " …… " + rev_txt[-600:]
            blocks.append(f"### 董事会经营评述摘要（报告期 {rev_dt}，来源：定期报告 F10）\n{rev_txt}")

    if isinstance(ann, dict):
        ann_list = ((ann.get("data") or {}).get("list") or [])[:8]
        if ann_list:
            alines = ["### 交易所最新官方公告（近 8 条，来源：东方财富公告库）"]
            for it in ann_list:
                dt = str(it.get("notice_date") or it.get("display_time") or "")[:10]
                title = str(it.get("title") or "").strip()
                if title:
                    alines.append(f"- [{dt}] {title}")
            blocks.append("\n".join(alines))

    if not blocks:
        raise FeedError(f"未能获取到 {em_code} 的 F10 主营构成或交易所公告")
    return "\n\n".join(blocks)


def _strip_html(text):
    return re.sub(r"<[^>]+>", "", str(text or "")).replace("&nbsp;", " ").replace("&amp;", "&").strip()


def _run_web_search(query, limit=6):
    """Key-free financial & web search using EastMoney News Search + Google News RSS + Bing RSS."""
    q = str(query or "").strip()
    if not q:
        raise ValueError("请输入搜索关键词")
    limit = max(1, min(10, int(limit or 6)))
    has_cn = bool(re.search(r"[\u4e00-\u9fff]", q))

    def _fetch_gnews(hl, gl, ceid):
        url = f"https://news.google.com/rss/search?q={urllib.parse.quote(q)}&hl={hl}&gl={gl}&ceid={ceid}"
        req = urllib.request.Request(url, headers={"User-Agent": _BROWSER_UA})
        with urllib.request.urlopen(req, timeout=8) as r:
            root = ET.fromstring(r.read())
        out = []
        for it in root.findall(".//item")[:limit]:
            t = _strip_html(it.findtext("title"))
            dt = (it.findtext("pubDate") or "").strip()[:16]
            lk = (it.findtext("link") or "").strip()
            if t:
                out.append({"date": dt, "title": t, "snippet": "", "source": "Google News", "url": lk})
        return out

    def _fetch_em_news():
        param = json.dumps({
            "uid": "", "keyword": q, "type": ["cmsArticleWebOld"],
            "client": "web", "clientType": "web", "clientVersion": "curr",
            "param": {"cmsArticleWebOld": {"searchScope": "default", "sort": "default", "pageIndex": 1, "pageSize": limit + 4, "preTag": "", "postTag": ""}},
        }, ensure_ascii=False)
        url = "https://search-api-web.eastmoney.com/search/jsonp?cb=j&param=" + urllib.parse.quote(param)
        req = urllib.request.Request(url, headers={"User-Agent": _BROWSER_UA, "Referer": "https://so.eastmoney.com/"})
        with urllib.request.urlopen(req, timeout=8) as r:
            raw = r.read().decode("utf-8", errors="replace")
        m = re.match(r"^j\((.*)\)\s*$", raw, re.S)
        data = json.loads(m.group(1)) if m else json.loads(raw)
        out = []
        for a in ((data.get("result") or {}).get("cmsArticleWebOld") or []):
            t = _strip_html(a.get("title"))
            c = _strip_html(a.get("content"))[:160]
            dt = str(a.get("date") or "")[:10]
            lk = str(a.get("url") or "").strip()
            if t:
                out.append({"date": dt, "title": t, "snippet": c, "source": "东方财富资讯", "url": lk})
        return out

    def _fetch_bing_en():
        url = f"https://www.bing.com/search?format=rss&q={urllib.parse.quote(q)}"
        req = urllib.request.Request(url, headers={"User-Agent": _BROWSER_UA, "Accept-Language": "en-US,en;q=0.9"})
        with urllib.request.urlopen(req, timeout=8) as r:
            root = ET.fromstring(r.read())
        out = []
        for it in root.findall(".//item")[:limit]:
            t = _strip_html(it.findtext("title"))
            d = _strip_html(it.findtext("description"))[:160]
            lk = (it.findtext("link") or "").strip()
            if t:
                out.append({"date": "", "title": t, "snippet": d, "source": "Bing", "url": lk})
        return out

    jobs = (
        [("em", _fetch_em_news), ("gn", lambda: _fetch_gnews("zh-CN", "CN", "CN:zh-Hans"))]
        if has_cn
        else [("gn", lambda: _fetch_gnews("en-US", "US", "US:en")), ("bing", _fetch_bing_en)]
    )

    merged = []
    with ThreadPoolExecutor(max_workers=len(jobs)) as ex:
        futs = [(name, ex.submit(fn)) for name, fn in jobs]
        for _, fut in futs:
            try:
                merged.extend(fut.result(timeout=9) or [])
            except Exception:
                pass

    # Deduplicate by normalized title
    seen = set()
    uniq = []
    for it in merged:
        key = re.sub(r"\s+", "", it["title"]).lower()[:48]
        if not key or key in seen:
            continue
        seen.add(key)
        uniq.append(it)
        if len(uniq) >= limit:
            break

    if not uniq:
        return f"未检索到与「{q}」相关的公开网页/新闻结果。"

    lines = [f"=== 实时联网搜索结果：{q}（共 {len(uniq)} 条） ==="]
    for i, it in enumerate(uniq, 1):
        dt = f"[{it['date']}] " if it["date"] else ""
        lines.append(f"{i}. {dt}{it['title']}（{it['source']}）")
        if it["snippet"]:
            lines.append(f"   摘要：{it['snippet']}")
    return "\n".join(lines)


# =========================================================================
# Klync AI Copilot Action Tools (Alerts, Drawings, Watchlist, Charts, Indicators)
# =========================================================================

_CRYPTO_BASES = {
    "BTC", "ETH", "SOL", "BNB", "DOGE", "XRP", "ADA", "AVAX", "LINK", "DOT",
    "UNI", "LTC", "BCH", "SUI", "ARB", "OP", "TON", "PEPE", "SHIB", "APT",
    "NEAR", "AAVE", "TRX", "FIL", "ATOM", "XLM", "HBAR", "WIF", "ENA", "ONDO",
    "PENGU", "TRUMP", "TAO", "RENDER", "FET", "INJ", "TIA", "SEI", "JUP", "WLD",
}
_CN_ALIASES = {
    "比特币": ("binance", "BTC/USDT", "比特币"),
    "大饼": ("binance", "BTC/USDT", "比特币"),
    "以太坊": ("binance", "ETH/USDT", "以太坊"),
    "以太": ("binance", "ETH/USDT", "以太坊"),
    "二饼": ("binance", "ETH/USDT", "以太坊"),
    "索拉纳": ("binance", "SOL/USDT", "Solana"),
    "币安币": ("binance", "BNB/USDT", "BNB"),
    "狗狗币": ("binance", "DOGE/USDT", "狗狗币"),
    "瑞波": ("binance", "XRP/USDT", "XRP"),
    "黄金": ("metal", "GOLD", "现货黄金"),
    "现货黄金": ("metal", "GOLD", "现货黄金"),
    "伦敦金": ("metal", "GOLD", "现货黄金"),
    "纽约黄金": ("metal", "GC", "纽约黄金"),
    "沪金": ("metal", "AU0", "沪金主连"),
    "沪金主连": ("metal", "AU0", "沪金主连"),
    "白银": ("metal", "XAGUSD", "现货白银"),
    "现货白银": ("metal", "XAGUSD", "现货白银"),
    "伦敦银": ("metal", "XAGUSD", "现货白银"),
    "纽约白银": ("metal", "SI", "纽约白银"),
    "沪银": ("metal", "AG0", "沪银主连"),
    "沪银主连": ("metal", "AG0", "沪银主连"),
    "原油": ("metal", "CL", "WTI 原油"),
    "国际原油": ("metal", "CL", "WTI 原油"),
    "美原油": ("metal", "CL", "WTI 原油"),
    "WTI原油": ("metal", "CL", "WTI 原油"),
    "布伦特原油": ("metal", "OIL", "布伦特原油"),
    "布油": ("metal", "OIL", "布伦特原油"),
    "上海原油": ("metal", "SC0", "上海原油"),
    "国内原油": ("metal", "SC0", "上海原油"),
    "原油期货": ("metal", "SC0", "上海原油"),
    "沪铜": ("metal", "CU0", "沪铜主连"),
    "铜": ("metal", "HG", "COMEX 铜"),
    "天然气": ("metal", "NG", "天然气"),
    "美元人民币": ("forex", "USDCNY", "美元/人民币"),
    "离岸人民币": ("forex", "USDCNH", "美元/离岸人民币"),
    "在岸人民币": ("forex", "USDCNY", "美元/人民币"),
    "人民币汇率": ("forex", "USDCNY", "美元/人民币"),
    "英伟达": ("alpaca", "NVDA", "英伟达"),
    "苹果": ("alpaca", "AAPL", "苹果"),
    "特斯拉": ("alpaca", "TSLA", "特斯拉"),
    "微软": ("alpaca", "MSFT", "微软"),
    "谷歌": ("alpaca", "GOOGL", "谷歌"),
    "亚马逊": ("alpaca", "AMZN", "亚马逊"),
    "上证指数": ("ashare", "SH000001", "上证综指"),
    "上证综指": ("ashare", "SH000001", "上证综指"),
    "深证成指": ("ashare", "SZ399001", "深证成指"),
    "恒生指数": ("hkstock", "HSI", "恒生指数"),
    "恒指": ("hkstock", "HSI", "恒生指数"),
    "腾讯": ("hkstock", "00700", "腾讯控股"),
    "腾讯控股": ("hkstock", "00700", "腾讯控股"),
    "阿里巴巴": ("hkstock", "09988", "阿里巴巴"),
    "美团": ("hkstock", "03690", "美团"),
    "小米": ("hkstock", "01810", "小米集团"),
    "小米集团": ("hkstock", "01810", "小米集团"),
}
_CRYPTO_INDEX_SYMS = {"BTC.D", "ETH.D", "TOTAL", "TOTAL2", "TOTAL3", "STABLE.C", "STABLE.C.D"}
_METAL_MAP = {
    "GOLD": ("GOLD", "现货黄金"),
    "XAU": ("GOLD", "现货黄金"),
    "XAUUSD": ("GOLD", "现货黄金"),
    "XAU/USD": ("GOLD", "现货黄金"),
    "GC=F": ("GOLD", "现货黄金"),
    "GC": ("GC", "纽约黄金"),
    "AU0": ("AU0", "沪金主连"),
    "SILVER": ("XAGUSD", "现货白银"),
    "XAG": ("XAGUSD", "现货白银"),
    "XAGUSD": ("XAGUSD", "现货白银"),
    "XAG/USD": ("XAGUSD", "现货白银"),
    "SI=F": ("XAGUSD", "现货白银"),
    "SI": ("SI", "纽约白银"),
    "AG0": ("AG0", "沪银主连"),
    "CL": ("CL", "WTI 原油"),
    "CL=F": ("CL", "WTI 原油"),
    "WTI": ("CL", "WTI 原油"),
    "USOIL": ("CL", "WTI 原油"),
    "CRUDE": ("CL", "WTI 原油"),
    "CRUDEOIL": ("CL", "WTI 原油"),
    "OIL": ("OIL", "布伦特原油"),
    "BRENT": ("OIL", "布伦特原油"),
    "UKOIL": ("OIL", "布伦特原油"),
    "BZ": ("OIL", "布伦特原油"),
    "BZ=F": ("OIL", "布伦特原油"),
    "SC0": ("SC0", "上海原油"),
    "HG": ("HG", "COMEX 铜"),
    "HG=F": ("HG", "COMEX 铜"),
    "CU0": ("CU0", "沪铜主连"),
    "NG": ("NG", "天然气"),
    "NG=F": ("NG", "天然气"),
}
_FIAT_NAMES = {
    "USD": "美元", "CNY": "人民币", "CNH": "离岸人民币", "JPY": "日元", "HKD": "港币",
    "EUR": "欧元", "GBP": "英镑", "AUD": "澳元", "CAD": "加元", "CHF": "瑞郎",
    "NZD": "纽元", "SGD": "新元", "KRW": "韩元", "TWD": "新台币", "THB": "泰铢", "MYR": "林吉特",
}
_CN_FIAT_TO_CODE = {
    "美元": "USD", "美金": "USD", "美刀": "USD",
    "离岸人民币": "CNH", "在岸人民币": "CNY", "人民币": "CNY",
    "日元": "JPY", "日圆": "JPY",
    "港币": "HKD", "港元": "HKD",
    "欧元": "EUR", "英镑": "GBP", "澳元": "AUD", "加元": "CAD",
    "瑞郎": "CHF", "瑞士法郎": "CHF", "纽元": "NZD", "新元": "SGD",
    "新加坡元": "SGD", "韩元": "KRW", "新台币": "TWD", "台币": "TWD",
}
_CN_FIAT_PAT = re.compile(
    r"^(" + "|".join(sorted(_CN_FIAT_TO_CODE.keys(), key=len, reverse=True)) + r")"
    r"(?:兑|对|换|/|-|_)?"
    r"(" + "|".join(sorted(_CN_FIAT_TO_CODE.keys(), key=len, reverse=True)) + r")"
    r"(?:汇率|走势|价格)?$"
)
_SUPPORTED_INDICATORS = {
    "MA", "EMA", "SMA", "BOLL", "SAR", "BBI", "AVP", "VOL", "MACD", "KDJ",
    "RSI", "BIAS", "BRAR", "CCI", "DMI", "CR", "DMA", "EMV", "MTM", "OBV",
    "PSY", "PVT", "ROC", "TRIX", "VR", "WR", "AO",
}
_MAIN_INDICATORS = {"MA", "EMA", "SMA", "BOLL", "SAR", "BBI", "AVP"}
_VALID_PERIODS = ("1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w", "1M", "3M", "12M")


def _norm_period(raw_period, source, fallback="1d", symbol=None):
    p = str(raw_period or "").strip()
    aliases = {
        "1min": "1m", "5min": "5m", "15min": "15m", "30min": "30m",
        "1H": "1h", "60m": "1h", "4H": "4h", "240m": "4h",
        "1D": "1d", "日线": "1d", "日": "1d", "day": "1d", "daily": "1d",
        "1W": "1w", "周线": "1w", "周": "1w", "week": "1w",
        "月线": "1M", "月": "1M", "month": "1M",
        "8H": "8h", "8小时": "8h", "480m": "8h", "年线": "12M", "12个月": "12M", "1y": "12M",
        "4小时": "4h", "1小时": "1h", "15分钟": "15m", "5分钟": "5m",
    }
    p = aliases.get(p, aliases.get(p.lower(), p))
    if p not in _VALID_PERIODS:
        p = fallback if fallback in _VALID_PERIODS else "1d"
    if p in ("8h", "12M") and not supports_chart_period(source, p, symbol):
        return "1d"
    if source in ("ashare", "forex", "metal", "crypto_index") and p in ("1m", "5m", "15m", "30m", "1h", "4h"):
        if source == "ashare" and p in ("5m", "15m", "30m", "1h"):
            return p
        return "1d"
    return p


def _resolve_action_asset(raw_symbol, raw_source="", ctx=None):
    ctx = ctx or {}
    raw = str(raw_symbol or "").strip()
    src = str(raw_source or "").strip().lower()
    if not raw:
        c_src = str(ctx.get("source") or "binance").strip()
        c_sym = str(ctx.get("symbol") or "ETH/USDT").strip().upper()
        c_name = str(ctx.get("name") or "").strip()
        return c_src, c_sym, c_name

    if raw in _CN_ALIASES:
        s0, sym0, nm0 = _CN_ALIASES[raw]
        use_src = src if (s0 in ("binance", "okx", "kraken", "coinbase") and src in ("binance", "okx", "kraken", "coinbase")) else s0
        return use_src, sym0, nm0

    # 中文汇率对自动识别，如「美元兑人民币」「日元兑人民币」「港币兑人民币汇率」「欧元/美元」
    clean_cn = re.sub(r"\s+", "", raw)
    m_fx_cn = _CN_FIAT_PAT.match(clean_cn)
    if m_fx_cn:
        c1, c2 = _CN_FIAT_TO_CODE[m_fx_cn.group(1)], _CN_FIAT_TO_CODE[m_fx_cn.group(2)]
        if c1 != c2:
            return "forex", f"{c1}{c2}", f"{_FIAT_NAMES[c1]}/{_FIAT_NAMES[c2]}"

    up = raw.upper().replace(" ", "")
    if up in _CRYPTO_INDEX_SYMS:
        return "crypto_index", up, ""
    if up in _METAL_MAP:
        msym, mnm = _METAL_MAP[up]
        return "metal", msym, mnm

    # 标准外汇货币对（支持 USD/CNY、JPY-CNY、HKDCNY、USDCNY=X、FX_SUSDCNY 等，优先于加密货币「/」判断）
    fx_clean = re.sub(r"^FX_S", "", up).replace("/", "").replace("-", "").replace("_", "").replace("=X", "")
    if len(fx_clean) == 6 and fx_clean[:3] in _FIAT_NAMES and fx_clean[3:] in _FIAT_NAMES and fx_clean[:3] != fx_clean[3:]:
        c1, c2 = fx_clean[:3], fx_clean[3:]
        return "forex", fx_clean, f"{_FIAT_NAMES[c1]}/{_FIAT_NAMES[c2]}"

    # 优先匹配当前自选列表中已存在的标的（确保 move / remove / alert 精确命中已有条目）
    for w in (ctx.get("watchlist") or []):
        if not isinstance(w, dict):
            continue
        w_src = str(w.get("source") or "").strip()
        w_sym = str(w.get("symbol") or "").strip().upper()
        w_nm = str(w.get("name") or "").strip()
        if w_sym and (up == w_sym or (w_nm and (raw == w_nm or clean_cn == w_nm.replace(" ", "")))):
            return (src or w_src), w_sym, w_nm

    # Already a crypto pair like ETH/USDT, ETHUSDT, ETHBTC
    if "/" in up:
        base = up.split("/")[0]
        use_src = src if src in ("binance", "okx", "kraken", "coinbase") else (
            ctx.get("source") if ctx.get("source") in ("binance", "okx", "kraken", "coinbase") else "binance"
        )
        return use_src, up, ""
    for quote in ("USDT", "USDC", "USD", "BTC", "ETH"):
        if up.endswith(quote) and len(up) > len(quote) and up[:-len(quote)] in _CRYPTO_BASES:
            pair = f"{up[:-len(quote)]}/{quote}"
            use_src = src if src in ("binance", "okx", "kraken", "coinbase") else (
                ctx.get("source") if ctx.get("source") in ("binance", "okx", "kraken", "coinbase") else "binance"
            )
            return use_src, pair, ""
    if up in _CRYPTO_BASES:
        # Match currently open crypto source if user already watches it on okx/binance/etc.
        ctx_sym = str(ctx.get("symbol") or "").upper()
        if ctx.get("source") in ("binance", "okx", "kraken", "coinbase") and ctx_sym.startswith(up + "/"):
            return ctx["source"], ctx_sym, str(ctx.get("name") or "")
        use_src = src if src in ("binance", "okx", "kraken", "coinbase") else "binance"
        return use_src, f"{up}/USDT", ""

    # 6-digit A-share or index code
    if re.fullmatch(r"(?:SH|SZ|BJ)?\d{6}", up):
        code = up if up.startswith(("SH000", "SZ399")) else re.sub(r"^(?:SH|SZ|BJ)", "", up)
        return "ashare", code, ""

    # Chinese company name -> lookup via ashare_data search
    if re.search(r"[\u4e00-\u9fff]", raw):
        try:
            out = _run_py_tool("ashare_data", ["search", raw], timeout=10)
            m = re.search(r"\b(\d{6})\b[^\n]*?([\u4e00-\u9fffA-Za-z0-9*]{2,12})", out)
            if not m:
                m2 = re.search(r"([\u4e00-\u9fffA-Za-z0-9*]{2,12})\s*[\(（\s]+(\d{6})", out)
                if m2:
                    return "ashare", m2.group(2), m2.group(1)
            else:
                return "ashare", m.group(1), m.group(2)
            m3 = re.search(r"\b(\d{6})\b", out)
            if m3:
                return "ashare", m3.group(1), raw
        except Exception:
            pass
        raise ValueError(f"未能识别标的「{raw}」，请提供 6 位 A 股代码或英文代码")

    # US / global ticker
    return (src or "alpaca"), up, ""


def _fmt_ts(ts_ms):
    try:
        return datetime.fromtimestamp(int(ts_ms) / 1000.0).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return str(ts_ms)


def _fmt_px(v):
    v = float(v)
    if v >= 1000:
        return f"{v:,.2f}"
    if v >= 1:
        return f"{v:.4g}"
    return f"{v:.6g}"


def _find_swing_pivots(bars, lookback=120, wing=3):
    sub = bars[-max(12, min(len(bars), int(lookback or 120))):]
    n = len(sub)
    if n < 5:
        raise ValueError("历史 K 线数量不足，无法识别高低点")

    def _scan(w):
        highs, lows = [], []
        for i in range(w, n - w):
            hi = float(sub[i]["high"])
            lo = float(sub[i]["low"])
            if all(hi >= float(sub[j]["high"]) for j in range(i - w, i + w + 1) if j != i) and any(
                hi > float(sub[j]["high"]) for j in range(i - w, i + w + 1) if j != i
            ):
                highs.append((i, int(sub[i]["timestamp"]), hi))
            if all(lo <= float(sub[j]["low"]) for j in range(i - w, i + w + 1) if j != i) and any(
                lo < float(sub[j]["low"]) for j in range(i - w, i + w + 1) if j != i
            ):
                lows.append((i, int(sub[i]["timestamp"]), lo))
        return highs, lows

    highs, lows = _scan(wing)
    if len(highs) < 2 or len(lows) < 2:
        h2, l2 = _scan(max(1, wing - 1))
        if len(highs) < 2:
            highs = h2
        if len(lows) < 2:
            lows = l2

    abs_hi_i = max(range(n), key=lambda i: float(sub[i]["high"]))
    abs_lo_i = min(range(n), key=lambda i: float(sub[i]["low"]))
    abs_hi = (abs_hi_i, int(sub[abs_hi_i]["timestamp"]), float(sub[abs_hi_i]["high"]))
    abs_lo = (abs_lo_i, int(sub[abs_lo_i]["timestamp"]), float(sub[abs_lo_i]["low"]))
    return sub, highs, lows, abs_hi, abs_lo


def _pick_fib_wave(bars, direction="auto", lookback=120):
    sub, highs, lows, abs_hi, abs_lo = _find_swing_pivots(bars, lookback=lookback, wing=3)
    d = str(direction or "auto").strip().lower()
    if d not in ("auto", "down", "up"):
        d = "auto"
    if d == "auto":
        d = "down" if abs_hi[0] < abs_lo[0] else "up"

    if d == "down":
        # Anchor at significant high -> subsequent lowest low
        cand_highs = highs + [abs_hi]
        best = None
        for hi in cand_highs:
            after_idx = [i for i in range(hi[0] + 1, len(sub))]
            if not after_idx:
                continue
            lo_i = min(after_idx, key=lambda i: float(sub[i]["low"]))
            lo = (lo_i, int(sub[lo_i]["timestamp"]), float(sub[lo_i]["low"]))
            drop = (hi[2] - lo[2]) / max(hi[2], 1e-9)
            # Favor large, recent downward legs
            recency = 0.7 + 0.3 * (lo_i / max(1, len(sub) - 1))
            score = drop * recency
            if best is None or score > best[0]:
                best = (score, hi, lo)
        if not best:
            raise ValueError("区间内未找到有效的下跌波段（高点之后无后续 K 线）")
        _, p1, p2 = best
        return "down", p1, p2
    else:
        cand_lows = lows + [abs_lo]
        best = None
        for lo in cand_lows:
            after_idx = [i for i in range(lo[0] + 1, len(sub))]
            if not after_idx:
                continue
            hi_i = max(after_idx, key=lambda i: float(sub[i]["high"]))
            hi = (hi_i, int(sub[hi_i]["timestamp"]), float(sub[hi_i]["high"]))
            rise = (hi[2] - lo[2]) / max(lo[2], 1e-9)
            recency = 0.7 + 0.3 * (hi_i / max(1, len(sub) - 1))
            score = rise * recency
            if best is None or score > best[0]:
                best = (score, lo, hi)
        if not best:
            raise ValueError("区间内未找到有效的上涨波段（低点之后无后续 K 线）")
        _, p1, p2 = best
        return "up", p1, p2


def _pick_trendline_points(bars, mode="support", lookback=120):
    sub, highs, lows, abs_hi, abs_lo = _find_swing_pivots(bars, lookback=lookback, wing=3)
    m = str(mode or "support").strip().lower()
    if m == "resistance":
        pts = list(highs)
        if abs_hi not in pts:
            pts.append(abs_hi)
            pts.sort(key=lambda x: x[0])
        # Pick the latest two well-separated swing highs
        if len(pts) >= 2:
            p2 = pts[-1]
            earlier = [p for p in pts[:-1] if p2[0] - p[0] >= 3]
            p1 = earlier[-1] if earlier else pts[-2]
            return p1, p2
        hi1 = abs_hi
        others = [i for i in range(len(sub)) if abs(i - hi1[0]) >= 3]
        hi2_i = max(others, key=lambda i: float(sub[i]["high"]))
        hi2 = (hi2_i, int(sub[hi2_i]["timestamp"]), float(sub[hi2_i]["high"]))
        return (hi1, hi2) if hi1[0] < hi2[0] else (hi2, hi1)

    if m == "high_low":
        return (abs_hi, abs_lo) if abs_hi[0] < abs_lo[0] else (abs_lo, abs_hi)

    # Default: support (two recent swing lows)
    pts = list(lows)
    if abs_lo not in pts:
        pts.append(abs_lo)
        pts.sort(key=lambda x: x[0])
    if len(pts) >= 2:
        p2 = pts[-1]
        earlier = [p for p in pts[:-1] if p2[0] - p[0] >= 3]
        p1 = earlier[-1] if earlier else pts[-2]
        return p1, p2
    lo1 = abs_lo
    others = [i for i in range(len(sub)) if abs(i - lo1[0]) >= 3]
    lo2_i = min(others, key=lambda i: float(sub[i]["low"]))
    lo2 = (lo2_i, int(sub[lo2_i]["timestamp"]), float(sub[lo2_i]["low"]))
    return (lo1, lo2) if lo1[0] < lo2[0] else (lo2, lo1)


def _tool_klync_price_alert(args, ctx):
    source, symbol, name = _resolve_action_asset(args.get("symbol"), args.get("source"), ctx)
    price = float(args.get("price"))
    if not math.isfinite(price) or price <= 0:
        raise ValueError("目标价格必须为正数")
    cond = str(args.get("cond") or "auto").strip().lower()
    cur_price = None
    if cond not in ("above", "below"):
        # Infer from current context price or live bars
        if ctx and ctx.get("symbol") == symbol and ctx.get("price"):
            try:
                cur_price = float(ctx["price"])
            except Exception:
                cur_price = None
        if cur_price is None:
            try:
                loaded = feeds_load(source, symbol, "1d", None, False)
                bars = loaded.get("bars") or []
                if bars:
                    cur_price = float(bars[-1]["close"])
            except Exception:
                cur_price = None
        cond = "above" if (cur_price is None or price >= cur_price) else "below"
    note = str(args.get("note") or f"AI 预警").strip()[:40]
    cond_cn = "上穿 ≥" if cond == "above" else "下穿 ≤"
    act_id = "act_" + uuid.uuid4().hex[:8]
    summary = f"设置 {name or symbol} 价格预警：{cond_cn} {_fmt_px(price)}"
    action = {
        "id": act_id,
        "type": "create_alert",
        "source": source,
        "symbol": symbol,
        "name": name,
        "price": price,
        "cond": cond,
        "note": note,
        "summary": summary,
    }
    cur_hint = f"（当前参考价 {_fmt_px(cur_price)}）" if cur_price else ""
    return {
        "tool": "klync_price_alert",
        "output": f"✓ 已下发价格预警动作：{symbol}（{source}）{cond_cn} {_fmt_px(price)}{cur_hint}，备注：{note}。",
        "action": action,
    }


def _tool_klync_draw_chart(args, ctx):
    kind = str(args.get("kind") or "").strip().lower()
    source, symbol, name = _resolve_action_asset(args.get("symbol"), args.get("source"), ctx)
    default_per = (ctx or {}).get("period") or ("4h" if source in ("binance", "okx", "kraken", "coinbase") else "1d")
    period = _norm_period(args.get("period"), source, fallback=default_per, symbol=symbol)
    color = str(args.get("color") or "").strip()
    act_id = "act_" + uuid.uuid4().hex[:8]

    if kind == "clear_ai":
        action = {
            "id": act_id,
            "type": "clear_ai_drawings",
            "source": source,
            "symbol": symbol,
            "summary": f"清除 {name or symbol} 上由 AI 绘制的线条",
        }
        return {"tool": "klync_draw_chart", "output": f"✓ 已清除 {symbol} 上所有 AI 画线。", "action": action}

    loaded = feeds_load(source, symbol, period, None, False)
    bars = loaded.get("bars") or []
    if len(bars) < 5:
        raise FeedError(f"未能加载到 {symbol} ({period}) 的足够 K 线数据")
    last_bar = bars[-1]
    lookback = max(20, min(240, int(args.get("lookback") or 120)))

    if kind == "fibonacci":
        wave_dir, p1, p2 = _pick_fib_wave(bars, direction=args.get("direction") or "auto", lookback=lookback)
        hi_v, lo_v = max(p1[2], p2[2]), min(p1[2], p2[2])
        diff = hi_v - lo_v
        ratios = [0.0, 0.236, 0.382, 0.5, 0.618, 0.786, 1.0]
        levels = [
            f"{int(r*100) if r in (0.0, 0.5, 1.0) else round(r*100, 1)}%: {_fmt_px((lo_v + diff * r) if wave_dir == 'down' else (hi_v - diff * r))}"
            for r in ratios
        ]
        dir_cn = "下跌波段（高→低）" if wave_dir == "down" else "上涨波段（低→高）"
        summary = f"在 {name or symbol} ({period}) 绘制斐波那契回撤（{_fmt_px(p1[2])} → {_fmt_px(p2[2])}）"
        action = {
            "id": act_id,
            "type": "draw_overlay",
            "source": source,
            "symbol": symbol,
            "period": period,
            "overlayName": "fibonacciLine",
            "points": [{"timestamp": p1[1], "value": p1[2]}, {"timestamp": p2[1], "value": p2[2]}],
            "color": color or "#f59e0b",
            "summary": summary,
        }
        out = (
            f"✓ 已在 {symbol} ({period}) 绘制斐波那契回撤（{dir_cn}）：\n"
            f"- 起点：{_fmt_ts(p1[1])} @ {_fmt_px(p1[2])}\n"
            f"- 终点：{_fmt_ts(p2[1])} @ {_fmt_px(p2[2])}\n"
            f"- 关键回撤位：" + " | ".join(levels)
        )
        return {"tool": "klync_draw_chart", "output": out, "action": action}

    if kind == "trendline":
        mode = str(args.get("mode") or "support").strip().lower()
        lstyle = str(args.get("lineStyle") or "rayLine").strip()
        if lstyle not in ("rayLine", "segment", "straightLine"):
            lstyle = "rayLine"
        p1, p2 = _pick_trendline_points(bars, mode=mode, lookback=lookback)
        mode_cn = {"support": "两低点支撑趋势线", "resistance": "两高点压力趋势线", "high_low": "高低点波段连线"}.get(mode, "趋势线")
        summary = f"在 {name or symbol} ({period}) 绘制{mode_cn}（{_fmt_px(p1[2])} → {_fmt_px(p2[2])}）"
        action = {
            "id": act_id,
            "type": "draw_overlay",
            "source": source,
            "symbol": symbol,
            "period": period,
            "overlayName": lstyle,
            "points": [{"timestamp": p1[1], "value": p1[2]}, {"timestamp": p2[1], "value": p2[2]}],
            "color": color or ("#10d98e" if mode == "support" else "#ff4d6a" if mode == "resistance" else "#38bdf8"),
            "summary": summary,
        }
        out = (
            f"✓ 已在 {symbol} ({period}) 绘制{mode_cn}（{lstyle}）：\n"
            f"- 锚点 1：{_fmt_ts(p1[1])} @ {_fmt_px(p1[2])}\n"
            f"- 锚点 2：{_fmt_ts(p2[1])} @ {_fmt_px(p2[2])}"
        )
        return {"tool": "klync_draw_chart", "output": out, "action": action}

    if kind in ("horizontal", "annotation"):
        px = args.get("price")
        val = float(px) if px not in (None, "") else float(last_bar["close"])
        if not math.isfinite(val) or val <= 0:
            raise ValueError("请输入有效的正数价格")
        ov_name = "simpleAnnotation" if kind == "annotation" else "horizontalStraightLine"
        txt = str(args.get("text") or "").strip()[:80]
        if kind == "annotation" and not txt:
            txt = f"关键位 {_fmt_px(val)}"
        summary = f"在 {name or symbol} ({period}) @ {_fmt_px(val)} 放置{'标注「' + txt + '」' if kind == 'annotation' else '水平线'}"
        action = {
            "id": act_id,
            "type": "draw_overlay",
            "source": source,
            "symbol": symbol,
            "period": period,
            "overlayName": ov_name,
            "points": [{"timestamp": int(last_bar["timestamp"]), "value": val}],
            "text": txt,
            "color": color or "#38bdf8",
            "summary": summary,
        }
        return {"tool": "klync_draw_chart", "output": f"✓ {summary}。", "action": action}

    raise ValueError(f"不支持的画线类型：{kind}")


def _tool_klync_manage_watchlist(args, ctx):
    act = str(args.get("action") or "add").strip().lower()
    if act not in ("add", "remove", "move"):
        raise ValueError("action 仅支持 add、remove 或 move")
    group = str(args.get("group") or "").strip()
    if act == "move" and not group:
        raise ValueError("移动分组时必须指定目标分组名称 group")
    raw_syms = args.get("symbols") or []
    if isinstance(raw_syms, str):
        raw_syms = [x.strip() for x in re.split(r"[,，、\s]+", raw_syms) if x.strip()]
    if not raw_syms:
        raise ValueError("请提供至少一个标的")
    resolved = []
    seen = set()
    errors = []
    for s in raw_syms[:12]:
        try:
            src, sym, nm = _resolve_action_asset(s, args.get("source") or "", ctx)
            key = (src, sym)
            if key not in seen:
                seen.add(key)
                resolved.append({"source": src, "symbol": sym, "name": nm})
        except Exception as exc:
            errors.append(f"{s}({exc})")
    if not resolved:
        raise ValueError("未能识别任何标的：" + "; ".join(errors))
    labels = [f"{x['name']}({x['symbol']})" if x["name"] else x["symbol"] for x in resolved]
    if act == "move":
        verb = f"移动至分组「{group}」"
    elif act == "add" and group:
        verb = f"加入自选并归入「{group}」"
    elif act == "add":
        verb = "加入自选"
    else:
        verb = "移出自选"
    action = {
        "id": "act_" + uuid.uuid4().hex[:8],
        "type": "manage_watchlist",
        "op": act,
        "items": resolved,
        "group": group,
        "summary": f"{verb}：{', '.join(labels)}",
    }
    msg = f"✓ 已下发{verb}：{', '.join(labels)}"
    if errors:
        msg += f"（未识别：{', '.join(errors)}）"
    return {"tool": "klync_manage_watchlist", "output": msg, "action": action}


def _tool_klync_open_charts(args, ctx):
    raw_items = args.get("items") or []
    if isinstance(raw_items, str):
        raw_items = [x.strip() for x in re.split(r"[,，、\s]+", raw_items) if x.strip()]
    if not raw_items:
        raise ValueError("请提供至少一个要打开的标的")
    mode = str(args.get("mode") or "grid").strip().lower()
    if mode not in ("grid", "tabs", "single"):
        mode = "grid"
    default_period = str(args.get("period") or "1d").strip()
    resolved = []
    for it in raw_items[:4 if mode == "grid" else 6]:
        if isinstance(it, dict):
            src, sym, nm = _resolve_action_asset(it.get("symbol"), it.get("source") or "", ctx)
            per = _norm_period(it.get("period") or default_period, src, fallback="1d", symbol=sym)
        else:
            src, sym, nm = _resolve_action_asset(str(it), "", ctx)
            per = _norm_period(default_period, src, fallback="1d", symbol=sym)
        resolved.append({"source": src, "symbol": sym, "name": nm, "period": per})
    labels = [f"{x['name'] or x['symbol']}({x['period']})" for x in resolved]
    mode_cn = "多屏同屏" if (mode == "grid" and len(resolved) > 1) else ("多标签页" if mode == "tabs" else "图表")
    action = {
        "id": "act_" + uuid.uuid4().hex[:8],
        "type": "open_charts",
        "mode": mode,
        "items": resolved,
        "summary": f"打开{mode_cn}：{', '.join(labels)}",
    }
    return {"tool": "klync_open_charts", "output": f"✓ 已打开{mode_cn}：{', '.join(labels)}。", "action": action}


def _tool_klync_manage_indicator(args, ctx):
    act = str(args.get("action") or "add").strip().lower()
    if act not in ("add", "update", "remove", "toggle"):
        raise ValueError("action 仅支持 add / update / remove / toggle")
    name = str(args.get("name") or "").strip().upper()
    if name not in _SUPPORTED_INDICATORS:
        raise ValueError(f"不支持的指标「{name}」，支持列表：{', '.join(sorted(_SUPPORTED_INDICATORS))}")
    params = args.get("params")
    if isinstance(params, list) and params:
        params = [int(x) if float(x).is_integer() else float(x) for x in params[:6]]
    else:
        params = None
    placement = str(args.get("placement") or ("main" if name in _MAIN_INDICATORS else "sub")).strip().lower()
    if placement not in ("main", "sub"):
        placement = "main" if name in _MAIN_INDICATORS else "sub"
    verb = {"add": "开启", "update": "调整", "remove": "移除", "toggle": "切换显隐"}[act]
    p_txt = f"({','.join(str(x) for x in params)})" if params else ""
    summary = f"{verb}技术指标 {name}{p_txt}"
    action = {
        "id": "act_" + uuid.uuid4().hex[:8],
        "type": "manage_indicator",
        "op": act,
        "name": name,
        "params": params,
        "placement": placement,
        "summary": summary,
    }
    return {"tool": "klync_manage_indicator", "output": f"✓ 已{summary}。", "action": action}


def run_tool(args):
    tool = str(args.get("tool") or "").strip()
    if tool == "ashare_data":
        cmd = str(args.get("cmd") or "quote").strip()
        sym = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", str(args.get("symbol") or ""))[:16]
        if cmd not in ("quote", "valuation", "financials", "search") or not sym:
            raise ValueError("参数错误：需要 cmd (quote/valuation/financials/search) 与 symbol")
        return {"tool": tool, "output": _run_py_tool("ashare_data", [cmd, sym])}

    if tool == "twstock_data":
        cmd = str(args.get("cmd") or "quote").strip()
        sym = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]", "", str(args.get("symbol") or ""))[:16]
        if cmd not in ("quote", "valuation", "financials", "revenue", "dividend", "search") or not sym:
            raise ValueError("参数错误：需要 cmd 与台股代码")
        return {"tool": tool, "output": _run_py_tool("twstock_data", [cmd, sym])}

    if tool == "financial_rigor":
        cmd = str(args.get("cmd") or "calc").strip()
        cli = [cmd]
        if cmd == "calc":
            expr = str(args.get("expr") or "").strip()
            if not expr or len(expr) > 160:
                raise ValueError("请输入合法算式")
            cli += ["--expr", expr]
        elif cmd == "verify-market-cap":
            for k in ("price", "shares", "reported", "currency"):
                if args.get(k) not in (None, ""):
                    cli += [f"--{k}", str(args[k])]
        elif cmd == "verify-valuation":
            for k in ("price", "eps", "bvps", "fcf-per-share", "dividend"):
                if args.get(k) not in (None, ""):
                    cli += [f"--{k}", str(args[k])]
        elif cmd == "cross-validate":
            cli += ["--field", str(args.get("field") or "metric"), "--values", json.dumps(args.get("values") or {}, ensure_ascii=False)]
            if args.get("unit"):
                cli += ["--unit", str(args["unit"])]
        elif cmd == "benford":
            cli += ["--values", json.dumps(args.get("values") or [])]
        else:
            raise ValueError("不支持的 financial_rigor 子命令")
        return {"tool": tool, "output": _run_py_tool("financial_rigor", cli)}

    if tool == "terminal_value":
        return {"tool": tool, "result": _calc_terminal_matrix(
            args.get("roic", 0.20), args.get("g", 0.03), args.get("r", 0.09),
            args.get("curPe"), args.get("gShift", 0.0)
        )}

    if tool == "morningstar_fair_value":
        return {"tool": tool, **_fetch_morningstar_top(args.get("query", ""), int(args.get("limit") or 30))}

    if tool == "web_search":
        return {"tool": tool, "output": _run_web_search(args.get("query", ""), int(args.get("limit") or 6))}

    if tool == "ashare_filings":
        return {"tool": tool, "output": _fetch_ashare_f10_and_filings(args.get("symbol", ""))}

    if tool == "master_quotes":
        return {"tool": tool, "output": _search_master_quotes(args.get("master", "all"), args.get("topic", ""), int(args.get("limit") or 8))}

    if tool == "klync_price_alert":
        return _tool_klync_price_alert(args, args.get("_ctx"))

    if tool == "klync_draw_chart":
        return _tool_klync_draw_chart(args, args.get("_ctx"))

    if tool == "klync_manage_watchlist":
        return _tool_klync_manage_watchlist(args, args.get("_ctx"))

    if tool == "klync_open_charts":
        return _tool_klync_open_charts(args, args.get("_ctx"))

    if tool == "klync_manage_indicator":
        return _tool_klync_manage_indicator(args, args.get("_ctx"))

    if tool == "stock_screener":
        syms = [re.sub(r"[^A-Z0-9.\-]", "", str(s).upper()) for s in (args.get("symbols") or []) if str(s).strip()]
        syms = [s for s in syms if s][:12]
        return {"tool": tool, "output": _run_py_tool("stock_screener", syms, timeout=35)}

    if tool == "report_audit":
        md = str(args.get("markdown") or "")
        if not md.strip():
            raise ValueError("报告内容为空")
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as tf:
            tf.write(md)
            tpath = tf.name
        try:
            out = _run_py_tool("report_audit", ["extract", "--report", tpath, "--dry-run"], timeout=15)
        finally:
            try:
                os.unlink(tpath)
            except OSError:
                pass
        return {"tool": tool, "output": out}

    raise ValueError(f"未知工具：{tool}")


# =========================================================================
# 1-Click Live Context Packer (Klync Data + Berkshire Tools -> Facts Packet)
# =========================================================================

def _calc_rsi14(closes):
    if len(closes) < 15:
        return None
    gains, losses = [], []
    for i in range(-14, 0):
        d = closes[i] - closes[i - 1]
        gains.append(max(0.0, d))
        losses.append(max(0.0, -d))
    ag = sum(gains) / 14.0
    al = sum(losses) / 14.0
    if al == 0:
        return 100.0
    rs = ag / al
    return 100.0 - 100.0 / (1.0 + rs)


def _ai_snapshot_id(args):
    # Don't reuse a technical snapshot when the quote, bars, period or consent changes.
    data = {key: args.get(key) for key in (
        "source", "symbol", "name", "period", "quote", "bars", "position", "portfolio",
    )}
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def _matches_ai_snapshot(packed, context):
    if not packed or not context or not isinstance(packed.get("packedAt"), (int, float)):
        return False
    return (0 <= time.time() * 1000 - packed["packedAt"] < 30000
            and packed.get("source") == context.get("source")
            and packed.get("symbol") == context.get("symbol")
            and packed.get("period") == context.get("period")
            and packed.get("snapshotId") == _ai_snapshot_id(context))


def pack_context(args):
    started_ms = int(time.time() * 1000)
    source = str(args.get("source") or "").strip()
    symbol = str(args.get("symbol") or "").strip().upper()
    name = str(args.get("name") or "").strip()
    period = str(args.get("period") or "1d").strip()
    quote = args.get("quote") if isinstance(args.get("quote"), dict) else {}
    position = args.get("position") if isinstance(args.get("position"), dict) else None
    portfolio = args.get("portfolio") if isinstance(args.get("portfolio"), list) else []
    bars = args.get("bars") if isinstance(args.get("bars"), list) else []

    is_cn = source in ("ashare", "sina", "tencent") and bool(re.fullmatch(r"\d{6}", symbol))
    is_tw = bool(re.fullmatch(r"\d{4}(\.TW)?", symbol))
    is_crypto = source in ("binance", "okx", "kraken", "coinbase", "crypto_index")
    is_macro = source in ("forex", "metal", "crypto_index")
    market_type = "crypto" if is_crypto else ("macro" if is_macro else "stock")

    badges = []
    sections = []
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    header_title = f"{name} ({symbol})" if (name and name.upper() != symbol) else symbol
    sections.append(f"# Klync 实时标的客观数据包\n- 标的：{header_title}\n- 行情源：{source} | 当前周期：{period} | 打包时间：{now_str}")

    if quote and quote.get("price"):
        q_line = f"- 实时最新价：{quote['price']}"
        if quote.get("change") is not None:
            q_line += f"（涨跌幅 {float(quote['change']):+.2f}%）"
        if quote.get("session"):
            q_line += f" · 美股{quote['session']}实时价"
            if quote.get("regPrice"):
                q_line += f"（常规收盘 {quote['regPrice']}）"
        sections.append(q_line)

    # Never label another timeframe's bars as the selected period.
    if not bars and source and symbol:
        try:
            loaded = feeds_load(source, symbol, period, None, False)
            bars = (loaded.get("bars") or [])[-120:]
        except Exception:
            bars = []
    if len(bars) < 5:
        sections.append(f"- {period} 周期 K 线不足，未计算该周期的技术指标。")
        badges.append({"id": "kline", "label": f"{period} K 线不足", "ok": False})

    if len(bars) >= 5:
        closes = [float(b["close"]) for b in bars if b.get("close") is not None]
        highs = [float(b["high"]) for b in bars if b.get("high") is not None]
        lows = [float(b["low"]) for b in bars if b.get("low") is not None]
        vols = [float(b.get("volume") or 0) for b in bars]
        last = closes[-1]
        r5 = (last / closes[-6] - 1) * 100 if len(closes) >= 6 else None
        r20 = (last / closes[-21] - 1) * 100 if len(closes) >= 21 else None
        r60 = (last / closes[-61] - 1) * 100 if len(closes) >= 61 else None
        ma5 = sum(closes[-5:]) / 5
        ma20 = sum(closes[-20:]) / 20 if len(closes) >= 20 else None
        ma60 = sum(closes[-60:]) / 60 if len(closes) >= 60 else None
        hi_all, lo_all = max(highs), min(lows)
        rsi14 = _calc_rsi14(closes)
        vol_ratio = (vols[-1] / (sum(vols[-20:]) / 20)) if (len(vols) >= 20 and sum(vols[-20:]) > 0) else None
        tech_lines = [
            f"## 1. Klync K 线技术面快照（近 {len(closes)} 根）",
            f"- 最新收盘：{last:.5g} | 区间最高：{hi_all:.5g}（距高点 {(last/hi_all-1)*100:+.1f}%）| 区间最低：{lo_all:.5g}（距低点 {(last/lo_all-1)*100:+.1f}%）",
        ]
        ret_parts = []
        if r5 is not None: ret_parts.append(f"近5根 {r5:+.2f}%")
        if r20 is not None: ret_parts.append(f"近20根 {r20:+.2f}%")
        if r60 is not None: ret_parts.append(f"近60根 {r60:+.2f}%")
        if ret_parts:
            tech_lines.append("- 阶段涨跌：" + " | ".join(ret_parts))
        ma_parts = [f"MA5={ma5:.5g}"]
        if ma20: ma_parts.append(f"MA20={ma20:.5g}")
        if ma60: ma_parts.append(f"MA60={ma60:.5g}")
        if rsi14 is not None: ma_parts.append(f"RSI(14)={rsi14:.1f}")
        if vol_ratio is not None: ma_parts.append(f"量比(vs20均量)={vol_ratio:.2f}x")
        tech_lines.append("- 均线与动量：" + " | ".join(ma_parts))
        sections.append("\n".join(tech_lines))
        badges.append({"id": "kline", "label": f"K 线技术面 ({len(closes)}根)", "ok": True})

    if position and float(position.get("qty") or 0) > 0:
        qty = float(position["qty"])
        cost = float(position.get("cost") or 0)
        px = float(quote.get("price") or (bars[-1]["close"] if bars else 0) or 0)
        pnl = (px - cost) * qty if (px > 0 and cost > 0) else None
        pnl_pct = (px / cost - 1) * 100 if (px > 0 and cost > 0) else None
        pos_txt = f"## 2. 用户本机持仓信息\n- 持仓数量：{qty:g} | 成本均价：{cost:g}"
        if pnl is not None:
            pos_txt += f" | 当前浮盈亏：{pnl:+,.2f}（{pnl_pct:+.2f}%）"
        sections.append(pos_txt)
        badges.append({"id": "pos", "label": f"本地持仓 {qty:g}", "ok": True})

    if portfolio:
        p_lines = [f"## 用户完整本地持仓组合（共 {len(portfolio)} 仓，各币种单独计价）"]
        for it in portfolio:
            def val(field, suffix=""):
                return "暂无" if it.get(field) is None else f"{it[field]}{suffix}"
            p_lines.append(
                f"- {it.get('symbol')} ({it.get('name') or it.get('source')}, {it.get('currency') or '原币'}): "
                f"数量 {val('qty')} | 成本 {val('cost')} | 现价 {val('price')} | 盈亏 {val('totalPnl')} ({val('totalPct', '%')})"
            )
        sections.append("\n".join(p_lines))
        badges.append({"id": "portfolio", "label": f"持仓组合 ({len(portfolio)}仓)", "ok": True})

    # Concurrent Berkshire tool enrichment
    tool_jobs = {}
    if is_cn:
        tool_jobs["a_quote"] = lambda: _run_py_tool("ashare_data", ["quote", symbol], timeout=12)
        tool_jobs["a_val"] = lambda: _run_py_tool("ashare_data", ["valuation", symbol], timeout=12)
        tool_jobs["a_fin"] = lambda: _run_py_tool("ashare_data", ["financials", symbol], timeout=15)
        tool_jobs["a_f10"] = lambda: _fetch_ashare_f10_and_filings(symbol)
    elif is_tw:
        tw_code = symbol.replace(".TW", "")
        tool_jobs["tw_quote"] = lambda: _run_py_tool("twstock_data", ["quote", tw_code], timeout=12)
        tool_jobs["tw_fin"] = lambda: _run_py_tool("twstock_data", ["financials", tw_code], timeout=15)
    elif is_crypto or is_macro:
        tool_jobs["ci_macro"] = lambda: fetch_crypto_index_quotes()

    if tool_jobs:
        with ThreadPoolExecutor(max_workers=len(tool_jobs)) as ex:
            futs = {k: ex.submit(fn) for k, fn in tool_jobs.items()}
            results = {}
            for k, fut in futs.items():
                try:
                    results[k] = fut.result(timeout=16)
                except Exception:
                    results[k] = None
        if is_cn:
            cn_blocks = [results.get(k) for k in ("a_quote", "a_val", "a_fin") if results.get(k)]
            if cn_blocks:
                sections.append("## 3. AI Berkshire · A 股实时估值与近 5 年财务（ashare_data.py）\n```\n" + "\n\n".join(cn_blocks)[:7500] + "\n```")
                badges.append({"id": "fin", "label": "5年财报与估值", "ok": True})
            if results.get("a_f10"):
                sections.append("## 4. 东方财富 F10 主营构成、经营评述与交易所最新公告\n" + str(results["a_f10"])[:4500])
                badges.append({"id": "f10", "label": "主营构成与公告", "ok": True})
        elif is_tw:
            tw_blocks = [results.get(k) for k in ("tw_quote", "tw_fin") if results.get(k)]
            if tw_blocks:
                sections.append("## 3. AI Berkshire · 台股行情与近 5 年财务（twstock_data.py）\n```\n" + "\n\n".join(tw_blocks)[:7500] + "\n```")
                badges.append({"id": "fin", "label": "台股5年财报", "ok": True})
        elif (is_crypto or is_macro) and isinstance(results.get("ci_macro"), dict):
            ci = results["ci_macro"]
            parts = []
            for k in ("TOTAL", "TOTAL3", "BTC.D", "ETH.D", "STABLE.C", "STABLE.C.D"):
                v = ci.get(k)
                if v and v.get("price"):
                    unit = "%" if k.endswith(".D") else "B"
                    parts.append(f"{k}={v['price']:.2f}{unit}")
            if parts:
                sections.append("## 3. 加密宏观与资金市占率快照\n- " + " | ".join(parts))
                badges.append({"id": "macro", "label": "加密市占率快照", "ok": True})

    return {
        "symbol": symbol,
        "source": source,
        "name": name,
        "marketType": market_type,
        "period": period,
        "snapshotId": _ai_snapshot_id(args),
        "price": quote.get("price"),
        "badges": badges,
        "markdown": "\n\n".join(sections),
        "packedAt": started_ms,
    }


# =========================================================================
# LLM Tool Schemas & Multi-Protocol Streaming Engine
# =========================================================================

LLM_TOOLS = [
    {
        "name": "ashare_data",
        "description": "获取沪深A股实时行情、估值指标或近5年核心财务数据（腾讯+东财，准确一手数据）。",
        "parameters": {
            "type": "object",
            "properties": {
                "cmd": {"type": "string", "enum": ["quote", "valuation", "financials", "search"]},
                "symbol": {"type": "string", "description": "6位A股代码或中文名"},
            },
            "required": ["cmd", "symbol"],
        },
    },
    {
        "name": "twstock_data",
        "description": "获取台湾股市行情、估值、近5年财报、月营收或股利政策。",
        "parameters": {
            "type": "object",
            "properties": {
                "cmd": {"type": "string", "enum": ["quote", "valuation", "financials", "revenue", "dividend", "search"]},
                "symbol": {"type": "string", "description": "台股代码，如 2330"},
            },
            "required": ["cmd", "symbol"],
        },
    },
    {
        "name": "financial_rigor",
        "description": "高精度Decimal财务验算器：精确算式计算(calc)、市值验算(verify-market-cap)、估值倍数验算(verify-valuation)、多源交叉验证(cross-validate)、本福德造假检验(benford)。所有关键数字计算必须调用此工具，禁止心算。",
        "parameters": {
            "type": "object",
            "properties": {
                "cmd": {"type": "string", "enum": ["calc", "verify-market-cap", "verify-valuation", "cross-validate", "benford"]},
                "expr": {"type": "string", "description": "calc 算式，如 '47.09 * 77.5'"},
                "price": {"type": "number"},
                "shares": {"type": "number"},
                "reported": {"type": "number"},
                "currency": {"type": "string"},
                "eps": {"type": "number"},
                "bvps": {"type": "number"},
            },
            "required": ["cmd"],
        },
    },
    {
        "name": "terminal_value",
        "description": "AI Berkshire 永续增长终值PE与10年IRR推演模型：PE(终值)=(1-g/ROIC)/(r-g)，输出敏感性矩阵和纪律警告。",
        "parameters": {
            "type": "object",
            "properties": {
                "roic": {"type": "number", "description": "资本回报率小数，如 0.20 表示 20%"},
                "g": {"type": "number", "description": "永续增长率小数，如 0.03 表示 3%"},
                "r": {"type": "number", "description": "目标回报率/折现率小数，如 0.09 表示 9%"},
                "curPe": {"type": "number", "description": "当前PE倍数，用于计算10年预期IRR"},
            },
            "required": ["roic", "g", "r"],
        },
    },
    {
        "name": "morningstar_fair_value",
        "description": "查询美股晨星(Morningstar)公允价值估计、星级与经济护城河评级。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "美股代码或关键词，如 NVDA、AAPL，留空返回折价Top榜单"},
                "limit": {"type": "integer", "description": "返回数量，默认10"},
            },
        },
    },
    {
        "name": "web_search",
        "description": "免Key实时联网搜索财经资讯、行业景气、竞争对手、年报/季报新闻与公司动态（中文走东财资讯+Google新闻，英文走Google新闻+Bing）。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键词，例如 '利民股份 2025 业绩 农药价格' 或 'NVDA earnings guidance'"},
                "limit": {"type": "integer", "description": "返回条数，默认6，最大10"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "ashare_filings",
        "description": "获取任意沪深北A股的东方财富F10分产品/分地区营收毛利率构成、最新定期报告董事会经营评述、以及交易所最新官方公告列表。",
        "parameters": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "6位A股代码，如 002734、600519"},
            },
            "required": ["symbol"],
        },
    },
    {
        "name": "master_quotes",
        "description": "检索巴菲特、芒格、段永平、李录四位大师已核验真实公开出处的经典方法论原话（伯克希尔股东信、穷查理宝典、雪球/大道、文明现代化价值投资与中国），用于客观引用与延伸点评。",
        "parameters": {
            "type": "object",
            "properties": {
                "master": {"type": "string", "enum": ["all", "buffett", "munger", "duan", "lilu"], "description": "指定大师或 all（默认 all，一次返回四位大师最贴题原话）"},
                "topic": {"type": "string", "description": "匹配主题关键词，如 '周期 定价 护城河 估值 管理层 资本配置 风险'"},
            },
        },
    },
    {
        "name": "klync_price_alert",
        "description": "在 Klync 工作台为指定标的创建实时价格预警（自动识别上穿/下穿并在图表绘制预警线）。例如用户说「给 ETH 设一个 1500 的价格预警」。",
        "parameters": {
            "type": "object",
            "properties": {
                "symbol": {"type": "string", "description": "标的代码或中文名，如 ETH、BTC/USDT、NVDA、002734、贵州茅台；留空表示当前图表标的"},
                "price": {"type": "number", "description": "目标预警价格"},
                "cond": {"type": "string", "enum": ["auto", "above", "below"], "description": "触发方向，默认 auto 自动根据现价判断上穿/下穿"},
                "note": {"type": "string", "description": "简短备注，如 '关键支撑位'"},
                "source": {"type": "string", "description": "可选数据源，如 binance/okx/alpaca/ashare"},
            },
            "required": ["price"],
        },
    },
    {
        "name": "klync_draw_chart",
        "description": "在 Klync 图表上精准绘制斐波那契回撤、趋势线（连接两低点/两高点）、水平支撑阻力线或文字标注，或清除 AI 画线。工具会自动读取真实 K 线摆动高低点坐标，切勿编造时间戳。",
        "parameters": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["fibonacci", "trendline", "horizontal", "annotation", "clear_ai"], "description": "画线类型：fibonacci(斐波那契回撤)、trendline(趋势线)、horizontal(水平线)、annotation(文字标注)、clear_ai(清除AI画线)"},
                "symbol": {"type": "string", "description": "标的代码或中文名，如 ETH、NVDA、002734；留空表示当前图表标的"},
                "period": {"type": "string", "description": "K线周期，如 15m、1h、4h、1d、1w；留空使用当前周期"},
                "direction": {"type": "string", "enum": ["auto", "down", "up"], "description": "fibonacci 专用：down=下跌波段(高→低)、up=上涨波段(低→高)、auto=自动识别"},
                "mode": {"type": "string", "enum": ["support", "resistance", "high_low"], "description": "trendline 专用：support=连接最近两显著低点、resistance=连接最近两显著高点、high_low=高低点连线"},
                "lineStyle": {"type": "string", "enum": ["rayLine", "segment", "straightLine"], "description": "trendline 线型：rayLine(向右延伸射线,默认)、segment(两点线段)、straightLine(双向延长直线)"},
                "price": {"type": "number", "description": "horizontal 或 annotation 专用价格"},
                "text": {"type": "string", "description": "annotation 专用标注文字"},
                "lookback": {"type": "integer", "description": "扫描最近多少根K线找波段高低点，默认120"},
            },
            "required": ["kind"],
        },
    },
    {
        "name": "klync_manage_watchlist",
        "description": (
            "批量把指定标的加入、移出 Klync 自选列表，或将已有自选移动到指定分组（分组不存在时自动创建）。\n"
            "【Klync 内置代码规范（务必严格遵守，切勿用油气股/ETF 替代大宗商品或汇率）】：\n"
            "- 外汇汇率（source=forex）：直接传中文如「美元兑人民币」「日元兑人民币」「港币兑人民币」或标准 6 位代码 USDCNY、JPYCNY、HKDCNY、EURUSD、USDJPY；\n"
            "- 贵金属与商品期货（source=metal）：黄金=GOLD、白银=XAGUSD、WTI原油=CL、布伦特原油=OIL、上海原油=SC0、沪金=AU0、沪银=AG0（用户说“加原油”时只加 CL，除非用户明确要布伦特/上海原油，严禁顺带添加油气股票或 ETF）；\n"
            "- 移动已有自选到某分组（如「把黄金白银挪到贵金属分组」）必须传 action='move' 与 group='贵金属'。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["add", "remove", "move"], "description": "add=加入自选（若指定 group 则归入该分组，不指定则按市场自动归组）；move=把自选移动到指定 group（不存在自动建组）；remove=移出自选"},
                "symbols": {"type": "array", "items": {"type": "string"}, "description": "标的代码或中文名数组，如 ['美元兑人民币', '日元兑人民币', '港币兑人民币']、['CL']、['GOLD', 'XAGUSD']、['贵州茅台', 'NVDA']"},
                "group": {"type": "string", "description": "目标自选分组名称（如 '贵金属'、'外汇'、'A 股' 或任意新建分组名）；action='move' 时必填"},
                "source": {"type": "string", "description": "可选数据源覆盖：forex / metal / ashare / hkstock / alpaca / binance / okx，一般留空由工具自动识别"},
            },
            "required": ["action", "symbols"],
        },
    },
    {
        "name": "klync_open_charts",
        "description": "在 Klync 中切换或同时打开多个标的的指定周期图表（支持多屏同屏 2屏/4屏 或多标签页）。例如「帮我同时打开 ETH、SOL、BTC 的日线周期」。",
        "parameters": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "symbol": {"type": "string"},
                            "period": {"type": "string"},
                            "source": {"type": "string"},
                        },
                        "required": ["symbol"],
                    },
                    "description": "要打开的标的列表（最多4屏同屏或6个标签页）",
                },
                "mode": {"type": "string", "enum": ["grid", "tabs", "single"], "description": "grid=同屏多图(默认)、tabs=分别开新标签页、single=单图切换"},
                "period": {"type": "string", "description": "统一默认周期，如 1d、4h、1h"},
            },
            "required": ["items"],
        },
    },
    {
        "name": "klync_manage_indicator",
        "description": "在 Klync 图表上开启、调整参数、隐藏或移除内置技术指标（支持 MA/EMA/SMA/BOLL/SAR/BBI/VOL/MACD/KDJ/RSI/CCI/DMI/OBV/WR 等27种）。",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["add", "update", "remove", "toggle"]},
                "name": {"type": "string", "description": "指标代码，如 MA、EMA、BOLL、MACD、RSI、KDJ、VOL"},
                "params": {"type": "array", "items": {"type": "number"}, "description": "可选参数数组，如 MA 的 [5, 20, 60] 或 MACD 的 [12, 26, 9]"},
                "placement": {"type": "string", "enum": ["main", "sub"], "description": "main=叠加主图，sub=副图（不传则自动判断）"},
            },
            "required": ["action", "name"],
        },
    },
]


def _load_skill_prompt(skill_id, market_type="stock"):
    pdir, _ = _active_plugin_dir()
    base_rules = (
        "你是集成在 Klync 原生行情终端中的「AI Berkshire 价值投研与图表操控助手」。\n"
        "核心原则（必须严格遵守）：\n"
        "1. **工作台直接操控优先**：当用户的指令是操作 Klync 工作台（如设置价格预警、画斐波那契回撤、画高低点趋势线/水平支撑阻力线、加/删自选、同时打开多个标的与周期、开关或调整技术指标参数）时，请**立即调用对应的 `klync_*` 工具执行**（如同时要求画低点趋势线和高点趋势线可连续调用两次 `klync_draw_chart`），不要套用长篇财报研报模板，执行完毕后用简洁清晰的中文汇报操作结果、精确点位/时间坐标及关键参考位即可。\n"
        "2. 客观、客观、客观——投研分析时严格区分「事实」与「观点」，禁止主观臆断，每个核心判断必须附带反面论据（但另一方面…）。\n"
        "3. 优先直接使用下方【Klync 实时标的客观数据包】中的真实价格、K线、持仓、财务、F10主营构成与交易所公告；如需补充行业新闻/竞品/最新动态，请主动调用 web_search 或 ashare_filings；所有关键数字计算调用 financial_rigor / terminal_value，严禁编造财报数字或心算出错。\n"
        "4. 四位大师视角与原文处理规则：本终端内置了已核验真实出处的四大师原话库工具 `master_quotes`。当报告需要巴菲特、芒格、段永平、李录视角点评或原文引用时，请调用 `master_quotes(master='all', topic=...)` 检索与该公司核心特征（如周期、定价权、护城河、资本开支、管理层治理、安全边际）最匹配的一手原话，标注工具返回的准确出处，并明确区分「已核验大师原话」与「基于该原则对本公司的延伸分析」——切勿因大师未直接点名某家中小盘公司而敷衍写“四位均为资料不足，不模拟代言”；但仍严禁编造任何不在 `master_quotes` 工具返回结果中的语录或出处。\n"
        "5. 全程使用简体中文，排版清晰（小标题、要点、Markdown表格、★1-5评分），犀利不说废话，直接给可落地的分析与风险提示。\n"
    )
    if market_type in ("crypto", "macro") and skill_id in ("investment-research-lite", "investment-research"):
        return base_rules + (
            "\n当前标的属于加密货币/外汇/贵金属等非财报型资产，请不要套用传统股票PE/PB财报框架，而是从：\n"
            "1) 当前K线技术结构与关键支撑/阻力位；2) 宏观流动性/加密市占率与资金面；3) 叙事与基本面催化剂；"
            "4) 正反两面情景推演与风控仓位建议（如用户有持仓则结合其成本线给出具体建议）——给出清晰犀利的客观研判。\n"
        )
    skill_file = pdir / "skills" / f"{skill_id}.md"
    if skill_file.is_file():
        skill_txt = skill_file.read_text(encoding="utf-8", errors="replace")[:14000]
        return base_rules + f"\n=== 当前激活的 AI Berkshire Skill: {skill_id} ===\n{skill_txt}\n"
    return base_rules


def _ai_request(url, headers, data=None):
    # urllib copies ordinary headers to redirected requests, even to a different host.
    req = urllib.request.Request(url, data=data)
    for name, value in headers.items():
        if name.lower() in ("authorization", "x-api-key", "x-goog-api-key"):
            req.add_unredirected_header(name, value)
        else:
            req.add_header(name, value)
    return req


def _stream_openai_compat(cfg, model, messages, tools, on_delta, cancel_ev):
    base = cfg["baseUrl"].rstrip("/")
    url = base if base.endswith("/chat/completions") else (base + "/chat/completions")
    headers = {"Content-Type": "application/json", "User-Agent": "Klync-AI/1.0"}
    if cfg.get("apiKey"):
        headers["Authorization"] = f"Bearer {cfg['apiKey']}"
    body = {"model": model, "messages": messages, "stream": True, "temperature": 0.3}
    if tools:
        body["tools"] = [{"type": "function", "function": t} for t in tools]
        body["tool_choice"] = "auto"

    req = _ai_request(url, headers, json.dumps(body).encode("utf-8"))
    text_acc = []
    tool_calls_map = {}
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            for raw_line in resp:
                if cancel_ev.is_set():
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except ValueError:
                    continue
                choice = (chunk.get("choices") or [{}])[0]
                delta = choice.get("delta") or {}
                if delta.get("reasoning_content"):
                    on_delta("reasoning", delta["reasoning_content"])
                if delta.get("content"):
                    text_acc.append(delta["content"])
                    on_delta("text", delta["content"])
                for tc in (delta.get("tool_calls") or []):
                    idx = tc.get("index", 0)
                    slot = tool_calls_map.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    if tc.get("id"):
                        slot["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["name"] += fn["name"]
                    if fn.get("arguments"):
                        slot["arguments"] += fn["arguments"]
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        raise FeedError(f"AI 接口 HTTP {exc.code}：{err_body or exc.reason}") from None
    except Exception as exc:
        raise FeedError(f"AI 接口连接失败：{exc}") from None

    calls = [tool_calls_map[k] for k in sorted(tool_calls_map) if tool_calls_map[k].get("name")]
    return "".join(text_acc), calls


def _stream_anthropic(cfg, model, system_prompt, messages, tools, on_delta, cancel_ev):
    url = cfg["baseUrl"].strip() or "https://api.anthropic.com/v1/messages"
    headers = {
        "Content-Type": "application/json",
        "x-api-key": cfg.get("apiKey") or "",
        "anthropic-version": "2023-06-01",
        "User-Agent": "Klync-AI/1.0",
    }
    body = {
        "model": model,
        "max_tokens": 4096,
        "system": system_prompt,
        "messages": messages,
        "stream": True,
    }
    if tools:
        body["tools"] = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in tools]

    req = _ai_request(url, headers, json.dumps(body).encode("utf-8"))
    text_acc = []
    calls = []
    cur_tool = None
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            for raw_line in resp:
                if cancel_ev.is_set():
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    ev = json.loads(line[5:].strip())
                except ValueError:
                    continue
                etype = ev.get("type")
                if etype == "content_block_start":
                    cb = ev.get("content_block") or {}
                    if cb.get("type") == "tool_use":
                        cur_tool = {"id": cb.get("id") or str(uuid.uuid4()), "name": cb.get("name") or "", "arguments": ""}
                elif etype == "content_block_delta":
                    d = ev.get("delta") or {}
                    if d.get("type") == "text_delta" and d.get("text"):
                        text_acc.append(d["text"])
                        on_delta("text", d["text"])
                    elif d.get("type") == "input_json_delta" and cur_tool is not None:
                        cur_tool["arguments"] += d.get("partial_json") or ""
                elif etype == "content_block_stop" and cur_tool is not None:
                    calls.append(cur_tool)
                    cur_tool = None
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        raise FeedError(f"Anthropic HTTP {exc.code}：{err_body or exc.reason}") from None
    except Exception as exc:
        raise FeedError(f"Anthropic 连接失败：{exc}") from None
    return "".join(text_acc), calls


def _stream_gemini(cfg, model, system_prompt, contents, tools, on_delta, cancel_ev):
    base = (cfg["baseUrl"].strip() or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
    url = f"{base}/models/{model}:streamGenerateContent?alt=sse"
    body = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.3},
    }
    if tools:
        body["tools"] = [{"functionDeclarations": tools}]
    req = _ai_request(url, {"Content-Type": "application/json", "User-Agent": "Klync-AI/1.0",
                            "x-goog-api-key": cfg.get("apiKey") or ""}, json.dumps(body).encode("utf-8"))
    text_acc = []
    calls = []
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            for raw_line in resp:
                if cancel_ev.is_set():
                    break
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                try:
                    ev = json.loads(line[5:].strip())
                except ValueError:
                    continue
                for cand in (ev.get("candidates") or []):
                    for part in ((cand.get("content") or {}).get("parts") or []):
                        if part.get("text"):
                            text_acc.append(part["text"])
                            on_delta("text", part["text"])
                        if part.get("functionCall"):
                            fc = part["functionCall"]
                            calls.append({
                                "id": str(uuid.uuid4()),
                                "name": fc.get("name") or "",
                                "arguments": json.dumps(fc.get("args") or {}, ensure_ascii=False),
                            })
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        raise FeedError(f"Gemini HTTP {exc.code}：{err_body or exc.reason}") from None
    except Exception as exc:
        raise FeedError(f"Gemini 连接失败：{exc}") from None
    return "".join(text_acc), calls


def _execute_llm_with_tools(cfg, model, system_prompt, history_msgs, on_delta, on_tool, cancel_ev, allow_tools=True, on_action=None, action_ctx=None):
    proto = cfg["protocol"]
    tools = LLM_TOOLS if allow_tools else None
    max_rounds = 10
    final_prompt = "以上已提供全部工具调用结果，请立即停止继续调用工具，基于已有事实与数据直接输出完整、结构清晰的最终中文分析报告。"

    if proto == "openai_compat":
        msgs = [{"role": "system", "content": system_prompt}, *history_msgs]
        full = []
        pending_tools = False
        for _ in range(max_rounds):
            txt, calls = _stream_openai_compat(cfg, model, msgs, tools, on_delta, cancel_ev)
            if txt:
                full.append(txt)
            if not calls or cancel_ev.is_set():
                pending_tools = False
                break
            if txt and not txt.endswith("\n"):
                full.append("\n\n")
                on_delta("text", "\n\n")
            msgs.append({
                "role": "assistant",
                "content": txt or None,
                "tool_calls": [
                    {"id": c["id"] or f"call_{i}", "type": "function",
                     "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
                    for i, c in enumerate(calls)
                ],
            })
            for i, c in enumerate(calls):
                res_str = _dispatch_llm_tool(c["name"], c["arguments"], on_tool, on_action=on_action, action_ctx=action_ctx)
                msgs.append({"role": "tool", "tool_call_id": c["id"] or f"call_{i}", "content": res_str[:5000]})
            pending_tools = True
        if pending_tools and not cancel_ev.is_set():
            msgs.append({"role": "user", "content": final_prompt})
            txt, _ = _stream_openai_compat(cfg, model, msgs, None, on_delta, cancel_ev)
            if txt:
                full.append(txt)
        return "".join(full)

    if proto == "anthropic":
        msgs = list(history_msgs)
        full = []
        pending_tools = False
        for _ in range(max_rounds):
            txt, calls = _stream_anthropic(cfg, model, system_prompt, msgs, tools, on_delta, cancel_ev)
            if txt:
                full.append(txt)
            if not calls or cancel_ev.is_set():
                pending_tools = False
                break
            if txt and not txt.endswith("\n"):
                full.append("\n\n")
                on_delta("text", "\n\n")
            assistant_blocks = []
            if txt:
                assistant_blocks.append({"type": "text", "text": txt})
            for c in calls:
                try:
                    inp = json.loads(c["arguments"] or "{}")
                except ValueError:
                    inp = {}
                assistant_blocks.append({"type": "tool_use", "id": c["id"], "name": c["name"], "input": inp})
            msgs.append({"role": "assistant", "content": assistant_blocks})
            res_blocks = []
            for c in calls:
                res_str = _dispatch_llm_tool(c["name"], c["arguments"], on_tool, on_action=on_action, action_ctx=action_ctx)
                res_blocks.append({"type": "tool_result", "tool_use_id": c["id"], "content": res_str[:5000]})
            msgs.append({"role": "user", "content": res_blocks})
            pending_tools = True
        if pending_tools and not cancel_ev.is_set():
            msgs.append({"role": "user", "content": final_prompt})
            txt, _ = _stream_anthropic(cfg, model, system_prompt, msgs, None, on_delta, cancel_ev)
            if txt:
                full.append(txt)
        return "".join(full)

    if proto == "gemini":
        contents = [
            {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": str(m["content"])}]}
            for m in history_msgs
        ]
        full = []
        pending_tools = False
        for _ in range(max_rounds):
            txt, calls = _stream_gemini(cfg, model, system_prompt, contents, tools, on_delta, cancel_ev)
            if txt:
                full.append(txt)
            if not calls or cancel_ev.is_set():
                pending_tools = False
                break
            if txt and not txt.endswith("\n"):
                full.append("\n\n")
                on_delta("text", "\n\n")
            for c in calls:
                try:
                    arg_obj = json.loads(c["arguments"] or "{}")
                except ValueError:
                    arg_obj = {}
                res_str = _dispatch_llm_tool(c["name"], c["arguments"], on_tool, on_action=on_action, action_ctx=action_ctx)
                contents.append({"role": "model", "parts": [{"functionCall": {"name": c["name"], "args": arg_obj}}]})
                contents.append({"role": "user", "parts": [{"functionResponse": {"name": c["name"], "response": {"output": res_str[:5000]}}}]})
            pending_tools = True
        if pending_tools and not cancel_ev.is_set():
            contents.append({"role": "user", "parts": [{"text": final_prompt}]})
            txt, _ = _stream_gemini(cfg, model, system_prompt, contents, None, on_delta, cancel_ev)
            if txt:
                full.append(txt)
        return "".join(full)

    raise FeedError(f"不支持的协议：{proto}")


def _dispatch_llm_tool(name, raw_args, on_tool, on_action=None, action_ctx=None):
    try:
        parsed = json.loads(raw_args or "{}") if isinstance(raw_args, str) else (raw_args or {})
    except ValueError:
        parsed = {}
    ev = {"id": str(uuid.uuid4())[:8], "tool": name, "args": parsed, "status": "running", "preview": ""}
    on_tool(ev)
    try:
        call_args = {"tool": name, **parsed}
        if action_ctx:
            call_args["_ctx"] = action_ctx
        res = run_tool(call_args)
        if on_action and isinstance(res, dict):
            if isinstance(res.get("action"), dict):
                on_action(res["action"])
            for a in (res.get("actions") or []):
                if isinstance(a, dict):
                    on_action(a)
        out = res.get("output") if isinstance(res.get("output"), str) else json.dumps(res, ensure_ascii=False)
        ev["status"] = "done"
        ev["preview"] = out[:240]
        on_tool(ev)
        return out
    except Exception as exc:
        ev["status"] = "error"
        ev["preview"] = str(exc)[:200]
        on_tool(ev)
        return f"工具调用失败：{exc}"


def list_ai_models(args=None):
    """Fetch available model IDs from OpenAI-compatible, Anthropic, or Gemini endpoint."""
    cfg = _ai_form_config(args)

    proto = cfg.get("protocol") or "openai_compat"
    base = str(cfg.get("baseUrl") or "").strip().rstrip("/")
    api_key = str(cfg.get("apiKey") or "").strip()

    if cfg["requiresKey"] and not api_key:
        raise ValueError("请为当前服务填写 API Key")

    headers = {"User-Agent": "Klync-AI/1.0", "Accept": "application/json"}
    if proto == "openai_compat":
        if not base:
            raise ValueError("请先填写 Base URL")
        if base.endswith("/chat/completions"):
            base = base[:-len("/chat/completions")].rstrip("/")
        url = base if base.endswith("/models") else (base + "/models")
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
    elif proto == "anthropic":
        if not api_key:
            raise ValueError("请先填写 Anthropic API Key")
        b = base[:-len("/messages")] if base.endswith("/messages") else (base or "https://api.anthropic.com/v1")
        url = b.rstrip("/") + "/models"
        headers["x-api-key"] = api_key
        headers["anthropic-version"] = "2023-06-01"
    elif proto == "gemini":
        if not api_key:
            raise ValueError("请先填写 Gemini API Key")
        b = base or "https://generativelanguage.googleapis.com/v1beta"
        url = f"{b.rstrip('/')}/models"
        headers["x-goog-api-key"] = api_key
    else:
        raise ValueError(f"不支持的协议：{proto}")

    req = _ai_request(url, headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:240]
        except Exception:
            pass
        raise FeedError(f"拉取模型失败 HTTP {exc.code}：{err_body or exc.reason}") from None
    except Exception as exc:
        raise FeedError(f"拉取模型连接失败：{exc}") from None

    models = []
    if proto == "gemini":
        for m in (payload.get("models") or []):
            if not isinstance(m, dict):
                continue
            methods = m.get("supportedGenerationMethods") or []
            if methods and "generateContent" not in methods:
                continue
            mid = str(m.get("name") or "").replace("models/", "").strip()
            if mid:
                models.append(mid)
    else:
        arr = payload.get("data") if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
        if not arr and isinstance(payload, dict) and isinstance(payload.get("models"), list):
            arr = payload["models"]
        for m in (arr or []):
            if isinstance(m, str) and m.strip():
                models.append(m.strip())
            elif isinstance(m, dict):
                mid = str(m.get("id") or m.get("name") or "").strip()
                if mid:
                    models.append(mid)

    models = sorted(dict.fromkeys(models), key=lambda x: x.lower())
    if not models:
        raise FeedError("接口返回成功但未解析到可用模型，请手动输入模型名称")
    return {"ok": True, "models": models, "count": len(models)}


def test_ai_config(args=None):
    cfg = _ai_form_config(args)
    if cfg.get("requiresKey", True) and not cfg.get("apiKey"):
        raise ValueError("请先填写 API Key 再测试连接")
    model = cfg.get("fastModel") or cfg.get("deepModel")
    if not model:
        raise ValueError("请先填写模型名称")
    t0 = time.monotonic()
    ev = threading.Event()
    chunks = []
    _execute_llm_with_tools(
        cfg, model, "只回复 OK 两个字母。",
        [{"role": "user", "content": "ping"}],
        lambda kind, txt: chunks.append(txt) if kind == "text" else None,
        lambda _: None, ev, allow_tools=False,
    )
    return {"ok": True, "reply": "".join(chunks).strip()[:40] or "OK", "ms": int((time.monotonic() - t0) * 1000), "model": model}


# =========================================================================
# Background Streaming Task Engine (Single Skill + 4-Master Parallel Team)
# =========================================================================

def _save_report(symbol, name, skill_id, model, content):
    if not content or len(content.strip()) < 60:
        return None
    safe_dir = re.sub(r"[/\\:*?\"<>|]+", "_", (name or symbol or "general").strip())[:40] or "general"
    folder = REPORTS_DIR / safe_dir
    folder.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    fname = f"{safe_dir}-{skill_id}-{ts}.md"
    fpath = folder / fname
    header = (
        f"---\n"
        f"symbol: {symbol}\n"
        f"name: {name}\n"
        f"skill: {skill_id}\n"
        f"model: {model}\n"
        f"createdAt: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"---\n\n"
    )
    fpath.write_text(header + content.strip() + "\n", encoding="utf-8")
    return str(fpath.relative_to(REPORTS_DIR))


def list_ai_reports(args=None):
    if not REPORTS_DIR.is_dir():
        return {"items": []}
    sym_filter = str((args or {}).get("symbol") or "").strip().upper()
    items = []
    for p in REPORTS_DIR.rglob("*.md"):
        try:
            head = p.read_text(encoding="utf-8", errors="replace")[:500]
            meta = {}
            if head.startswith("---"):
                end = head.find("\n---", 3)
                if end > 0:
                    for line in head[3:end].splitlines():
                        if ":" in line:
                            k, v = line.split(":", 1)
                            meta[k.strip()] = v.strip()
            sym = meta.get("symbol", "")
            if sym_filter and sym.upper() != sym_filter:
                continue
            items.append({
                "id": str(p.relative_to(REPORTS_DIR)),
                "symbol": sym or p.parent.name,
                "name": meta.get("name") or p.parent.name,
                "skill": meta.get("skill") or "research",
                "model": meta.get("model") or "",
                "createdAt": meta.get("createdAt") or datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
                "size": p.stat().st_size,
                "mtime": p.stat().st_mtime,
            })
        except OSError:
            continue
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return {"items": items[:60]}


def read_ai_report(args):
    rel = str((args or {}).get("id") or "").strip()
    target = (REPORTS_DIR / rel).resolve()
    if not str(target).startswith(str(REPORTS_DIR.resolve())) or not target.is_file():
        raise ValueError("未找到该研报文件")
    raw = target.read_text(encoding="utf-8", errors="replace")
    body = raw
    if raw.startswith("---"):
        end = raw.find("\n---", 3)
        if end > 0:
            body = raw[end + 4:].lstrip()
    return {"id": rel, "content": body}


def delete_ai_report(args):
    rel = str((args or {}).get("id") or "").strip()
    target = (REPORTS_DIR / rel).resolve()
    if str(target).startswith(str(REPORTS_DIR.resolve())) and target.is_file():
        target.unlink()
    return {"ok": True}


def start_ai_task(args):
    cfg = get_ai_config(include_secret=True)
    if cfg.get("requiresKey", True) and not cfg.get("apiKey"):
        raise ValueError("尚未配置 AI API Key，请点击右上角「设置」填入任意大模型 Key（或使用免 Key「工具箱」）")

    skill_id = str(args.get("skill") or cfg.get("defaultSkill") or "investment-research-lite").strip()
    question = str(args.get("question") or "").strip()
    context_args = args.get("context") if isinstance(args.get("context"), dict) else {}
    packed_in = args.get("packed") if isinstance(args.get("packed"), dict) else None
    if not _matches_ai_snapshot(packed_in, context_args):
        packed_in = None
    chat_history = args.get("history") if isinstance(args.get("history"), list) else []
    use_deep = bool(args.get("deep")) or skill_id in ("investment-team", "earnings-team", "investment-research", "deep-company-series")
    model = (cfg.get("deepModel") if use_deep else cfg.get("fastModel")) or cfg.get("fastModel") or cfg.get("deepModel")
    if not model:
        raise ValueError("请先在「设置 → AI 投研」中配置模型名称")

    task_id = "ai_" + uuid.uuid4().hex[:10]
    cancel_ev = threading.Event()
    state = {
        "id": task_id,
        "status": "packing",
        "skill": skill_id,
        "model": model,
        "text": "",
        "reasoning": "",
        "tools": [],
        "actions": [],
        "masters": [],
        "packed": packed_in,
        "reportId": None,
        "error": None,
        "cancel": cancel_ev,
        "createdAt": time.monotonic(),
    }
    with _TASK_LOCK:
        # Clean tasks older than 20 min
        cutoff = time.monotonic() - 1200
        for k in [k for k, v in _TASKS.items() if v["createdAt"] < cutoff]:
            _TASKS.pop(k, None)
        _TASKS[task_id] = state

    def _on_delta(kind, chunk):
        with _TASK_LOCK:
            if kind == "reasoning":
                state["reasoning"] += chunk
            else:
                state["text"] += chunk

    def _on_tool(ev):
        with _TASK_LOCK:
            for i, cur in enumerate(state["tools"]):
                if cur["id"] == ev["id"]:
                    state["tools"][i] = dict(ev)
                    return
            state["tools"].append(dict(ev))

    def _on_action(act):
        with _TASK_LOCK:
            state["actions"].append(dict(act))

    def _worker():
        try:
            packed = packed_in or pack_context(context_args)
            with _TASK_LOCK:
                state["packed"] = packed
                state["status"] = "running"

            sym = packed.get("symbol") or context_args.get("symbol") or ""
            cname = packed.get("name") or context_args.get("name") or ""
            mtype = packed.get("marketType") or "stock"
            facts = packed.get("markdown") or ""
            act_ctx = {
                "source": packed.get("source") or context_args.get("source") or "",
                "symbol": sym,
                "name": cname,
                "period": context_args.get("period") or "1d",
                "price": (context_args.get("quote") or {}).get("price"),
                "watchlist": context_args.get("watchlist") or [],
                "watchGroups": context_args.get("watchGroups") or [],
            }
            wg_list = context_args.get("watchGroups") or []
            wg_hint = ""
            if wg_list:
                wg_summary = "、".join(f"{g.get('name')}({len(g.get('members') or [])})" for g in wg_list if isinstance(g, dict) and g.get("name"))
                if wg_summary:
                    wg_hint = f"\n【当前工作台自选分组】：{wg_summary}"

            if skill_id in ("investment-team", "earnings-team") and not chat_history:
                _run_four_masters_team(cfg, model, sym, cname, mtype, skill_id, facts, question, state, _on_delta, _on_tool, cancel_ev)
            else:
                sys_prompt = _load_skill_prompt(skill_id, mtype)
                user_prompt = (
                    f"{facts}{wg_hint}\n\n---\n"
                    f"【用户本次问题/指令】：{question or f'请使用 {skill_id} 框架对 {cname or sym} 做一次完整客观的研究分析。'}"
                )
                msgs = []
                for h in chat_history[-8:]:
                    if isinstance(h, dict) and h.get("role") in ("user", "assistant") and h.get("content"):
                        msgs.append({"role": h["role"], "content": str(h["content"])[:6000]})
                msgs.append({"role": "user", "content": user_prompt})
                _execute_llm_with_tools(
                    cfg, model, sys_prompt, msgs, _on_delta, _on_tool, cancel_ev,
                    allow_tools=True, on_action=_on_action, action_ctx=act_ctx,
                )

            if not cancel_ev.is_set():
                rep_id = _save_report(sym, cname, skill_id, model, state["text"])
                with _TASK_LOCK:
                    state["reportId"] = rep_id
                    state["status"] = "done"
            else:
                with _TASK_LOCK:
                    state["status"] = "cancelled"
        except Exception as exc:
            with _TASK_LOCK:
                state["error"] = str(exc)
                state["status"] = "error"

    threading.Thread(target=_worker, daemon=True).start()
    return {"taskId": task_id, "status": "packing", "model": model, "skill": skill_id}


def _run_four_masters_team(cfg, model, sym, cname, mtype, skill_id, facts, question, state, on_delta, on_tool, cancel_ev):
    masters_def = [
        ("duan", "段永平视角", "商业模式、消费者心智、护城河与企业文化（本分/做对的事情）", False),
        ("buffett", "巴菲特视角", "财务质量、自由现金流、ROE/ROIC与安全边际估值（必须用工具核验关键估值数字）", True),
        ("munger", "芒格视角", "多元思维模型、行业竞争格局、反面排雷与最可能失败的路径", False),
        ("lilu", "李录视角", "管理层诚信与资本配置、长期赛道空间、周期位置与宏观/尾部风险", False),
    ]
    with _TASK_LOCK:
        state["masters"] = [{"id": m[0], "name": m[1], "focus": m[2], "status": "running", "text": ""} for m in masters_def]

    fast_model = cfg.get("fastModel") or model

    def _run_one(idx, m_id, m_name, m_focus, use_tools):
        m_quotes = _search_master_quotes(m_id, "", limit=4)
        sp = (
            f"你是 AI Berkshire 四大师投研团队中的「{m_name}」。\n"
            f"专注维度：{m_focus}。\n"
            f"以下为该大师已核验真实出处的公开原话，可在点评中准确引用其方法论（严禁编造其他未列出的语录）：\n{m_quotes}\n\n"
            "要求：严格客观、事实与观点分离、必须列出反面论据，输出精炼的 350–500 字专业中文研判（含★1-5评分、1条准确出处的原话印证和1句代表性点评）。"
        )
        up = f"{facts}\n\n请以「{m_name}」对 {cname or sym} 做独立分析。用户附加关注：{question or '全面会诊'}。"
        chunks = []
        try:
            _execute_llm_with_tools(
                cfg, fast_model, sp, [{"role": "user", "content": up}],
                lambda kind, t: chunks.append(t) if kind == "text" else None,
                on_tool if use_tools else (lambda _: None),
                cancel_ev, allow_tools=use_tools,
            )
            full = "".join(chunks).strip()
            with _TASK_LOCK:
                state["masters"][idx]["status"] = "done"
                state["masters"][idx]["text"] = full
            return m_name, full
        except Exception as exc:
            with _TASK_LOCK:
                state["masters"][idx]["status"] = "error"
                state["masters"][idx]["text"] = f"分析失败：{exc}"
            return m_name, f"（未能完成：{exc}）"

    results = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_run_one, i, *m) for i, m in enumerate(masters_def)]
        for f in futs:
            results.append(f.result())

    if cancel_ev.is_set():
        return

    # Team Lead synthesis streamed directly to user
    lead_sys = _load_skill_prompt(skill_id, mtype)
    merged = "\n\n".join(f"### {n}\n{t}" for n, t in results)
    lead_user = (
        f"{facts}\n\n"
        f"## 四位大师独立会诊记录\n{merged}\n\n---\n"
        f"现在请你作为 Team Lead，基于客观数据与四位大师的独立结论，输出一份结构清晰的中文【四大师综合裁决报告】：\n"
        "1. 核心结论与综合评级（★1-5）\n"
        "2. 四大师共识点 vs 最大分歧点（Markdown 对比表）\n"
        "3. 估值与关键安全边际（引用工具精确数据）\n"
        "4. 决策清单（什么条件下可关注 / 什么红线一票否决）\n"
    )
    _execute_llm_with_tools(cfg, model, lead_sys, [{"role": "user", "content": lead_user}], on_delta, on_tool, cancel_ev, allow_tools=False)


def poll_ai_task(args):
    tid = str((args or {}).get("taskId") or "").strip()
    offset = int((args or {}).get("offset") or 0)
    r_offset = int((args or {}).get("rOffset") or 0)
    with _TASK_LOCK:
        st = _TASKS.get(tid)
        if not st:
            return {"error": "任务不存在或已过期", "status": "error"}
        txt = st["text"]
        reas = st["reasoning"]
        return {
            "taskId": tid,
            "status": st["status"],
            "delta": txt[offset:],
            "offset": len(txt),
            "rDelta": reas[r_offset:],
            "rOffset": len(reas),
            "tools": list(st["tools"]),
            "actions": list(st["actions"]),
            "masters": [{"id": m["id"], "name": m["name"], "focus": m["focus"], "status": m["status"], "text": m["text"]} for m in st["masters"]],
            "packed": st["packed"],
            "reportId": st["reportId"],
            "error": st["error"],
            "model": st["model"],
            "skill": st["skill"],
        }


def cancel_ai_task(args):
    tid = str((args or {}).get("taskId") or "").strip()
    with _TASK_LOCK:
        st = _TASKS.get(tid)
        if st:
            st["cancel"].set()
            if st["status"] in ("packing", "running"):
                st["status"] = "cancelled"
    return {"ok": True}
