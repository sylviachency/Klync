'use strict';

/* ============ Klync 市场总览（Market Hub） ============ */
let hubOpen=false, hubData={}, hubBusy=false;
let hubTimer=0;
const hubPending=new Set(), hubFailed=new Set(), hubBoards=new Map();
const hubSources=['fed','yieldCurve','fx','calendar','earnings'];
const hubMarketGroups={cn:'沪深 A 股',us:'美股',crypto:'加密现货'};
const hubWatchGroups={watch:'全部自选',...hubMarketGroups};
const hubBoardSource={cn:'ashare',us:'alpaca',crypto:'binance'};
const hubBoardErrors=new Map(),hubBoardAttempts=new Map();
let hubPulse=0;
const calendarViews=new Map(),earningsViews=new Map();
const hubEl=(cls,text)=>element('div',text,cls);
const hubBtn=(text,fn,cls='hub-btn')=>button(text,fn,cls);
function hubChip(label,selected,fn){
  const b=hubBtn(label,fn,'hub-pill');
  b.setAttribute('aria-pressed',String(selected));
  return b;
}
function hubCard(title,action){
  const card=element('section',undefined,'hub-card'),head=hubEl('hub-card-head');
  head.append(element('h2',title,'hub-card-title'));
  if(action)head.append(action);
  card.append(head);return card;
}
function hubMeta(key,src){
  const obj=hubData[key];
  const mark=hubFailed.has(key)?(obj?' · 更新失败，保留历史':' · 更新失败'):hubPending.has(key)?' · 更新中':obj&&!obj.checkedAt?' · 随附快照':'';
  return element('span',src+' · '+(obj?.date||'待更新')+mark,'hub-row-sub');
}

function hubFmtNum(v, unit = '', isFx = false) {
  if (v == null || v === '') return '—';
  const n = Number(v);
  if (!Number.isFinite(n)) return '—';
  if (unit === 'B') {
    if (Math.abs(n) >= 1000) return (n / 1000).toFixed(2) + 'T';
    return n.toFixed(2) + 'B';
  }
  if (unit === '%') return n.toFixed(2) + '%';
  const a = Math.abs(n);
  const d = isFx ? (a < 0.1 ? 5 : 4) : (a >= 100 ? 2 : a >= 1 ? 2 : a >= 0.01 ? 5 : 6);
  return n.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
}

function hubFmtPct(v) {
  if (v == null || v === '') return '—';
  const n = Number(v);
  if (!Number.isFinite(n)) return '—';
  return (n > 0 ? '+' : '') + n.toFixed(2) + '%';
}

function hubPctClass(v, isCN = false) {
  const n = Number(v);
  if (!Number.isFinite(n) || n === 0) return 'flat';
  const up = n > 0;
  if (isCN) return up ? 'cn-up' : 'cn-down';
  return up ? 'up' : 'down';
}

function hubOpenChart(source, symbol, name) {
  if (!symbol) return;
  if (!markets[source]) {
    const label = source === 'yahoo' ? 'Yahoo Finance' : (venueNames[source] || source);
    notify('请在设置的「数据源配置」中启用 ' + label + '，再查看 ' + symbol);
    return;
  }
  if (name && !searchAliases[symbol]) searchAliases[symbol] = name;
  closeMarketHub(false);
  switchTo({ source, symbol });
}

function buildMiniSparkSvg(values, up) {
  const nums = (values || []).filter(Number.isFinite);
  if (nums.length < 2) return '';
  const min = Math.min(...nums), max = Math.max(...nums), span = max - min || 1;
  const w = 320, h = 64, pad = 4;
  const pts = nums.map((v, i) => [
    Number((pad + (i / (nums.length - 1)) * (w - pad * 2)).toFixed(1)),
    Number((pad + (1 - (v - min) / span) * (h - pad * 2)).toFixed(1)),
  ]);
  const line = 'M' + pts.map(p => p[0] + ' ' + p[1]).join(' L');
  const area = line + ` L${pts[pts.length - 1][0]} ${h} L${pts[0][0]} ${h} Z`;
  const color = up ? 'var(--up)' : 'var(--down)';
  const gid = 'hsp_' + Math.random().toString(36).slice(2, 8);
  return `<svg class="hub-spark-svg" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
    <defs><linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="${color}" stop-opacity="0.24"/>
      <stop offset="100%" stop-color="${color}" stop-opacity="0.01"/>
    </linearGradient></defs>
    <path d="${area}" fill="url(#${gid})"/>
    <path d="${line}" fill="none" stroke="${color}" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/>
  </svg>`;
}

let hubGradient=0;
const hubPlotObserver=new ResizeObserver(entries=>{
  for(const {target,contentRect} of entries){
    if(target.isConnected&&contentRect.width>0&&target.hubWidth!==Math.round(contentRect.width)){
      target.hubWidth=Math.round(contentRect.width);
      mountHeroChart(target,target.hubData);
    }
  }
});
function observeHubPlot(plot){
  plot.hubWidth=plot.clientWidth;
  mountHeroChart(plot,plot.hubData);
  hubPlotObserver.observe(plot);
}
function mountHeroChart(container, hero) {
  container.replaceChildren();
  const series = Array.isArray(hero?.series) ? hero.series : [];
  if (series.length < 2) {
    container.append(element('div', hubBusy ? '正在加载走势数据…' : '暂无走势数据，请刷新重试', 'hub-empty'));
    return;
  }
  const candle=hero.style==='candle';
  if(candle&&!hero.bars.every(b=>[b.open,b.high,b.low,b.close].every(Number.isFinite)&&
      b.high>=Math.max(b.open,b.close)&&b.low<=Math.min(b.open,b.close))){
    container.append(hubEl('mh-placeholder mh-note','当前日线缺少有效的开高低收数据，请切换为折线图'));
    return;
  }
  const vals = series.map(p => p[1]);
  const low = candle?Math.min(...hero.bars.map(b=>b.low)):Math.min(...vals);
  const high = candle?Math.max(...hero.bars.map(b=>b.high)):Math.max(...vals);
  const pad=low===high?Math.max(Math.abs(low)*.001,.0001):0;
  const min=low-pad,max=high+pad,span=max-min;
  const w = Math.max(225,container.hubWidth||500), h = 158, pl = 9, pr = 69, pt = 11, pb = 22;
  const iw = w - pl - pr, ih = h - pt - pb;
  const coords = series.map((p, i) => ({
    ts: p[0], val: p[1],
    x: pl + (i / (series.length - 1)) * iw,
    y: pt + (1 - (p[1] - min) / span) * ih,
  }));
  const isUp = (hero.pct ?? (vals.at(-1) - vals[0])) >= 0;
  const color = isUp !== isRedUp(hero.source) ? 'var(--up)' : 'var(--down)';
  const dLine = 'M' + coords.map(c => c.x.toFixed(1) + ' ' + c.y.toFixed(1)).join(' L');
  const dArea = dLine + ` L${coords.at(-1).x.toFixed(1)} ${pt + ih} L${coords[0].x.toFixed(1)} ${pt + ih} Z`;
  const gid = 'hero_grad_' + (++hubGradient);
  const y=v=>pt+(max-v)*ih/span;
  const bodyWidth=Math.min(14,Math.max(1,iw/coords.length*.67));
  const candles=candle?hero.bars.map((b,i)=>{
    const x=coords[i].x;
    const c=(b.close>=b.open)!==isRedUp(hero.source)?'var(--up)':'var(--down)';
    return '<path d="M'+x+' '+y(b.high)+'V'+y(b.low)+'" stroke="'+c+'"/>'+
      '<rect x="'+(x-bodyWidth/2)+'" y="'+y(Math.max(b.open,b.close))+'" width="'+bodyWidth+'" height="'+Math.max(1,Math.abs(y(b.open)-y(b.close)))+'" fill="'+c+'"/>';
  }).join(''):'';

  const yTicks = [max, min + span * 0.5, min];
  const gridHtml = yTicks.map((v, idx) => {
    const y = pt + (idx / 2) * ih;
    return `<line x1="${pl}" y1="${y.toFixed(1)}" x2="${w - pr}" y2="${y.toFixed(1)}" stroke="var(--border)" stroke-dasharray="3 3" stroke-width="1"/>
      <text x="${w - pr + 6}" y="${(y + 3.5).toFixed(1)}" fill="var(--muted)" font-size="10.5" font-family="ui-monospace,SFMono-Regular,Menlo,monospace">${hubFmtNum(v, hero.unit, hero.source === 'forex')}</text>`;
  }).join('');

  const xIdxs = [...new Set([0,...(iw>250?[Math.floor(coords.length*.33),Math.floor(coords.length*.66)]:[Math.floor(coords.length*.5)]),coords.length-1])];
  const fmtDate = ts => {
    if(typeof ts === "string")return ts.slice(5).replace("-","/");
    const dt = new Date(ts);
    return `${String(dt.getMonth() + 1).padStart(2, '0')}/${String(dt.getDate()).padStart(2, '0')}`;
  };
  const xTicksHtml = xIdxs.map(idx => {
    const c = coords[idx];
    return `<text x="${c.x.toFixed(1)}" y="${h - 4}" text-anchor="${idx === 0 ? 'start' : idx === coords.length - 1 ? 'end' : 'middle'}" fill="var(--muted)" font-size="10">${fmtDate(c.ts)}</text>`;
  }).join('');

  const wrap = element('div', undefined, 'hub-hero-svg-wrap');
  wrap.innerHTML = `<svg class="hub-hero-svg" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">
    <defs><linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="${color}" stop-opacity="0.24"/>
      <stop offset="100%" stop-color="${color}" stop-opacity="0.01"/>
    </linearGradient></defs>
    ${gridHtml}
    ${hero.style==='area'?'<path d="'+dArea+'" fill="url(#'+gid+')"/>':''}
    ${candle?candles:'<path d="'+dLine+'" fill="none" stroke="'+color+'" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round"/>'}
    <line class="hero-cross-x" x1="0" y1="${pt}" x2="0" y2="${pt + ih}" stroke="var(--accent)" stroke-dasharray="3 3" stroke-width="1" opacity="0"/>
    <circle class="hero-dot" cx="0" cy="0" r="4" fill="${color}" stroke="var(--bg)" stroke-width="2" opacity="0"/>
    ${xTicksHtml}
  </svg><div class="hub-chart-tip" hidden></div>`;

  const svg = wrap.querySelector('svg');
  const crossX = wrap.querySelector('.hero-cross-x');
  const dot = wrap.querySelector('.hero-dot');
  const tip = wrap.querySelector('.hub-chart-tip');

  svg.onmousemove = e => {
    const rect = svg.getBoundingClientRect();
    const rx = ((e.clientX - rect.left) / rect.width) * w;
    const ratio = Math.max(0, Math.min(1, (rx - pl) / iw));
    const idx = Math.round(ratio * (coords.length - 1));
    const ptItem = coords[idx];
    if (!ptItem) return;
    crossX.setAttribute('x1', ptItem.x.toFixed(1));
    crossX.setAttribute('x2', ptItem.x.toFixed(1));
    crossX.setAttribute('opacity', '0.75');
    dot.setAttribute('cx', ptItem.x.toFixed(1));
    dot.setAttribute('cy', ptItem.y.toFixed(1));
    dot.setAttribute('opacity', '1');
    const dt = new Date(ptItem.ts);
    const dStr = `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}-${String(dt.getDate()).padStart(2, '0')}`;
    tip.textContent = `${typeof ptItem.ts==="string"?ptItem.ts:dStr} · ${hubFmtNum(ptItem.val, hero.unit, hero.source === 'forex')}`;
    if(candle){
      const b=hero.bars[idx],f=v=>hubFmtNum(v,hero.unit,hero.source==='forex');
      tip.textContent=dStr+'　开 '+f(b.open)+'　高 '+f(b.high)+'　低 '+f(b.low)+'　收 '+f(b.close);
    }
    tip.hidden = false;
    const leftPct = Math.max(8, Math.min(82, ((ptItem.x / w) * 100)));
    const half=Math.min(tip.offsetWidth/2,rect.width/2);
    tip.style.left=Math.min(rect.width-half,Math.max(half,leftPct*rect.width/100))+'px';
  };
  svg.onmouseleave = () => {
    crossX.setAttribute('opacity', '0');
    dot.setAttribute('opacity', '0');
    tip.hidden = true;
  };
  container.append(wrap);
}

