'use strict';

// Only the layout is saved on Done. Edits never change holdings or watchlist membership.
const hubPairs={USDCNY:'USD / CNY',HKDCNY:'HKD / CNY',EURUSD:'EUR / USD',USDJPY:'USD / JPY',GBPUSD:'GBP / USD'};
const hubModules={
  quotes:{name:'行情速览',render:quotesCard,defaults:{size:6,assets:null,category:'watch',view:'tiles'}},
  chart:{name:'市场走势',render:heroCard,defaults:{size:4,symbol:'',days:90,style:'area'}},
  fed:{name:'美联储政策利率',render:rateCard,defaults:{size:2,years:5}},
  ranks:{name:'市场涨跌幅榜',render:marketRankSection,defaults:{size:6,scope:'cn',limit:6,side:'both'}},
  watchRanks:{name:'自选涨跌幅榜',render:watchRankSection,defaults:{size:4,scope:'watch',limit:6,side:'both'}},
  yieldCurve:{name:'美国国债收益率',render:bondCard,defaults:{size:2,curve:true}},
  fx:{name:'参考汇率',render:forexCard,defaults:{size:2,pairs:Object.keys(hubPairs)}},
  calendar:{name:'财经日历',render:calendarCard,defaults:{size:2,limit:5,mode:'next'}},
  earnings:{name:'财报日历',render:earningsCard,defaults:{size:2,limit:5,market:'all'}},
  watch:{name:'我的自选',render:watchCard,defaults:{size:4,group:'all',limit:6,sort:0}},
  positions:{name:'本地持仓',render:portfolioCard,defaults:{size:2,allocation:true,details:true}}
};
const defaultHubOrder=['quotes','chart','fed','ranks','yieldCurve','fx','calendar','earnings'];
let hubLayout=null,hubDraft=null;
const hubCurrent=()=>hubDraft||hubLayout;
// Original single-card workspaces use the type name as their ID. Additional
// instances have distinct IDs, including after a sibling is removed.
const hubType=id=>id.split(':')[0];
const hubIds=kind=>(hubCurrent()?.order||[]).filter(id=>hubType(id)===kind);
const hubVisible=kind=>hubIds(kind).length>0;
const hubSizes=[2,3,4,6],hubWidths={2:'1/3',3:'1/2',4:'2/3',6:'整行'};
const hubStyles={area:'面积图',line:'折线图',candle:'K 线图'};
const hubUnmasked=new Set();
function setHubChoice(id,change){
  if(!hubCurrent()?.order.includes(id))return;
  Object.assign(hubConfig(id),change);
  if(!hubDraft){
    workspace.hubLayout=structuredClone(hubLayout);
    saveWorkspace();
  }
  renderMarketHub();
}
const hubConfig=id=>hubCurrent().settings[id];
const hubFields=a=>({source:a.source,symbol:a.symbol,name:typeof a.name==='string'?a.name:''});
function normalizeHubLayout(raw){
  const settings={};
  const order=Array.isArray(raw?.order)?[...new Set(raw.order.filter(id=>
    typeof id==='string'&&/^[a-zA-Z]+(?::[0-9]+)?$/.test(id)&&Object.prototype.hasOwnProperty.call(hubModules,hubType(id))))]:[...defaultHubOrder];
  for(const key of order){
    const id=hubType(key),def=hubModules[id];
    const cfg=structuredClone(def.defaults),saved=raw?.settings?.[key];
    for(const key of Object.keys(cfg)){
      const v=saved?.[key];
      if(typeof v===typeof cfg[key]&&typeof v!=='object')cfg[key]=v;
    }
    if(!hubSizes.includes(cfg.size))cfg.size=def.defaults.size;
    const limits={calendar:[3,5,8],earnings:[3,5,8],ranks:[3,6,10],watchRanks:[3,6,10],watch:[3,6,10,15]};
    if(limits[id]&&!limits[id].includes(cfg.limit))cfg.limit=def.defaults.limit;
    if(id==='watch'&&![0,1,-1].includes(cfg.sort))cfg.sort=0;
    if(id==='chart'&&![30,60,90].includes(cfg.days))cfg.days=90;
    if(id==='fed'&&![3,5,10].includes(cfg.years))cfg.years=5;
    if(id==='calendar'&&!['next','past'].includes(cfg.mode))cfg.mode='next';
    if(id==='earnings'&&!Object.keys(earningsMarkets).includes(cfg.market))cfg.market='all';
    // Older layouts saved scope 'watch' on ranks. Keep that slot as the market board.
    if(id==='ranks'&&!Object.keys(hubMarketGroups).includes(cfg.scope))cfg.scope='cn';
    if(id==='watchRanks'&&!Object.keys(hubWatchGroups).includes(cfg.scope))cfg.scope='watch';
    if(id==='chart'&&!Object.keys(hubStyles).includes(cfg.style))cfg.style='area';
    if(['ranks','watchRanks'].includes(id)&&!['both','up','down'].includes(cfg.side))cfg.side='both';
    if(id==='quotes'){
      if(!['tiles','spark','list'].includes(cfg.view))cfg.view='tiles';
      if(!Object.keys(hubCollections).includes(cfg.category))cfg.category='watch';
      if(Array.isArray(saved?.assets)){
        const unique=new Map();
        for(const a of saved.assets){
          if(typeof a?.source==='string'&&a.source&&typeof a.symbol==='string'&&a.symbol)
            unique.set(assetKey(a),hubFields(a));
          if(unique.size===6)break;
        }
        if(unique.size)cfg.assets=[...unique.values()];
      }
    }
    if(id==='fx'&&Array.isArray(saved?.pairs)){
      const pairs=Object.keys(hubPairs).filter(k=>saved.pairs.includes(k));
      if(pairs.length)cfg.pairs=pairs;
    }
    settings[key]=cfg;
  }
  return {order,settings};
}
function autoHubAssets(){
  // Honor pins from the earlier preview on first migration.
  const pins=!hubDraft&&!workspace.hubLayout&&Array.isArray(workspace.hubPins)?workspace.hubPins:[];
  const preferred=pins.map(k=>workspace.watch.find(a=>assetKey(a)===k)).filter(Boolean);
  return [...new Set([...preferred,...workspace.watch])].slice(0,6).map(hubFields);
}
function hubAssets(id){
  return hubConfig(id).assets??autoHubAssets();
}
window.hubExtraAssets=()=>{
  if(!hubOpen||hubDraft)return [];
  const unique=new Map();
  for(const id of hubIds('quotes')){
    if(quoteCategory(id)!=='watch')continue;
    for(const a of hubAssets(id))if(markets[a.source]&&!isFavorite(a))unique.set(assetKey(a),a);
  }
  return [...unique.values()];
};
function syncHubOptions(){
  hubUnmasked.clear();
}
function resetHubView(){
  hubAutoKey='';
  hubDraft=null;
  hubLayout=normalizeHubLayout(workspace.hubLayout);
  if(!workspace.hubLayout&&workspace.hubPins?.length&&workspace.watch.length&&hubLayout.settings.quotes)hubLayout.settings.quotes.assets=autoHubAssets();
  syncHubOptions();
}
function startHubEdit(){
  if(hubDraft)return;
  hubDraft=structuredClone(hubLayout);
  syncHubOptions();
  renderMarketHub();
}
function finishHubEdit(save){
  if(!hubDraft)return false;
  if(save){
    if(saveBlocked){notify('本机配置不可用，暂时无法保存布局');return false;}
    calendarViews.clear();earningsViews.clear();
    hubLayout=normalizeHubLayout(hubDraft);
    workspace.hubLayout=structuredClone(hubLayout);
    delete workspace.hubPins;
    saveWorkspace();
  }
  hubDraft=null;
  syncHubOptions();
  renderMarketHub();
  loadMarketHub();
  return true;
}
window.cancelHubEdit=()=>finishHubEdit(false);

