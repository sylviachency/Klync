"""Earnings dates for US stocks (Nasdaq / Zacks) and A-shares (Eastmoney 业绩预约披露).

Dates come from third-party schedules. US dates may be Zacks estimates until a
company confirms them; A-share appointment dates may be changed by the company.
"""
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from feeds import _fetch_text, FeedError

NY = ZoneInfo('America/New_York')
CN = ZoneInfo('Asia/Shanghai')
US_DAYS = 10          # trading days scanned for the hub list
CN_DAYS = 45          # calendar days scanned for A-share appointments
MAX_SYMBOLS = 60
US_PER_DAY = 60      # largest companies kept per US trading day
SYMBOL_TTL = 12 * 3600

# api.nasdaq.com stalls requests that do not look like the nasdaq.com site.
NASDAQ_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
                  '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'Accept': 'application/json, text/plain, */*',
    'Accept-Language': 'en-US,en;q=0.9',
    'Origin': 'https://www.nasdaq.com',
    'Referer': 'https://www.nasdaq.com/',
    'sec-ch-ua': '"Chromium";v="131", "Not_A Brand";v="24"',
    'sec-ch-ua-mobile': '?0',
    'sec-ch-ua-platform': '"macOS"',
    'sec-fetch-dest': 'empty',
    'sec-fetch-mode': 'cors',
    'sec-fetch-site': 'same-site',
}
EM_URL = 'https://datacenter-web.eastmoney.com/api/data/v1/get'
EM_COLUMNS = ('SECURITY_CODE,SECURITY_NAME_ABBR,SECUCODE,REPORT_TYPE_NAME,REPORT_DATE,'
              'FIRST_APPOINT_DATE,APPOINT_PUBLISH_DATE,ACTUAL_PUBLISH_DATE,IS_PUBLISH,TRADE_MARKET')
US_TIMES = {'time-pre-market': 'bmo', 'time-after-hours': 'amc'}

_LOCK = threading.Lock()
_SYMBOL_CACHE = {}


def _json(text):
    try:
        data = json.loads(text)
    except ValueError:
        raise FeedError('财报数据源返回了无法识别的数据') from None
    if not isinstance(data, dict):
        raise FeedError('财报数据源返回了无法识别的数据')
    return data


def _nasdaq(path, params=None):
    url = 'https://api.nasdaq.com/api/' + path + ('?' + urlencode(params) if params else '')
    return _json(_fetch_text(url, NASDAQ_HEADERS, timeout=12))


def _eastmoney(filt, size, sort='APPOINT_PUBLISH_DATE', direction='1'):
    params = {'reportName': 'RPT_PUBLIC_BS_APPOIN', 'columns': EM_COLUMNS, 'pageSize': size,
              'pageNumber': 1, 'sortColumns': sort, 'sortTypes': direction, 'filter': filt}
    data = _json(_fetch_text(EM_URL + '?' + urlencode(params), {'Referer': 'https://data.eastmoney.com/'}))
    result = data.get('result') or {}
    rows = result.get('data') if isinstance(result, dict) else None
    return rows if isinstance(rows, list) else []


def _money(value):
    digits = re.sub(r'[^0-9.]', '', str(value or ''))
    try:
        return float(digits) if digits else None
    except ValueError:
        return None


def _day(value):
    text = str(value or '')[:10]
    return text if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text) else ''


def _trading_days(start, count):
    day, out = start, []
    while len(out) < count:
        if day.weekday() < 5:
            out.append(day)
        day += timedelta(days=1)
    return out


def _us_day(day):
    data = _nasdaq('calendar/earnings', {'date': day.isoformat()})
    rows = ((data.get('data') or {}).get('rows')) or []
    items = []
    for row in rows if isinstance(rows, list) else []:
        symbol = str(row.get('symbol') or '').strip().upper()
        if not re.fullmatch(r'[A-Z][A-Z0-9./-]{0,9}', symbol):
            continue
        eps = str(row.get('epsForecast') or '').strip()
        items.append({
            'market': 'us', 'symbol': symbol, 'name': str(row.get('name') or '')[:80],
            'date': day.isoformat(), 'session': US_TIMES.get(row.get('time'), ''),
            'quarter': str(row.get('fiscalQuarterEnding') or '')[:20],
            'eps': eps if re.fullmatch(r'\(?\$?-?[0-9.]+\)?', eps) else '',
            'cap': _money(row.get('marketCap')), 'confirmed': True,
        })
    items.sort(key=lambda x: -(x['cap'] or 0))
    return items[:US_PER_DAY]


def _cn_row(row):
    publish = _day(row.get('ACTUAL_PUBLISH_DATE'))
    planned = _day(row.get('APPOINT_PUBLISH_DATE'))
    first = _day(row.get('FIRST_APPOINT_DATE'))
    code = str(row.get('SECURITY_CODE') or '')
    if not re.fullmatch(r'\d{6}', code):
        return None
    return {
        'market': 'cn', 'symbol': code, 'secucode': str(row.get('SECUCODE') or ''),
        'name': str(row.get('SECURITY_NAME_ABBR') or '')[:40],
        'report': str(row.get('REPORT_TYPE_NAME') or '').replace(' ', '')[:20],
        'date': publish or planned, 'published': str(row.get('IS_PUBLISH')) == '1' and bool(publish),
        'changed': bool(first and planned and first != planned), 'confirmed': True,
    }


def upcoming():
    """Upcoming reports for the Market Hub list."""
    now_ny = datetime.now(NY)
    today_cn = datetime.now(CN).date()
    items, offline = [], []
    days = _trading_days(now_ny.date(), US_DAYS)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda d: _safe(_us_day, d), days))
    if all(r is None for r in results):
        offline.append('Nasdaq')
    for r in results:
        items.extend(r or [])
    try:
        end = today_cn + timedelta(days=CN_DAYS)
        rows = _eastmoney(f"(APPOINT_PUBLISH_DATE>='{today_cn}')(APPOINT_PUBLISH_DATE<='{end}')"
                          "(IS_PUBLISH=\"0\")", 500)
        items.extend(x for x in map(_cn_row, rows) if x and x['date'])
    except FeedError:
        offline.append('东方财富')
    if len(offline) == 2:
        raise FeedError('Nasdaq 和东方财富财报日历均暂不可用')
    items.sort(key=lambda x: (x['date'], -(x.get('cap') or 0)))
    return {'date': today_cn.isoformat(), 'items': items, 'offline': offline,
            'checkedAt': int(time.time() * 1000)}


def _safe(fn, *args):
    try:
        return fn(*args)
    except FeedError:
        return None


_US_REPORT = re.compile(r'report earnings on\s+(\d{2})/(\d{2})/(\d{4})', re.I)


def _us_symbol(symbol):
    data = _nasdaq(f'analyst/{symbol}/earnings-date')
    text = str((data.get('data') or {}).get('reportText') or '')
    match = _US_REPORT.search(text)
    if not match:
        return {'date': ''}
    month, day, year = match.groups()
    return {'date': f'{year}-{month}-{day}', 'estimated': 'estimated' in text[:match.start()].lower()}


def _cn_secucode(symbol):
    raw = symbol.strip().upper()
    match = re.fullmatch(r'(SH|SZ|BJ)?(\d{6})', raw)
    if not match:
        return None
    prefix, code = match.groups()
    if not prefix:
        prefix = 'SH' if code[0] in '569' else 'BJ' if code[0] in '48' else 'SZ'
    return code + '.' + prefix


def _cn_symbols(secucodes):
    if not secucodes:
        return {}
    since = (datetime.now(CN).date() - timedelta(days=400)).isoformat()
    codes = ','.join('"' + c + '"' for c in secucodes)
    rows = _eastmoney(f"(SECUCODE in ({codes}))(REPORT_DATE>='{since}')", 200, 'REPORT_DATE', '-1')
    out = {}
    for row in rows:
        item = _cn_row(row)
        if not item or not item['date']:
            continue
        prev = out.get(item['secucode'])
        # Prefer the next unpublished report, else the latest published one.
        if prev is None or (not item['published'] and prev['published']):
            out[item['secucode']] = item
    return out


def _us_ticker(symbol):
    ticker = symbol.strip().upper().split(':')[-1]
    return ticker if re.fullmatch(r'[A-Z][A-Z0-9.]{0,9}', ticker) else None


def for_symbols(entries):
    """entries: list of (key, market, symbol) with market 'us' or 'cn'. Returns {key: info}."""
    now = time.time()
    result, us_todo, cn_todo = {}, {}, {}
    for key, market, symbol in entries[:MAX_SYMBOLS]:
        ident = _us_ticker(symbol) if market == 'us' else _cn_secucode(symbol) if market == 'cn' else None
        if not ident:
            continue
        with _LOCK:
            hit = _SYMBOL_CACHE.get((market, ident))
        if hit and now - hit[0] < SYMBOL_TTL:
            result[key] = hit[1]
            continue
        (us_todo if market == 'us' else cn_todo).setdefault(ident, []).append(key)

    fresh = {}
    if us_todo:
        with ThreadPoolExecutor(max_workers=4) as pool:
            for ident, info in zip(us_todo, pool.map(lambda s: _safe(_us_symbol, s), us_todo)):
                if info is not None:
                    fresh[('us', ident)] = dict(info, market='us')
    if cn_todo:
        found = _safe(_cn_symbols, list(cn_todo))
        if found is not None:
            for ident in cn_todo:
                row = found.get(ident)
                fresh[('cn', ident)] = ({'market': 'cn', 'date': row['date'], 'report': row['report'],
                                         'published': row['published'], 'changed': row['changed']}
                                        if row else {'market': 'cn', 'date': ''})
    stamp = time.time()
    with _LOCK:
        for k, v in fresh.items():
            _SYMBOL_CACHE[k] = (stamp, v)
    for (market, ident), info in fresh.items():
        for key in (us_todo if market == 'us' else cn_todo).get(ident, []):
            result[key] = info
    return {'items': result, 'checkedAt': int(stamp * 1000)}