function mountYieldCurveChart(container, yc) {
  container.replaceChildren();
  const pts = Array.isArray(yc?.points) ? yc.points : [];
  if (pts.length < 2) {
    container.append(element('div', '国债收益率曲线加载中…', 'hub-empty'));
    return;
  }
  const allVals = pts.flatMap(p => [p.yield, p.prev].filter(Number.isFinite));
  const min = Math.floor((Math.min(...allVals) - 0.15) * 10) / 10;
  const max = Math.ceil((Math.max(...allVals) + 0.15) * 10) / 10;
  const span = max - min || 1;
  const w = 440, h = 158, pl = 38, pr = 16, pt = 14, pb = 26;
  const iw = w - pl - pr, ih = h - pt - pb;

  const coords = pts.map((p, i) => ({
    ...p,
    x: pl + (i / (pts.length - 1)) * iw,
    y: pt + (1 - (p.yield - min) / span) * ih,
    py: Number.isFinite(p.prev) ? pt + (1 - (p.prev - min) / span) * ih : null,
  }));
  const curLine = 'M' + coords.map(c => `${c.x.toFixed(1)} ${c.y.toFixed(1)}`).join(' L');
  const prevCoords = coords.filter(c => c.py !== null);
  const prevLine = prevCoords.length > 1 ? 'M' + prevCoords.map(c => `${c.x.toFixed(1)} ${c.py.toFixed(1)}`).join(' L') : '';

  const yLevels = [max, (max + min) / 2, min];
  const grid = yLevels.map((v, i) => {
    const y = pt + (i / 2) * ih;
    return `<line x1="${pl}" y1="${y.toFixed(1)}" x2="${w - pr}" y2="${y.toFixed(1)}" stroke="var(--border)" stroke-dasharray="3 3" stroke-width="1"/>
      <text x="${pl - 6}" y="${(y + 3.5).toFixed(1)}" text-anchor="end" fill="var(--muted)" font-size="10">${v.toFixed(1)}%</text>`;
  }).join('');

  const xLabels = coords.map((c, i) => {
    if (i % 2 === 1 && i !== coords.length - 1 && c.tenor !== '2Y' && c.tenor !== '10Y') return '';
    return `<text x="${c.x.toFixed(1)}" y="${h - 6}" text-anchor="middle" fill="var(--muted)" font-size="10">${c.tenor}</text>`;
  }).join('');

  const dots = coords.map((c, i) =>
    `<circle class="yc-dot" data-idx="${i}" cx="${c.x.toFixed(1)}" cy="${c.y.toFixed(1)}" r="3.6" fill="var(--accent)" stroke="var(--bg)" stroke-width="1.6"/>`
  ).join('');

  const wrap = element('div', undefined, 'hub-yc-wrap');
  wrap.innerHTML = `<svg class="hub-yc-svg" viewBox="0 0 ${w} ${h}">
    ${grid}
    ${prevLine ? `<path d="${prevLine}" fill="none" stroke="var(--muted)" stroke-opacity="0.45" stroke-dasharray="4 3" stroke-width="1.4"/>` : ''}
    <path d="${curLine}" fill="none" stroke="var(--accent)" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>
    ${dots}
    ${xLabels}
  </svg><div class="hub-chart-tip" hidden></div>`;

  const svg = wrap.querySelector('svg');
  const tip = wrap.querySelector('.hub-chart-tip');
  svg.onmousemove = e => {
    const rect = svg.getBoundingClientRect();
    const rx = ((e.clientX - rect.left) / rect.width) * w;
    let best = coords[0], bestD = Infinity;
    for (const c of coords) {
      const d = Math.abs(c.x - rx);
      if (d < bestD) { bestD = d; best = c; }
    }
    const bp = Number.isFinite(best.diffBp) ? ` (${best.diffBp >= 0 ? '+' : ''}${best.diffBp}bp)` : '';
    tip.textContent = `美债 ${best.tenor}: ${best.yield.toFixed(2)}%${bp}`;
    tip.hidden = false;
    tip.style.left = Math.max(10, Math.min(72, (best.x / w) * 100)) + '%';
  };
  svg.onmouseleave = () => { tip.hidden = true; };
  container.append(wrap);
}

function makeStarBtn(source, symbol, name) {
  const asset = { source, symbol, ...(name ? { name } : {}) };
  const starred = typeof isFavorite === 'function' && isFavorite(asset);
  const btn = button(starred ? '★' : '☆', e => {
    e.stopPropagation();
    if (name && !searchAliases[symbol]) searchAliases[symbol] = name;
    changeFavorite(asset, 'all');
    const nowStar = isFavorite(asset);
    btn.textContent = nowStar ? '★' : '☆';
    btn.classList.toggle('is-starred', nowStar);
    btn.setAttribute('aria-pressed',String(nowStar));
    btn.title=nowStar?'从自选移出':'加入自选列表';
    notify(nowStar ? `已将 ${name || symbol} 加入自选` : `已从自选移出 ${name || symbol}`);
  }, 'hub-star' + (starred ? ' is-starred' : ''));
  btn.setAttribute('aria-pressed',String(starred));
  btn.setAttribute('aria-label','自选 '+symbol);
  btn.title = starred ? '从自选移出' : '加入自选列表';
  return btn;
}