const hubIconPaths={
  edit:'M13.5 5.5l5 5M4 20l4.6-1 11-11a2.6 2.6 0 0 0 0-3.7 2.6 2.6 0 0 0-3.7 0l-11 11L4 20z',
  prev:'M12 20V4m-7 7 7-7 7 7',
  next:'M12 4v16m-7-7 7 7 7-7',
  remove:'M5.5 5.5l13 13m0-13-13 13',
  copy:'M8 8h12v12H8zM4 16V4h12',
  plus:'M12 5v14M5 12h14',
  grip:'M9 5h.1M15 5h.1M9 12h.1M15 12h.1M9 19h.1M15 19h.1'
};
function hubIcon(name){
  const node=element('span',undefined,'hc-glyph');
  node.innerHTML='<svg viewBox="0 0 24 24" width="16" height="16" stroke="currentColor" fill="none" stroke-width="'+(name==='grip'?3.3:1.8)+'" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="'+hubIconPaths[name]+'"/></svg>';
  return node;
}
function hubTool(name,title,fn,disabled=false){
  const b=hubBtn('',fn,'hc-tool hc-'+name);
  b.append(hubIcon(name));b.title=title;b.setAttribute('aria-label',title);b.disabled=disabled;
  return b;
}
function moveHubItem(list,from,to){
  if(from<0||from===to||to<0||from>=list.length||to>=list.length)return;
  list.splice(to,0,...list.splice(from,1));
}
function hubMoveControls(list,i,name,update){
  const move=to=>{moveHubItem(list,i,to);update();};
  return [
    hubTool('prev','前移'+name,()=>move(i-1),i===0),
    hubTool('next','后移'+name,()=>move(i+1),i===list.length-1),
    hubTool('remove','移除'+name,()=>{list.splice(i,1);update();})
  ];
}
function addHubCard(kind,copyId){
  if(!hubDraft)return;
  const {order,settings}=hubDraft;
  let id=kind,n=1;
  while(order.includes(id))id=kind+':'+(++n);
  const cfg=structuredClone(copyId?settings[copyId]:hubModules[kind].defaults);
  if(!copyId&&kind==='chart'){
    const used=new Set(hubIds(kind).map(k=>hubConfig(k).symbol||defaultChartSymbol()));
    const pool=chartOptions();
    const next=pool.find(a=>!used.has(assetKey(a))&&hubDaily(a).length>1)||
      pool.find(a=>!used.has(assetKey(a))&&isFavorite(a));
    if(next)cfg.symbol=assetKey(next);
    cfg.size=3;
  }
  if(!copyId&&kind==='quotes'&&hubVisible(kind)){
    const used=new Set(hubIds(kind).map(quoteCategory));
    cfg.category=Object.keys(hubCollections).find(k=>k!=='watch'&&!used.has(k)&&hubCollection(k).length)||'watch';
  }
  settings[id]=cfg;
  order.splice(copyId?order.indexOf(copyId)+1:order.length,0,id);
  closePanel();renderMarketHub();
  const slot=$('market-hub').querySelector('[data-id="'+id+'"]');
  slot?.scrollIntoView?.({block:'nearest'});
  slot?.classList.add('hc-just-added');
}
function hubEditStrip(slot,id,index){
  const kind=hubType(id),name=hubModules[kind].name,strip=hubEl('hc-strip');
  const handle=hubEl('hc-grip');handle.append(hubIcon('grip'));handle.title='拖动排序';
  const edit=hubBtn('编辑',()=>hubSettings(id),'hub-link-btn hc-config');
  edit.prepend(hubIcon('edit'));edit.title='编辑'+name;
  edit.setAttribute('aria-label',edit.title);
  const width=dropdown(hubWidths,String(hubConfig(id).size),v=>resizeHubSlot(slot,Number(v)));
  width.className='hc-width';width.title='卡片宽度';width.setAttribute('aria-label',name+'宽度');
  const copy=hubTool('copy','复制'+name,()=>addHubCard(kind,id));
  strip.append(handle,edit,hubEl('hc-spacer'),width,copy,...hubMoveControls(hubDraft.order,index,name,renderMarketHub));
  return strip;
}
function resizeHubSlot(slot,size){
  if(!hubDraft||!hubSizes.includes(size))return;
  hubConfig(slot.dataset.id).size=size;
  slot.dataset.size=size;
  slot.querySelector('.hc-width').value=String(size);
  const grip=slot.querySelector('.hc-resize');
  grip.setAttribute('aria-valuenow',hubSizes.indexOf(size)+1);
  grip.setAttribute('aria-valuetext',hubWidths[size]);
  slot.querySelector('.hc-size-label').textContent=hubWidths[size];
}
function bindHubResize(slot,id){
  const grip=hubEl('hc-resize'),badge=hubEl('hc-size-label');
  grip.tabIndex=0;grip.setAttribute('role','slider');
  grip.title='左右拖动调整卡片宽度';
  grip.setAttribute('aria-label',hubModules[hubType(id)].name+'宽度');
  grip.setAttribute('aria-valuemin','1');grip.setAttribute('aria-valuemax','4');
  grip.innerHTML='<svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M2 13L13 2M8 13L13 8"/></svg>';
  // At the right edge of the window a card can grow from its left corner.
  const left=hubEl('hc-resize hc-from-left');
  left.setAttribute('aria-hidden','true');left.title=grip.title;
  left.innerHTML=grip.innerHTML;
  slot.append(grip,left,badge);resizeHubSlot(slot,hubConfig(id).size);
  let drag;
  function begin(e,handle,direction){
    if(e.button!==0||drag)return;
    e.preventDefault();e.stopPropagation();
    const grid=slot.parentElement;
    drag={id:e.pointerId,x:e.clientX,handle,direction,initial:Number(slot.dataset.size),
      unit:(grid.getBoundingClientRect().width+(parseFloat(getComputedStyle(grid).columnGap)||14))/6};
    handle.setPointerCapture(e.pointerId);
    slot.classList.add('hc-resizing');
  }
  function move(e){
    if(!drag||drag.id!==e.pointerId||!drag.unit)return;
    const target=drag.initial+drag.direction*(e.clientX-drag.x)/drag.unit;
    const current=Number(slot.dataset.size);
    const distance=x=>Math.abs(x-target);
    const next=hubSizes.reduce((best,n)=>distance(n)<distance(best)?n:best,current);
    if(distance(next)+.06<distance(current))resizeHubSlot(slot,next);
  }
  function stop(e,cancel){
    if(!drag||drag.id!==e.pointerId)return;
    if(cancel)resizeHubSlot(slot,drag.initial);
    const {handle}=drag;
    drag=null;slot.classList.remove('hc-resizing');
    if(handle.hasPointerCapture(e.pointerId))handle.releasePointerCapture(e.pointerId);
  }
  for(const handle of [grip,left]){
    handle.onpointerdown=e=>begin(e,handle,handle===grip?1:-1);
    handle.onpointermove=move;
    handle.onpointerup=e=>stop(e,false);
    handle.onpointercancel=handle.onlostpointercapture=e=>stop(e,true);
  }
  grip.onkeydown=e=>{
    const i=hubSizes.indexOf(Number(slot.dataset.size));
    const index={ArrowRight:i+1,ArrowLeft:i-1,Home:0,End:3}[e.key];
    if(index==null)return;
    e.preventDefault();e.stopPropagation();
    resizeHubSlot(slot,hubSizes[Math.max(0,Math.min(3,index))]);
  };
}
function bindHubDrag(slot,id){
  const strip=slot.querySelector('.hc-strip');
  strip.draggable=true;
  strip.ondragstart=e=>{
    if(!e.dataTransfer||e.target?.closest?.('button,select'))return;
    e.dataTransfer.setData('text/plain',id);e.dataTransfer.effectAllowed='move';
    slot.classList.add('hc-moving');
  };
  const clear=()=>document.querySelectorAll('.hc-moving,.hc-target').forEach(
    n=>n.classList.remove('hc-moving','hc-target'));
  strip.ondragend=clear;
  slot.ondragover=e=>{
    if(!document.querySelector('.hc-moving')||slot.classList.contains('hc-moving'))return;
    e.preventDefault();e.dataTransfer.dropEffect='move';slot.classList.add('hc-target');
  };
  slot.ondragleave=e=>{if(!slot.contains(e.relatedTarget))slot.classList.remove('hc-target');};
  slot.ondrop=e=>{
    const moving=document.querySelector('.hc-moving');
    if(!moving||!hubDraft)return;
    e.preventDefault();clear();
    const order=hubDraft.order;
    moveHubItem(order,order.indexOf(moving.dataset.id),order.indexOf(id));
    renderMarketHub();
  };
}
// Small schematic previews. No prices, balances or recommendations.
const hubLibrary=[
  ['chart','行情','面积、折线或 K 线，独立选标的'],
  ['quotes','行情','多标的报价、迷你走势与列表'],
  ['ranks','行情','沪深 A 股、美股和币安现货涨跌幅'],
  ['watchRanks','个人','仅在我的自选中按涨跌幅排序'],
  ['watch','个人','按自选分组查看最新价与涨跌'],
  ['positions','个人','市值、浮动盈亏和资产分布'],
  ['fed','宏观','目标区间、上次调整与利率历史'],
  ['yieldCurve','宏观','不同期限的收益率与前日对比'],
  ['fx','宏观','选择要查看的参考货币对'],
  ['calendar','宏观','即将发布的美国经济数据与历史结果'],
  ['earnings','个股','美股与 A 股即将发布的财报，自选优先']
];
function hubThumbnail(kind){
  const thumb=hubEl('hc-thumb');
  const rect=(x,y,w,h,c='currentColor',r=2)=>'<rect x="'+x+'" y="'+y+'" width="'+w+'" height="'+h+'" fill="'+c+'" rx="'+r+'"/>';
  const path=(d,c='var(--accent)')=>'<path d="'+d+'" fill="none" stroke="'+c+'" stroke-width="2.3" stroke-linejoin="round" stroke-linecap="round"/>';
  const up='var(--up)',down='var(--down)',blue='var(--accent)';
  let s='';
  if(['chart','yieldCurve','fed'].includes(kind)){
    for(const y of [12,32,52])s+=rect(6,y,188,1,'var(--border)');
    if(kind==='chart'){
      const line='M6 45L19 38 30 40 46 26 55 30 64 23 79 32 90 30 104 44 118 39 133 22 145 28 163 11 175 18 194 8';
      s+='<path d="'+line+'V55H6Z" fill="var(--tint)"/>'+path(line);
    }else if(kind==='fed')s+=path('M6 50H25V41H46V34H63V23H81V12H116V21H133V29H151V37H169V30H194');
    else{
      const ys=[15,23,29,33,35,30,17,10];
      s+=path('M'+ys.map((y,i)=>(10+i*26)+' '+y).join('L'));
      ys.forEach((y,i)=>{s+=rect(7+i*26,y-3,6,6,blue,3);});
    }
  }else if(kind==='positions'){
    s='<circle cx="48" cy="31" r="22" fill="none" stroke="var(--accent)" stroke-width="10"/><circle cx="48" cy="31" r="22" fill="none" stroke="var(--up)" stroke-dasharray="48 145" stroke-width="10"/>';
    for(const i of [0,1])s+=rect(98,18+i*21,7,7,i?up:blue,3)+rect(115,19+i*21,i?39:61,5);
  }else if(kind==='quotes'){
    [6,72,138].forEach((x,i)=>{s+=rect(x,9,34,5)+rect(x,22,48,9,'var(--ink-secondary)')+rect(x,41,29,10,i===1?down:up,4);});
  }else if(kind==='ranks'||kind==='watchRanks'){
    for(let i=0;i<3;i++)for(const j of [0,1]){
      const x=5+j*102,y=10+17*i;
      s+=rect(x,y,35-3*i,6)+rect(x+49,y,39-i*10,6,j?down:up);
    }
  }else{
    for(const i of [0,1,2]){
      const y=9+18*i;
      if(kind==='calendar'||kind==='earnings')s+=rect(8,y,29,9,blue)+rect(53,y+2,120-i*20,5);
      else{
        s+=rect(8,y,42-i*4,6)+rect(148,y,42,6,'var(--ink-secondary)');
        if(kind==='watch')s+=path('M74 '+(y+4)+'l11 -4 8 5 9 -7 11 5 13 -6',i===1?down:up);
        else s+=rect(69,y,49,6,blue);
      }
    }
  }
  thumb.innerHTML='<svg aria-hidden="true" viewBox="0 0 200 62">'+s+'</svg>';
  return thumb;
}
function openHubGallery(){
  if(!hubDraft)return;
  const body=openPanel('添加卡片',true);
  const bar=hubEl('hc-library-head'),tabs=hubEl('hub-pill-group'),grid=hubEl('hc-library');
  bar.append(tabs,hubEl('mh-note','同一种卡片可以添加多次，分别设置'));
  body.append(bar,grid);
  const show=group=>{
    tabs.replaceChildren();grid.replaceChildren();
    for(const name of ['全部','行情','个人','宏观'])tabs.append(hubChip(name,name===group,()=>show(name)));
    for(const [kind,category,desc] of hubLibrary){
      if(group!=='全部'&&category!==group)continue;
      const b=hubBtn('',()=>addHubCard(kind),'hc-choice'),head=hubEl('hc-choice-head');
      b.dataset.add=kind;b.setAttribute('aria-label','添加'+hubModules[kind].name);
      head.append(element('b',hubModules[kind].name));
      const n=hubIds(kind).length;
      if(n)head.append(element('small','已有 '+n+' 张'));
      head.append(hubEl('hc-spacer'),hubIcon('plus'));
      b.append(hubThumbnail(kind),head,element('small',desc));grid.append(b);
    }
  };
  show('全部');
}
function hubSettings(key,config=structuredClone(hubConfig(key))){
  const id=hubType(key);
  if(!hubDraft)return;
  const body=openPanel(id==='quotes'?'编辑行情速览':'编辑'+hubModules[id].name);
  const select=(key,label,options)=>{
    const control=dropdown(options,String(config[key]),v=>{
      config[key]=typeof config[key]==='number'?Number(v):v;
    });
    control.dataset.setting=key;row(body,label,control);
  };
  const toggle=(key,label)=>row(body,label,checkbox(config[key],v=>{config[key]=v;}));
  const count=(key,label,items,suffix)=>select(key,label,Object.fromEntries(items.map(n=>[n,n+' '+suffix])));
  const hint=hubEl('hc-error');hint.setAttribute('role','status');
  select('size','卡片宽度',{2:'窄 · 1/3',3:'中 · 1/2',4:'宽 · 2/3',6:'整行'});
  switch(id){
    case 'quotes':{
      select('category','默认行情',Object.fromEntries(Object.entries(hubCollections).filter(([k])=>k==='watch'||hubCollection(k).length)));
      select('view','展示方式',{tiles:'数字行情',spark:'迷你走势',list:'紧凑列表'});
      renderHubSymbols(body,config,key);break;
    }
    case 'chart':{
      const choices={'':'自动选择可用日线'};
      for(const a of chartOptions())choices[assetKey(a)]=(a.name||a.symbol)+' · '+hubProvider(a);
      if(!Object.prototype.hasOwnProperty.call(choices,config.symbol))config.symbol='';
      select('symbol','标的',choices);
      select('style','图表类型',hubStyles);
      count('days','显示范围',[30,60,90],'根日线');break;
    }
    case 'ranks':case 'watchRanks':
      select('scope','默认范围',id==='ranks'?hubMarketGroups:hubWatchGroups);
      select('side','显示榜单',{both:'涨幅榜和跌幅榜',up:'仅涨幅榜',down:'仅跌幅榜'});count('limit','每榜最多',[3,6,10],'个');break;
    case 'fed':count('years','利率走势',[3,5,10],'年');break;
    case 'yieldCurve':toggle('curve','显示收益率曲线与前日对比');break;
    case 'fx':
      sectionTitle(body,'显示的货币对');
      for(const [key,text] of Object.entries(hubPairs)){
        row(body,text,checkbox(config.pairs.includes(key),on=>{
          config.pairs=on?[...config.pairs,key]:config.pairs.filter(k=>k!==key);
          hint.textContent='';
        }));
      }
      break;
    case 'calendar':
      select('mode','默认显示',{next:'即将发布',past:'历史数据'});
      count('limit','显示条数',[3,5,8],'条');break;
    case 'earnings':
      select('market','默认市场',earningsMarkets);
      count('limit','显示条数',[3,5,8],'条');break;
    case 'watch':{
      const groups={all:'全部自选',...watchGroupChoices(),loose:'未分组'};
      if(!Object.prototype.hasOwnProperty.call(groups,config.group))config.group='all';
      select('group','默认分组',groups);
      select('sort','排列方式',{0:'自选顺序',1:'涨幅优先','-1':'跌幅优先'});
      count('limit','最多显示',[3,6,10,15],'个');break;
    }
    case 'positions':
      toggle('allocation','显示资产分布');toggle('details','显示持仓明细');
      body.append(hubEl('mh-note','每次进入总览时隐藏金额。此卡片只读取本地持仓。'));break;
  }
  body.append(hint);
  actions(body,hubBtn('取消',closePanel),hubBtn('应用',()=>{
    if(!hubDraft)return;
    if(id==='fx'&&!config.pairs.length){hint.textContent='请至少选择一个货币对';return;}
    if(id==='quotes'&&config.assets?.length===0){hint.textContent='请选择标的，或切换为跟随自选';return;}
    hubDraft.settings[key]=config;
    syncHubOptions();closePanel();renderMarketHub();
  },'primary'));
}
function renderHubSymbols(body,config,cardId){
  const list=hubEl('hc-symbols'),tip=hubEl('mh-note','最多 6 个。这里的调整只用于行情速览，保留原自选列表。');
  body.append(list,tip);
  const reset=()=>{config.assets=null;config.category='watch';body.querySelector('[data-setting=category]').value='watch';redraw();};
  function change(index){
    openSymbolSearch(null,null,item=>{
      const assets=config.assets??autoHubAssets(),key=assetKey(item);
      const old=assets.findIndex(a=>assetKey(a)===key);
      if(old!==-1&&old!==index){
        if(index<assets.length)[assets[index],assets[old]]=[assets[old],assets[index]];
        else {hubSettings(cardId,config);$('panel-body').querySelector('.hc-error').textContent='该标的已在行情速览中';return;}
      }else assets[index]=hubFields(item);
      config.assets=assets;config.category='watch';
      hubSettings(cardId,config);
    });
    $('panel-body').prepend(hubBtn('‹ 返回行情速览',()=>hubSettings(cardId,config),'hub-link-btn'));
  }
  function redraw(){
    list.replaceChildren();
    const error=body.querySelector('.hc-error');if(error)error.textContent='';
    const assets=config.assets??autoHubAssets();
    const header=hubEl('hub-card-head');
    header.append(element('b','我的行情 · '+assets.length+'/6'),
      config.assets?hubBtn('恢复跟随自选',reset,'hub-link-btn'):hubEl('mh-note','跟随自选前 6 个'));
    list.append(header);
    const save=()=>{
      config.assets=assets;config.category='watch';
      body.querySelector('[data-setting=category]').value='watch';
      redraw();
    };
    assets.forEach((a,i)=>{
      const line=hubEl('hc-symbol'),name=hubName(a);
      const item=hubBtn('',()=>change(i),'hc-symbol-name');
      item.append(element('b',name),element('small',hubProvider(a)+(name===a.symbol?'':' · '+a.symbol)));
      line.append(element('span',String(i+1),'mh-note'),item,hubBtn('替换',()=>change(i),'hub-link-btn'),...hubMoveControls(assets,i,name,save));
      list.append(line);
    });
    if(assets.length<6)list.append(hubBtn('＋ 选择标的',()=>change(assets.length),'hub-btn hc-choose'));
  }
  redraw();
}

