"""Aggregated market overview feed for Klync Market Hub (local requests, TTL-cached)."""
import market_calendar
import market_earnings
import market_macro
import math
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlencode
import re
import threading
import time

from feeds import (
    FeedError, _fetch_text, fetch_crypto_index_quotes, get_json,
    load_crypto_index, load_forex, load_metal, load_tencent, load_yahoo,
)

_LOCK = threading.Lock()
_CACHE = {}


def _cached(key, ttl, fn, force=False):
    now = time.monotonic()
    if not force:
        with _LOCK:
            hit = _CACHE.get(key)
            if hit and now - hit[0] < ttl:
                return hit[1]
    val = fn()
    with _LOCK:
        _CACHE[key] = (time.monotonic(), val)
    return val


def _fnum(v, default=None):
    try:
        n = float(v)
        return n if math.isfinite(n) else default
    except (TypeError, ValueError):
        return default


def _parse_sina_lines(txt):
    out = {}
    for line in txt.splitlines():
        if '="' not in line:
            continue
        lhs, rhs = line.split('="', 1)
        code = lhs.split("hq_str_")[-1].strip()
        out[code] = rhs.rstrip('"; \r\n').split(",")
    return out


def _fetch_indices():
    defs = [
        ("s_sh000001", "sh000001", "上证综指", "SH000001", "cn", "ashare", "SH000001"),
        ("s_sz399001", "sz399001", "深证成指", "SZ399001", "cn", "ashare", "SZ399001"),
        ("hkHSI", "hsi", "恒生指数", "HSI", "hk", "hkstock", "HSI"),
        ("gb_$inx", "sp500", "S&P 500", "SPX", "us", "yahoo", "^GSPC"),
        ("gb_$ndx", "ndx", "Nasdaq 100", "NDX", "us", "yahoo", "^NDX"),
        ("int_nikkei", "nikkei", "日经 225", "NI225", "jp", "yahoo", "^N225"),
        ("int_ftse", "ftse", "FTSE 100", "UKX", "eu", "yahoo", "^FTSE"),
        ("int_dax", "dax", "德国 DAX", "DAX", "eu", "yahoo", "^GDAXI"),
    ]
    codes = ",".join(d[0] for d in defs)
    txt = _fetch_text("https://hq.sinajs.cn/list=" + codes,
                      {"Referer": "https://finance.sina.com.cn/"}, encoding="gbk")
    parsed = _parse_sina_lines(txt)
    items = []
    for sina_code, key, name, ticker, region, chart_src, chart_sym in defs:
        p = parsed.get(sina_code)
        if not p or len(p) < 4:
            continue
        price = pct = diff = None
        if sina_code.startswith("s_"):
            price, diff, pct = _fnum(p[1]), _fnum(p[2]), _fnum(p[3])
        elif sina_code.startswith("hk"):
            if len(p) >= 9:
                price, diff, pct = _fnum(p[6]), _fnum(p[7]), _fnum(p[8])
        elif sina_code.startswith("gb_"):
            if len(p) >= 5:
                price, pct, diff = _fnum(p[1]), _fnum(p[2]), _fnum(p[4])
        elif sina_code.startswith("int_"):
            price, diff, pct = _fnum(p[1]), _fnum(p[2]), _fnum(p[3])
        if price is None or price <= 0:
            continue
        items.append({
            "key": key, "name": name, "ticker": ticker, "region": region,
            "price": price, "diff": diff, "pct": pct,
            "source": chart_src, "symbol": chart_sym,
        })
    return items