function isMarketHubOpen(){return hubOpen;}
window.isMarketHubOpen=isMarketHubOpen;
function openMarketHub(force=false){
  if(typeof isAIFullscreen==='function'&&isAIFullscreen())closeAIDrawer();
  if(!hubOpen){
    $('market-hub').scrollTop=0;
    hubOpen=true;
    resetHubView();
    calendarViews.clear();earningsViews.clear();
    hubPulse=setInterval(()=>{
      if(!hubOpen||hubDraft||$('panel').open||document.hidden||hubInteracting())return;
      for(const id of hubIds('ranks'))fetchBoard(hubConfig(id).scope);
      if(hubVisible('calendar')){
        if(Date.now()-(hubData.calendar?.checkedAt||0)>600000)loadMarketHub(false,['calendar']);
        else renderMarketHub();
      }
    },60000);
  }
  document.querySelector('.shell').classList.add('is-hub');
  $('market-hub').hidden=false;
  renderTabBar();
  renderMarketHub();
  loadMarketHub(force);
}
window.openMarketHub=openMarketHub;
function closeMarketHub(rerenderTabs=true){
  if(!hubOpen)return;
  clearInterval(hubPulse);
  hubOpen=false;hubUnmasked.clear();hubDraft=null;hubPlotObserver.disconnect();
  document.querySelector('.shell').classList.remove('is-hub');
  $('market-hub').hidden=true;
  $('market-hub').replaceChildren();
  if(rerenderTabs)renderTabBar();
  requestAnimationFrame(()=>{chart?.resize?.();resizeMultiGrid?.();});
}
window.closeMarketHub=closeMarketHub;

function hubInteracting(){
  return $('market-hub').querySelector('.hub-chart-tip:not([hidden]),button:active,select:focus');
}
function scheduleHubUpdate(){
  if(!hubOpen||hubDraft||hubTimer)return;
  hubTimer=setTimeout(()=>{
    hubTimer=0;
    if(!hubOpen)return;
    if(hubDraft||$('panel').open)return;
    if(hubInteracting()){scheduleHubUpdate();return;}
    renderMarketHub();
  },1200);
}
window.scheduleHubUpdate=scheduleHubUpdate;
// Each visible reference card is refreshed independently. A slow response from a
// removed card must never restore that card or replace a layout being edited.
let hubSeed=null;
async function loadMarketHub(force=false,only=null){
  if(!hubOpen||hubDraft)return;
  const show=id=>hubVisible(id)&&(!only||only.includes(id));
  if(['quotes','watch','positions','watchRanks','chart'].some(show))refreshWatchQuotes(force);
  if(show('chart')||show('quotes'))refreshHubSeries(force);
  const update=()=>{
    hubBusy=hubSources.some(k=>hubVisible(k)&&hubPending.has(k));
    if(!hubOpen||hubDraft)return;
    if(hubInteracting())scheduleHubUpdate();else renderMarketHub();
  };
  if(show('ranks'))for(const scope of new Set(hubIds('ranks').map(id=>hubConfig(id).scope)))fetchBoard(scope,force);
  if(!hubSources.some(show)){update();return;}
  if(!hubSeed)hubSeed=backendCall({op:'market_overview',only:'snapshot'})
    .then(seed=>{hubData={...seed,...hubData};})
    .catch(()=>{hubSeed=null;});
  await hubSeed;
  if(!hubOpen||hubDraft)return;
  const keys=hubSources.filter(k=>show(k)&&!hubPending.has(k)&&
    (force||hubFailed.has(k)||Date.now()-(hubData[k]?.checkedAt||0)>600000));
  for(const key of keys){hubPending.add(key);hubFailed.delete(key);}
  update();
  await Promise.all(keys.map(async key=>{
    try{
      const data=(await backendCall({op:'market_overview',only:key,force}))?.[key];
      if(!data?.date||data.date<(hubData[key]?.date||''))throw new Error();
      hubData[key]=data;
    }catch{hubFailed.add(key);}
    finally{hubPending.delete(key);update();}
  }));
}
async function fetchBoard(scope,force=false){
  if(hubPending.has(scope)||hubDraft||!hubOpen)return;
  const source=hubBoardSource[scope];
  if(!source||!markets[source]){
    hubBoards.delete(scope);hubBoardAttempts.delete(scope);
    return;
  }
  if(!force&&hubBoardAttempts.has(scope)&&Date.now()-hubBoardAttempts.get(scope)<60000)return;
  hubBoardAttempts.set(scope,Date.now());
  hubPending.add(scope);hubBoardErrors.delete(scope);
  if(!hubInteracting())renderMarketHub();
  try{
    const result=await backendCall({op:'market_overview',only:'movers',moverMarket:scope,force});
    const b=result?.movers;
    if(!markets[source])return;
    if(b?.market!==scope||!Number.isFinite(b.ts)||!Array.isArray(b.gainers)||!Array.isArray(b.losers)||
       !b.gainers.length&&!b.losers.length&&!b.sampleSize&&!b.ranked||
       ![...b.gainers,...b.losers].every(a=>a.source===source&&a.symbol&&Number.isFinite(a.pct)&&a.price>0))
      throw new Error('榜单数据不完整');
    hubBoards.set(scope,b);
  }catch(e){
    const msg=e.message||'暂时无法获取市场榜单';
    const previous=hubBoards.get(scope);
    if(/未启用/.test(msg)||previous&&Date.now()-previous.ts>(scope==='crypto'?900000:96*3600000))
      hubBoards.delete(scope);
    hubBoardErrors.set(scope,msg);
  }
  finally{
    hubPending.delete(scope);
    if(hubOpen&&!hubDraft&&hubIds('ranks').some(id=>hubConfig(id).scope===scope)){
      if(hubInteracting())scheduleHubUpdate();else renderMarketHub();
    }
  }
}

function hubName(a){
  return nameFirstMarket(a.source)?assetDisplayName(a)||a.symbol:a.symbol;
}
function hubProvider(a){return venueNames[a.source]||venueShort[a.source]||a.source;}
function hubQuote(a){
  const q=quoteBook.get(assetKey(a));
  if(!markets[a.source]||!q||!Number.isFinite(q.price)||q.price<=0||q.error)return null;
  return q;
}
function hubQuoteTime(a){
  const q=hubQuote(a);
  if(!markets[a.source])return '源未启用';
  if(!q)return quoteBook.get(assetKey(a))?.error?'更新失败':'等待报价';
  if(q.liveAt)return '接收 '+new Date(q.liveAt).toLocaleTimeString('zh-CN',{hour12:false});
  return q.sparkKind==='ts'?'分时快照':q.ts?'日线 '+new Date(q.ts).toLocaleDateString('zh-CN'):'行情快照';
}
function hubPercent(a){
  const v=hubQuote(a)?.change;
  return element('span',hubFmtPct(v),'hub-pct-sm '+hubPctClass(v,isRedUp(a.source)));
}
function hubGo(a){
  if(!markets[a.source]){settingsPanel('sources');return;}
  hubOpenChart(a.source,a.symbol,assetDisplayName(a));
}
function hubRow(a,extra){
  const el=hubEl('mh-row'),q=hubQuote(a);
  const b=hubBtn('',()=>hubGo(a),'mh-name');
  b.title=hubName(a)+' · '+hubProvider(a)+' · '+hubQuoteTime(a);
  b.append(element('b',hubName(a)),element('small',(hubName(a)!==a.symbol?a.symbol+' · ':'')+(venueShort[a.source]||a.source)));
  el.append(b,element('span',q?formatPrice(q.price,a.source,a.symbol):'—','hub-row-price'),hubPercent(a));
  if(extra)el.append(extra);
  return el;
}