function renderMarketHub(){
  const root=$('market-hub');
  if(!root||!hubOpen)return;
  const inner=hubEl('hub-inner'),head=hubEl('hub-header'),left=hubEl('hub-head-left');
  const editing=!!hubDraft;
  inner.classList.toggle('hc-editing',editing);
  left.append(element('h1',editing?'编辑总览':'市场总览','hub-title'));
  const failed=hubSources.filter(k=>hubVisible(k)&&hubFailed.has(k));
  if(!editing&&(hubBusy||failed.length))left.append(hubEl('hub-updated',hubBusy?'正在更新…':
    failed.length+' 项未更新 · 数据日期见各卡片'));
  head.append(left);
  const top=hubEl('hc-top');
  if(editing){
    const actions=hubEl('hub-head-actions');
    actions.append(hubBtn('恢复默认',()=>{hubDraft=normalizeHubLayout();syncHubOptions();renderMarketHub();},'hub-link-btn'),
      hubBtn('取消',()=>finishHubEdit(false)),hubBtn('完成',()=>finishHubEdit(true),'hub-btn primary'));
    const add=hubBtn('添加卡片',openHubGallery,'hub-btn hc-add');
    add.prepend(hubIcon('plus'));
    left.append(add,hubEl('mh-note hc-help','拖动顶栏排序，拖动底部两角调整宽度'));
    head.append(actions);top.append(head,hubEl('mh-note hc-compact-note','窗口较窄，卡片按半行或整行预览。放大窗口后恢复所选宽度。'));
  }else{
    head.append(hubTool('edit','编辑总览',startHubEdit));top.append(head);
  }
  const grid=hubEl('hc-grid');
  const order=hubCurrent().order;
  order.forEach((id,i)=>{
    const slot=hubEl('hc-slot'),config=hubConfig(id);
    const kind=hubType(id);
    slot.dataset.card=kind;slot.dataset.id=id;slot.dataset.size=config.size;
    const card=hubModules[kind].render(config,id);
    if(editing){
      slot.append(hubEditStrip(slot,id,i));
      card.inert=true;card.setAttribute('aria-hidden','true');
      bindHubDrag(slot,id);bindHubResize(slot,id);
    }
    slot.append(card);grid.append(slot);
  });
  if(!order.length){
    const blank=hubEl('hub-card mh-placeholder');
    blank.append(hubEl('mh-note','总览中还没有卡片'));
    blank.append(hubBtn('添加卡片',()=>{if(!hubDraft)startHubEdit();openHubGallery();},'hub-btn hc-add'));
    grid.append(blank);
  }
  inner.append(top,grid);
  const focused=root.contains(document.activeElement)?Array.from(root.querySelectorAll('button,select')).indexOf(document.activeElement):-1;
  const oldScroll=root.scrollTop;
  // Quote updates replace the grid. Keep each scrollable calendar at its own row.
  for(const list of root.querySelectorAll('.mh-calendar')){
    const id=list.closest('.hc-slot').dataset.id;
    const next=grid.querySelector('[data-id="'+id+'"] .mh-calendar');
    if(next&&list.dataset.mode===next.dataset.mode)next.dataset.scroll=String(list.scrollTop);
  }
  hubPlotObserver.disconnect();
  root.replaceChildren(inner);
  for(const list of grid.querySelectorAll('.mh-calendar[data-scroll]'))list.scrollTop=Number(list.dataset.scroll);
  for(const plot of grid.querySelectorAll('.mh-plot'))observeHubPlot(plot);
  if(focused>=0)root.querySelectorAll('button,select')[focused]?.focus({preventScroll:true});
  root.scrollTop=oldScroll;
}
window.renderMarketHub=renderMarketHub;