def _fetch_hero_series(hero_key):
    hk = str(hero_key or "sh000001").lower()
    series = []
    title = "上证综合指数"
    ticker = "000001"
    source = "ashare"
    symbol = "000001"
    unit = ""

    def from_rows(rows):
        return [[int(r["timestamp"]), float(r["close"])] for r in rows[-90:] if r.get("close")]

    if hk == "sh000001":
        title, ticker, source, symbol = "上证综合指数", "SH000001", "ashare", "SH000001"
        rows, _, _ = load_tencent("sh000001", "1d", None, 90, {"fqt": "raw"})
        series = from_rows(rows)
    elif hk == "sz399001":
        title, ticker, source, symbol = "深证成指", "SZ399001", "ashare", "SZ399001"
        rows, _, _ = load_tencent("sz399001", "1d", None, 90, {"fqt": "raw"})
        series = from_rows(rows)
    elif hk == "hsi":
        title, ticker, source, symbol = "恒生指数", "HSI", "hkstock", "HSI"
        rows, _, _ = load_tencent("hkHSI", "1d", None, 90, {"fqt": "raw"})
        series = from_rows(rows)
    elif hk == "sp500":
        title, ticker, source, symbol = "标普 500 指数", "SPX", "yahoo", "^GSPC"
        rows, _, _ = load_yahoo(symbol, "1d", None, 90)
        series = from_rows(rows)
    elif hk == "ndx":
        title, ticker, source, symbol = "纳斯达克 100", "NDX", "yahoo", "^NDX"
        rows, _, _ = load_yahoo(symbol, "1d", None, 90)
        series = from_rows(rows)
    elif hk == "total":
        title, ticker, source, symbol, unit = "加密货币总市值", "TOTAL", "crypto_index", "TOTAL", "B"
        rows, _, _ = load_crypto_index("TOTAL", "1d", None, 90)
        series = from_rows(rows)
    elif hk == "usdcny":
        title, ticker, source, symbol = "美元兑人民币", "USDCNY", "forex", "USDCNY"
        rows, _, _ = load_forex("USDCNY", "1d", None, 90)
        series = from_rows(rows)
    elif hk == "gold":
        title, ticker, source, symbol = "现货黄金", "GOLD", "metal", "GOLD"
        rows, _, _ = load_metal("GOLD", "1d", None, 90)
        series = from_rows(rows)
    else:
        title, ticker, source, symbol = "上证综合指数", "000001", "tencent", "sh000001"
        rows, _, _ = load_tencent("sh000001", "1d", None, 90, {"fqt": "raw"})
        series = from_rows(rows)

    last = series[-1][1] if series else None
    prev = series[-2][1] if len(series) >= 2 else None
    pct = ((last / prev - 1.0) * 100.0) if (last and prev) else None
    return {
        "key": hk, "title": title, "ticker": ticker, "source": source, "symbol": symbol,
        "unit": unit, "price": last, "pct": pct, "series": series,
    }


def _fetch_crypto_summary():
    quotes = fetch_crypto_index_quotes()
    total_spark = []
    try:
        rows, _, _ = load_crypto_index("TOTAL", "1d", None, 35)
        total_spark = [float(r["close"]) for r in rows[-30:]]
    except Exception:
        pass
    spot = []
    try:
        arr = get_json("https://data-api.binance.vision/api/v3/ticker/24hr",
                       {"symbols": '["BTCUSDT","ETHUSDT","SOLUSDT"]'})
        names = {"BTCUSDT": ("BTC/USDT", "比特币"), "ETHUSDT": ("ETH/USDT", "以太坊"), "SOLUSDT": ("SOL/USDT", "Solana")}
        for r in (arr if isinstance(arr, list) else []):
            sym = r.get("symbol")
            if sym in names:
                s, cn = names[sym]
                spot.append({
                    "symbol": s, "name": cn, "source": "binance",
                    "price": _fnum(r.get("lastPrice")),
                    "pct": _fnum(r.get("priceChangePercent")),
                })
    except Exception:
        pass

    def item(sym):
        d = quotes.get(sym) or {}
        p, pv = _fnum(d.get("price")), _fnum(d.get("prev"))
        pct = ((p / pv - 1.0) * 100.0) if (p and pv) else None
        return {"symbol": sym, "price": p, "pct": pct}

    return {
        "total": item("TOTAL"),
        "total3": item("TOTAL3"),
        "btcD": item("BTC.D"),
        "ethD": item("ETH.D"),
        "stableC": item("STABLE.C"),
        "stableCD": item("STABLE.C.D"),
        "totalSpark": total_spark,
        "spot": spot,
    }