function policyRange(pair){return pair.map(v=>(v/100).toFixed(2)+'%').join(' – ');}
function policyChange(n){return (n>0?'加息 ':'降息 ')+Math.abs(n)+' bp';}
function policyChart(events,start){
  const end=Date.parse(hubData.fed.date),t0=Date.parse(start+'-01-01');
  const visible=events.filter(x=>Date.parse(x.date)>=t0);
  if(!visible.length)return hubEl('hub-updated','该时段无调整记录');
  const x=d=>6+354*(Date.parse(d)-t0)/Math.max(1,end-t0);
  const ceiling=Math.max(600,...events.map(e=>e.high));
  const y=n=>75-68*n/ceiling;
  let path='M6 '+y(visible[0].previous[1]);
  for(const p of visible)path+='H'+x(p.date)+'V'+y(p.high);
  path+='H360';
  const wrap=hubEl('mh-rateplot');
  const lastYear=new Date(end).getUTCFullYear();
  const years=Array.from({length:lastYear-start+1},(_,i)=>start+i).filter(d=>d===start||d===lastYear||((d-start)%Math.ceil((lastYear-start+1)/5)===0&&lastYear-d>=1));
  wrap.innerHTML='<svg role="img" aria-label="目标区间上限，按生效日" viewBox="0 0 397 99">'+
    [0,ceiling/2,ceiling].map(v=>'<path stroke="var(--border)" stroke-dasharray="3 4" d="M6 '+y(v)+'H360"/><text x="395" y="'+(y(v)+4)+'" text-anchor="end">'+v/100+'%</text>').join('')+
    '<path d="'+path+'V75H6Z" fill="var(--tint)"/><path d="'+path+'" fill="none" stroke="var(--accent)" stroke-width="2"/>'+
    years.map(t=>'<text x="'+x(t+'-01-01')+'" y="95">'+t+'</text>').join('')+
    visible.map(e=>'<circle cx="'+x(e.date)+'" cy="'+y(e.high)+'" r="2.5" fill="var(--panel)" stroke="var(--accent)" stroke-width="1.5"><title>'+e.date+' · '+policyRange([e.low,e.high])+'</title></circle>').join('')+'</svg>';
  return wrap;
}
function openRateHistory(){
  const data=hubData.fed,events=data.history,last=events.at(-1);
  const body=openPanel('美联储利率调整历史');
  body.append(hubMeta('fed','美联储 · 联邦基金目标区间'),hubEl('mh-measure',policyRange([last.low,last.high])),
    hubEl('hint','调整前 '+policyRange(last.previous)+'　'+policyChange(last.bp)+'　美东 '+last.date+' 生效'));
  if(last.announced)body.append(hubEl('hint','最近一次公告（北京时间） '+new Date(last.announced).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})));
  body.append(policyChart(events,2015),hubEl('hint','目标区间上限 · 仅列已生效的调整，100 bp = 1 个百分点。'));
  const filters=hubEl('hub-pill-group'),list=hubEl('mh-history');
  function fill(mode){
    filters.replaceChildren();
    for(const [m,t] of [['all','全部'],['up','加息'],['down','降息']])filters.append(hubChip(t,m===mode,()=>fill(m)));
    list.replaceChildren();
    const line=(a,b,c)=>{
      const r=hubEl('mh-history-row');
      r.append(element('span',a),element('span',b),element('span',c));list.append(r);
    };
    line('生效日（美东）','调整幅度','调整后区间');
    for(const e of [...events].reverse()){
      if(mode==='up'&&e.bp<0||mode==='down'&&e.bp>0)continue;
      line(e.date,policyChange(e.bp),policyRange([e.low,e.high]));
    }
  }
  fill('all');body.append(filters,list,hubEl('hint','资料来源　美国联邦储备委员会 · Open Market Operations'));
}
function rateCard(config){
  const data=hubData.fed,events=data?.history,last=events?.at(-1);
  const card=hubCard('美联储政策利率',last?hubBtn('调整历史 ›',openRateHistory,'hub-link-btn'):null);
  if(!last){card.append(hubMeta('fed','美联储'));return card;}
  const measure=hubEl('mh-inline');
  measure.append(element('b',policyRange([last.low,last.high]),'mh-measure'),element('span',policyChange(last.bp),'hub-ticker-chip'));
  card.append(hubEl('hub-updated','联邦基金利率目标区间'),measure,
    hubEl('mh-note','前值 '+policyRange(last.previous)+'　'+last.date+' 生效'),
    policyChart(events,Math.max(2015,Number(data.date.slice(0,4))-config.years+1)),hubMeta('fed','美联储 · 目标上限'));
  return card;
}
function bondCard(config){
  const yc=hubData.yieldCurve,card=hubCard('美国国债收益率',hubMeta('yieldCurve','美国财政部'));
  if(!yc?.points?.length)return card;
  const spread=Math.round(yc.spread10_2*100);
  card.append(hubEl('mh-note','10 年 '+yc.y10.toFixed(2)+'%　10 年 − 2 年 '+(spread>0?'+':'')+spread+' bp'));
  if(config.curve){
    const plot=hubEl('hub-yc-chart-box');mountYieldCurveChart(plot,yc);card.append(plot);
  }
  const grid=hubEl('hub-yc-grid');
  for(const p of yc.points.filter(x=>['3M','2Y','5Y','10Y','30Y'].includes(x.tenor))){
    const cell=hubEl('hub-yc-cell');
    cell.append(element('span',p.tenor,'yc-t'),element('b',p.yield.toFixed(2)+'%','yc-v'),
      element('span',p.diffBp==null?'—':(p.diffBp>0?'+':'')+p.diffBp+' bp','yc-b'));
    grid.append(cell);
  }
  card.append(grid);return card;
}
function forexCard(config){
  const card=hubCard('参考汇率',hubMeta('fx','欧洲央行'));
  for(const row of hubData.fx?.items||[]){
    if(!config.pairs.includes(row.symbol))continue;
    const r=hubEl('mh-pair');
    r.append(element('span',row.symbol.slice(0,3)+' / '+row.symbol.slice(3)),element('b',row.price.toFixed(4)));
    if(Number.isFinite(row.pct))r.append(element('span',hubFmtPct(row.pct),'hub-pct-sm '+hubPctClass(row.pct)));
    card.append(r);
  }
  card.append(hubEl('mh-note','按欧洲央行每日欧元参考价换算 · 非实时报价'));
  return card;
}
function calendarItems(past,now=Date.now()){
  return (hubData.calendar?.items||[]).filter(e=>past?e.ts<=now:e.ts>now)
    .sort((a,b)=>past?b.ts-a.ts:a.ts-b.ts);
}
function calendarDate(e,now){
  const today=new Date(now+8*3600000).toISOString().slice(0,10);
  const tomorrow=new Date(now+32*3600000).toISOString().slice(0,10);
  const day=e.time.slice(0,10);
  return (day===today?'今天':day===tomorrow?'明天':day.slice(5))+' '+e.time.slice(11);
}
const releaseSummaries=new Map();
const releaseID=e=>e.key+':'+e.ts;
function releaseDetail(e,back){
  const now=Date.now(),past=e.ts<=now,verified=past&&e.results?.length;
  const body=openPanel(e.title),box=hubEl('hc-release');
  const state=hubEl('hc-release-label',verified?'已公布 · 发布当期数据':past?'已到计划时间 · 结果待核实':'即将发布');
  box.append(state,hubEl('hc-release-time',e.time+' 北京时间'),hubEl('mh-note',
    (e.agency==='BLS'?'美国劳工统计局':'美国经济分析局')+(e.period?' · '+e.period:'')));
  if(verified){
    const results=hubEl('hc-results');
    for(const [label,value] of e.results){
      const row=hubEl('hc-result');row.append(element('span',label),element('strong',value));results.append(row);
    }
    box.append(results);
  }
  const summary=hubEl('hc-summary');
  summary.setAttribute('role','status');
  if(past&&!verified)box.append(summary);
  box.append(element('p',e.detail));
  // A previous issue is only comparable if there is no intervening release.
  const previous=e.key&&(hubData.calendar?.items||[]).filter(row=>row.key===e.key&&row.ts<e.ts).at(-1);
  if(previous?.ts<=now&&previous.results?.length){
    const prev=hubBtn('',()=>releaseDetail(previous,()=>releaseDetail(e,back)),'hc-previous');
    prev.append(element('span','上次公布 · '+(previous.period||previous.time.slice(0,10))),
      element('b',previous.results[0].join(' ')+' ›'));
    box.append(prev);
  }
  const source=e.live?(hubFailed.has('calendar')||hubData.calendar?.offline?.includes(e.agency)?'上次获取的日程':'官方在线日程'):
    '日程快照 '+(hubData.calendar?.snapshotDate||'');
  box.append(hubEl('mh-note',source+(past?' · 数据可能有后续修订':' · 时间可能调整')));
  const links=hubEl('hc-release-links');
  function link(label,href){
    if(!href)return;
    const a=element('a',label+' ↗');a.href=href;links.append(a);return a;
  }
  const report=past&&link(verified?'官方原文':e.agency==='BEA'?'官方发布档案':'查阅当期公告',e.archive);
  link('官方日程',e.schedule);
  box.append(links);body.append(box);
  if(back)body.append(hubBtn('‹ 返回',back,'hub-link-btn'));
  if(!past||verified||!e.key)return;
  const display=data=>{
    state.textContent='已公布 · 官方摘要';
    summary.textContent=data.summary;
    if(report){report.href=data.archive;report.textContent='官方原文 ↗';}
  };
  const key=releaseID(e);
  if(releaseSummaries.has(key)){display(releaseSummaries.get(key));return;}
  summary.textContent='正在查阅当期公告…';
  backendCall({op:'market_overview',only:'release',key:e.key,ts:e.ts}).then(({release})=>{
    if(release?.key!==e.key||release?.ts!==e.ts||!release.summary||!release.archive)throw new Error();
    releaseSummaries.set(key,release);
    if(box.isConnected)display(release);
    if(hubOpen&&!hubDraft)renderMarketHub();
  }).catch(()=>{
    if(box.isConnected)summary.textContent='暂未取得当期结果，可查看官方发布记录。';
  });
}
function calendarRow(e,now,back){
  const past=e.ts<=now;
  const row=hubBtn('',()=>releaseDetail(e,back),'hc-event');
  const date=element('time',calendarDate(e,now));
  date.dateTime=new Date(e.ts).toISOString();
  const title=element('span',e.title,'hc-event-name');
  row.title=e.time+' 北京时间 · '+e.title+' '+e.period;
  row.append(date,title);
  if(past){
    const summary=e.results?.length?e.results[0].join(' '):releaseSummaries.has(releaseID(e))?'查看官方摘要':'结果待核实';
    row.append(element('small',summary,'hc-event-result'));
  }else if(back&&e.period)row.append(element('small',e.period,'hc-event-result'));
  row.append(element('span','›','hc-chevron'));
  return row;
}
function calendarAll(past){
  const body=openPanel('财经日历 · 北京时间');
  const tabs=hubEl('hub-pill-group hc-library-head'),list=hubEl('hc-full-calendar');
  tabs.append(hubChip('即将发布',!past,()=>calendarAll(false)),hubChip('历史数据',past,()=>calendarAll(true)));
  const now=Date.now();
  let month='';
  for(const e of calendarItems(past,now)){
    if(e.time.slice(0,7)!==month){
      month=e.time.slice(0,7);
      list.append(element('h3',month.replace('-',' 年 ')+' 月'));
    }
    list.append(calendarRow(e,now,()=>calendarAll(past)));
  }
  if(!month)list.append(hubEl('mh-note',past?'暂无历史记录':'暂无后续日程，请稍后刷新'));
  body.append(tabs,list);
}
/* ---------- 财报日历：美股 Nasdaq（Zacks），A 股东方财富业绩预约披露 ---------- */
const earningsMarkets={all:'全部',us:'美股',cn:'A 股'};
const earningsSessions={bmo:'盘前',amc:'盘后'};
function earningsWatchKeys(){
  const keys=new Set();
  for(const a of workspace.watch||[]){
    const kind=markets[a.source]?.kind||a.source,sym=String(a.symbol||'').toUpperCase();
    if(['ashare','sina','tencent'].includes(kind)){const m=sym.match(/(\d{6})$/);if(m)keys.add('cn:'+m[1]);}
    else keys.add('us:'+sym.replace('-','.'));
  }
  return keys;
}
function earningsItems(market){
  const watch=earningsWatchKeys(),today=new Date(Date.now()+8*3600000).toISOString().slice(0,10);
  return (hubData.earnings?.items||[])
    .filter(e=>e.date>=today&&(market==='all'||e.market===market))
    .map(e=>({...e,watched:watch.has(e.market+':'+e.symbol)}));
}
function earningsDay(day){
  const now=Date.now();
  const today=new Date(now+8*3600000).toISOString().slice(0,10);
  const tomorrow=new Date(now+32*3600000).toISOString().slice(0,10);
  return day===today?'今天':day===tomorrow?'明天':day.slice(5);
}
let earningsAlpacaReady=null;
async function earningsOpen(e){
  if(e.market==='cn'){hubOpenChart('ashare',e.symbol,e.name);return;}
  // Alpaca without keys cannot load bars, so fall back to Yahoo when it is enabled.
  if(earningsAlpacaReady===null){
    try{earningsAlpacaReady=Boolean((await backendCall({op:'get_settings'}))?.alpaca?.configured);}
    catch{earningsAlpacaReady=false;}
  }
  hubOpenChart(markets.alpaca&&(earningsAlpacaReady||!markets.yahoo)?'alpaca':'yahoo',e.symbol,e.name);
}
function earningsRow(e,full){
  const row=hubBtn('',()=>earningsOpen(e),'hc-event hc-earn');
  const date=element('time',earningsDay(e.date)+(e.session?' '+earningsSessions[e.session]:''));
  date.dateTime=e.date;
  const label=e.market==='cn'?(e.name||e.symbol):e.symbol;
  const name=element('span',(e.watched?'★ ':'')+label,'hc-event-name');
  if(e.watched)row.classList.add('is-watched');
  const sub=e.market==='cn'?e.report+(e.changed?' · 已改期':''):
    (full?e.name:'')+(e.eps?(full?' · ':'')+'EPS 预期 '+e.eps:'');
  row.title=e.date+' · '+(e.market==='cn'?e.symbol+' '+e.name+' '+e.report+'（预约披露日）':
    e.symbol+' '+e.name+(e.quarter?' · 财季 '+e.quarter:'')+(e.eps?' · EPS 预期 '+e.eps:''));
  row.append(date,name);
  if(sub)row.append(element('small',sub,'hc-event-result'));
  row.append(element('span','›','hc-chevron'));
  return row;
}
function earningsAll(market){
  const body=openPanel('财报日历');
  const tabs=hubEl('hub-pill-group hc-library-head'),list=hubEl('hc-full-calendar');
  for(const [id,label] of Object.entries(earningsMarkets))tabs.append(hubChip(label,market===id,()=>earningsAll(id)));
  let day='';
  const items=earningsItems(market).sort((a,b)=>a.date.localeCompare(b.date)||(b.watched-a.watched)||((b.cap||0)-(a.cap||0)));
  for(const e of items){
    if(e.date!==day){day=e.date;list.append(element('h3',earningsDay(day)+' · '+day));}
    list.append(earningsRow(e,true));
  }
  if(!day)list.append(hubEl('mh-note','暂无即将发布的财报'+(market!=='us'?'。A 股年报预约日通常在 12 月底至 1 月公布':'')));
  body.append(tabs,list,hubEl('mh-note','美股：Nasdaq / Zacks 日程，每日按市值取前 60 家，盘前盘后以公司公告为准。'+
    'A 股：东方财富业绩预约披露，公司可能改期。★ 为自选标的。'));
}
function earningsCard(config,id){
  const current=(!hubDraft&&earningsViews.get(id))||config.market;
  const tabs=hubEl('hub-pill-group');
  for(const [mode,label] of Object.entries(earningsMarkets)){
    tabs.append(hubChip(label,current===mode,()=>{earningsViews.set(id,mode);renderMarketHub();}));
  }
  const card=hubCard('财报日历',tabs),list=hubEl('mh-calendar');
  // Watched names first, then by date and size, so the limit keeps what matters.
  const all=earningsItems(current);
  const rows=[...all.filter(e=>e.watched),...all.filter(e=>!e.watched)].slice(0,config.limit)
    .sort((a,b)=>a.date.localeCompare(b.date)||(b.watched-a.watched)||((b.cap||0)-(a.cap||0)));
  for(const e of rows)list.append(earningsRow(e,false));
  const data=hubData.earnings;
  if(!rows.length)list.append(hubEl('mh-note',hubPending.has('earnings')?'正在获取财报日程…':
    hubFailed.has('earnings')&&!data?'财报日程获取失败':'暂无即将发布的财报'));
  const foot=hubEl('hub-card-head');
  const offline=data?.offline?.length||hubFailed.has('earnings');
  foot.append(hubEl('mh-note',hubPending.has('earnings')?'更新中':
    offline?(data?.offline?.join('、')||'日程')+' 更新失败':'Nasdaq · 东方财富'));
  if(offline&&!hubPending.has('earnings'))foot.append(hubBtn('重试',()=>loadMarketHub(true,['earnings']),'hub-link-btn'));
  foot.append(hubBtn('全部 ›',()=>earningsAll(current),'hub-link-btn'));
  card.append(list,foot);
  return card;
}
function calendarCard(config,id){
  const current=(!hubDraft&&calendarViews.get(id))||config.mode;
  const past=current==='past',now=Date.now(),data=hubData.calendar;
  const tabs=hubEl('hub-pill-group');
  for(const [mode,label] of [['next','即将发布'],['past','历史数据']]){
    tabs.append(hubChip(label,current===mode,()=>{
      calendarViews.set(id,mode);
      renderMarketHub();
    }));
  }
  const card=hubCard('财经日历',tabs),list=hubEl('mh-calendar');
  list.dataset.mode=current;
  const rows=calendarItems(past,now).slice(0,config.limit);
  for(const e of rows)list.append(calendarRow(e,now));
  if(!rows.length)list.append(hubEl('mh-note',hubPending.has('calendar')?'正在更新日程…':
    past?'暂无历史记录':'暂无后续日程，请稍后刷新'));
  const foot=hubEl('hub-card-head');
  const offline=data?.offline?.length||hubFailed.has('calendar');
  const cached=[...new Set(rows.filter(e=>!e.live).map(e=>e.agency))];
  const source=hubPending.has('calendar')?'更新中':cached.length&&data?.snapshotDate?
    (cached.length===1?cached[0]+' 快照 ':'含快照 ')+data.snapshotDate:
    offline?'使用上次日程':data?.checkedAt?'BLS / BEA':'随附日程';
  const note=hubEl('mh-note','北京时间 · '+source);
  note.title='美国劳工统计局（BLS）与美国经济分析局（BEA）精选日程'+
    (offline?' · '+(data?.offline?.join('、')||'日程')+' 更新失败，保留上次日程或快照':'');
  foot.append(note);
  if(offline&&!hubPending.has('calendar')){
    const retry=hubBtn('重试',()=>loadMarketHub(true,['calendar']),'hub-link-btn');
    retry.title=(data?.offline?.join('、')||'日程')+' 更新失败，点击重试';
    retry.setAttribute('aria-label',retry.title);
    foot.append(retry);
  }
  foot.append(hubBtn('全部日程 ›',()=>calendarAll(past),'hub-link-btn'));
  card.append(list,foot);
  return card;
}

