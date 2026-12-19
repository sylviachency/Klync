// Market Hub integration in an isolated DOM. No external sockets, credentials or saved workspace.
'use strict';
const assert=require('node:assert/strict');
const {read,w,d,$,evaluate:ev,pause,errors,bars}=require('./review-test-dom.cjs');
const requests=[],history=[],writes=[];
let usOffline=true,usCached=false;
w.webkit={messageHandlers:{
  marketBars:{postMessage:async p=>{history.push(p);if(p.symbol==='TEST')return {error:'offline'};return {bars:structuredClone(bars),label:'offline',more:false};}},
  workspace:{postMessage:async r=>{
    if(r.action==='save')writes.push(structuredClone(r.value));
    if(r.action!=='backend')return true;
    const p=r.payload;
    if(p.op!=='market_overview')return {};
    requests.push(p.only);
    if(p.only==='movers'){
      if(p.moverMarket==='us')return usOffline?{error:'美股数据源不可用'}:
        {movers:{market:'us',provider:usCached?'东方财富':'Nasdaq',ts:Date.now()-(usCached?3600000:0),
          ...(usCached?{stale:true,fallback:true,ranked:true}:{sampleSize:2}),
          gainers:[{symbol:'USAA',source:'alpaca',name:'US One',price:11,pct:20}],losers:[]}};
      const cn=p.moverMarket==='cn',source=cn?'ashare':'binance';
      return {movers:{market:p.moverMarket,ts:Date.now(),
        gainers:[{symbol:cn?'600100':'TEST/USDT',name:'上涨样本',price:8,pct:3,source}],
        losers:[{symbol:cn?'002100':'NEW/USDT',name:'下跌样本',price:6,pct:-4,source}]}};
    }
    if(p.only==='snapshot')return {boards:{cn:'沪深行情',us:'Nasdaq',crypto:'币安'},calendar:{items:[
      {time:'2099-01-01 21:30',ts:Date.now()+60000,title:'待发布测试',results:[],agency:'BEA'},
      {time:'2000-01-01 21:30',ts:1,title:'历史测试',results:[['季调环比','+0.7%']],agency:'BLS',
       archive:'https://www.bls.gov/news.release/archives/ppi_12152026.htm'}]},fed:{date:'2024-05-01',history:[
      {date:'2022-03-17',previous:[0,25],low:25,high:50,bp:25}]}};
    return {error:'offline'};
  }}
}};
const root=$('market-hub'),labels=()=>root.textContent;
const tap=t=>{
  const b=[...($('panel').open?$('panel-body'):root).querySelectorAll('button')].find(b=>b.textContent.trim()===t);
  assert(b,t);b.click();
};
(async()=>{
  ev(read('../market/vendor/klinecharts.min.js'));
  for(const file of ['watch-groups','features','paper','overview','hub-layout','app']){
    ev(read('ui/'+file+'.js').replace(/\bstartWorkspace\(\);\s*$/,''));
  }
  ev("workspace=structuredClone(defaults);loadWatchGroups();ensureTabs();installControls();"+
    "workspace.watch=[]; workspace.positions={}; openMarketHub()");
  await pause(30);
  assert.match(labels(),/美联储政策利率.*0.25%.*0.50%/);
  assert.match(labels(),/更新失败/);
  assert.doesNotMatch(labels(),/快讯|预测|持仓市值/);
  assert.deepEqual([...requests].sort(),['calendar','earnings','fed','fx','movers','snapshot','yieldCurve']);
  assert.equal(history.length,0);
  assert.match(root.querySelector('[data-card=ranks]').textContent,/涨幅榜.*跌幅榜/);
  tap('全球指数');await pause(35);
  assert(history.some(r=>r.symbol==='SH000001'&&r.period==='1d'));
  assert(!history.some(r=>r.source==='hkstock'||r.source==='yahoo'));
  assert.equal(ev('workspace.watch.length'),0);
  tap('我的行情');
  const originalLayout=ev('JSON.stringify(workspace.hubLayout)');
  ev("workspace.watch=[{source:'binance',symbol:'ETH/USDT'},{source:'binance',symbol:'BTC/USDT'}];"+
     "workspace.positions={'binance:ETH/USDT':{qty:2,cost:100},'binance:ETH/BTC':{qty:4,cost:2},'alpaca:TEST':{qty:1,cost:1}};"+
     "for(const [k,p,c] of [['ETH/USDT',120,-1],['BTC/USDT',200,3],['ETH/BTC',20,2]])"+
     "quoteBook.set('binance:'+k,{price:p,change:c,spark:[2,3,4,5,6,7],checked:Date.now()});renderMarketHub()");
  assert.equal(root.querySelectorAll('.mh-tile').length,2);
  const market=()=>root.querySelector('[data-card=ranks]').textContent;
  assert.match(market(),/涨幅榜上涨样本.*跌幅榜下跌样本/);
  assert.doesNotMatch(market(),/BTC|ETH/);
  assert.match(labels(),/待发布测试/);
  assert.doesNotMatch(labels(),/历史测试/);
  tap('历史数据');assert.match(labels(),/历史测试.*季调环比 \+0.7%/);
  root.querySelector('.hc-event').click();
  assert.match($('panel-body').textContent,/已公布.*季调环比.*官方原文/);
  assert($('panel-body').querySelector('a').href.includes('archives/ppi'));
  ev("closePanel()");tap('即将发布');
  tap('美股');await pause(20);
  assert.match(market(),/美股数据源不可用.*重试/);
  assert.doesNotMatch(market(),/ETH|BTC|上涨样本|仅统计自选/);
  usOffline=false;root.querySelector('[data-card=ranks] .hc-board-foot button').click();await pause(20);
  assert.match(market(),/USAA.*暂无下跌标的.*Nasdaq/);
  usOffline=true;root.querySelector('[data-card=ranks] .hc-board-foot button').click();await pause(20);
  assert.match(market(),/上次成功获取.*USAA/);
  assert.doesNotMatch(market(),/BTC|ETH|上涨样本/);
  usOffline=false;usCached=true;
  root.querySelector('[data-card=ranks] .hc-board-foot button').click();await pause(20);
  assert.match(market(),/上次成功获取.*USAA.*东方财富（备用）.*市场排行.*缓存于.*重试/);
  assert.doesNotMatch(market(),/有效报价|Nasdaq|BTC|ETH/);
  usCached=false;
  root.querySelector('[data-card=ranks] .hc-board-foot button').click();await pause(20);
  assert.match(market(),/Nasdaq.*2 个有效报价.*获取于/);
  assert.doesNotMatch(market(),/上次成功|缓存于|备用/);
  tap('加密现货');await pause(20);assert.match(market(),/TEST\/USDT/);
  assert.doesNotMatch(market(),/BTC|ETH/);
  tap('沪深 A 股');await pause(20);
  assert.match(market(),/上涨样本/);
  const click=selector=>{
    if(selector.startsWith('[data-add=')&&!$('panel').open)d.querySelector('.hub-header .hc-add').click();
    const b=d.querySelector(selector);
    assert(b&&!b.disabled,selector);b.click();
  };
  const order=()=>[...root.querySelectorAll('.hc-slot')].map(s=>s.dataset.card);
  const setup=id=>click('[data-card="'+id+'"] .hc-config');
  const remove=id=>click('[data-card="'+id+'"] .hc-remove');
  const setting=(key,v)=>{
    const sel=d.querySelector('[data-setting="'+key+'"]');
    sel.value=String(v);sel.dispatchEvent(new w.Event('change',{bubbles:true}));
  };
  const original=ev('JSON.stringify([workspace.watch,workspace.positions,workspace.watchGroups,workspace.activeGroup])');
  const initial=order();
  assert.equal(initial.length,7);
  assert(!d.querySelector('.tab-portfolio,#watch-portfolio'));
  assert.equal(root.querySelectorAll('.hub-header button').length,1);
  assert.doesNotMatch(labels(),/添加关注|返回 K 线|本地持仓/);
  click('.hc-edit');
  remove('quotes');assert(!order().includes('quotes'));
  click('[data-add=quotes]');assert.equal(order().at(-1),'quotes');
  click('[data-card=quotes] .hc-prev');assert.equal(order().at(-2),'quotes');
  click('[data-add=watch]');click('[data-add=positions]');
  assert.equal(order().length,9);
  for(const id of order()){
    setup(id);assert($('panel').open,id);
    assert(d.querySelector('[data-setting=size]'));
    assert($('panel-body').querySelectorAll('select,input').length>=2,id);
    tap('应用');assert(!$('panel').open,id);
  }
  tap('取消');
  assert.deepEqual(order(),initial);
  assert.equal(ev('JSON.stringify(workspace.hubLayout)'),originalLayout);
  click('.hc-edit');setup('quotes');
  setting('size',3);
  click('.hc-symbol .hc-next');
  click('.hc-symbol .hc-remove');
  tap('＋ 选择标的');
  const search=d.querySelector('#panel-body input[type=search]');
  search.value='SOL/USDT';search.dispatchEvent(new w.Event('input',{bubbles:true}));
  click('.search-row');tap('应用');
  assert.equal(ev('hubDraft.settings.quotes.assets[1].symbol'),'SOL/USDT');
  assert.equal(ev('hubDraft.settings.quotes.size'),3);
  setup('fed');setting('years',10);tap('应用');
  setup('fx');
  for(const check of $('panel-body').querySelectorAll('input[type=checkbox]'))check.click();
  tap('应用');assert($('panel').open);assert.match($('panel-body').textContent,/至少选择/);
  click('#panel-body input[type=checkbox]');tap('应用');
  setup('calendar');setting('limit',3);tap('应用');
  click('[data-add=watch]');click('[data-add=positions]');
  setup('watch');setting('sort',1);tap('应用');
  // Drag from the first card to the second using the same transfer and target handlers.
  const transfer={setData(){},effectAllowed:''};
  const strip=root.querySelector('.hc-strip');
  strip.ondragstart({dataTransfer:transfer});
  const target=root.querySelector('[data-card=chart]');
  target.ondragover({dataTransfer:transfer,preventDefault(){}});
  target.ondrop({preventDefault(){}});
  assert.equal(order()[1],'quotes');
  assert.equal(ev('JSON.stringify(workspace.hubLayout)'),originalLayout);
  tap('完成');await pause(70);
  assert.equal(writes.at(-1).hubLayout.settings.fed.years,10);
  assert.equal(writes.at(-1).hubLayout.settings.fx.pairs.length,1);
  assert.equal(writes.at(-1).hubLayout.settings.calendar.limit,3);
  assert.equal(ev('window.hubExtraAssets()[0].symbol'),'SOL/USDT');
  assert.match(labels(),/已报价市值.*1\/3.*••••••/);
  assert(!root.querySelector('.mh-ring'));tap('显示金额');
  assert.match(labels(),/\$240\.00.*\+\$40\.00/);
  assert.match(labels(),/单独查看/);
  assert(root.querySelector('.mh-ring'));
  const saved=order();
  ev('closeMarketHub();workspace=JSON.parse(JSON.stringify(workspace));openMarketHub()');
  await pause(40);
  assert.deepEqual(order(),saved);
  assert.doesNotMatch(labels(),/240\.00/);
  assert.equal(root.querySelector('[data-card=quotes]').dataset.size,'3');
  assert.match(root.querySelector('[data-card=quotes]').textContent,/ETH\/USDT.*SOL\/USDT/);
  ev('workspace.appearance.privacyMode=true;renderMarketHub()');
  tap('隐私模式');assert.doesNotMatch(labels(),/240\.00/);
  click('.hc-edit');tap('恢复默认');assert.deepEqual(order(),initial);
  const escape=()=>d.dispatchEvent(new w.KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true}));
  escape();assert(ev('isMarketHubOpen()'));assert.deepEqual(order(),saved);
  click('.hc-edit');
  for(const id of saved)remove(id);
  requests.length=0;
  tap('完成');await pause(35);
  ev('closeMarketHub();openMarketHub()');await pause(35);
  assert.deepEqual(order(),[]);assert.deepEqual(requests,[]);
  assert.deepEqual(ev('JSON.stringify([workspace.watch,workspace.positions,workspace.watchGroups,workspace.activeGroup])'),original);
  tap('添加卡片');click('[data-add=fed]');tap('完成');await pause(35);
  assert.deepEqual(requests,['fed']);
  assert.deepEqual(order(),['fed']);
  // An empty dashboard can be rebuilt with just one narrow card.
  click('.hc-edit');remove('fed');
  click('.hub-header .hc-add');
  assert.equal(d.querySelectorAll('[data-add]').length,10);
  tap('行情');assert.equal(d.querySelectorAll('[data-add]').length,3);
  click('[data-add=chart]');
  const slot=id=>root.querySelector('[data-id="'+id+'"]');
  const edit=id=>slot(id).querySelector('.hc-config').click();
  edit('chart');setting('size',2);setting('symbol','binance:ETH/USDT');tap('应用');
  tap('完成');await pause(40);
  assert.equal(slot('chart').dataset.size,'2');
  assert.equal(order().length,1);
  click('.hc-edit');
  const drag=(selector,delta,cancel=false)=>{
    const grip=slot('chart').querySelector(selector);
    grip.setPointerCapture=()=>{};grip.hasPointerCapture=()=>false;
    grip.parentElement.parentElement.getBoundingClientRect=()=>({width:1320});
    const start={pointerId:7,button:0,clientX:100,preventDefault(){},stopPropagation(){}};
    grip.onpointerdown(start);
    grip.onpointermove({...start,clientX:100+delta});
    (cancel?grip.onpointercancel:grip.onpointerup)(start);
    return Number(slot('chart').dataset.size);
  };
  assert.equal(drag('.hc-resize',60),2);
  assert.equal(drag('.hc-resize',220),3);
  assert.equal(drag('.hc-from-left',-220),4);
  assert.equal(drag('.hc-resize',420,true),4);
  assert.equal(drag('.hc-resize',420),6);
  assert.equal(drag('.hc-resize',-2000),2);
  const grip=slot('chart').querySelector('.hc-resize');
  grip.onkeydown({key:'ArrowRight',preventDefault(){},stopPropagation(){}});
  assert.equal(slot('chart').querySelector('.hc-width').value,'3');
  assert.equal(grip.getAttribute('aria-valuetext'),'1/2');
  tap('取消');assert.equal(slot('chart').dataset.size,'2');
  click('.hc-edit');
  click('[data-card=chart] .hc-copy');click('[data-add=chart]');
  assert.deepEqual(order(),['chart','chart','chart']);
  edit('chart:2');setting('style','line');setting('days',30);tap('应用');
  edit('chart:3');setting('symbol','binance:BTC/USDT');setting('style','candle');tap('应用');
  history.length=0;
  ev("hubSeries.clear();barCache.clear();for(const row of quoteBook.values()){row.spark=[];row.liveAt=Date.now()}");
  tap('完成');await pause(80);
  for(const sym of ['ETH/USDT','BTC/USDT']){
    assert.equal(history.filter(r=>r.symbol===sym&&r.period==='1d').length,1,sym);
  }
  assert.equal(ev("hubConfig('chart:2').days"),30);
  assert.equal(ev("hubConfig('chart').days"),90);
  slot('chart:2').querySelector('[data-mode=candle]').click();
  assert.equal(ev("hubConfig('chart').style"),'area');
  assert.equal(ev("hubConfig('chart:2').style"),'candle');
  ev('closeMarketHub();openMarketHub()');await pause(40);
  assert.equal(ev("hubConfig('chart:3').symbol"),'binance:BTC/USDT');
  assert.equal(ev("hubConfig('chart:2').style"),'candle');
  ev("barCache.clear();hubSeries.get('binance:ETH/USDT').ts-=610000;renderMarketHub()");
  assert.match(slot('chart:2').textContent,/缓存/);
  history.length=0;ev('refreshHubSeries()');await pause(45);
  assert.equal(history.filter(r=>r.symbol==='ETH/USDT').length,1);
  assert.doesNotMatch(slot('chart:2').textContent,/缓存/);
  click('.hc-edit');remove('chart');click('[data-add=chart]');
  assert.deepEqual([...ev('hubDraft.order')],['chart:2','chart:3','chart']);
  click('[data-add=quotes]');click('[data-add=quotes]');
  edit('quotes');setting('view','spark');tap('应用');
  edit('quotes:2');setting('category','watch');setting('view','list');tap('应用');
  click('[data-add=watchRanks]');click('[data-add=watchRanks]');
  edit('watchRanks');setting('side','up');tap('应用');
  edit('watchRanks:2');setting('side','down');tap('应用');
  tap('完成');await pause(40);
  assert(slot('quotes').querySelector('.hc-quotes-spark'));
  assert(slot('quotes:2').querySelector('.hc-quotes-list'));
  assert.match(slot('watchRanks').textContent,/涨幅榜.*BTC\/USDT/);
  assert.doesNotMatch(slot('watchRanks').textContent,/跌幅榜|ETH\/USDT/);
  assert.match(slot('watchRanks:2').textContent,/跌幅榜.*ETH\/USDT/);
  assert.doesNotMatch(slot('watchRanks:2').textContent,/涨幅榜|BTC\/USDT/);
  assert.equal(ev('JSON.stringify([workspace.watch,workspace.positions,workspace.watchGroups,workspace.activeGroup])'),original);
  escape();assert(!ev('isMarketHubOpen()'));
  requests.length=0;
  ev("workspace.hubLayout={order:['watchRanks']};openMarketHub(true)");
  await pause(35);
  assert.match(slot('watchRanks').textContent,/仅统计自选.*2\/2/);
  assert.deepEqual(requests,[]);
  ev("closeMarketHub();workspace.hubLayout={order:['ranks','ranks:2'],settings:{ranks:{scope:'watch',size:3,side:'up'},'ranks:2':{scope:'cn',side:'down'}}};openMarketHub(true)");
  await pause(35);
  assert.equal(ev("hubConfig('ranks').scope"),'cn');
  assert.equal(ev("hubConfig('ranks').size"),3);
  assert.deepEqual(requests,['movers']);
  assert.match(slot('ranks').textContent,/市场涨幅榜.*上涨样本/);
  assert.match(slot('ranks:2').textContent,/市场跌幅榜.*下跌样本/);
  assert.doesNotMatch(labels(),/BTC|ETH|仅统计自选/);
  escape();assert(!ev('isMarketHubOpen()'));
  assert.deepEqual(errors,[]);
  console.log('Market Hub passed: gallery, instances, snapped widths, charts, shared series, rankings, mask and restore');
})().then(()=>w.close(),e=>{console.error(e);w.close();process.exitCode=1;});