def _fetch_fx_metals():
    codes = "fx_susdcny,fx_sjpycny,fx_shkdcny,fx_seurusd,hf_CL,hf_NG,hf_XAU,hf_XAG,hf_GC,hf_HG"
    txt = _fetch_text("https://hq.sinajs.cn/list=" + codes,
                      {"Referer": "https://finance.sina.com.cn/"}, encoding="gbk")
    parsed = _parse_sina_lines(txt)

    fx_defs = [
        ("fx_susdcny", "USDCNY", "美元/人民币"),
        ("fx_sjpycny", "JPYCNY", "日元/人民币"),
        ("fx_shkdcny", "HKDCNY", "港元/人民币"),
        ("fx_seurusd", "EURUSD", "欧元/美元"),
    ]
    fx = []
    for code, sym, name in fx_defs:
        p = parsed.get(code)
        if p and len(p) >= 11:
            val = _fnum(p[8] or p[1])
            pct = _fnum(p[10])
            if val:
                fx.append({"symbol": sym, "name": name, "source": "forex", "price": val, "pct": pct})

    comm_defs = [
        ("hf_XAU", "GOLD", "现货黄金", "美元/盎司"),
        ("hf_XAG", "XAGUSD", "现货白银", "美元/盎司"),
        ("hf_CL", "CL", "轻质原油", "美元/桶"),
        ("hf_NG", "NG", "天然气", "美元/MMBtu"),
        ("hf_HG", "HG", "COMEX 铜", "美元/磅"),
    ]
    commodities = []
    for code, sym, name, unit in comm_defs:
        p = parsed.get(code)
        if p and len(p) >= 8:
            val, prev = _fnum(p[0]), _fnum(p[7])
            if val:
                pct = ((val / prev - 1.0) * 100.0) if (prev and prev > 0) else None
                commodities.append({"symbol": sym, "name": name, "unit": unit, "source": "metal", "price": val, "pct": pct})

    usdcny_spark = []
    try:
        rows, _, _ = load_forex("USDCNY", "1d", None, 35)
        usdcny_spark = [float(r["close"]) for r in rows[-30:]]
    except Exception:
        pass

    return {"fx": fx, "commodities": commodities, "usdcnySpark": usdcny_spark}


# Separate from the user's watchlist. Only fixed endpoints can be queried.
BOARD_SOURCES = {'cn':'ashare', 'us':'alpaca', 'crypto':'binance'}
BOARD_LABELS = {'sina':'新浪财经', 'eastmoney':'东方财富', 'nasdaq':'Nasdaq 股票筛选器',
                'zz':'自在量化', 'binance':'币安现货 · USDT 交易对'}


def _rank(market, rows, basis):
    pool = {r['symbol']:r for r in rows if r['price'] > 0 and r['pct'] is not None}
    if not pool:
        raise FeedError('未取得有效行情')
    def side(sign):
        return sorted((r for r in pool.values() if r['pct']*sign > 0),
                      key=lambda r:(-sign*r['pct'], r['symbol']))[:10]
    return dict(market=market, basis=basis, sampleSize=len(pool),
                gainers=side(1), losers=side(-1))


def _fetch_movers_cn():
    result = get_json('https://api.zizizaizai.com/v3/market/kline/realtime',
                      {'format':'compact'}, {'sdk-key':'anonymous', 'Accept-Encoding':'gzip'}, timeout=4)
    data = result.get('data') if isinstance(result, dict) else None
    if isinstance(result,dict) and str(result.get('code'))=='429':
        raise FeedError('数据源 HTTP 429 · 请求频率受限')
    if not isinstance(data, dict) or result.get('code') != 200:
        raise FeedError('沪深行情暂不可用，请稍后重试')
    cols, rows = data.get('columns'), data.get('rows')
    if (not isinstance(cols,list) or not {'ts_code','name','pre_close','close'} <= set(cols)
            or not isinstance(rows,list) or len(rows)!=data.get('count')):
        raise FeedError('沪深行情快照不完整')
    quotes = []
    for values in rows:
        if not isinstance(values,list) or len(values)!=len(cols):
            continue
        row = dict(zip(cols,values))
        code = str(row.get('ts_code'))
        if not re.fullmatch(r'(?:(?:60|68)[0-9]{4}\.SH|(?:00|30)[0-9]{4}\.SZ)',code):
            continue
        price, prev = _fnum(row.get('close'),0), _fnum(row.get('pre_close'),0)
        if price <= 0 or prev <= 0:
            continue
        quotes.append(dict(symbol=code[:6], source='ashare', name=str(row.get('name') or '').strip()[:24],
                           price=price, pct=_fnum(round((price/prev-1)*100,6))))
    # A snapshot during the opening auction can include indicative prices and no trades.
    indicative = 'vol' in cols and not any(
        _fnum(v[cols.index('vol')],0)>0 for v in rows if isinstance(v,list) and len(v)==len(cols))
    return _rank('cn',quotes,'参考报价较昨收 · 未见成交' if indicative else '较昨收')