const hubCollections={watch:'我的行情',indices:'全球指数',macro:'外汇与商品',crypto:'加密概览'};
const hubPresets=[
  ['ashare','SH000001','上证指数'],['ashare','SZ399001','深证成指'],['hkstock','HSI','恒生指数'],
  ['yahoo','^GSPC','标普 500'],['yahoo','^NDX','纳指 100'],['yahoo','^IXIC','纳斯达克综合'],
  ['forex','USDCNY','美元/人民币'],['forex','EURUSD','欧元/美元'],['forex','USDJPY','美元/日元'],
  ['metal','GOLD','现货黄金'],['metal','XAGUSD','现货白银'],['metal','CL','原油'],
  ['crypto_index','TOTAL','加密总市值'],['crypto_index','BTC.D','BTC 占比'],['crypto_index','ETH.D','ETH 占比'],
  ['crypto_index','STABLE.C.D','稳定币占比'],['crypto_index','TOTAL3','剔除 BTC / ETH'],['crypto_index','STABLE.C','稳定币市值']
].map(([source,symbol,name])=>({source,symbol,name,category:source==='crypto_index'?'crypto':['forex','metal'].includes(source)?'macro':'indices'}));
const hubCollection=k=>hubPresets.filter(a=>a.category===k&&markets[a.source]&&markets[a.source].periods?.includes('1d')!==false);
function quoteCategory(id){
  const category=hubConfig(id).category;
  return hubCollection(category).length?category:'watch';
}
function groupTabs(id){
  const el=hubEl('hub-pill-group');
  for(const [k,label] of Object.entries(hubCollections)){
    if(k!=='watch'&&!hubCollection(k).length)continue;
    el.append(hubChip(label,quoteCategory(id)===k,()=>{
      if(quoteCategory(id)===k)return;
      setHubChoice(id,{category:k});
      refreshHubSeries();
    }));
  }
  return el;
}
// A single queue serves all cards. Identical daily series share both the
// in-flight request and the cache, never the selection or visual settings.
const hubSeries=new Map(),hubSeriesTasks=new Map(),hubErrors=new Map();
let hubSeriesWorkers=0;
const hubQueue=[];
function chartOptions(){
  const list=new Map();
  const assets=[...hubPresets,...workspace.watch,...hubIds('quotes').flatMap(id=>hubAssets(id))];
  for(const id of hubIds('chart')){
    const key=hubConfig(id).symbol,i=key.indexOf(':');
    if(i>0&&key.length>i+1)assets.push({source:key.slice(0,i),symbol:key.slice(i+1)});
  }
  for(const a of assets){
    const key=assetKey(a);
    if(markets[a.source]&&markets[a.source].periods?.includes('1d')!==false&&!list.has(key))list.set(key,a);
  }
  return [...list.values()];
}
let hubSeriesLimit=32;
function cacheHubDaily(key,bars,ts){
  hubSeries.delete(key);
  hubSeries.set(key,{bars:bars.slice(-90),ts});
  if(hubSeries.size>hubSeriesLimit)hubSeries.delete(hubSeries.keys().next().value);
}
function hubDaily(a,freshOnly=false){
  if(!markets[a.source])return [];
  const key=assetKey(a),cached=hubSeries.get(key);
  const hit=window.getCachedBars?.(a.source,a.symbol,'1d');
  // Keep the last dated series when the chart workbench evicts its copy.
  // A stale copy may be displayed, but must never prevent a new request.
  if(hit?.bars.length>1&&(!cached||hit.ts>cached.ts))cacheHubDaily(key,hit.bars,hit.ts);
  const entry=hubSeries.get(key);
  if(!entry||(freshOnly&&Date.now()-entry.ts>=600000))return [];
  return entry.bars;
}
let hubAutoKey='';
function defaultChartSymbol(){
  // Loading another card must not change the auto-selected chart mid-session.
  const options=chartOptions();
  if(hubAutoKey&&options.some(a=>assetKey(a)===hubAutoKey))return hubAutoKey;
  const a=options.find(a=>hubDaily(a).length>1)||options.find(isFavorite);
  hubAutoKey=a?assetKey(a):'';
  return hubAutoKey;
}
async function readHubDaily(a,force){
  const result=await quoteDailyHistory(a,force&&hubDaily(a).length>1);
  if(!markets[a.source])return;
  let bars=result.bars?.filter(b=>Number.isFinite(b.close)&&Number.isFinite(b.timestamp))||[];
  if(force&&bars.length){
    const byTime=new Map([...hubDaily(a),...bars].map(b=>[b.timestamp,b]));
    bars=[...byTime.values()].sort((x,y)=>x.timestamp-y.timestamp);
  }
  if(bars.length<2)throw new Error('暂时没有可用日线');
  cacheHubDaily(assetKey(a),bars,Date.now());
}
function runHubQueue(){
  while(hubSeriesWorkers<3&&hubQueue.length){
    const {a,force}=hubQueue.shift(),key=assetKey(a);
    if(!hubOpen||hubDraft||!markets[a.source]||!hubSeriesTasks.has(key)){
      hubSeriesTasks.delete(key);continue;
    }
    hubSeriesWorkers++;
    readHubDaily(a,force).catch(err=>{
      hubErrors.set(key,err?.message||'暂时无法获取日线');
    }).finally(()=>{
      hubSeriesTasks.delete(key);hubSeriesWorkers--;
      runHubQueue();
      if(hubOpen&&!hubDraft&&!hubInteracting()&&!hubSeriesTasks.size)renderMarketHub();
      else scheduleHubUpdate();
    });
  }
}
function refreshHubSeries(force=false){
  if(!hubOpen||hubDraft)return;
  const requested=new Map();
  const add=a=>{if(a&&markets[a.source]&&markets[a.source].periods?.includes('1d')!==false)requested.set(assetKey(a),a);};
  const options=chartOptions();
  for(const id of hubIds('chart')){
    const key=hubConfig(id).symbol||defaultChartSymbol();
    if(key)add(options.find(a=>assetKey(a)===key));
  }
  for(const id of hubIds('quotes'))hubCollection(quoteCategory(id)).forEach(add);
  window.hubExtraAssets().forEach(add);
  hubSeriesLimit=Math.max(32,requested.size+8);
  for(const key of hubErrors.keys())if(!requested.has(key))hubErrors.delete(key);
  for(let i=hubQueue.length-1;i>=0;i--){
    const key=assetKey(hubQueue[i].a);
    if(!requested.has(key)){hubQueue.splice(i,1);hubSeriesTasks.delete(key);}
  }
  for(const [key,a] of requested){
    if(hubSeriesTasks.has(key)||(!force&&hubDaily(a,true).length>1&&!hubErrors.has(key)))continue;
    hubErrors.delete(key);
    hubSeriesTasks.set(key,a);
    hubQueue.push({a,force});
  }
  runHubQueue();renderMarketHub();
}
function selectHero(id,key){
  if(key==='search'){
    openSymbolSearch(null,null,a=>{
      if(markets[a.source]?.periods?.includes('1d')===false){notify('该数据源未提供日线');return;}
      closePanel();selectHero(id,assetKey(a));
    });
    return;
  }
  setHubChoice(id,{symbol:key});refreshHubSeries();
}
function chartStyleBar(id,config){
  const controls=hubEl('hc-modes');
  const paths={area:'<path d="M2 13L7 8l4 2 7-7v14H2Z" fill="currentColor" fill-opacity=".16"/><path d="M2 13L7 8l4 2 7-7"/>',
    line:'<path d="M2 15l4-7 5 5 7-10"/>',
    candle:'<path d="M6 3v3m0 7v4m8-15v2m0 7v4"/><rect x="4" y="6" width="4" height="7" rx=".5"/><rect x="12" y="4" width="4" height="7" rx=".5" fill="currentColor"/>'};
  for(const [mode,label] of Object.entries(hubStyles)){
    const b=hubBtn('',()=>setHubChoice(id,{style:mode}),'hc-mode');
    b.title=label;b.setAttribute('aria-label',label);b.dataset.mode=mode;
    b.setAttribute('aria-pressed',String(config.style===mode));
    b.innerHTML='<svg viewBox="0 0 20 20" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'+paths[mode]+'</svg>';
    controls.append(b);
  }
  return controls;
}
function heroCard(config,id){
  const options=chartOptions(),selected=config.symbol||defaultChartSymbol();
  const asset=options.find(a=>assetKey(a)===selected);
  const chooser=element('select',undefined,'mh-select');
  chooser.setAttribute('aria-label','切换走势标的');
  const option=(key,text)=>{const o=element('option',text);o.value=key;chooser.append(o);};
  if(!asset)option('',selected?'数据源未启用':'选择标的');
  for(const a of options)option(assetKey(a),(hubPresets.includes(a)?a.name:hubName(a))+' · '+(venueShort[a.source]||a.source));
  option('search','搜索其他标的…');
  chooser.value=asset?selected:'';
  chooser.onchange=()=>{const key=chooser.value;chooser.value=asset?selected:'';chooser.blur();selectHero(id,key);};
  const card=hubCard('市场走势',chooser);
  if(!asset){
    const prompt=hubEl('mh-placeholder'),choices=hubEl('mh-inline');
    prompt.append(hubEl('mh-note',selected?'该标的行情源未启用，选择其他标的或配置数据源':'暂未收到日线，可切换标的'));
    for(const a of hubCollection('indices').slice(0,3))choices.append(hubBtn(a.name,()=>selectHero(id,assetKey(a)),'hub-pill'));
    if(selected||!options.length)choices.append(hubBtn('配置数据源',()=>settingsPanel('sources'),'hub-link-btn'));
    prompt.append(choices);card.append(prompt);return card;
  }
  const bars=hubDaily(asset).slice(-config.days),last=bars.at(-1),prev=bars.at(-2);
  const error=hubErrors.get(selected),pending=hubSeriesTasks.has(selected);
  const top=hubEl('mh-inline hc-chart-top');
  if(bars.length>=2){
    const price=last.close,pct=prev.close>0?(price/prev.close-1)*100:null;
    top.append(element('b',formatPrice(price,asset.source,asset.symbol),'mh-measure'),
      element('span',hubFmtPct(pct),'hub-pct '+hubPctClass(pct,isRedUp(asset.source))));
    const plot=hubEl('mh-plot');
    plot.hubData={source:asset.source,unit:asset.source==='crypto_index'?(asset.symbol.endsWith('.D')?'%':'B'):'',pct,bars,
      style:config.style,series:bars.map(b=>[b.timestamp,b.close])};
    top.append(chartStyleBar(id,config));card.append(top,plot);
  }else if(!error)card.append(hubEl('mh-placeholder mh-note',hubDraft?'完成后加载日线':pending?'正在加载日线…':'等待日线'));
  if(error)card.append(hubEl('mh-note',error));
  const footer=hubEl('hub-card-head');
  const period=dropdown({30:'30 日',60:'60 日',90:'90 日'},String(config.days),v=>{
    period.blur();setHubChoice(id,{days:Number(v)});
  });
  period.className='hc-period';period.setAttribute('aria-label','走势范围');
  const dated=last&&(error||!hubDaily(asset,true).length?'缓存 · ':'日线 · ')+new Date(last.timestamp).toLocaleDateString('zh-CN');
  footer.append(period,hubEl('mh-note',dated||hubProvider(asset)));
  if(error){
    const requiresKey=needsAlpacaKey(asset.source,error);
    footer.append(hubBtn(requiresKey?'配置密钥':'重试',requiresKey?openAlpacaKey:()=>refreshHubSeries(true),'hub-link-btn'));
  }
  footer.append(hubBtn('打开大图 ↗',()=>hubGo(asset),'hub-link-btn'));
  card.append(footer);return card;
}
// Ranking cards share only presentation. A missing market board stays empty.
function rankCard(config,id,prefix,groups,onSelect){
  const tabs=hubEl('hub-pill-group');
  for(const [scope,title] of Object.entries(groups)){
    tabs.append(hubChip(title,config.scope===scope,()=>{
      if(config.scope===scope)return;
      setHubChoice(id,{scope});
      onSelect?.(scope);
    }));
  }
  const name=config.side==='up'?'涨幅榜':config.side==='down'?'跌幅榜':'涨跌幅榜';
  const card=hubCard(prefix+name,tabs);
  card.classList.add('mh-ranks');
  return card;
}
function rankColumns(config,sides,makeRow,empty){
  const grid=hubEl('mh-rank-grid');
  if(config.side!=='both')grid.classList.add('hc-single');
  for(const [i,label] of ['涨幅榜','跌幅榜'].entries()){
    if(config.side==='up'&&i===1||config.side==='down'&&i===0)continue;
    const col=hubEl('mh-rank-col');
    if(config.side==='both')col.append(hubEl('mh-note hc-rank-label',label));
    for(const a of sides[i].slice(0,config.limit))col.append(makeRow(a));
    if(!sides[i].length)col.append(hubEl('mh-note hc-no-ranks',empty||(i?'暂无下跌标的':'暂无上涨标的')));
    grid.append(col);
  }
  return grid;
}
function watchRankSection(config,id){
  const card=rankCard(config,id,'自选',hubWatchGroups);
  const pool=workspace.watch.filter(a=>config.scope==='watch'||(markets[a.source]?.group||marketGroups[a.source])===config.scope);
  const quotes=pool.filter(a=>Number.isFinite(hubQuote(a)?.change));
  const rows=sign=>quotes.filter(a=>sign*hubQuote(a).change>0)
    .sort((a,b)=>sign*(hubQuote(b).change-hubQuote(a).change)||assetKey(a).localeCompare(assetKey(b)));
  const empty=!pool.length?'暂无该范围的自选标的':!quotes.length?'暂无可用的涨跌幅数据':'';
  const foot=hubEl('hub-card-head hc-board-foot');
  foot.append(hubEl('mh-note','仅统计自选 · '+quotes.length+'/'+pool.length+' 个有涨跌幅'),
    hubBtn('管理自选 ›',manageWatch,'hub-link-btn'));
  card.append(rankColumns(config,[rows(1),rows(-1)],a=>hubRow(a),empty),foot);
  return card;
}
function marketRankRow(a){
  const row=hubEl('mh-row'),btn=hubBtn('',()=>hubGo(a),'mh-name');
  const cn=a.source==='ashare'&&a.name;
  btn.append(element('b',cn?a.name:a.symbol));
  if(cn)btn.append(element('small',a.symbol));
  else if(a.source==='alpaca'&&a.name&&a.name!==a.symbol)btn.append(element('small',a.name));
  btn.title=[a.symbol,a.name].filter(Boolean).join(' · ');
  const price=a.price<1?a.price.toLocaleString('en-US',{maximumSignificantDigits:6}):formatPrice(a.price,a.source,a.symbol);
  row.append(btn,element('span',price,'hub-row-price'),
    element('span',hubFmtPct(a.pct),'hub-pct-sm '+hubPctClass(a.pct,isRedUp(a.source))),makeStarBtn(a.source,a.symbol,a.name));
  return row;
}
function marketRankSection(config,id){
  const scope=config.scope,enabled=!!markets[hubBoardSource[scope]];
  const card=rankCard(config,id,'市场',hubMarketGroups,scope=>fetchBoard(scope));
  const board=enabled&&hubBoards.get(scope),busy=enabled&&hubPending.has(scope);
  const error=enabled?hubBoardErrors.get(scope):'对应行情源未启用，请检查数据源设置';
  const foot=hubEl('hub-card-head hc-board-foot');
  const provider=board?.provider||hubData.boards?.[scope]||hubMarketGroups[scope];
  const stale=board&&(board.stale||error);
  if(!board){
    const status=busy?'正在获取市场榜单…':error||(hubDraft?'完成编辑后加载市场榜单':'正在加载榜单…');
    card.append(hubEl('mh-note hc-board-status',status));
  }else{
    if(stale){
      const warning=hubEl('mh-note hc-board-stale','行情源暂不可用，显示上次成功获取的榜单');
      warning.title=error||'已尝试所有可用行情源，稍后自动重试';
      card.append(warning);
    }
    card.append(rankColumns(config,[board.gainers,board.losers],marketRankRow));
  }
  const time=board?new Date(board.ts).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',
    month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}):'';
  const meta=board?[provider+(board.fallback?'（备用）':''),board.basis,board.ranked?'市场排行':
    board.sampleSize?board.sampleSize+' 个有效报价':'',(stale?'缓存于 ':'获取于 ')+time+'（北京时间）'].filter(Boolean).join(' · '):provider;
  foot.append(hubEl('mh-note',meta));
  if(error?.includes('未启用'))foot.append(hubBtn('数据源设置',()=>settingsPanel('sources'),'hub-link-btn'));
  if(enabled){
    const refresh=hubBtn(busy?'更新中…':error||stale?'重试':'刷新',()=>fetchBoard(scope,true),'hub-link-btn');
    refresh.disabled=busy;foot.append(refresh);
  }
  card.append(foot);return card;
}
function marketQuotes(id){
  const hubCategory=quoteCategory(id),view=hubConfig(id).view;
  const grouped=hubEl('mh-quick hc-quotes-'+view);
  function appendTile(b,a,pct,history){
    if(view==='spark'){
      const spark=hubEl('hc-tiny-plot');
      const prices=history?.length>1?history:hubDaily(a).slice(-30).map(p=>p.close);
      if(prices.length>1)spark.innerHTML=buildMiniSparkSvg(prices,(pct>=0)!==isRedUp(a.source));
      else spark.textContent='暂无走势';
      b.append(spark);
    }
    grouped.append(b);
  }
  if(hubCategory!=='watch'){
    for(const a of hubCollection(hubCategory)){
      const key=assetKey(a),bars=hubDaily(a),last=bars.at(-1),prev=bars.at(-2);
      const pending=hubSeriesTasks.has(key),failed=hubErrors.has(key);
      const pct=prev?.close>0?(last.close/prev.close-1)*100:null;
      const b=hubBtn('',()=>{
        if(failed)refreshHubSeries(true);else hubGo(a);
      },'mh-tile');
      const head=hubEl('hub-card-head');
      head.append(element('b',a.name),element('span',hubFmtPct(pct),'hub-pct-sm '+hubPctClass(pct,isRedUp(a.source))));
      b.append(head,element('b',last?formatPrice(last.close,a.source,a.symbol):pending?'加载中…':'重试','mh-tile-price'),
        element('small',(venueShort[a.source]||a.source)+' · '+(last?(failed||!hubDaily(a,true).length?'缓存 ':'日线 ')+new Date(last.timestamp).toLocaleDateString('zh-CN'):failed?'暂不可用':'等待日线')));
      b.title=hubProvider(a)+' · '+a.symbol+' · 查看走势';
      b.disabled=pending&&!last;
      appendTile(b,a,pct);
    }
    return grouped;
  }
  for(const a of hubAssets(id)){
    const q=hubQuote(a),k=assetKey(a),bars=hubDaily(a),last=bars.at(-1),prev=bars.at(-2);
    const pct=q?.change??(!q&&prev?.close>0?(last.close/prev.close-1)*100:null);
    const price=q?.price??last?.close;
    const needsKey=!price&&quoteBook.get(k)?.needsKey;
    const b=hubBtn('',needsKey?openAlpacaKey:()=>hubGo(a),'mh-tile');
    const first=hubEl('hub-card-head');
    first.append(element('b',hubName(a)),element('span',hubFmtPct(pct),'hub-pct-sm '+hubPctClass(pct,isRedUp(a.source))));
    const status=!q&&last?'日线 '+new Date(last.timestamp).toLocaleDateString('zh-CN'):
      hubErrors.has(k)&&!q?'暂不可用':hubQuoteTime(a);
    b.append(first,element('b',price?formatPrice(price,a.source,a.symbol):'—','mh-tile-price'),
      element('small',needsKey?'配置 Alpaca 密钥':(venueShort[a.source]||a.source)+' · '+status));
    b.title=hubProvider(a)+' · '+a.symbol;
    appendTile(b,a,pct,q?.spark);
  }
  return grouped;
}
function quotesCard(config,id){
  const card=hubCard('行情速览',groupTabs(id)),tiles=marketQuotes(id);
  if(tiles.childElementCount)card.append(tiles);
  else card.append(hubEl('mh-note','暂无标的。点击右上角的铅笔，再点这张卡的「编辑」添加标的。'));
  return card;
}