def _fetch_movers_crypto():
    data = get_json('https://data-api.binance.vision/api/v3/ticker/24hr', {},
                    {'Accept-Encoding':'gzip'})
    rows = []
    now = time.time()*1000
    for row in data if isinstance(data,list) else []:
        if not isinstance(row,dict):
            continue
        sym = str(row.get('symbol'))
        if (not re.fullmatch(r'[A-Z0-9]+USDT',sym) or _fnum(row.get('quoteVolume'),0)<=0
                or _fnum(row.get('count'),0)<=0 or abs(now-_fnum(row.get('closeTime'),0))>900000):
            continue
        rows.append(dict(symbol=sym[:-4]+'/USDT', name=sym[:-4], source='binance',
                         price=_fnum(row.get('lastPrice'),0), pct=_fnum(row.get('priceChangePercent'))))
    return _rank('crypto',rows,'滚动 24 小时')


def _stock_symbol(symbol, name):
    # The abbreviated company name in a ranked list can omit the security type.
    # Nasdaq fifth-character suffixes: W warrants, R rights, U units.
    if not re.fullmatch(r'[A-Z][A-Z0-9.-]{0,11}',symbol):
        return False
    if re.search(r'\b(?:warrants?|rights|units)\b|认股权证|認股權證',name,re.I):
        return False
    if re.search(r'[.-](?:WS?|WT|WTS|RT?|U)$',symbol):
        return False
    if re.fullmatch('[A-Z]{4}[WRU]',symbol) and not re.search(r'\b(?:common stock|ordinary shares)\b',name,re.I):
        return False
    return True


def _fetch_movers_us():
    # The downloaded screener has data.rows, unlike the paginated data.table.
    # Use its percentage field, not the absolute net change. No brokerage keys.
    result = get_json('https://api.nasdaq.com/api/screener/stocks',
                      dict(tableonly='true', limit=25, offset=0, download='true'),
                      {'Referer':'https://www.nasdaq.com/', 'Origin':'https://www.nasdaq.com',
                       'User-Agent':'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Version/18.0 Safari/605.1.15'}, timeout=5)
    data = result.get('data') if isinstance(result,dict) else None
    rows = data.get('rows') if isinstance(data,dict) else None
    if not isinstance(rows,list) or _fnum(data.get('totalrecords'),len(rows))!=len(rows):
        raise FeedError('美股行情快照不完整')
    quotes = []
    for row in rows:
        if not isinstance(row,dict):
            continue
        sym = str(row.get('symbol') or '').strip().upper()
        name = ' '.join(str(row.get('name') or '').split())
        if not _stock_symbol(sym,name):
            continue
        price = _fnum(str(row.get('lastsale')).strip().lstrip('$').replace(',',''),0)
        change = str(row.get('pctchange')).strip()
        if not change.endswith('%'):
            continue
        quotes.append(dict(symbol=sym, name=name[:90] or sym, source='alpaca',
                           price=price, pct=_fnum(change[:-1].replace(',',''))))
    return _rank('us',quotes,'日涨跌幅 · 可能延迟')


def _sorted_page(market, provider, descending):
    # These are market-wide top/bottom pages, never a page sorted locally by price.
    cn = market == 'cn'
    if provider == 'eastmoney':
        data = get_json('https://push2.eastmoney.com/api/qt/clist/get', {
            'pn':1, 'pz':50, 'po':int(descending), 'np':1, 'fltt':2, 'invt':2,
            'fid':'f3', 'fs':'m:0 t:6,m:0 t:80,m:1 t:2,m:1 t:23' if cn else 'm:105,m:106,m:107',
            'fields':'f2,f3,f12,f13,f14', 'ut':'bd1d9ddb04089700cf9c27f6f7426281'
        }, {'Referer':'https://quote.eastmoney.com/'}, timeout=3)
        payload = data.get('data') if isinstance(data,dict) else None
        items = payload.get('diff') if isinstance(payload,dict) else None
        if isinstance(items,dict):
            items = list(items.values())
    elif cn:
        items = get_json('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData',
                         {'page':1, 'num':40, 'sort':'changepercent','asc':int(not descending), 'node':'hs_a'},
                         {'Referer':'https://finance.sina.com.cn/'}, timeout=3, fallback_encoding='gb18030')
    else:
        params = {'page':1,'num':40,'sort':'chg','asc':int(not descending),'market':'','id':''}
        url = 'https://stock.finance.sina.com.cn/usstock/api/jsonp.php/var/US_CategoryService.getList?'
        text = _fetch_text(url+urlencode(params), {'Referer':'https://finance.sina.com.cn/'},
                           encoding='gb18030', timeout=3)
        # Only parse the known JSONP envelope. Never evaluate remote code.
        match = re.search(r'\bvar\s*\(\s*(\{.*\})\s*\)\s*;?\s*$',text,re.S)
        payload = json.loads(match[1]) if match else None
        items = payload.get('data') if isinstance(payload,dict) else None
    rows = []
    for r in items if isinstance(items,list) else []:
        if not isinstance(r,dict):
            continue
        if provider == 'eastmoney':
            code, name, price, pct = (r.get(k) for k in ('f12','f14','f2','f3'))
            if str(r.get('f13')) not in (('0','1') if cn else ('105','106','107')):
                continue
        elif cn:
            code, name, price, pct = (r.get(k) for k in ('code','name','trade','changepercent'))
        else:
            code, name, price, pct = r.get('symbol'), r.get('cname') or r.get('name'), r.get('price'), r.get('chg')
        code = str(code or '').strip().upper()
        name = ' '.join(str(name or code).split())[:90]
        if cn:
            if not re.fullmatch(r'(?:60|68|00|30)[0-9]{4}',code):
                continue
        elif not _stock_symbol(code,name):
            continue
        price, pct = _fnum(price,0), _fnum(str(pct).rstrip('%'))
        if price<=0 or pct is None or pct<=-100:
            continue
        rows.append(dict(symbol=code,name=name,source=BOARD_SOURCES[market],price=price,pct=pct))
    # Reject a server ignoring the sort parameter, or a response with no valid quotes.
    sign = 1 if descending else -1
    if not rows or any((a['pct']-b['pct'])*sign < -0.001 for a,b in zip(rows,rows[1:])):
        raise FeedError('未返回有效的涨跌幅排序')
    return rows


def _backoff(exc):
    code = getattr(exc,'status',None)
    delay = 900 if code==429 or 'HTTP 429' in str(exc) else 180 if code in (401,403,451) else 60
    return max(delay,getattr(exc,'retry_after',0))


def _ranked_stock(market, provider):
    # Accept the two directions from a single source or move on to another source.
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(_sorted_page,market,provider,desc) for desc in (True,False)]
    failures = [job.exception() for job in jobs if job.exception()]
    if failures:
        # One direction might be rate-limited while the other one times out.
        raise max(failures,key=_backoff)
    up, down = (job.result() for job in jobs)
    if up[-1]['pct']<down[-1]['pct'] or {r['symbol'] for r in up} & {r['symbol'] for r in down}:
        raise FeedError('涨跌榜数据重复或方向不符')
    board = _rank(market,up+down,'较昨收' if market=='cn' else '日涨跌幅 · 可能延迟')
    # The top/bottom pages do not report how many quotes were considered.
    board.pop('sampleSize')
    board['ranked'] = True
    return board


# Try lightweight sorted pages first. Full snapshots are independent fallbacks.
BOARD_ROUTES = {'cn':('sina','eastmoney','zz'), 'us':('sina','eastmoney','nasdaq'), 'crypto':('binance',)}
BOARD_PROVIDERS = {k:' / '.join(BOARD_LABELS[p] for p in routes) for k,routes in BOARD_ROUTES.items()}
BOARD_LOADERS = {'zz':_fetch_movers_cn,'nasdaq':_fetch_movers_us,'binance':_fetch_movers_crypto}
_BOARD_LOCKS = {market:threading.Lock() for market in BOARD_ROUTES}
_BOARD_STATE = {}


def _read_board(path, market):
    if path is None:
        return {}
    try:
        if path.stat().st_size>65536:
            return {}
        state = json.loads(path.read_text(encoding='utf-8'))
        board = state.get('board')
        if board is not None:
            if board['market']!=market or board['provider'] not in [BOARD_LABELS[p] for p in BOARD_ROUTES[market]]:
                return {}
            if not isinstance(board['ts'],int) or board['ts']>time.time()*1000:
                return {}
            for key,sign in [('gainers',1),('losers',-1)]:
                side = board[key]
                if not isinstance(side,list) or len(side)>10:
                    return {}
                for r in side:
                    if (r['source']!=BOARD_SOURCES[market] or not isinstance(r['symbol'],str) or
                            not isinstance(r['name'],str) or not math.isfinite(r['price']) or r['price']<=0 or
                            not math.isfinite(r['pct']) or r['pct']*sign<=0 or
                            (market=='us' and not _stock_symbol(r['symbol'],r['name']))):
                        return {}
        if not isinstance(state.get('blocked'),dict):
            return {}
        return state
    except (OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError):
        return {}