function watchCard(config,instance){
  const hubSort=config.sort,hubWatchGroup=config.group;
  const controls=hubEl('mh-inline');
  controls.append(hubBtn('分组',()=>groupEditor(),'hub-link-btn'),hubBtn('管理自选',manageWatch,'hub-link-btn'));
  const card=hubCard('我的自选',controls),groups=hubEl('hub-pill-group');
  const options=[['all','全部'],...workspace.watchGroups.map(g=>[g.id,g.name]),['loose','未分组']];
  const selected=options.some(([id])=>id===hubWatchGroup)?hubWatchGroup:'all';
  for(const [id,label] of options){
    if(id==='loose'&&!groupMemberCount(id)&&id!==selected)continue;
    groups.append(hubChip(label+' '+groupMemberCount(id),selected===id,()=>{
      setHubChoice(instance,{group:id});
    }));
  }
  card.append(groups);
  const rows=visibleAssets(selected).slice();
  if(!rows.length){
    card.append(hubEl('mh-note','该分组还没有标的。'));
    return card;
  }
  const pct=a=>hubQuote(a)?.change;
  if(hubSort)rows.sort((a,b)=>Number.isFinite(pct(a))===Number.isFinite(pct(b))?
    (Number.isFinite(pct(a))?hubSort*(pct(b)-pct(a)):0):Number.isFinite(pct(a))?-1:1);
  const labels=hubEl('mh-watch-row mh-note');
  labels.append(element('span','名称 / 代码'),element('span','最新价'),hubBtn('涨跌幅 '+(hubSort>0?'↓':hubSort<0?'↑':'↕'),()=>{
    setHubChoice(instance,{sort:hubSort===0?1:hubSort===1?-1:0});
  },'hub-link-btn'),element('span','走势','mh-history-mini'),element('span','来源 / 状态','mh-source-col'));
  card.append(labels);
  for(const a of rows.slice(0,config.limit)){
    const k=assetKey(a),q=hubQuote(a),r=hubRow(a);
    r.className='mh-watch-row';
    const mini=hubEl('mh-history-mini');
    if(q?.spark?.length>1)mini.innerHTML=buildMiniSparkSvg(q.spark,(q.change>=0)!==isRedUp(a.source));
    const needsKey=markets[a.source]&&quoteBook.get(k)?.needsKey;
    const src=hubBtn('',needsKey?openAlpacaKey:()=>settingsPanel('sources'),'mh-name mh-provider');
    src.append(element('span',needsKey?'配置 Alpaca 密钥':venueShort[a.source]||a.source),element('small',needsKey&&!q?'日线未配置':hubQuoteTime(a)));
    src.title=hubProvider(a)+(needsKey?' · 配置美股日线密钥':' · 打开数据源设置');
    r.append(mini,src);card.append(r);
  }
  if(rows.length>config.limit)card.append(hubEl('mh-note','显示 '+config.limit+' / '+rows.length+' 个标的'));
  return card;
}
function portfolioCard(config,id){
  const privateMode=!!workspace.appearance.privacyMode,hide=privateMode||!hubUnmasked.has(id);
  const controls=hubEl('mh-inline');
  controls.append(hubBtn(privateMode?'隐私模式':hide?'显示金额':'隐藏金额',()=>{
    if(privateMode){notify('已开启全局隐私模式，请在管理持仓中修改');return;}
    if(hide)hubUnmasked.add(id);else hubUnmasked.delete(id);renderMarketHub();
  },'hub-link-btn'),hubBtn('管理持仓 ›',()=>openPortfolioPanel(),'hub-link-btn'));
  const card=hubCard('本地持仓',controls);
  const held=watchAndPositionAssets().map(a=>({a,m:calcPositionMetrics(a)})).filter(x=>x.m);
  if(!held.length){
    card.append(hubEl('mh-note','录入数量和成本后，可在这里查看持仓市值、浮动盈亏和资产分布。模拟交易使用独立账本。'),
      hubBtn(workspace.watch.length?'录入持仓':'管理自选',workspace.watch.length?()=>openPortfolioPanel():manageWatch));
    return card;
  }
  const mask=text=>hide?'••••••':text;
  // Cross-crypto, currency pairs and derivatives require dedicated quantity
  // and contract units. Do not turn their raw price into a dollar valuation.
  for(const row of held){
    const {a}=row,kind=markets[a.source]?.kind||a.source;
    row.valued=['ashare','hkstock','alpaca'].includes(kind)||
      (['binance','kraken','okx','coinbase'].includes(kind)&&/\/(USD|USDT|USDC|CNY|HKD)$/.test(a.symbol))||
      (kind==='yahoo'&&/^[A-Z0-9-]+(?:\.(?:HK|SS|SZ))?$/.test(a.symbol));
  }
  const pref=getPnlCurrency(),ccys=new Set(held.filter(x=>x.valued).map(x=>x.m.currency));
  const ccy=pref==='native'?(ccys.size===1?[...ccys][0]:'CNY'):pref;
  const totals=new Map();
  let count=0,pnlCount=0,sum=0,pnl=0;
  for(const row of held){
    const {a,m}=row;
    if(!hubQuote(a)||!Number.isFinite(m.value)||!row.valued)continue;
    const value=convertMoney(m.value,m.currency,ccy);
    if(!Number.isFinite(value)||value<=0)continue;
    row.value=value;count++;sum+=value;
    const type=groupTitles[markets[a.source]?.group||marketGroups[a.source]]||venueShort[a.source]||a.source;
    totals.set(type,(totals.get(type)||0)+value);
    if(Number.isFinite(m.totalPnl)){pnl+=convertMoney(m.totalPnl,m.currency,ccy);pnlCount++;}
  }
  card.append(hubEl('mh-note','已报价市值 · '+ccy+' · '+count+'/'+held.length+' 笔'),
    hubEl('mh-measure',mask(count?fmtMoneyWithCcy(sum,ccy,false):'—')),
    hubEl('mh-note','浮动盈亏　'+mask(pnlCount?fmtMoneyWithCcy(pnl,ccy):'—')+' · '+pnlCount+' 笔'));
  if(count&&!hide&&config.allocation){
    const parts=Array.from(totals).sort((a,b)=>b[1]-a[1]),palette=['var(--accent)','#18a899','#e2a03a','#9463d9','#e76478','#4592ae','#8796b0'];
    const area=hubEl('mh-hold'),ring=hubEl('mh-ring'),legend=hubEl('mh-legend');
    let start=0;
    const arcs=parts.map(([label,value],i)=>{
      const pct=value/sum*100,color=palette[i%palette.length],prev=start;
      start+=pct;
      const line=hubEl('mh-inline'),dot=element('i');
      dot.style.background=color;
      line.append(dot,element('span',label),element('b',pct.toFixed(1)+'%'));legend.append(line);
      return color+' '+prev+'% '+start+'%';
    });
    ring.style.background='conic-gradient('+arcs.join(',')+')';
    ring.append(element('span',count+' 笔'));area.append(ring,legend);card.append(area);
  }
  if(count!==held.length||pnlCount!==count)card.append(hubEl('mh-note','缺少报价或无法确认计价单位的持仓不计入合计。缺少成本的持仓不计入盈亏。'));
  if(held.some(x=>x.value&&/\/USD[TC]$/.test(x.a.symbol)))card.append(hubEl('mh-note','USDT、USDC 按 1 美元估算。'));
  if([...ccys].some(c=>c!==ccy))card.append(hubEl('mh-note','按工作台参考汇率估算，行情不可用时沿用默认汇率。'));
  if(config.details)for(const {a,valued,value} of held){
    const b=hubBtn('',()=>openPositionEditor(a),'mh-pair mh-edit');
    b.append(element('b',hubName(a)),element('span',!valued?'单独查看':value==null?'暂无报价':mask(fmtMoneyWithCcy(value,ccy,false))),element('span','›'));
    b.title='管理 '+a.symbol+' 的本地持仓';card.append(b);
  }
  card.append(hubEl('mh-note','仅统计本地录入的持仓 · 不含模拟账户和现金'));
  return card;
}