def _write_board(path,state):
    if path is None:
        return
    try:
        path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile('w',encoding='utf-8',dir=path.parent,delete=False) as tmp:
            json.dump(state,tmp,ensure_ascii=False,allow_nan=False)
        Path(tmp.name).replace(path)
    except (OSError,ValueError):
        # A read-only or full cache directory must not prevent live quotes.
        if 'tmp' in locals():
            try:
                Path(tmp.name).unlink(missing_ok=True)
            except OSError:
                pass


def _board(market,force,cache_dir):
    # Serialize per market, including manual refreshes. Unix times survive a restart.
    path = cache_dir/(market+'.json') if cache_dir else None
    with _BOARD_LOCKS[market]:
        key = (market,path)
        if key not in _BOARD_STATE:
            _BOARD_STATE[key] = _read_board(path,market)
        state = _BOARD_STATE[key]
        now = time.time()
        saved = state.get('board')
        ttl = 60 if market=='crypto' else 120
        if saved and not state.get('failed') and 0<=now-saved['ts']/1000 < (15 if force else ttl):
            return saved
        blocked = state.setdefault('blocked',{})
        errors = []
        attempted = False
        for provider in BOARD_ROUTES[market]:
            label = BOARD_LABELS[provider]
            until = _fnum(blocked.get(provider),0)
            if now<until:
                errors.append(label+' 暂停请求')
                continue
            attempted = True
            try:
                loader = BOARD_LOADERS.get(provider)
                data = loader() if loader else _ranked_stock(market,provider)
            except (FeedError,ValueError,OSError) as exc:
                blocked[provider] = time.time()+_backoff(exc)
                reason = str(exc).replace('数据源','').strip() if isinstance(exc,FeedError) else '响应无效'
                errors.append(label+' '+reason)
                continue
            blocked.pop(provider,None)
            state.pop('failed',None)
            state['board'] = dict(data,provider=label,ts=int(time.time()*1000),fallback=bool(errors))
            _write_board(path,state)
            return state['board']
        if attempted:
            state['failed'] = True
            _write_board(path,state)
        # Old quotes never get a new timestamp, or appear as the current session.
        if saved and 0<=time.time()-saved['ts']/1000 <= (900 if market=='crypto' else 96*3600):
            return dict(saved,stale=True)
        if not attempted:
            delay = min(_fnum(blocked[p],now) for p in BOARD_ROUTES[market])-now
            raise FeedError(f'行情源暂不可用，{max(1,math.ceil(delay))} 秒后可重试')
        raise FeedError('，'.join(errors)+'。稍后自动重试')



def get_overview(args, *, board_cache_dir=None):
    args = args or {}
    only = str(args.get("only") or "snapshot")
    force = bool(args.get("force"))
    if only == "snapshot":
        data = market_macro.snapshot()
        data["boards"] = BOARD_PROVIDERS
        return data
    if only == "movers":
        name = args.get("moverMarket")
        if not isinstance(name,str) or name not in BOARD_ROUTES:
            raise FeedError("未知排行市场")
        return {"movers":_board(name,force,board_cache_dir)}
    if only == "earnings":
        return {"earnings": _cached("earnings", 3600, market_earnings.upcoming, force)}
    if only == "release":
        with _LOCK:
            schedule = _CACHE.get('calendar')
        data = schedule[1] if schedule else market_calendar.calendar()
        event = next((e for e in data['items'] if e['key']==args.get('key') and e['ts']==args.get('ts')),None)
        if not event or event['ts']>time.time()*1000:
            raise FeedError('未找到已到计划时间的日程')
        cache_key = 'release:'+event['key']+':'+str(event['ts'])
        return {'release':_cached(cache_key,86400,lambda:market_calendar.fetch_release(event))}
    if only not in market_macro.PUBLIC_SERIES:
        raise FeedError("未知总览数据项")
    def fetch():
        value = market_macro.PUBLIC_SERIES[only]()
        return dict(value,checkedAt=int(time.time()*1000))
    return {only:_cached(only,600,fetch,force)}
