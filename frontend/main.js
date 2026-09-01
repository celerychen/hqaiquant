// 避免 localhost→IPv6(::1) 回退偶发 30s 超时：用 localhost/::1 打开时同源重定向到 127.0.0.1（直连 IPv4，无后端重启、无 CORS）
(function(){
  var h = location.hostname;
  if (h === 'localhost' || h === '::1' || h === '[::1]') {
    var port = location.port || (location.protocol === 'https:' ? '443' : '80');
    var target = 'http://127.0.0.1:' + port + location.pathname + location.search;
    if (location.href !== target) { location.replace(target); }
  }
})();
const API='';
const APP_VERSION="2026-07-10-autochan";
// SuperTrend 渲染版本戳：ST虚线(阶梯)+ 空头段(绿)↔实体上沿 绿色半透明填充(堆叠面积单边)。改 SuperTrend 渲染后务必手动顶此戳。
// 否则浏览器沿用旧 ?v 缓存、永远拿到旧 main.js（no-cache 只能挡"未来"缓存，清不掉"已存在"的旧缓存）。
const BUILD="st20260901a";
console.log('[build]', BUILD, 'SuperTrend=ST虚线 + 空头段绿填充(实体上沿↔ST)');
window.__BUILD__=BUILD;
try{ document.title = document.title + ' [' + BUILD + ']'; }catch(e){}
(function(){try{var t=document.createElement('div');t.id='buildTag';t.textContent='build:'+BUILD;
  t.style.cssText='position:fixed;left:4px;bottom:2px;z-index:9999;font:11px monospace;color:#f85149;opacity:.85;pointer-events:none;background:rgba(13,17,23,.6);padding:1px 4px;border-radius:3px;';
  document.body.appendChild(t);}catch(e){}})();
let currentCode='',currentKlineData=[],currentLimit=750,currentAdjust='qfq';
let currentPeriod='day';  // day / week / min5 / min15 / min30 / min60
let currentSource='csv';  // csv 离线CSV源 / tdx 通达信vipdoc实时源
// 前端内存缓存：key=code|period|adjust|limit|start|end -> API 完整响应。命中则不发网络请求，秒开。
const klineCache = new Map();
// 指标计算结果前端内存缓存：相同(指标+参数+标的+周期+复权+窗口)的请求直接命中，跳过网络与后端重算。
// 内存缓存，刷新/关闭页面即清空（天然对应「刷通达信→硬刷浏览器」的心智，不会像 .bin 那样陈旧残留）。
const indicatorCache = new Map();

function indicatorCacheKey(name, params, start, end){
  return [
    name,
    currentCode,
    currentPeriod,
    currentAdjust,
    currentLimit,
    currentSource,
    start || '',
    end || '',
    JSON.stringify(params || {})
  ].join('|');
}

// 带缓存的指标请求：命中则直接返回缓存的 API 响应，否则 fetchJSON(/api/indicator) 并写入缓存。
// 覆盖 addIndicator 内全部 4 条路径（ZIGZAG/CHAN/SUPERTREND/通用），缓存逻辑只此一处。
async function fetchIndicatorCached(name, params, start, end){
  const key = indicatorCacheKey(name, params, start, end);
  const hit = indicatorCache.get(key);
  if(hit){
    console.log('[indicatorCache] HIT', name, JSON.stringify(params));
    return hit;                       // 命中：直接返回，跳过后端重算
  }
  const json = await fetchJSON(API+'/api/indicator', {
    method:'POST',
    headers:{'Content-Type':'application/json'},
    body:JSON.stringify({
      code:currentCode, indicator:name, params,
      start_date:start||null, end_date:end||null,
      limit:currentLimit, period:currentPeriod, adjust:currentAdjust, source:currentSource
    })
  });
  if(indicatorCache.size > 500) indicatorCache.clear();  // 简单容量保护，避免长会话跨多票无限增长
  indicatorCache.set(key, json);
  return json;
}

let addedIndicators=[];
let currentSignals=[];
let currentStrategy='boma';
let chartKline=null,chartVolume=null,chartEquity=null;
let chartSlope=null,chartMacd=null,chartMacdAtr=null,chartRsi=null,chartKdj=null,chartVol=null,chartRsrs=null,chartYzVolatility=null,chartChop=null,chartDmx=null,chartMaInverse=null;
let zigzagData=null;  // ZigZag 指标数据缓存
let chanData=null;    // 缠论指标数据缓存
let supertrendData=null; // SuperTrend 指标数据缓存
let chanZsMode='peak'; // 中枢画法：peak=震荡带[DD,GG] / strict=正统[ZD,ZG]
var sharedZoom = { start: 0, end: 100 };
// 周期切换时携带的「源周期可见日期窗口」，供新周期加载后按相同时间范围显示（而非铺满全部历史）
let pendingZoomDateWindow = null;
var chartsInitialized = false;
// 防止 window 级监听（resize/keydown）在每次 loadKline 重新 initCharts 时重复叠加
var globalListenersBound = false;
// 侧栏折叠：各面板独立记忆折叠状态；allCharts 提到模块级，供折叠后统一 resize
var panelCollapsed = { data:false, factor:false, model:false, strategy:false, market:false };
var currentTab = 'data';
var allCharts = [];

// 指标窗口配置（模块化管理）- 移除 MACD_ATR（已合并到 MACD）
const INDICATOR_WINDOWS = {
  'MA_SLOPE':  { id: 'chart-slope',   title: '均线斜率 (SLOPE)',  yAxis: { scale: false, min: null, max: null, formatter: v => v!=null ? v.toFixed(1)+'°' : '' } },
  'MACD':      { id: 'chart-macd',    title: 'MACD',               yAxis: { scale: true } },
  'RSI':       { id: 'chart-rsi',     title: 'RSI',                yAxis: { scale: false, min: 0, max: 100 } },
  'KDJ':       { id: 'chart-kdj',     title: 'KDJ',                yAxis: { scale: false } },
  'VOL':       { id: 'chart-vol',      title: 'VOL',                yAxis: { scale: true, formatter: v => v>=1e8?(v/1e8).toFixed(1)+'亿':v>=1e4?(v/1e4).toFixed(0)+'万':v } },
  'RSRS':      { id: 'chart-rsrs',     title: 'RSRS 阻力支撑强度',  yAxis: { scale: true } },
  'YZ_VOLATILITY': { id: 'chart-yz-volatility', title: 'Yang-Zhang 波动率', yAxis: { scale: true, formatter: v => v!=null ? (v*100).toFixed(2)+'%' : '' } },
  'CHOP':      { id: 'chart-chop',     title: 'CHOP 震荡指标',      yAxis: { scale: false, min: 0, max: 100 } },
  'DMX':       { id: 'chart-dmx',      title: 'DMX 双极性方向指标', yAxis: { scale: true } },
  'MA_INVERSE':{ id: 'chart-ma-inverse', title: '均值回归 (MA Inverse)', yAxis: { scale: false, min: 0, max: 1 } },
  'EQUITY':    { id: 'chart-equity',   title: '策略净值曲线',       yAxis: { scale: true, formatter: v => v!=null ? '¥'+(v/1e4).toFixed(2)+'万' : '' } }
};

// 叠加到K线的指标
const OVERLAY_INDICATORS = ['MA', 'EMA', 'BOLL', 'IIR', 'ONE_EURO', 'JMA', 'DONCHIAN'];

// 叠加到成交量的指标
const VOL_OVERLAY_INDICATORS = ['VOL'];

const COLORS = ['#58a6ff','#f0883e','#bc8cff','#56d364','#e3b341'];

function makeDataZoom() {
  return [
    { type: 'slider', xAxisIndex: 0, start: sharedZoom.start, end: sharedZoom.end, height: 14, bottom: 2, borderColor: '#30363d', backgroundColor: '#161b22', fillerColor: 'rgba(88,166,255,.15)', handleStyle: { color: '#58a6ff', borderColor: '#58a6ff' }, moveHandleStyle: { color: '#58a6ff' }, textStyle: { color: '#8b949e', fontSize: 10 } },
    { type: 'inside', xAxisIndex: 0 }
  ];
}

function showLoading(t){document.getElementById('loadingText').textContent=t;document.getElementById('loadingMask').classList.add('visible');}
function hideLoading(){document.getElementById('loadingMask').classList.remove('visible');}
function toast(msg,type='success'){const el=document.getElementById('toast');el.textContent=msg;el.className='toast show '+type;setTimeout(()=>el.classList.remove('show'),3000);}
async function fetchJSON(url, opts = {}) {
  // 添加超时处理（30秒）
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 120000);
  
  try {
    const r = await fetch(url, { ...opts, signal: controller.signal });
    clearTimeout(timeout);
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || '请求失败');
    return j;
  } catch (e) {
    clearTimeout(timeout);
    if (e.name === 'AbortError') {
      throw new Error('请求超时（30秒），请重试');
    }
    throw e;
  }
}

/* 股票搜索 */
let _searchTimer=null;
let _searchResults=[];
let _searchIdx=-1;

function onStockSearchInput(val){
  const dd=document.getElementById('searchDropdown');
  if(!val.trim()){dd.style.display='none';return;}
  clearTimeout(_searchTimer);
  _searchTimer=setTimeout(()=>doStockSearch(val.trim()),200);
}

async function doStockSearch(kw){
  const dd=document.getElementById('searchDropdown');
  try{
    const j=await fetch('/api/stocks/search?q='+encodeURIComponent(kw)+'&source='+currentSource);
    const d=await j.json();
    _searchResults=d.results||[];
    _searchIdx=-1;
    if(_searchResults.length===0){
      dd.innerHTML='<div style="padding:10px 12px;color:var(--text-muted);font-size:12px;">无匹配结果</div>';
      dd.style.display='block';
      return;
    }
    dd.innerHTML=_searchResults.map((r,i)=>{
      const localTag=r.local?' <span class="local-tag">本地</span>':'';
      return '<div class="search-item" data-idx="'+i+'" onclick="selectStock('+i+')"><span><span class="code">'+r.code+'</span><span class="name">'+r.name+'</span></span>'+localTag+'</div>';
    }).join('');
    dd.style.display='block';
  }catch(e){dd.style.display='none';}
}

function onStockSearchKeydown(e){
  const dd=document.getElementById('searchDropdown');
  if(dd.style.display!=='block')return;
  if(e.key==='ArrowDown'){
    e.preventDefault();_searchIdx=Math.min(_searchIdx+1,_searchResults.length-1);updateSearchHighlight();
  }else if(e.key==='ArrowUp'){
    e.preventDefault();_searchIdx=Math.max(_searchIdx-1,0);updateSearchHighlight();
  }else if(e.key==='Enter'&&_searchIdx>=0){
    e.preventDefault();selectStock(_searchIdx);
  }else if(e.key==='Escape'){
    dd.style.display='none';
  }
}

function updateSearchHighlight(){
  document.querySelectorAll('.search-item').forEach((el,i)=>{
    el.classList.toggle('active',i===_searchIdx);
  });
}

function selectStock(idx){
  const r=_searchResults[idx];
  if(!r)return;
  document.getElementById('stockSearchInput').value=r.name+' ('+r.code+')';
  document.getElementById('stockCodeInput').value=r.code;
  document.getElementById('searchDropdown').style.display='none';
  loadKline();
}

/* 侧栏折叠模块：折叠后 .chart-area 吃掉面板让出的宽度，需显式 resize 让 canvas 位图跟上容器 */
function resizeAllCharts(){
  allCharts.forEach(function(c){
    if(!c || c.isDisposed()) return;
    var el = c.getDom();
    // 隐藏容器(display:none)resize 会把 canvas 压成 0×0，切回来即空白，必须跳过
    if(!el || el.offsetWidth === 0) return;
    c.resize();
  });
}

// 按 panelCollapsed[currentTab] 应用折叠态；无过渡动画，宽度即时生效故只需 resize 一次
function applyPanelCollapse(){
  var collapsed = !!panelCollapsed[currentTab];
  ['data','factor','strategy','model','market'].forEach(function(t){
    var p = document.getElementById('panel-'+t);
    if(p) p.classList.toggle('collapsed', t === currentTab && collapsed);
  });
  var tg = document.getElementById('panelToggle');
  if(tg){
    tg.classList.toggle('collapsed', collapsed);
    tg.textContent = collapsed ? '▶' : '◀';
    tg.title = collapsed ? '展开面板' : '折叠面板';
  }
  resizeAllCharts();
}

// 折叠/展开当前可见面板（各面板折叠状态独立记忆）
function togglePanel(){
  panelCollapsed[currentTab] = !panelCollapsed[currentTab];
  applyPanelCollapse();
}

/* 导航切换 */
function switchNav(tab){
  currentTab = tab;
  document.querySelectorAll('.nav-btn').forEach(b=>b.classList.remove('active'));
  document.getElementById('nav-'+tab).classList.add('active');
  ['data','factor','strategy','model','market'].forEach(t=>{const p=document.getElementById('panel-'+t); if(p)p.classList.remove('visible');});
  const cp=document.getElementById('panel-'+tab); if(cp)cp.classList.add('visible');
  // 进入「当日大盘分析」时默认隐藏右侧 K 线区，点表格行后再显示
  const cc=document.getElementById('charts-container'); if(cc) cc.style.display = (tab==='market') ? 'none' : '';
  applyPanelCollapse(); // 切 tab 后按该面板自己的折叠状态还原
}

/* RPS 大盘分析 */
function loadRps(){
  const days = Array.from(document.querySelectorAll('#rps-days input:checked')).map(c=>parseInt(c.value,10));
  const scopeEl = document.querySelector('input[name="rps-scope"]:checked');
  const scope = scopeEl ? scopeEl.value : 'all_stock';
  if(!days.length){ toast('请至少选择一个 RPS 天数','error'); return; }
  const topPct = parseInt(document.getElementById('rps-toppct').value,10) || 20;
  const st = document.getElementById('rps-status'); if(st) st.textContent='计算中...';
  showLoading('计算 RPS...');
  fetchJSON(API+'/api/rps', {method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({days, scope, top_pct:topPct})})
    .then(json=>{
      _rpsLastRows = json.rows||[]; _rpsLastDays = json.days||days; _rpsLastScope = scope;
      renderRpsTable(_rpsLastRows, _rpsLastDays, scope);
      renderBreadth(json);
      if(st) st.textContent = '已完成 · 基准日 '+(json.as_of_date||'')+' · 共 '+((json.rows||[]).length)+' 条';
      toast('RPS 分析完成','success');
    })
    .catch(e=>{ if(st) st.textContent=''; toast(e.message,'error'); })
    .finally(()=>hideLoading());
}

function renderRpsTable(rows, days, scope){
  const tbl = document.getElementById('rps-table');
  if(!tbl) return;
  if(!rows || !rows.length){ tbl.innerHTML='<div style="padding:12px;color:var(--muted);font-size:12px;">无数据</div>'; return; }
  const hasGroup = rows.some(r=>r.group);
  let html = '<table class="rps-table"><thead><tr><th>#</th><th>代码</th><th>名称</th>';
  if(hasGroup) html += '<th>分组</th>';
  days.forEach(d=> html += '<th class="sortable" onclick="sortRpsBy('+d+')">'+d+'日</th>');
  html += '</tr></thead><tbody>';
  rows.forEach((r,i)=>{
    const nm = (r.name||'').replace(/'/g,"\\'");
    const grp = (r.group||'').replace(/'/g,"\\'");
    html += '<tr onclick="selectRpsRow(\''+r.code+'\',\''+scope+'\',\''+nm+'\')">';
    html += '<td>'+(i+1)+'</td><td>'+r.code+'</td><td>'+(r.name||'')+'</td>';
    if(hasGroup) html += '<td>'+(r.group||'')+'</td>';
    days.forEach(d=>{
      const v = r['rps_'+d];
      let cls='', txt='—';
      if(v!=null){ txt = v.toFixed(1); cls = v>=90?'rps-hi':(v>=70?'rps-mid':''); }
      else { cls='rps-na'; }
      html += '<td class="'+cls+'">'+txt+'</td>';
    });
    html += '</tr>';
  });
  html += '</tbody></table>';
  tbl.innerHTML = html;
}

/* 点表头按某天 RPS 重排（默认按最长周期） */
let _rpsLastRows=null, _rpsLastDays=null, _rpsLastScope=null;
function sortRpsBy(d){
  if(!_rpsLastRows) return;
  const rows = _rpsLastRows.slice().sort((a,b)=> (b['rps_'+d]!=null?b['rps_'+d]:-1) - (a['rps_'+d]!=null?a['rps_'+d]:-1));
  renderRpsTable(rows, _rpsLastDays, _rpsLastScope);
}

function renderBreadth(json){
  const card = document.getElementById('breadth-card');
  if(!card) return;
  const b = json.breadth;
  if(!b || !json.days || !json.days.length){ card.style.display='none'; return; }
  const N = json.days.reduce((a,c)=>Math.max(a,c), 0);   // 默认按所选最长周期
  const bd = b[N];
  if(!bd || !bd.total){ card.style.display='none'; return; }
  const isSector = json.scope && json.scope.indexOf('_index') >= 0;
  const pcts = bd.bracket_pct || [];
  const labels = bd.bracket_labels || [];
  const maxPct = Math.max.apply(null, pcts.concat([1]));
  let bars = '';
  for(let i=0;i<labels.length;i++){
    const h = Math.max(1.5, pcts[i] / maxPct * 100);
    bars += '<div class="breadth-bin">'
          + '<div class="bb-pct">'+(pcts[i]!=null?pcts[i]:'')+'%</div>'
          + '<div class="bb-bar" style="height:'+h.toFixed(1)+'%;background:'+breadthColor(i,labels.length)+'"></div>'
          + '</div>';
  }
  let labs = '';
  for(let i=0;i<labels.length;i++){ labs += '<span>'+labels[i]+'</span>'; }
  const sign = v => (v>0?'+':'') + v;
  const title = (isSector ? '板块宽度' : '市场宽度') + ' · ' + N + '日';
  card.innerHTML =
    '<div class="breadth-head"><span class="breadth-title">'+title+'</span>'
    + '<span class="breadth-date">基准日 '+(json.as_of_date||'')+'</span></div>'
    + '<div class="breadth-stats">'
    +   bstat(bd.total, '纳入统计')
    +   bstat(bd.up_pct+'%', '上涨占比('+bd.up_count+')')
    +   bstat(sign(bd.avg_ret)+'%', '平均'+N+'日收益')
    +   bstat(sign(bd.median_ret)+'%', '中位'+N+'日收益')
    + '</div>'
    + '<div class="breadth-bars">'+bars+'</div>'
    + '<div class="breadth-labels">'+labs+'</div>'
    + '<div class="breadth-foot">收益分布（左跌→右涨，绿→红）。右侧红柱越高、上涨占比越接近 100%，'+(isSector?'板块':'市场')+'越呈普涨宽度行情。</div>';
  card.style.display='';
}
function bstat(v, l){
  return '<div class="breadth-stat"><span class="bs-v">'+v+'</span><span class="bs-l">'+l+'</span></div>';
}
function breadthColor(i, n){
  const hue = 130 - (130 * i / Math.max(1, n-1)); // 130=绿(弱) → 0=红(强)
  return 'hsl('+hue.toFixed(0)+',65%,48%)';
}

function selectRpsRow(code, scope, name){
  const cc = document.getElementById('charts-container'); if(cc) cc.style.display='';
  if(scope==='all_stock' || scope==='stock_industry' || scope==='stock_concept'){
    const inp = document.getElementById('stockCodeInput');
    if(inp) inp.value = code;
    currentCode = code;
    loadKline();
  } else {
    selectRpsSector(scope, name);
  }
}

async function selectRpsSector(scope, name){
  showLoading('加载板块K线...');
  try{
    const innerScope = (scope==='industry_index')?'industry':(scope==='concept_index')?'concept':scope;
    const url = API+'/api/sector-kline?scope='+encodeURIComponent(innerScope)+'&name='+encodeURIComponent(name)+'&adjust=hfq&period=day&limit=500';
    const json = await fetchJSON(url);
    renderExternalKline(json, name);
    toast(name+' 板块K线加载成功','success');
  }catch(e){ toast(e.message,'error'); }finally{ hideLoading(); }
}

function renderExternalKline(json, name){
  if(!json || !json.data || !json.data.length){ toast('该板块无K线数据','error'); return; }
  currentKlineData = json.data;
  currentSignals = [];
  currentStockName = name || (json.name||'');
  const tb = document.getElementById('chartToolbar'); if(tb) tb.style.display='flex';
  const ag = document.getElementById('adjustGroup'); if(ag) ag.style.display = json.is_index ? 'none' : 'flex';
  sharedZoom = applyDateWindowToZoom(null);
  Object.values(INDICATOR_WINDOWS).forEach(function(w){ if(w.id!=='chart-equity'){ var el=document.getElementById(w.id); if(el) el.style.display='none'; } });
  [chartKline,chartVolume,chartEquity,chartSlope,chartMacd,chartMacdAtr,chartRsi,chartKdj,chartVol,chartRsrs,chartYzVolatility,chartChop,chartDmx,chartMaInverse].forEach(function(c){ if(c&&!c.isDisposed()) c.dispose(); });
  chartsInitialized=false;
  initCharts();
  renderKline(currentKlineData, currentStockName||name||'');
  renderVolume(currentKlineData);
  if(currentKlineData.length){
    const si=document.getElementById('startDateInput'), ei=document.getElementById('endDateInput');
    const fmt=s=>(s||'').split(' ')[0];
    if(si) si.value=fmt(currentKlineData[0].date);
    if(ei) ei.value=fmt(currentKlineData[currentKlineData.length-1].date);
  }
}

/* 图表初始化 */
function initCharts(){
  if (chartsInitialized) return; // 防止重复初始化
  chartsInitialized = true;

  chartKline=echarts.init(document.getElementById('chart-kline'),'dark');
  chartVolume=echarts.init(document.getElementById('chart-volume'),'dark');
  chartEquity=echarts.init(document.getElementById('chart-equity'),'dark');

  // 初始化指标窗口图表
  chartSlope=echarts.init(document.getElementById('chart-slope'),'dark');
  chartMacd=echarts.init(document.getElementById('chart-macd'),'dark');
  chartMacdAtr=echarts.init(document.getElementById('chart-macd-atr'),'dark');
  chartRsi=echarts.init(document.getElementById('chart-rsi'),'dark');
  chartKdj=echarts.init(document.getElementById('chart-kdj'),'dark');
  chartVol=echarts.init(document.getElementById('chart-vol'),'dark');
  chartRsrs=echarts.init(document.getElementById('chart-rsrs'),'dark');
  chartYzVolatility=echarts.init(document.getElementById('chart-yz-volatility'),'dark');
  chartChop=echarts.init(document.getElementById('chart-chop'),'dark');
  chartDmx=echarts.init(document.getElementById('chart-dmx'),'dark');
  chartMaInverse=echarts.init(document.getElementById('chart-ma-inverse'),'dark');

  // 所有图表实例列表（赋值给模块级变量，供折叠/窗口变化时统一 resize）
  allCharts = [chartKline, chartVolume, chartSlope, chartMacd, chartMacdAtr, chartRsi, chartKdj, chartVol, chartRsrs, chartYzVolatility, chartChop, chartDmx, chartMaInverse, chartEquity];

  // 统一的缩放同步函数（防止 datazoom 事件递归）
  var _isSyncing = false;
  function syncZoom(sourceChart) {
    if (_isSyncing) return;
    _isSyncing = true;
    try {
    var opt = sourceChart.getOption();
    var dz = opt.dataZoom;
    if (!dz || !dz[0]) return;
    sharedZoom.start = dz[0].start;
    sharedZoom.end = dz[0].end;

    // 构建统一的 dataZoom 配置（start/end 都包含）
    var klineDz = makeDataZoom();
    var subDz = [
      { type: 'slider', xAxisIndex: 0, start: sharedZoom.start, end: sharedZoom.end, show: false },
      { type: 'inside', xAxisIndex: 0 }
    ];

    allCharts.forEach(function(c) {
      if (c && !c.isDisposed() && c !== sourceChart) {
        if (c === chartKline) {
          // K线图保持slider可见
          c.setOption({dataZoom: klineDz}, false);
        } else {
          // 副图：slider隐藏但保留配置
          c.setOption({dataZoom: subDz}, false);
        }
      }
    });
    } finally {
      _isSyncing = false;
      // 缩放后按可见窗口重算主图 y 轴（K 线随缩放保持饱满）
      recomputeKlineYAxis();
    }
  }

  // 为所有图表添加缩放事件监听
  allCharts.forEach(function(c) {
    if (c) {
      c.on('datazoom', function() {
        syncZoom(c);
      });
    }
  });

  if (!globalListenersBound) {
  window.addEventListener('resize', ()=>{
    allCharts.forEach(c=>{if(c&&!c.isDisposed())c.resize();});
  });

  // 键盘缩放和平移：↑ 放大 ↓ 缩小 ← 左移 → 右移
  window.addEventListener('keydown', function(e) {
    if (e.target.tagName === 'INPUT' || e.target.tagName === 'SELECT' || e.target.tagName === 'TEXTAREA') return;
    if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown' && e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    e.preventDefault();
    var range = sharedZoom.end - sharedZoom.start;
    var MIN_SPAN = 0.01;   // 可见范围最小跨度(百分比)：5分钟图约对应1~几根K线，日线由ECharts兜底到1根
    var newStart, newEnd;
    if (e.key === 'ArrowUp') {
      // 放大：以当前中心收缩可见范围（去掉原 5% 硬下限，允许一直放到接近单根K线）
      var newRange = Math.max(range * 0.85, MIN_SPAN);
      var center = (sharedZoom.start + sharedZoom.end) / 2;
      newStart = Math.max(0, center - newRange / 2);
      newEnd   = Math.min(100, center + newRange / 2);
    } else if (e.key === 'ArrowDown') {
      // 缩小：以当前中心扩大可见范围
      var newRange = Math.min(range / 0.85, 100);
      var center = (sharedZoom.start + sharedZoom.end) / 2;
      newStart = Math.max(0, center - newRange / 2);
      newEnd   = Math.min(100, center + newRange / 2);
    } else if (e.key === 'ArrowLeft') {
      // 左移：显示更早的数据
      var shift = range * 0.05;
      newStart = Math.max(0, sharedZoom.start - shift);
      newEnd = newStart + range;
      if (newEnd > 100) { newEnd = 100; newStart = 100 - range; }
    } else {
      // 右移：显示更新的数据
      var shift = range * 0.05;
      newEnd = Math.min(100, sharedZoom.end + shift);
      newStart = newEnd - range;
      if (newStart < 0) { newStart = 0; newEnd = range; }
    }
    if (chartKline && !chartKline.isDisposed()) {
      chartKline.dispatchAction({ type: 'dataZoom', start: newStart, end: newEnd });
    }
  });
    globalListenersBound = true;
  }

  // 恢复用户自定义的图表高度并启用拖拽调整
  restoreChartHeights();
  setupChartResizers();
}

/* ========== 图表高度拖拽调整 ========== */
const CHART_MIN_H = 80;    // 每张图最小高度
const CHART_MAX_H = 900;   // 每张图最大高度（封顶）
const CHART_DEFAULT_H = {  // 各图默认高度（与 main.css 保持一致）
  'chart-kline':400, 'chart-volume':200,
  'chart-slope':180, 'chart-macd':180, 'chart-macd-atr':180,
  'chart-rsi':180, 'chart-kdj':180, 'chart-vol':180,
  'chart-rsrs':180, 'chart-yz-volatility':180, 'chart-chop':180, 'chart-dmx':180, 'chart-ma-inverse':180, 'chart-equity':280
};
const CHART_H_STORAGE_KEY = 'hqaiquant_chart_heights';

// 容器 id -> 对应 ECharts 实例
function chartInstanceById(id){
  switch(id){
    case 'chart-kline': return chartKline;
    case 'chart-volume': return chartVolume;
    case 'chart-slope': return chartSlope;
    case 'chart-macd': return chartMacd;
    case 'chart-macd-atr': return chartMacdAtr;
    case 'chart-rsi': return chartRsi;
    case 'chart-kdj': return chartKdj;
    case 'chart-vol': return chartVol;
    case 'chart-rsrs': return chartRsrs;
    case 'chart-yz-volatility': return chartYzVolatility;
    case 'chart-chop': return chartChop;
    case 'chart-dmx': return chartDmx;
    case 'chart-ma-inverse': return chartMaInverse;
    case 'chart-equity': return chartEquity;
    default: return null;
  }
}

function loadChartHeights(){
  try{ return JSON.parse(localStorage.getItem(CHART_H_STORAGE_KEY)) || {}; }
  catch(e){ return {}; }
}
function saveChartHeight(id, h){
  const m = loadChartHeights();
  m[id] = h;
  try{ localStorage.setItem(CHART_H_STORAGE_KEY, JSON.stringify(m)); }catch(e){}
}

// 初始化时从 localStorage 恢复各图自定义高度（无记录则保持 CSS 默认）
function restoreChartHeights(){
  const m = loadChartHeights();
  Object.keys(CHART_DEFAULT_H).forEach(id=>{
    const el = document.getElementById(id);
    if(!el) return;
    let h = m[id];
    if(typeof h!=='number' || isNaN(h)) return;
    h = Math.max(CHART_MIN_H, Math.min(CHART_MAX_H, h));
    el.style.height = h + 'px';
  });
}

// 给每个图表容器追加/重建底部拖拽条，实现鼠标上下拖动改高度
// 每次都重建并追加到容器末尾，确保拖拽条永远位于 ECharts 画布之上，不会被遮挡拦截
function setupChartResizers(){
  Object.keys(CHART_DEFAULT_H).forEach(id=>{
    const el = document.getElementById(id);
    if(!el) return;
    // 先移除旧的（换股票 rebuild 后画布会被重新插入，旧拖拽条可能落在画布下方）
    const old = el.querySelector(':scope > .chart-resizer');
    if(old) old.remove();

    const rz = document.createElement('div');
    rz.className = 'chart-resizer';
    rz.title = '拖动调整图表高度';
    el.appendChild(rz); // 末尾追加 → 绘制顺序/层级最后，永远在画布之上

    let startY = 0, startH = 0;
    const onMove = (ev)=>{
      const dy = ev.clientY - startY;
      const h = Math.max(CHART_MIN_H, Math.min(CHART_MAX_H, startH + dy));
      el.style.height = h + 'px';
      const inst = chartInstanceById(id);
      if(inst && !inst.isDisposed()) inst.resize();
    };
    const onUp = ()=>{
      document.removeEventListener('mousemove', onMove);
      document.removeEventListener('mouseup', onUp);
      rz.classList.remove('dragging');
      document.body.style.userSelect = '';
      saveChartHeight(id, Math.round(el.getBoundingClientRect().height));
    };
    // 监听挂在拖拽条本身：mousedown 落在拖拽条上（其 z-index 最高）而非画布，
    // 并 stopPropagation + preventDefault，阻止 ECharts 的 inside-zoom 抢走拖拽事件
    rz.addEventListener('mousedown',(ev)=>{
      if(ev.button!==0) return;
      ev.preventDefault();
      ev.stopPropagation();
      startY = ev.clientY;
      startH = el.getBoundingClientRect().height;
      rz.classList.add('dragging');
      document.body.style.userSelect = 'none';
      document.addEventListener('mousemove', onMove);
      document.addEventListener('mouseup', onUp);
    });
  });
}

// 指标窗口图表实例映射（移除了 MACD_ATR，已合并到 MACD）
const INDICATOR_CHARTS = {
  'MA_SLOPE': () => chartSlope,
  'MACD': () => chartMacd,
  'RSI': () => chartRsi,
  'KDJ': () => chartKdj,
  'VOL': () => chartVol,
  'RSRS': () => chartRsrs,
  'YZ_VOLATILITY': () => chartYzVolatility,
  'CHOP': () => chartChop,
  'DMX': () => chartDmx,
  'MA_INVERSE': () => chartMaInverse,
  'EQUITY': () => chartEquity

  

};

// 获取指标的Y轴配置
function getYAxisConfig(indName) {
  const cfg = INDICATOR_WINDOWS[indName];
  if (!cfg || !cfg.yAxis) return {};
  const yCfg = cfg.yAxis;
  const result = { scale: yCfg.scale || false };
  if (yCfg.min !== null) result.min = yCfg.min;
  if (yCfg.max !== null) result.max = yCfg.max;
  return result;
}

// 获取Y轴刻度格式化函数
function getYAxisFormatter(indName) {
  const cfg = INDICATOR_WINDOWS[indName];
  return cfg && cfg.yAxis ? cfg.yAxis.formatter : null;
}

// 构建指标系列数据
function buildIndicatorSeries(indicators, indName) {
  const dates = currentKlineData.map(d => d.date);
  const series = [];
  let ci = 0;

  for (const ind of indicators) {
    const m = {};
    for (const row of ind.data) m[row.date] = row;
    const keys = Object.keys(ind.data[0] || {}).filter(k => k !== 'date' && k !== 'close' && k !== 'MA_LINE' && k !== 'SMOOTH_LINE');

    // ── MA_INVERSE：分位曲线的 5 日平滑线（后端固定列 SMOOTH_LINE，橙色虚线，画在同一副图）──
    if (indName === 'MA_INVERSE' && ind.data && ind.data[0] && ('SMOOTH_LINE' in ind.data[0])) {
      const smName = `平滑(${((ind.params && ind.params.smooth) || 'JMA').toUpperCase()}5)`;
      const svals = dates.map(d => m[d] ? m[d]['SMOOTH_LINE'] ?? null : null);
      series.push({
        name: smName,
        type: 'line',
        data: svals,
        smooth: false,
        symbol: 'none',
        lineStyle: { width: 1.5, color: '#f0883e', type: 'dashed' },
        itemStyle: { color: '#f0883e' },
        z: 10
      });
    }

    for (const key of keys) {
      const vals = dates.map(d => m[d] ? m[d][key] ?? null : null);
      const color = COLORS[ci % COLORS.length];

      // MACD类指标需要特殊处理（DIF/DEA为线，MACD柱为 bar）
      if (indName === 'MACD') {
        if (key === 'DIF' || key === 'DEA') {
          series.push({
            name: key,
            type: 'line',
            data: vals,
            smooth: false,
            symbol: 'none',
            lineStyle: { width: 1.5, color: color },
            itemStyle: { color: color }
          });
        } else if (key === 'MACD' || key === 'ATR') {
          series.push({
            name: key,
            type: 'bar',
            data: vals.map(v => ({ value: v, itemStyle: { color: v >= 0 ? '#f85149' : '#3fb950' } })),
            barWidth: '60%'
          });
        } else {
          series.push({
            name: key,
            type: 'line',
            data: vals,
            smooth: false,
            symbol: 'none',
            lineStyle: { width: 1.5, color: color },
            itemStyle: { color: color }
          });
        }
      } else {
        series.push({
          name: key,
          type: 'line',
          data: vals,
          smooth: false,
          symbol: 'none',
          lineStyle: { width: 1.5, color: color },
          itemStyle: { color: color }
        });
      }
      ci++;
    }
  }
  return series;
}

// 渲染指标窗口（模块化统一函数）
function renderIndicatorWindow(indName) {
  // 特殊处理 EQUITY（净值曲线）
  if (indName === 'EQUITY') {
    renderEquityWindow();
    return;
  }

  const cfg = INDICATOR_WINDOWS[indName];
  if (!cfg) return;

  const chartFn = INDICATOR_CHARTS[indName];
  if (!chartFn) return;
  const chart = chartFn();

  const el = document.getElementById(cfg.id);
  const indicators = addedIndicators.filter(i => i.name === indName);

  if (indicators.length === 0) {
    el.style.display = 'none';
    if (chart && !chart.isDisposed()) chart.setOption({ series: [] }, true);
    return;
  }

  el.style.display = 'block';
  chart.resize();

  const dates = currentKlineData.map(d => d.date);
  const series = buildIndicatorSeries(indicators, indName);

  // CHOP 震荡指标：叠加两条水平参考线（趋势/震荡分界 38.2、震荡/强震荡分界 61.8）
  if (indName === 'CHOP') {
    const chopMarkLine = {
      silent: true,
      symbol: 'none',
      lineStyle: { type: 'dashed', color: '#6e7681', width: 1 },
      label: { show: true, position: 'end', color: '#8b949e', fontSize: 10, formatter: p => p.name },
      data: [
        { yAxis: 38.2, name: '38.2 趋势/震荡' },
        { yAxis: 61.8, name: '61.8 震荡/强震荡' }
      ]
    };
    series.forEach(s => { s.markLine = chopMarkLine; });
  }

  // DMX 双极性方向指标：仅叠加 0 轴
  if (indName === 'DMX') {
    const dmxMarkLine = {
      silent: true,
      symbol: 'none',
      lineStyle: { type: 'dashed', color: '#6e7681', width: 1 },
      label: { show: true, position: 'end', color: '#8b949e', fontSize: 10, formatter: p => p.name },
      data: [
        { yAxis: 0, name: '0 轴' }
      ]
    };
    series.forEach(s => { s.markLine = dmxMarkLine; });
  }

  // 均值回归 (MA Inverse)：叠加 95% 超买 / 5% 超卖 两条水平虚线（区间 [0,1]）
  if (indName === 'MA_INVERSE') {
    const maInvMarkLine = {
      silent: true,
      symbol: 'none',
      lineStyle: { type: 'dashed', color: '#6e7681', width: 1 },
      label: { show: true, position: 'end', color: '#8b949e', fontSize: 10, formatter: p => p.name },
      data: [
        { yAxis: 0.95, name: '95% 偏离上轨' },
        { yAxis: 0.05, name: '5% 偏离下轨' }
      ]
    };
    series.forEach(s => { s.markLine = maInvMarkLine; });
  }

  const yAxisConfig = getYAxisConfig(indName);
  const formatterFn = getYAxisFormatter(indName);

  chart.setOption({
    backgroundColor: '#0d1117',
    animation: false,
    title: { text: cfg.title, textStyle: { color: '#8b949e', fontSize: 12 }, left: 12, top: 4 },
    tooltip: { trigger: 'axis', backgroundColor: '#161b22', borderColor: '#30363d', textStyle: { color: '#e6edf3', fontSize: 11 } },
    legend: { top: 2, right: 70, textStyle: { color: '#8b949e', fontSize: 11 }, data: series.map(s => s.name) },
    grid: { left: '60px', right: '60px', top: '28px', bottom: '36px' },
    xAxis: { type: 'category', data: dates, axisLine: { lineStyle: { color: '#30363d' } }, axisLabel: { color: '#8b949e', fontSize: 10, show: false }, splitLine: { show: false } },
    yAxis: {
      type: 'value',
      position: 'right',
      ...yAxisConfig,
      axisLabel: {
        color: '#8b949e',
        fontSize: 10,
        formatter: formatterFn ? formatterFn : undefined
      },
      splitLine: { lineStyle: { color: '#21262d' } }
    },
    dataZoom: [{ type: 'slider', xAxisIndex: 0, start: sharedZoom.start, end: sharedZoom.end, show: false }, { type: 'inside', xAxisIndex: 0 }],
    series: series
  }, true);
}

// 渲染净值曲线窗口
function renderEquityWindow() {
  if (!window.currentEquityData || !window.currentEquityData.length) return;
  if (!chartEquity) return;

  const cfg = INDICATOR_WINDOWS['EQUITY'];
  const el = document.getElementById(cfg.id);
  el.style.display = 'block';
  chartEquity.resize();

  const equity = window.currentEquityData;
  const buyHoldEquity = window.currentBuyHoldEquity || [];

  // 构建日期到净值的映射
  const equityMap = {};
  equity.forEach(d => { equityMap[d.date] = d.equity; });

  const buyHoldMap = {};
  buyHoldEquity.forEach(d => { buyHoldMap[d.date] = d.equity; });

  // 使用 currentKlineData 的日期作为 X 轴（确保同步）
  const dates = currentKlineData.map(d => d.date);

  // 构建净值序列（无数据的地方为 null）
  const equityVals = dates.map(d => equityMap[d] !== undefined ? equityMap[d] : null);
  const buyHoldVals = dates.map(d => buyHoldMap[d] !== undefined ? buyHoldMap[d] : null);

  const series = [{
    name: '策略净值',
    type: 'line',
    data: equityVals,
    smooth: false,
    symbol: 'none',
    lineStyle: { width: 2, color: '#58a6ff' },
    connectNulls: true,  // 连接非 null 的数据点
    areaStyle: {
      color: {
        type: 'linear',
        x: 0, y: 0, x2: 0, y2: 1,
        colorStops: [
          { offset: 0, color: 'rgba(88,166,255,.25)' },
          { offset: 1, color: 'rgba(88,166,255,0)' }
        ]
      }
    }
  }];

  if (buyHoldEquity && buyHoldEquity.length) {
    series.push({
      name: '买入持有',
      type: 'line',
      data: buyHoldVals,
      smooth: false,
      symbol: 'none',
      lineStyle: { width: 1, color: '#8b949e', type: 'dashed' },
      connectNulls: true
    });
  }

  chartEquity.setOption({
    backgroundColor: '#0d1117',
    animation: false,
    title: { text: cfg.title, textStyle: { color: '#8b949e', fontSize: 12 }, left: 12, top: 4 },
    tooltip: { trigger: 'axis', backgroundColor: '#161b22', borderColor: '#30363d', textStyle: { color: '#e6edf3', fontSize: 11 } },
    legend: { top: 2, right: 70, textStyle: { color: '#8b949e', fontSize: 11 }, data: series.map(s => s.name) },
    grid: { left: '70px', right: '60px', top: '28px', bottom: '36px' },
    xAxis: { type: 'category', data: dates, axisLine: { lineStyle: { color: '#30363d' } }, axisLabel: { color: '#8b949e', fontSize: 10, show: false }, splitLine: { show: false } },
    yAxis: {
      type: 'value',
      position: 'right',
      scale: true,
      axisLabel: {
        color: '#8b949e',
        fontSize: 10,
        formatter: cfg.yAxis.formatter ? cfg.yAxis.formatter : undefined
      },
      splitLine: { lineStyle: { color: '#21262d' } }
    },
    dataZoom: [{ type: 'slider', xAxisIndex: 0, start: sharedZoom.start, end: sharedZoom.end, show: false }, { type: 'inside', xAxisIndex: 0 }],
    series: series
  }, true);
}


// 渲染所有指标窗口
function renderAllIndicatorWindows() {
  for (const indName of Object.keys(INDICATOR_WINDOWS)) {
    renderIndicatorWindow(indName);
  }
}

// 周期/复权切换时：按当前 currentPeriod / currentAdjust 重新请求并绘制所有已添加指标
// （addIndicator 内部已按新周期/复权取数、更新 addedIndicators 并重绘叠加层与独立窗口）
async function refreshAllIndicators(){
  const names=[...new Set(addedIndicators.map(i=>i.name))];
  for(const n of names){
    try{ await addIndicator(n); }catch(e){ console.error('[refreshInd]',n,e); }
  }
}

/* 加载K线 */
// 全局保存最近一次成功加载 K 线时返回的中文名
let currentStockName='';

async function loadKline(limit, keepIndicators=false){
  const code=document.getElementById('stockCodeInput').value.trim();
  const start=document.getElementById('startDateInput').value.trim();
  const end=document.getElementById('endDateInput').value.trim();
  if(!code)return toast('请输入股票代码','error');
  currentCode=code;if(limit)currentLimit=limit;
  // 换股票时重置所有指标状态；周期/复权切换(keepIndicators)则保留已添加指标，随后按新周期重算
  if(!keepIndicators){
    addedIndicators=[];
    zigzagData=null;  // 重置 ZigZag 数据
    chanData=null;    // 重置缠论数据
    supertrendData=null; // 重置 SuperTrend 数据
    updateAddedList();
  }
  // 换股票时清空上一支票的回测绩效，避免老票绩效面板/净值曲线残留
  window.currentEquityData=[];
  window.currentBuyHoldEquity=[];
  const _equityEl=document.getElementById('chart-equity');
  if(_equityEl)_equityEl.style.display='none';
  const _metricsDisplay=document.getElementById('metricsDisplay');
  if(_metricsDisplay)_metricsDisplay.style.display='none';
  const _metricsGrid=document.getElementById('metricsGrid');
  if(_metricsGrid)_metricsGrid.innerHTML='';
  showLoading('加载K线数据...');
  try{
    const _key=[code,currentPeriod,currentAdjust,currentLimit,start,end].join('|');
    let json;
    if(klineCache.has(_key)){
      json=klineCache.get(_key);                 // 前端缓存命中：跳过网络请求
    }else{
      let url=API+'/api/kline/'+encodeURIComponent(code)+'?limit='+currentLimit+'&adjust='+currentAdjust+'&source='+currentSource+'&period='+currentPeriod;
      if(start)url+='&start_date='+start;
      if(end)url+='&end_date='+end;
      json=await fetchJSON(url);
      klineCache.set(_key,json);
    }
    currentKlineData=json.data;currentSignals=[];
    currentStockName=json.name||'';
    document.getElementById('chartToolbar').style.display='flex';
    // 指数（无复权概念）：隐藏整组复权按钮；股票：恢复并显示并同步当前复权
    const adjustGroup=document.getElementById('adjustGroup');
    if(json.is_index){
      adjustGroup.style.display='none';
    }else{
      adjustGroup.style.display='flex';
      syncAdjustButtons();
    }
    // 周期切换：若带了「源周期可见日期窗口」，初始显示范围对齐到该窗口（只显示与日线窗口一致的那段）；
    // 否则保持原行为（铺满全部数据）。这样由日线切到分钟线时不会一上来铺满全部历史。
    sharedZoom = applyDateWindowToZoom(pendingZoomDateWindow);
    pendingZoomDateWindow = null;
    // 隐藏所有副图窗口
    // 隐藏所有副图窗口：从 INDICATOR_WINDOWS 唯一数据源遍历，新增窗口自动覆盖（避免硬编码列表漏清旧票指标）
    Object.values(INDICATOR_WINDOWS).forEach(function(w){ if(w.id!=='chart-equity'){ var el=document.getElementById(w.id); if(el)el.style.display='none'; } });
    // 历史遗留窗口 id（不在 INDICATOR_WINDOWS 中，保留隐藏以防残留）
    ['chart-macd-atr'].forEach(function(id){var el=document.getElementById(id);if(el)el.style.display='none';});
    // 销毁所有图表并重新初始化，避免事件监听器堆积导致缩放卡死
    [chartKline,chartVolume,chartEquity,chartSlope,chartMacd,chartMacdAtr,chartRsi,chartKdj,chartVol,chartRsrs,chartYzVolatility,chartChop,chartDmx,chartMaInverse].forEach(function(c){if(c&&!c.isDisposed())c.dispose();});
    chartsInitialized=false;
    initCharts();
    renderKline(currentKlineData,currentStockName||code);
    renderVolume(currentKlineData);
    // 周期/复权切换(keepIndicators)：保留已添加指标，并按新周期/复权数据源重算+重绘
    if(keepIndicators && addedIndicators.length){
      await refreshAllIndicators();
    }
    // 用实际返回的K线日期范围回填输入框，使显示的起止日期始终与当前周期数据一致。
    // 关键修复：原逻辑「仅当输入框为空才填」，导致切换周期后开始日期仍停在旧周期的值
    // （例如日线 2023-01-01 切到分钟线，后端已 clamp 到 2024-09-09，但输入框不更新）。
    if(currentKlineData.length){
      const startInput=document.getElementById('startDateInput');
      const endInput=document.getElementById('endDateInput');
      const fmtDate=s=>(s||'').split(' ')[0];   // 分钟线带时间(YYYY-MM-DD HH:MM)，日期框只取日期部分
      startInput.value=fmtDate(currentKlineData[0].date);
      endInput.value=fmtDate(currentKlineData[currentKlineData.length-1].date);
    }
    toast((json.name||code)+' K线加载成功 ('+currentKlineData.length+'条)','success');
  }catch(e){toast(e.message,'error');}finally{hideLoading();}
}

function setAdjust(btn,adjust){
  document.querySelectorAll('#adjustGroup .period-btn').forEach(b=>b.classList.remove('active'));
  btn.classList.add('active');
  currentAdjust=adjust;
  loadKline(undefined, true);  // 保留已添加指标，并按新复权重算重绘
}
function setPeriod(btn,period){
  // 周线/分钟线仅通达信源可用
  const _needsTdx = (period==='week' || /^min\d+$/.test(period));
  if(currentSource!=='tdx' && _needsTdx){
    toast(period==='week' ? '周线仅支持通达信数据源' : '分钟线仅支持通达信数据源','error');
    return;
  }
  document.querySelectorAll('#periodGroup .period-btn').forEach(b=>b.classList.remove('active'));
  btn.classList.add('active');
  // 周期切换：记住当前可见日期窗口，新周期加载后按相同时间范围显示（而非铺满全部历史）
  pendingZoomDateWindow = captureVisibleDateWindow();
  // 切到分钟线/周线时加载全量数据（否则只取 currentLimit 条，无法覆盖日线窗口）
  if(/^min\d+$/.test(period) || period==='week') currentLimit = 0;
  currentPeriod=period;
  loadKline(undefined, true);  // 保留已添加指标，并按新周期重算重绘
}
// 取当前 K 线可见窗口对应的日期范围（date-only），用于周期切换后保持相同时间显示范围
function captureVisibleDateWindow(){
  const n = currentKlineData.length;
  if(!n) return null;
  const denom = n>1 ? n-1 : 1;
  const i0 = Math.floor((sharedZoom.start||0)/100 * denom);
  const i1 = Math.ceil((sharedZoom.end||100)/100 * denom);
  const a = Math.max(0, Math.min(n-1, i0));
  const b = Math.max(0, Math.min(n-1, i1));
  const dayOnly = s => (s||'').split(' ')[0];
  return { start: dayOnly(currentKlineData[a].date), end: dayOnly(currentKlineData[b].date) };
}
// 把「源周期可见日期窗口」映射到新周期数据的 dataZoom 百分比；无窗口或与数据无交集则铺满全部
function applyDateWindowToZoom(win){
  const N = currentKlineData.length;
  if(!win || N===0) return { start:0, end:100 };
  const dayOnly = s => (s||'').split(' ')[0];
  const ws = win.start, we = win.end;
  let j0 = -1, j1 = -1;
  for(let i=0;i<N;i++){
    const dd = dayOnly(currentKlineData[i].date);
    if(dd >= ws && j0 < 0) j0 = i;   // 首个日期 >= 窗口起
    if(dd <= we) j1 = i;             // 最后一个日期 <= 窗口止
  }
  if(j0 < 0) j0 = 0;
  if(j1 < 0) j1 = N-1;
  if(j1 < j0) return { start:0, end:100 };
  if(N===1) return { start:0, end:100 };
  return {
    start: Math.max(0, (j0/(N-1))*100),
    end: Math.min(100, (j1/(N-1))*100)
  };
}
function syncAdjustButtons(){
  document.querySelectorAll('#adjustGroup .period-btn').forEach(b=>{
    b.classList.toggle('active', b.dataset.adjust===currentAdjust);
  });
}
function syncPeriodButtons(){
  document.querySelectorAll('#periodGroup .period-btn').forEach(b=>{
    b.classList.toggle('active', b.dataset.period===currentPeriod);
  });
}

/* 数据源切换：离线CSV / 通达信vipdoc */
function switchDataSource(src){
  currentSource=src;
  const csvBtn=document.getElementById('ds-csv-btn');
  const tdxBtn=document.getElementById('ds-tdx-btn');
  const cfg=document.getElementById('tdx-config-block');
  const title=document.getElementById('data-load-title');
  if(csvBtn)csvBtn.classList.toggle('active',src==='csv');
  if(tdxBtn)tdxBtn.classList.toggle('active',src==='tdx');
  if(cfg)cfg.style.display=(src==='tdx')?'block':'none';
  if(title)title.textContent=(src==='tdx')?'通达信数据加载':'离线数据加载';
  // 切换源时清空当前K线，避免误读
  currentKlineData=[];
  // 离开通达信源时，分钟线不可用，回到日线
  if(src!=='tdx'){ currentPeriod='day'; syncPeriodButtons(); }
  // 通达信标签：确保目录配置已拉取
  if(src==='tdx'){ fillTdxRootIfEmpty(); }
}

async function fillTdxRootIfEmpty(){
  const inp=document.getElementById('tdxRootInput');
  if(!inp)return;
  if(inp.value.trim())return;
  try{
    const j=await fetchJSON(API+'/api/tdx/config');
    if(j&&j.vipdoc_root)inp.value=j.vipdoc_root;
  }catch(e){/* 忽略：使用默认值 */}
}

async function applyTdxRoot(){
  const inp=document.getElementById('tdxRootInput');
  const status=document.getElementById('tdxConfigStatus');
  if(!inp)return;
  const root=inp.value.trim();
  if(!root){toast('请填写 vipdoc 根目录','error');return;}
  showLoading('正在应用并扫描 vipdoc...');
  try{
    const j=await fetchJSON(API+'/api/tdx/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({root})});
    if(j&&j.ok){
      if(status)status.innerHTML='<span style="color:var(--green)">✓ 已配置</span> 目录：'+j.vipdoc_root+'<br>可用股票：'+(j.stocks||0)+' 只（市场：'+(j.markets||[]).join(',')+'）';
      toast('通达信数据源配置成功（'+j.stocks+' 只）','success');
    }else{
      if(status)status.innerHTML='<span style="color:var(--red)">✗ 配置失败</span>';
      toast('配置失败','error');
    }
  }catch(e){
    if(status)status.innerHTML='<span style="color:var(--red)">✗ '+e.message+'</span>';
    toast('配置失败: '+e.message,'error');
  }finally{hideLoading();}
}

async function testTdxRoot(){
  const inp=document.getElementById('tdxRootInput');
  const status=document.getElementById('tdxConfigStatus');
  if(!inp)return;
  const root=inp.value.trim();
  if(!root){toast('请填写 vipdoc 根目录','error');return;}
  showLoading('正在测试连接...');
  try{
    const j=await fetchJSON(API+'/api/tdx/stocks?root='+encodeURIComponent(root));
    if(status)status.innerHTML='<span style="color:var(--green)">✓ 连接成功</span> 可用股票：'+(j.count||0)+' 只<br>示例：'+((j.sample||[]).slice(0,8).join(', ')||'无');
    toast('连接成功：'+j.count+' 只股票','success');
  }catch(e){
    if(status)status.innerHTML='<span style="color:var(--red)">✗ '+e.message+'</span>';
    toast('连接失败: '+e.message,'error');
  }finally{hideLoading();}
}

// 批量预拉取复权因子（聚合单文件，彻底离线）
async function startBatchCache(){
  const status=document.getElementById('batchCacheStatus');
  if(!status)return;
  status.innerHTML='⏳ 正在启动批量缓存...';
  try{
    const j=await fetchJSON(API+'/api/tdx/cache-factors',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({})});
    if(j&&j.ok){
      status.innerHTML='⏳ 已启动，共 '+(j.total||0)+' 只，缓存中...';
      pollBatchCache();
    }else{
      status.innerHTML='<span style="color:var(--red)">✗ '+(j&&j.msg||'启动失败')+'</span>';
    }
  }catch(e){
    status.innerHTML='<span style="color:var(--red)">✗ '+e.message+'</span>';
  }
}

async function pollBatchCache(){
  const status=document.getElementById('batchCacheStatus');
  if(!status)return;
  try{
    const s=await fetchJSON(API+'/api/tdx/cache-factors/status');
    if(s.running){
      const pct=s.total?Math.round(s.done/s.total*100):0;
      status.innerHTML='⏳ 缓存中 '+s.done+'/'+s.total+' ('+pct+'%) 当前:'+(s.current||'')+(s.stopped?' [已停止]':'');
      setTimeout(pollBatchCache,1500);
    }else{
      status.innerHTML='<span style="color:var(--green)">✓ 批量缓存完成</span> 共 '+s.total+' 只'+(s.error?' 错误:'+s.error:'')+(s.stopped?'（用户中断）':'');
    }
  }catch(e){
    status.innerHTML='<span style="color:var(--red)">✗ 查询进度失败: '+e.message+'</span>';
  }
}


/* 指标选择/添加 */
let selectedIndicator=null;
function selectIndicator(name){
  // 只操作独立指标的 params-area（跳过群组内的 inline-params）
  document.querySelectorAll('.params-area:not(.inline-params)').forEach(el=>el.classList.remove('visible'));
  document.querySelectorAll('.indicator-item').forEach(el=>el.classList.remove('active'));
  if(selectedIndicator===name){selectedIndicator=null;return;}
  selectedIndicator=name;
  document.getElementById('ind-'+name).classList.add('active');
  document.getElementById('params-'+name).classList.add('visible');
}

// 群组展开/折叠
function toggleGroup(name){
  const group=document.getElementById('group-'+name);
  if(!group)return;
  group.classList.toggle('expanded');
}

// 均线类子指标选择
let _selectedSub=null;
function selectSubIndicator(type){
  // 取消前一个选中
  if(_selectedSub){
    const prev=document.getElementById('sub-'+_selectedSub);
    if(prev)prev.classList.remove('active');
    const prevParams=document.getElementById('params-'+_selectedSub);
    if(prevParams)prevParams.classList.remove('visible');
  }
  _selectedSub=type;
  const el=document.getElementById('sub-'+type);
  if(el)el.classList.add('active');
  const radio=document.getElementById('radio-'+type);
  if(radio)radio.checked=true;
  const params=document.getElementById('params-'+type);
  if(params)params.classList.add('visible');
}

function onSlopeMaTypeChange(){
  const radio=document.querySelector('input[name="slope-ma"]:checked');
  const showBeta=radio && (radio.value==='IIR' || radio.value==='ONE_EURO');
  document.getElementById('slope-beta-row').style.display=showBeta?'block':'none';
  const showPhase=radio && radio.value==='JMA';
  document.getElementById('slope-phase-row').style.display=showPhase?'block':'none';
}

function onMacdMaTypeChange(){
  const radio=document.querySelector('input[name="macd-ma"]:checked');
  const showBeta=radio && radio.value==='ONE_EURO';
  document.getElementById('macd-beta-row').style.display=showBeta?'block':'none';
  const showPhase=radio && radio.value==='JMA';
  document.getElementById('macd-phase-row').style.display=showPhase?'block':'none';
}

// 根据所选平滑类型，切换显示对应的额外参数输入（IIR/ONE_EURO→beta，JMA→phase）
function onMaTypeChange(ind){
  var t = document.getElementById('param-'+ind+'-ma_type').value;
  var betaRow = document.getElementById('param-'+ind+'-ma_beta-row');
  var phaseRow = document.getElementById('param-'+ind+'-ma_phase-row');
  var betaLabel = document.getElementById('param-'+ind+'-ma_beta-label');
  var betaInput = document.getElementById('param-'+ind+'-ma_beta');
  if(t==='IIR'){
    betaRow.style.display=''; phaseRow.style.display='none';
    betaLabel.textContent='IIR beta ∈[0,1)';
    betaInput.placeholder='默认 0.25';
  } else if(t==='ONE_EURO'){
    betaRow.style.display=''; phaseRow.style.display='none';
    betaLabel.textContent='OneEuro beta ∈[0,0.1]';
    betaInput.placeholder='默认 0.05';
  } else if(t==='JMA'){
    betaRow.style.display='none'; phaseRow.style.display='';
  } else {
    betaRow.style.display='none'; phaseRow.style.display='none';
  }
}

function getParams(name){
  const p={};
  if(name==='MA')p.periods=document.getElementById('param-MA-periods').value.split(',').map(Number).filter(Boolean);
  else if(name==='EMA')p.periods=document.getElementById('param-EMA-periods').value.split(',').map(Number).filter(Boolean);
  else if(name==='IIR'){
    p.periods=document.getElementById('param-IIR-periods').value.split(',').map(Number).filter(Boolean);
    p.beta=parseFloat(document.getElementById('param-IIR-beta').value);
  }
  else if(name==='ONE_EURO'){
    p.periods=document.getElementById('param-ONE_EURO-periods').value.split(',').map(Number).filter(Boolean);
    p.beta=parseFloat(document.getElementById('param-ONE_EURO-beta').value);
  }
  else if(name==='JMA'){
    p.periods=document.getElementById('param-JMA-periods').value.split(',').map(Number).filter(Boolean);
    p.phase=parseInt(document.getElementById('param-JMA-phase').value);
  }
  else if(name==='MACD'){
    p.fast=+document.getElementById('param-MACD-fast').value;
    p.slow=+document.getElementById('param-MACD-slow').value;
    p.signal=+document.getElementById('param-MACD-signal').value;
    // 读取均线类型 radio
    const maRadio=document.querySelector('input[name="macd-ma"]:checked');
    p.ma_type=maRadio?maRadio.value:'EMA';
    // 读取 ATR 归一化 checkbox
    p.atr_norm=document.getElementById('param-MACD-atr_norm').checked;
    // 读取 beta（OneEuro）和 phase（JMA）
    if(p.ma_type==='ONE_EURO')p.beta=parseFloat(document.getElementById('param-MACD-beta').value);
    if(p.ma_type==='JMA')p.phase=parseInt(document.getElementById('param-MACD-phase').value);
  }
  else if(name==='MA_SLOPE'){
    p.periods=document.getElementById('param-MA_SLOPE-periods').value.split(',').map(Number).filter(Boolean);
    const slopeRadio=document.querySelector('input[name="slope-ma"]:checked');
    p.ma_type=slopeRadio?slopeRadio.value:'MA';
    p.beta=parseFloat(document.getElementById('param-MA_SLOPE-beta').value);
    if(p.ma_type==='JMA')p.phase=parseInt(document.getElementById('param-MA_SLOPE-phase').value);
  }
  else if(name==='RSI')p.periods=document.getElementById('param-RSI-periods').value.split(',').map(Number).filter(Boolean);
  else if(name==='BOLL'){p.period=+document.getElementById('param-BOLL-period').value;p.std_dev=+document.getElementById('param-BOLL-std_dev').value;}
  else if(name==='KDJ')p.period=+document.getElementById('param-KDJ-period').value;
  else if(name==='VOL')p.periods=document.getElementById('param-VOL-periods').value.split(',').map(Number).filter(Boolean);
  else if(name==='RSRS'){p.N=+document.getElementById('param-RSRS-N').value;p.M=+document.getElementById('param-RSRS-M').value;}
  else if(name==='YZ_VOLATILITY'){
    p.window=parseInt(document.getElementById('param-YZ_VOLATILITY-window').value);
    p.annualize=document.getElementById('param-YZ_VOLATILITY-annualize').checked;
  }
  else if(name==='CHOP'){
    p.window=parseInt(document.getElementById('param-CHOP-window').value)||14;
    p.ma_type=document.getElementById('param-CHOP-ma_type').value||'MA';
    p.ma_period=parseInt(document.getElementById('param-CHOP-ma_period').value)||9;
    var cmb=document.getElementById('param-CHOP-ma_beta').value;
    if(cmb!=='') p.ma_beta=parseFloat(cmb);
    var cmp=document.getElementById('param-CHOP-ma_phase').value;
    if(cmp!=='') p.ma_phase=parseFloat(cmp);
  }
  else if(name==='DMX'){
    p.window=parseInt(document.getElementById('param-DMX-window').value)||14;
    p.ma_type=document.getElementById('param-DMX-ma_type').value||'EMA';
    var dmb=document.getElementById('param-DMX-ma_beta').value;
    if(dmb!=='') p.ma_beta=parseFloat(dmb);
    var dmp=document.getElementById('param-DMX-ma_phase').value;
    if(dmp!=='') p.ma_phase=parseFloat(dmp);
  }
  else if(name==='DONCHIAN'){
    p.window=parseInt(document.getElementById('param-DONCHIAN-window').value)||20;
  }
  else if(name==='MA_INVERSE'){
    p.ma_type=document.getElementById('param-MA_INVERSE-ma_type').value||'MA';
    p.N=parseInt(document.getElementById('param-MA_INVERSE-N').value)||20;
    p.M=parseInt(document.getElementById('param-MA_INVERSE-M').value)||60;
    if(p.M<=p.N){ toast('统计窗口 M 必须大于均线周期 N','error'); return {}; }
    // 分位映射方式：GAUSS 高斯（正态 CDF） / LOGGAUSS 对数高斯（先取对数再正态 CDF） / NONPARAM 非参（滚动经验分位）
    p.dist=(document.getElementById('param-MA_INVERSE-dist')||{}).value||'GAUSS';
    // 分位曲线 5 日平滑方式：JMA / ONE_EURO / IIR / NONE（不输出）
    p.smooth=(document.getElementById('param-MA_INVERSE-smooth')||{}).value||'NONE';
    const maInvBeta=document.getElementById('param-MA_INVERSE-ma_beta').value;
    if(maInvBeta!=='') p.beta=parseFloat(maInvBeta);
    const maInvPhase=document.getElementById('param-MA_INVERSE-ma_phase').value;
    if(maInvPhase!=='') p.phase=parseFloat(maInvPhase);
  }
  else if(name==='ZIGZAG'){
    p.depth=parseInt(document.getElementById('param-ZIGZAG-depth').value)||12;
    p.deviation=parseFloat(document.getElementById('param-ZIGZAG-deviation').value)||5;
    p.backstep=parseInt(document.getElementById('param-ZIGZAG-backstep').value)||3;
  }
  else if(name==='CHAN'){
    p.bi_min_bars=parseInt(document.getElementById('param-CHAN-bi_min_bars').value)||5;
    p.zhongshu_min_bi=parseInt(document.getElementById('param-CHAN-zhongshu_min_bi').value)||3;
    p.show_signals=document.getElementById('param-CHAN-show_signals').checked;
    p.zs_mode=document.getElementById('param-CHAN-zs_mode').value||'peak';
  }
  else if(name==='SUPERTREND'){
    p.atr_period=parseInt(document.getElementById('param-SUPERTREND-atr_period').value)||10;
    p.multiplier=parseFloat(document.getElementById('param-SUPERTREND-multiplier').value)||3.0;
  }
  return p;
}

async function addIndicator(name){
  if(!currentCode)return toast('请先加载K线数据','error');
  const params=getParams(name);
  const key=name+JSON.stringify(params);

  // ZigZag 指标特殊处理（叠加在K线图上，用折线连接转折点）
  if(name==='ZIGZAG'){
    showLoading('计算 ZigZag 指标...');
    try{
      const start=document.getElementById('startDateInput').value.trim();
      const end=document.getElementById('endDateInput').value.trim();
      const json=await fetchIndicatorCached(name, params, start, end);
      zigzagData=json.data;  // 保存 ZigZag 数据
      // 把 ZigZag 加入 addedIndicators，这样"已显示指标"列表里能看到它
      const key='ZIGZAG';
      const existingIdx=addedIndicators.findIndex(i=>i.key===key);
      if(existingIdx!==-1)addedIndicators.splice(existingIdx,1);
      addedIndicators.push({name:'ZIGZAG',params,data:json.data,key});
      updateAddedList();
      renderKline(currentKlineData);  // 重新渲染K线图（会包含 ZigZag 线段）
      toast('ZigZag 指标已添加','success');
    }catch(e){toast(e.message,'error');}finally{hideLoading();}
    return;  // 重要：不执行后面的通用逻辑
  }

  // 缠论指标特殊处理（叠加在K线图上：笔 + 线段 + 中枢 + 买卖点）
  if(name==='CHAN'){
    showLoading('计算缠论指标...');
    try{
      // 缠论在「全量数据（股票第一根K线起）」上计算，后端算完再按
      // 当前可见窗口(start/end/limit)切片返回。这里把与K线图完全一致的
      // 窗口参数传给后端，保证返回的日期与K线蜡烛一一对齐。
      const start=document.getElementById('startDateInput').value.trim();
      const end=document.getElementById('endDateInput').value.trim();
      const json=await fetchIndicatorCached(name, params, start, end);
      chanData=json.data;  // 保存缠论数据
      chanZsMode=(params&&params.zs_mode)||'peak';  // 中枢画法：peak=震荡带[DD,GG] / strict=正统[ZD,ZG]
      const key='CHAN';
      const existingIdx=addedIndicators.findIndex(i=>i.key===key);
      if(existingIdx!==-1)addedIndicators.splice(existingIdx,1);
      addedIndicators.push({name:'CHAN',params,data:json.data,key});
      updateAddedList();
      renderKline(currentKlineData);  // 重新渲染K线图（会包含缠论线段/中枢/买卖点）
      toast('缠论指标已添加','success');
    }catch(e){toast(e.message,'error');}finally{hideLoading();}
    return;  // 重要：不执行后面的通用逻辑
  }

  // SuperTrend 指标特殊处理（叠加在K线图上：轨道线 + 趋势填充带 + 翻转买卖标签）
  if(name==='SUPERTREND'){
    showLoading('计算 SuperTrend 指标...');
    try{
      // 与缠论一致：后端在「全量数据（股票第一根K线起）」上计算，
      // 再按当前可见窗口(start/end/limit)切片返回，保证与K线蜡烛日期一一对齐。
      const start=document.getElementById('startDateInput').value.trim();
      const end=document.getElementById('endDateInput').value.trim();
      const json=await fetchIndicatorCached(name, params, start, end);
      supertrendData=json.data;  // 保存 SuperTrend 数据
      const key='SUPERTREND';
      const existingIdx=addedIndicators.findIndex(i=>i.key===key);
      if(existingIdx!==-1)addedIndicators.splice(existingIdx,1);
      addedIndicators.push({name:'SUPERTREND',params,data:json.data,key});
      updateAddedList();
      renderKline(currentKlineData);  // 重新渲染K线图（会包含 SuperTrend 轨道/带/标签）
      toast('SuperTrend 指标已添加','success');
    }catch(e){toast(e.message,'error');}finally{hideLoading();}
    return;  // 重要：不执行后面的通用逻辑
  }

  // 如果同类型指标已存在，先删除旧指标（支持改参数后重新计算）
  const existingIdx=addedIndicators.findIndex(i=>i.name===name);
  if(existingIdx!==-1){
    addedIndicators.splice(existingIdx,1);
    updateAddedList();
    // 删除后重新渲染（清空旧的均线）
    if(VOL_OVERLAY_INDICATORS.includes(name)){
      renderVolume(currentKlineData);
    } else if(OVERLAY_INDICATORS.includes(name)){
      renderKlineOverlay();
    }
  }

  if(addedIndicators.find(i=>i.key===key))return toast('该指标已添加','error');
  showLoading('计算'+name+'指标...');
  try{
    const start=document.getElementById('startDateInput').value.trim();
    const end=document.getElementById('endDateInput').value.trim();
    const json=await fetchIndicatorCached(name, params, start, end);
    const ind={name,params,data:json.data,key};
    addedIndicators.push(ind);
    updateAddedList();

    // 根据指标类型选择渲染方式
    if(OVERLAY_INDICATORS.includes(name)) {
      // 叠加到K线图
      renderKlineOverlay();
    } else if(VOL_OVERLAY_INDICATORS.includes(name)) {
      // 叠加到成交量图
      renderVolume(currentKlineData);
    } else if(INDICATOR_WINDOWS[name]) {
      // 独立窗口
      renderIndicatorWindow(name);
      // MA_INVERSE 还需把“选择的均线”叠加到 K 线主图
      if(name==='MA_INVERSE') renderKlineOverlay();
    }

    toast(name+'指标已添加','success');
  }catch(e){toast(e.message,'error');}finally{hideLoading();}
}

async function refreshIndicator(ind){
  const start=document.getElementById('startDateInput').value.trim();
  const end=document.getElementById('endDateInput').value.trim();
  try{
    const json=await fetchIndicatorCached(ind.name, ind.params, start, end);
    ind.data=json.data;
  }catch(e){console.warn('刷新指标失败',e);}
}

function removeIndicator(key){
  const removed = addedIndicators.find(i => i.key === key);
  addedIndicators=addedIndicators.filter(i=>i.key!==key);
  updateAddedList();

  // 处理 ZigZag 指标删除
  if(removed && removed.name==='ZIGZAG'){
    zigzagData=null;  // 清空 ZigZag 数据
    renderKline(currentKlineData);  // 重新渲染K线图（不再包含 ZigZag）
    return;
  }
  // 处理缠论指标删除
  if(removed && removed.name==='CHAN'){
    chanData=null;  // 清空缠论数据
    renderKline(currentKlineData);  // 重新渲染K线图（不再包含缠论）
    return;
  }
  // 处理 SuperTrend 指标删除
  if(removed && removed.name==='SUPERTREND'){
    supertrendData=null;  // 清空 SuperTrend 数据
    renderKline(currentKlineData);  // 重新渲染K线图（不再包含 SuperTrend）
    return;
  }

  // 根据删除的指标类型选择渲染方式
  if(removed && OVERLAY_INDICATORS.includes(removed.name)) {
    renderKlineOverlay();
  } else if(removed && VOL_OVERLAY_INDICATORS.includes(removed.name)) {
    renderVolume(currentKlineData);
  } else {
    // 独立窗口指标，调用对应的渲染函数
    renderAllIndicatorWindows();
    // MA_INVERSE 删除后需把 K 线主图上的叠加均线一并清掉
    if(removed && removed.name==='MA_INVERSE') renderKlineOverlay();
  }
}

function formatIndicatorParams(ind){
  const {name,params}=ind;
  if(name==='MA_SLOPE'){
    const mt=params.ma_type||'MA';
    const ps=params.periods?params.periods.join(','):'';
    let s=mt+'('+ps+')';
    if((mt==='IIR'||mt==='ONE_EURO')&&params.beta!==undefined)s+=' β='+params.beta;
    return name+' '+s;
  }
  if(name==='JMA'){
    const ps=params.periods?params.periods.join(','):'';
    let s='('+ps+')';
    if(params.phase!==undefined&&params.phase!==0)s+=' phase='+params.phase;
    return name+' '+s;
  }
  if(name==='MACD'){
    let s=params.fast+','+params.slow+','+params.signal;
    if(params.ma_type)s+=','+params.ma_type;
    if(params.atr_norm)s+=',atr';
    return name+'('+s+')';
  }
  if(params.periods)return name+'(P'+params.periods.join(',')+')';
  if(params.period)return name+'(P'+params.period+')';
  if(name==='SUPERTREND')return name+'(ATR'+params.atr_period+',Mult'+params.multiplier+')';
  return name+' '+JSON.stringify(params);
}

function updateAddedList(){
  const c=document.getElementById('addedIndicators');
  if(addedIndicators.length===0){c.innerHTML='<span style="font-size:12px;color:var(--text-muted)">暂无</span>';return;}
  c.innerHTML=addedIndicators.map((ind,idx)=>'<div class="added-tag"><span>'+formatIndicatorParams(ind)+'</span><span class="remove-btn" data-idx="'+idx+'">x</span></div>').join('');
  c.querySelectorAll('.remove-btn').forEach(btn=>{btn.addEventListener('click',()=>{
    const idx=parseInt(btn.getAttribute('data-idx'),10);
    if(!isNaN(idx)&&addedIndicators[idx]){
      const removed = addedIndicators[idx];
      addedIndicators.splice(idx,1);
      updateAddedList();
      // 处理 ZigZag 删除（叠加在K线上，需要清空 zigzagData 并重新渲染）
      if(removed.name==='ZIGZAG'){
        zigzagData=null;
        renderKline(currentKlineData);
        return;
      }
      // 处理缠论删除
      if(removed.name==='CHAN'){
        chanData=null;
        renderKline(currentKlineData);
        return;
      }
      // 处理 SuperTrend 删除
      if(removed.name==='SUPERTREND'){
        supertrendData=null;
        renderKline(currentKlineData);
        return;
      }
      // 根据删除的指标类型选择渲染方式
      if(OVERLAY_INDICATORS.includes(removed.name)) {
        renderKlineOverlay();
      } else if(VOL_OVERLAY_INDICATORS.includes(removed.name)) {
        renderVolume(currentKlineData);
      } else {
        renderAllIndicatorWindows();
        // MA_INVERSE 删除后需把 K 线主图上的叠加均线一并清掉
        if(removed.name==='MA_INVERSE') renderKlineOverlay();
      }
    }
  });});
}

/* 渲染K线 */
// 分钟线：检测"价格恒定段"并在该价位画水平直线，把静止价格及其造成的K线空缺连起来。
// 只要连续多根分钟bar的收盘价不变（涨停封板/跌停封板/一字板/极不活跃无成交都算），价格即静止；
// 通达信对无成交的分钟可能不生成bar，导致K线在该价位断裂出现空缺，用水平直线跨过空缺。
function currentPeriodMin(){
  const m=/min(\d+)/.exec(currentPeriod||'');
  return m?+m[1]:5;
}
function buildFlatPriceLines(data){
  if(currentPeriod==='day')return [];
  const eps=0.005;
  const lines=[];
  const byDay={};
  data.forEach(d=>{const day=d.date.slice(0,10);(byDay[day]=byDay[day]||[]).push(d);});
  for(const day in byDay){
    const arr=byDay[day];
    const open0=arr[0].open;
    let seg=[arr[0]];
    const pushSeg=()=>{
      if(seg.length>=2){                   // 连续≥2根同价才画（排除偶发单根）
        const s=seg[0], e=seg[seg.length-1];
        const price=s.close;
        let color='#8b949e', tag='';       // 普通静止：灰，无线标签
        if(price>=open0*1.095){color='#bc8cff';tag='涨停 ';}      // 涨停：紫
        else if(price<=open0*0.905){color='#22d3ee';tag='跌停 ';}  // 跌停：青
        lines.push([
          {coord:[s.date,price], lineStyle:{color,width:1.5}},
          {coord:[e.date,price], lineStyle:{color,width:1.5},
            label:{show:tag!=='', formatter:tag+price.toFixed(2), color, fontSize:10, position:'end'}}
        ]);
      }
      seg=[];
    };
    for(let i=1;i<arr.length;i++){
      if(Math.abs(arr[i].close-arr[i-1].close)<eps)seg.push(arr[i]); // 相邻同价→并入恒定段
      else {pushSeg(); seg=[arr[i]];}                                // 价格变动→结束旧段，开新段
    }
    pushSeg();
  }
  return lines;
}

// 主图 y 轴范围：按「当前可见窗口」的 K 线高低动态计算（非全量窗口）。
// 配合 dataZoom 缩放：每缩放一次就按当前可见的 K 线子集重算 min/max，
// 这样放大到某窄区间时 y 轴随之收紧，K 线保持饱满、不会压扁成一条带。
// ST 线/填充仍画在同一轴上，超出 K 线部分钳制在 K 跨度的 15% 内（可见窗口口径）。
function recomputeKlineYAxis(){
  if(!chartKline||chartKline.isDisposed())return;
  const n=currentKlineData.length;
  if(!n)return;
  const s=sharedZoom.start||0, e=sharedZoom.end||100;
  let i0=Math.floor(s/100*(n-1));
  let i1=Math.ceil(e/100*(n-1));
  if(i1<0||i0>n-1)return;
  i0=Math.max(0,i0); i1=Math.min(n-1,i1);
  if(i1<i0)return;
  let lo=Infinity,hi=-Infinity;
  for(let i=i0;i<=i1;i++){ const d=currentKlineData[i]; if(d.low<lo)lo=d.low; if(d.high>hi)hi=d.high; }
  if(!isFinite(lo)||!isFinite(hi)||hi<=lo)return;
  const kspan=hi-lo;
  let extra=0;
  if(supertrendData&&supertrendData.length){
    const m=Math.min(supertrendData.length,n);
    for(let i=i0;i<m&&i<=i1;i++){ const d=supertrendData[i]; if(d&&d.SUPERTREND!=null&&d.SUPERTREND!==undefined){ const dv=Math.max(lo-d.SUPERTREND,d.SUPERTREND-hi); if(dv>extra)extra=dv; } }
  }
  extra=Math.min(extra,kspan*0.15);              // 钳制 ST 超出量，杜绝轴被撑爆压扁
  const pad=Math.max(kspan*0.06,extra);
  chartKline.setOption({yAxis:{min:lo-pad,max:hi+pad}});
}

function renderKline(data,code,signals){
  if(!data||!data.length)return;
  const last=data[data.length-1],prev=data[data.length-2]||last;
  const pct=last.pctChg!=null?last.pctChg:((last.close-prev.close)/prev.close*100);
  const isUp=pct>=0;
  // 标题：优先中文名（全局 currentStockName），无则回退 code
  const _title=currentStockName||currentCode;
  document.getElementById('stockTitle').textContent=_title;
  // 副标题：股票代码（小灰字），仅当标题与代码不同时才显示，避免重复
  let _subEl=document.getElementById('stockCode');
  if(!_subEl){
    _subEl=document.createElement('span');
    _subEl.id='stockCode';
    _subEl.style.cssText='margin-left:8px;font-size:12px;color:#8b949e;font-weight:400;';
    document.getElementById('stockTitle').parentNode.insertBefore(_subEl, document.getElementById('stockTitle').nextSibling);
  }
  _subEl.textContent=_title===currentCode?'':currentCode;
  // 价格统一 2 位小数
  document.getElementById('stockPrice').textContent=Number(last.close).toFixed(2);
  document.getElementById('stockPrice').style.color=isUp?'#f85149':'#3fb950';
  document.getElementById('stockChange').textContent=(isUp?'+':'')+pct.toFixed(2)+'%';
  document.getElementById('stockChange').style.color=isUp?'#f85149':'#3fb950';
  const dates=data.map(d=>d.date);
  const flatLines=buildFlatPriceLines(data);   // 分钟线价格恒定水平直线
  // 涨停紫色、跌停青色，普通涨跌沿用全局红绿色
  const ohlc=data.map((d,i)=>{
    const val=[d.open,d.close,d.low,d.high];
    const prev=i>0?data[i-1].close:d.close;
    const limitUp=Math.round(prev*1.1*100)/100;
    const limitDown=Math.round(prev*0.9*100)/100;
    if(Math.abs(d.high-limitUp)<0.005)
      return{value:val,itemStyle:{color:'#bc8cff',color0:'#bc8cff',borderColor:'#a855f7',borderColor0:'#a855f7'}};
    if(Math.abs(d.low-limitDown)<0.005)
      return{value:val,itemStyle:{color:'#22d3ee',color0:'#22d3ee',borderColor:'#06b6d4',borderColor0:'#06b6d4'}};
    return val;
  });
  const buySig=new Set(),sellSig=new Set();
  if(signals&&signals.length>0)signals.forEach(s=>{if(s.signal===1)buySig.add(s.date);if(s.signal===-1)sellSig.add(s.date);});
  const d2i={};dates.forEach((d,i)=>d2i[d]=i);
  const buyM=[],sellM=[];
  buySig.forEach(ds=>{const si=d2i[ds];if(si==null)return;const ei=si;if(ei>=data.length)return;buyM.push([dates[ei],data[ei].high*1.015]);});
  sellSig.forEach(ds=>{const si=d2i[ds];if(si==null)return;const ei=si;if(ei>=data.length)return;sellM.push([dates[ei],data[ei].low*0.985]);});
  const ov=buildOverlay(data);
  // 用户手动标注（圆形标记，红色买入、绿色卖出）
  const userBuy=[],userSell=[];
  if(userLabels&&userLabels.length)userLabels.forEach(lb=>{
    const di=d2i[lb.date];if(di===undefined)return;
    if(lb.type==='close_buy'||lb.type==='open_buy')userBuy.push([dates[di],data[di].high*1.02]);
    else userSell.push([dates[di],data[di].low*0.98]);
  });
  const seriesList=[

      {name:'K线',type:'candlestick',data:ohlc,itemStyle:{color:'#f85149',color0:'#3fb950',borderColor:'#f85149',borderColor0:'#3fb950'},
        markLine:flatLines.length?{silent:true,symbol:'none',data:flatLines}:undefined},
      ...ov,
      ...(buyM.length?[{name:'买入',type:'scatter',symbol:'triangle',symbolSize:12,data:buyM,itemStyle:{color:'#f85149'},tooltip:{formatter:p=>'买入信号<br/>'+p.value[0]+'<br/>价:'+p.value[1].toFixed(2)}}]:[]),
      ...(sellM.length?[{name:'卖出',type:'scatter',symbol:'triangle',symbolRotate:180,data:sellM,itemStyle:{color:'#3fb950'},tooltip:{formatter:p=>'卖出信号<br/>'+p.value[0]+'<br/>价:'+p.value[1].toFixed(2)}}]:[]),
      ...(userBuy.length?[{name:'手动买点',type:'scatter',symbol:'circle',symbolSize:10,data:userBuy,itemStyle:{color:'#f85149',borderColor:'#fff',borderWidth:2},tooltip:{formatter:p=>'📈 手动买点<br/>'+p.value[0]}}]:[]),
      ...(userSell.length?[{name:'手动卖点',type:'scatter',symbol:'circle',symbolSize:10,data:userSell,itemStyle:{color:'#3fb950',borderColor:'#fff',borderWidth:2},tooltip:{formatter:p=>'📉 手动卖点<br/>'+p.value[0]}}]:[]),
      ...(zigzagData&&zigzagData.length?[function(){
        // 构建ZigZag数据点
        const zigzagMap={};
        zigzagData.forEach(d=>{
          if(d.zigzag!==null){
            zigzagMap[d.date]=d.zigzag;
          }
        });

        // 只取当前显示的日期范围内的ZigZag点
        const zigzagLineData=dates.map((date,i)=>{
          if(zigzagMap[date]!==undefined){
            return [date, zigzagMap[date]];
          }
          return null;
        }).filter(Boolean);

        if(zigzagLineData.length<2)return [];

        return {
          name:'ZigZag',
          type:'line',
          data:zigzagLineData,
          symbol:'none',
          lineStyle:{color:'#ff9800',width:2,type:'solid'},
          connectNulls:false,
          tooltip:{show:false}
        };
      }()]:[]),
      // ── 缠论：线段 + 中枢 + 买卖点 ──
      ...(chanData&&chanData.length?(function(){
        // 1) 线段转折点
        const chanMap={};      // date -> 笔(bi)价格
        const segMap={};       // date -> 线段(seg)价格
        const zhStart={};      // 中枢id -> {date,low,high}（起点，low/high 取自 slow/shigh）
        const zhEnd={};        // 中枢id -> {date,low,high}（终点，low/high 取自 elow/ehigh）
        const signalMap={};    // date -> 买卖点代码
        chanData.forEach(d=>{
          if(d.chan_line!==null) chanMap[d.date]=d.chan_line;
          if(d.seg_line!==null && d.seg_line!==undefined) segMap[d.date]=d.seg_line;
          if(d.zhongshu_sid!=null && d.zhongshu_sid!==undefined){
            // 正统[ZD,ZG]用 slow/shigh；震荡带[DD,GG]用 plow/phigh
            const lo = chanZsMode==='strict'? d.zhongshu_slow : d.zhongshu_plow;
            const hi = chanZsMode==='strict'? d.zhongshu_shigh : d.zhongshu_phigh;
            zhStart[d.zhongshu_sid]={date:d.date, low:lo, high:hi};
          }
          if(d.zhongshu_eid!=null && d.zhongshu_eid!==undefined){
            const lo = chanZsMode==='strict'? d.zhongshu_elow : d.zhongshu_plow;
            const hi = chanZsMode==='strict'? d.zhongshu_ehigh : d.zhongshu_phigh;
            zhEnd[d.zhongshu_eid]={date:d.date, low:lo, high:hi};
          }
          if(d.signal!==null) signalMap[d.date]=d.signal;
        });
        const chanLineData=dates.map(date=>{
          if(chanMap[date]!==undefined) return [date, chanMap[date]];
          return null;
        }).filter(Boolean);
        const segLineData=dates.map(date=>{
          if(segMap[date]!==undefined) return [date, segMap[date]];
          return null;
        }).filter(Boolean);
        // 笔/线段/中枢/买卖点 任一存在就渲染（不再因"笔<2点"而整体跳过）
        if(!chanLineData.length && !segLineData.length && !Object.keys(zhStart).length && !Object.keys(zhEnd).length && !Object.keys(signalMap).length) return [];

        // 2) 中枢矩形：按 id 分组（中枢在时间里会重叠/交错，位置配对必错；
        //    被截断到可见区外的端点 clamp 到图表左右边缘）
        const firstDate=dates[0], lastDate=dates[dates.length-1];
        const zhIds=new Set([...Object.keys(zhStart), ...Object.keys(zhEnd)]);
        const zhAreas=[];
        zhIds.forEach(id=>{
          const st=zhStart[id], en=zhEnd[id];
          const low  = st? st.low  : (en? en.low  : null);
          const high = st? st.high : (en? en.high : null);
          if(low==null || high==null || low>=high) return;   // 跳过缺端点或退化(零高度)中枢
          const sDate = st? st.date : firstDate;
          const eDate = en? en.date : lastDate;
          zhAreas.push([{xAxis:sDate,yAxis:low},{xAxis:eDate,yAxis:high}]);
        });

        // 3) 买卖点：用K线收盘价定位标记，并用中文文字单独标识买/卖点类型
        //    区分严格买卖点(一买/二买/三买)与"类"买卖点(类一买/类二买…)
        const BS_TEXT={1:'一买',4:'类一买',2:'二买',5:'类二买',3:'三买','-1':'一卖','-4':'类一卖','-2':'二卖','-5':'类二卖','-3':'三卖'};
        const closeMap={};
        data.forEach(d=>{ closeMap[d.date]=d.close; });
        const buyData=[], sellData=[];
        Object.keys(signalMap).forEach(date=>{
          const code=signalMap[date];
          const price=chanMap[date]!==undefined?chanMap[date]:(closeMap[date]!==undefined?closeMap[date]:null);
          if(price===null) return;
          const isBuy=code>0;
          const text=BS_TEXT[code]||(isBuy?'买':'卖');
          const color=isBuy?'#f85149':'#3fb950';
          const item={
            value:[date, price],
            // 单独的文字标识：带底色气泡，买点朝上方、卖点朝下方，避免与图形重叠难辨
            label:{
              show:true,
              formatter:text,
              position:isBuy?'top':'bottom',
              color:color,
              backgroundColor:'rgba(8,10,18,0.78)',
              padding:[2,4],
              borderRadius:3,
              fontSize:11,
              fontWeight:'bold'
            }
          };
          if(isBuy){            // 买点（红色：看涨/做多）
            // 一买=三角, 类一买=针(pin), 二买=圆, 类二买=方, 三买=菱形
            item.symbol = code===1?'triangle':(code===4?'pin':(code===2?'circle':(code===5?'rect':'diamond')));
            item.itemStyle={color:'#f85149'};
            item.symbolSize=12;
            buyData.push(item);
          }else{                 // 卖点（绿色：看跌/做空）
            item.symbol = code===-1?'triangle':(code===-4?'pin':(code===-2?'circle':(code===-5?'rect':'diamond')));
            item.itemStyle={color:'#3fb950'};
            item.symbolSize=12;
            if(item.symbol==='triangle'||item.symbol==='pin') item.symbolRotate=180;
            sellData.push(item);
          }
        });

        // 4) 笔转折点标注：把每一笔的高低转折点用「买区 / 卖区」文字标出，
        //    让"明显的买点"(下跌后的低点)一眼可见；与缠论严格买卖点(一买/二买…)区分。
        //    排除已被缠论买卖点占用的日期，避免两种文字重叠。
        const turnPts = Object.keys(chanMap)
          .filter(d=>signalMap[d]===undefined)
          .sort((a,b)=>dates.indexOf(a)-dates.indexOf(b))
          .map(d=>[d, chanMap[d]]);
        const isPeak = (j)=>{
          const p=turnPts[j][1];
          const prev = j>0?turnPts[j-1][1]:null;
          const next = j<turnPts.length-1?turnPts[j+1][1]:null;
          if(prev!==null && next!==null) return (p<prev && p<next)?'low':(p>prev && p>next?'high':null);
          if(prev!==null) return p<prev?'low':(p>prev?'high':null);
          if(next!==null) return p<next?'low':(p>next?'high':null);
          return null;
        };
        const turnData=[];
        for(let j=0;j<turnPts.length;j++){
          const kind=isPeak(j);
          if(!kind) continue;
          const [d,p]=turnPts[j];
          const isLow = kind==='low';
          turnData.push({
            value:[d,p],
            symbol:'circle', symbolSize:6,
            itemStyle:{color:'#8b949e'},
            label:{
              show:true,
              formatter:isLow?'买区':'卖区',
              position:isLow?'bottom':'top',
              color:isLow?'#f85149':'#3fb950',
              backgroundColor:'rgba(8,10,18,0.6)',
              padding:[1,3], borderRadius:2, fontSize:10, fontWeight:'bold'
            }
          });
        }

        const series=[];
        // 3.1) 笔(bi)：金色折线（与线段区分颜色）
        if(chanLineData.length>=2) series.push({
          name:'缠论笔',
          type:'line',
          data:chanLineData,
          symbol:'none',
          lineStyle:{color:'#e3b341',width:1.5,type:'solid'},
          connectNulls:false,
          tooltip:{show:false},
          // 中枢矩形（半透明紫色）挂在笔这条线上
          markArea: zhAreas.length?{
            silent:true,
            itemStyle:{color:'rgba(188,140,255,0.18)',borderColor:'rgba(188,140,255,0.55)',borderWidth:1},
            data:zhAreas
          }:undefined
        });
        // 3.2) 线段(seg)：蓝色粗折线（更高级别，与笔区分）
        if(segLineData.length>=2) series.push({
          name:'缠论线段',
          type:'line',
          data:segLineData,
          symbol:'none',
          lineStyle:{color:'#58a6ff',width:2.5,type:'solid'},
          connectNulls:false,
          tooltip:{show:false},
          z:4
        });
        if(turnData.length) series.push({name:'笔转折点',type:'scatter',data:turnData,z:5,silent:true,tooltip:{show:false},labelLayout:{hideOverlap:true}});
        // 缠论买卖点文字始终显示（不隐藏），优先于"买区/卖区"，保证每个买卖点都清晰可见
        if(buyData.length) series.push({name:'缠论买点',type:'scatter',data:buyData,z:9,tooltip:{formatter:p=>((p.data&&p.data.label&&p.data.label.formatter)||'缠论买点')+'<br/>'+p.value[0]+'<br/>价:'+Number(p.value[1]).toFixed(2)}});
        if(sellData.length) series.push({name:'缠论卖点',type:'scatter',data:sellData,z:9,tooltip:{formatter:p=>((p.data&&p.data.label&&p.data.label.formatter)||'缠论卖点')+'<br/>'+p.value[0]+'<br/>价:'+Number(p.value[1]).toFixed(2)}});
        return series;
      }()):[]),
      // ── SuperTrend（超级趋势）：ST 阶梯虚线 + 空头(绿)↔实体上沿 / 多头(红)↔实体下沿 半透明填充 ──
      // 配色 A 股：多头=红(#f85149) / 空头=绿(#3fb950)
      ...(supertrendData&&supertrendData.length?(function(){
        const stMap={}, dirMap={};
        supertrendData.forEach(d=>{
          if(d.SUPERTREND!==null && d.SUPERTREND!==undefined) stMap[d.date]=d.SUPERTREND;
          if(d.SUPERTREND_DIR!==null && d.SUPERTREND_DIR!==undefined) dirMap[d.date]=Math.round(d.SUPERTREND_DIR);
        });
        const stPts=dates.map(date=>{
          const v=stMap[date], dir=dirMap[date];
          if(v!==undefined && dir!==undefined) return [date, v, dir];
          return null;
        }).filter(Boolean);
        const runs=[]; let cur=null;
        for(const pt of stPts){
          if(!cur || pt[2]!==cur.dir){ if(cur) runs.push(cur); cur={dir:pt[2],pts:[pt]}; }
          else cur.pts.push(pt);
        }
        if(cur) runs.push(cur);
        for(let j=1;j<runs.length;j++){ runs[j].pts=[runs[j-1].pts[runs[j-1].pts.length-1], ...runs[j].pts]; }
        const series=[];
        for(const run of runs){
          const col=run.dir===1?'#f85149':'#3fb950';
          series.push({name:'SuperTrend',type:'line',data:run.pts,symbol:'none',
            step:'start', lineStyle:{color:col,width:2,type:'dashed'},connectNulls:true,z:11,
            tooltip:{formatter:p=>'SuperTrend<br/>'+p.value[0]+'<br/>'+Number(p.value[1]).toFixed(2)}});
        }
        // 空头段(dir=-1)：在绿色虚线(ST,贴在价上) 与 K线实体上沿 max(open,close) 之间画绿色半透明填充
        // 用堆叠面积实现：透明基线=实体上沿, 绿色填充区=ST↔实体上沿(厚度)。仅空头段有值, 多头段断开。
        const downBase=dates.map(date=>{
          const dd=dirMap[date], s=stMap[date];
          if(dd===-1 && s!==undefined){ const di=d2i[date], o=data[di].open, c=data[di].close; return [date, Math.max(o,c)]; }
          return [date, '-'];
        });
        const downArea=dates.map(date=>{
          const dd=dirMap[date], s=stMap[date];
          if(dd===-1 && s!==undefined){ const di=d2i[date], o=data[di].open, c=data[di].close, b=Math.max(o,c); return [date, Math.abs(s-b)]; }
          return [date, '-'];
        });
        series.push({name:'ST空头下界',type:'line',data:downBase,stack:'stdown',symbol:'none',step:'start',lineStyle:{opacity:0},areaStyle:{opacity:0},silent:true,z:3});
        series.push({name:'ST空头填充',type:'line',data:downArea,stack:'stdown',symbol:'none',step:'start',lineStyle:{opacity:0},areaStyle:{color:'rgba(63,185,80,0.22)'},silent:true,z:3});
        // 多头段(dir=1)：在红色虚线(ST,贴在价下) 与 K线实体下沿 min(open,close) 之间画红色半透明填充
        // 与绿侧对称用正面积堆叠：透明基线=ST(支撑线), 红色填充区=实体下沿−ST(正值→向上厚度)。
        // 注意必须用正值堆叠(同绿侧), 不能用负值(负值堆叠 ECharts 不渲染, 红带会消失)。
        // 仅多头段有值(stMap 缺失则跳过), 空头段置 '-' 断开。轴已被锁在 [K∪ST] 内, base=ST 不会压扁 K 线。
        const upBase=dates.map(date=>{
          const dd=dirMap[date], s=stMap[date];
          if(dd===1 && s!==undefined){ return [date, s]; }
          return [date, '-'];
        });
        const upArea=dates.map(date=>{
          const dd=dirMap[date], s=stMap[date];
          if(dd===1 && s!==undefined){ const di=d2i[date], o=data[di].open, c=data[di].close, lo=Math.min(o,c); return [date, lo - s]; }
          return [date, '-'];
        });
        series.push({name:'ST多头下界',type:'line',data:upBase,stack:'stup',symbol:'none',step:'start',lineStyle:{opacity:0},areaStyle:{opacity:0},silent:true,z:3});
        series.push({name:'ST多头填充',type:'line',data:upArea,stack:'stup',symbol:'none',step:'start',lineStyle:{opacity:0},areaStyle:{color:'rgba(248,81,73,0.22)'},silent:true,z:3});
        return series;
      }()):[])
  ];
  // 主图 y 轴范围只由 K 线本身(最高/最低)决定：避免叠加指标(尤其 SuperTrend 的 ST 线/填充)
  // 把轴上下撑大、导致 K 线被压扁、上下留大量空白。ST 线/填充仍画在同一轴上(像素对齐)，
  // 超出 K 线范围的部分由图表边界自然裁掉——K 线恢复饱满；且 ST 通常落在 K 线高低区间内、基本不被裁。
  let _yLo=Infinity,_yHi=-Infinity;
  for(const _d of data){ if(_d.low<_yLo)_yLo=_d.low; if(_d.high>_yHi)_yHi=_d.high; }
  let _yMin,_yMax;
  if(isFinite(_yLo)&&isFinite(_yHi)&&_yHi>_yLo){
    const _kspan=_yHi-_yLo;
    // ST 线恒贴着价格（仅 ATR×3 量级偏离）；把 ST 超出 K 线的部分钳制在 K 跨度的 15% 以内：
    // 既保证 ST/红绿带完整可见，又从结构上杜绝「轴被 ST 撑爆 → K 线压扁」（分钟线/重加时 ST 范围偶偏大）。
    let _extra=0;
    if(supertrendData&&supertrendData.length){
      for(const _d of supertrendData){ const _v=_d.SUPERTREND; if(_v!==null&&_v!==undefined){ const _d2=Math.max(_yLo-_v,_v-_yHi); if(_d2>_extra)_extra=_d2; } }
    }
    _extra=Math.min(_extra,_kspan*0.15);
    const _pad=Math.max(_kspan*0.06,_extra);
    _yMin=_yLo-_pad; _yMax=_yHi+_pad;
  }
  chartKline.setOption({
    backgroundColor:'#0d1117',animation:false,
    tooltip:{
      trigger:'axis',
      axisPointer:{type:'cross'},
      backgroundColor:'#161b22',
      borderColor:'#30363d',
      textStyle:{color:'#e6edf3',fontSize:12},
      // K线 4 个价（开/收/低/高）+ 叠加的均线类指标（统一 2 位小数）
      formatter:function(params){
        if(!params || !Array.isArray(params) || !params.length)return '';
        const xs=params[0].axisValue;
        const cdl=params.find(p=>p.seriesType==='candlestick');
        let html='<div style="margin-bottom:4px;color:#8b949e;">'+xs+'</div>';
        if(cdl && cdl.dataIndex!==undefined){
          const d=currentKlineData[cdl.dataIndex];
          if(d){
            html+='<div>开 <span style="float:right;margin-left:18px;">'+Number(d.open).toFixed(2)+'</span></div>'
              +'<div>收 <span style="float:right;margin-left:18px;color:'+(d.close>=d.open?'#f85149':'#3fb950')+';">'+Number(d.close).toFixed(2)+'</span></div>'
              +'<div>低 <span style="float:right;margin-left:18px;">'+Number(d.low).toFixed(2)+'</span></div>'
              +'<div>高 <span style="float:right;margin-left:18px;">'+Number(d.high).toFixed(2)+'</span></div>';
          }
        }
        // 叠加到 K 线的均线类指标（OV 列表中的 line）
        for(const p of params){
          if(p.seriesName==='SuperTrend')continue;   // 超级趋势线单独用自带 tooltip 渲染
          if(p.seriesType!=='line'||p.data==null)continue;
          const raw=Array.isArray(p.data)?p.data[1]:p.data;
          const v=raw==null?'':Number(raw).toFixed(2);
          const color=p.color||'#8b949e';
          html+='<div><span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:'+color+';margin-right:6px;vertical-align:middle;"></span>'+p.seriesName+' <span style="float:right;margin-left:18px;">'+v+'</span></div>';
        }
        return html;
      }
    },
    legend:{top:2,right:70,textStyle:{color:'#8b949e',fontSize:11},data:ov.map(s=>s.name)},
    grid:{left:'60px',right:'60px',top:'12px',bottom:'48px'},
    xAxis:{type:'category',data:dates,axisLine:{lineStyle:{color:'#30363d'}},axisLabel:{color:'#8b949e',fontSize:11},splitLine:{show:false}},
    yAxis:{type:'value',position:'right',min:_yMin,max:_yMax,axisLine:{lineStyle:{color:'#30363d'}},axisLabel:{color:'#8b949e',fontSize:11},splitLine:{lineStyle:{color:'#21262d'}}},
    dataZoom:makeDataZoom(),
    series:seriesList
  },{replaceMerge:['series','legend']});
  // 按当前缩放窗口精修 y 轴（避免重加指标/刷新时 K 线压扁）
  recomputeKlineYAxis();
}

function buildOverlay(klineData){
  const dates=klineData.map(d=>d.date);
  const series=[];
  const colors=['#58a6ff','#f0883e','#bc8cff','#56d364','#e3b341'];
  let ci=0;
  const maInvOverlayNames=new Set();
  for(const ind of addedIndicators){
    // ── MA_INVERSE：把其“选择的均线”叠加到 K 线主图（分位仍在独立附图）──
    if(ind.name==='MA_INVERSE'){
      if(ind.data && ind.data[0] && ('MA_LINE' in ind.data[0])){
        const m={};for(const row of ind.data)m[row.date]=row;
        const vals=dates.map(d=>m[d]?m[d]['MA_LINE']??null:null);
        const mt=(ind.params.ma_type||'MA').toUpperCase();
        const N=ind.params.N||20;
        let nm=`均线(${mt}${N})`;
        if(mt==='IIR'||mt==='ONE_EURO'){ const b=ind.params.beta!=null?ind.params.beta:(mt==='ONE_EURO'?0.05:0.25); nm=`均线(${mt}${N},β${Number(b)})`; }
        else if(mt==='JMA'){ nm=`均线(${mt}${N},φ${ind.params.phase||0})`; }
        // 同一根均线可能被“高斯 / 非参”两个分位实例同时引用，主图只画一次
        if(!maInvOverlayNames.has(nm)){
          maInvOverlayNames.add(nm);
          series.push({name:nm,type:'line',data:vals,smooth:false,symbol:'none',
            lineStyle:{width:1.8,color:'#ffd166'},itemStyle:{color:'#ffd166'},z:10});
        }
      }
      continue;
    }
    if(!['MA','EMA','BOLL','IIR','ONE_EURO','JMA','DONCHIAN'].includes(ind.name))continue;
    const m={};for(const row of ind.data)m[row.date]=row;
    // 收集所有非空 key（不依赖 ind.data[0]，避免空行导致丢失列）
    const keys=new Set();
    for(const row of ind.data){
      for(const k of Object.keys(row||{})){
        if(k!=='date'&&k!=='close')keys.add(k);
      }
    }
    const isDon = ind.name==='DONCHIAN';
    for(const key of keys){
      const vals=dates.map(d=>m[d]?m[d][key]??null:null);
      let color, ltype='solid', lw=1.5;
      if(isDon){
        // 唐奇安通道：统一配色，中轨实线、上下轨虚线
        color='#d2a8ff';
        if(key.includes('DC_UP_')||key.includes('DC_LOW_')) ltype='dashed';
      } else {
        color=colors[ci%colors.length];
      }
      series.push({name:key,type:'line',data:vals,smooth:false,symbol:'none',lineStyle:{width:lw,type:ltype,color:color},itemStyle:{color:color},z:10});
      ci++;
    }
  }
  return series;
}

function renderKlineOverlay(){if(currentKlineData.length)renderKline(currentKlineData,currentStockName||currentCode,currentSignals);}

function renderVolume(data){
  const dates=data.map(d=>d.date);
  const vols=data.map(d=>({value:d.volume,itemStyle:{color:d.close>=d.open?'#f85149':'#3fb950'}}));

  const series=[{type:'bar',data:vols,name:'成交量',barWidth:'95%'}];

  // 放量箭头：当日成交量 >= 前一日 1.4 倍时，在成交量柱顶部标记三角形箭头
  const surgeFlags=data.map((d,i)=>{
    if(i===0||!d.volume||!data[i-1].volume)return null;
    if(d.volume>=data[i-1].volume*1.4)
      return {value:d.volume,itemStyle:{color:d.close>=d.open?'#f85149':'#3fb950'}};
    return null;
  });
  series.push({
    name:'放量(1.4x)',type:'scatter',data:surgeFlags,
    symbol:'triangle',symbolSize:14,symbolRotate:180,
    symbolOffset:[0,'-70%'],zlevel:1,silent:true,
    tooltip:{trigger:'item',formatter:p=>p.value>=1e8?(p.value/1e8).toFixed(1)+'亿':p.value>=1e4?(p.value/1e4).toFixed(0)+'万':p.value}
  });

  // 叠加VOL均线：只取 VOL_MA* 开头的 key
  const volIndicators=addedIndicators.filter(i=>i.name==='VOL');
  if(volIndicators.length>0){
    const VOL_MA_COLORS=['#58a6ff','#f0883e','#bc8cff','#56d364','#e3b341'];
    let ci=0;
    for(const ind of volIndicators){
      if(!Array.isArray(ind.data)||ind.data.length===0)continue;
      // 明确收集所有 VOL_MA 开头的 key（防漏/防多余）
      const keys=Object.keys(ind.data[0]).filter(k=>k!=='date' && k!=='volume' && k.startsWith('VOL_MA'));
      const dateMap={};
      for(const row of ind.data)dateMap[row.date]=row;
      for(const key of keys){
        const vals=dates.map(d=>dateMap[d]?dateMap[d][key]??null:null);
        series.push({
          name:key,
          type:'line',
          data:vals,
          smooth:false,
          symbol:'none',
          lineStyle:{width:1.5,color:VOL_MA_COLORS[ci%VOL_MA_COLORS.length]},
          itemStyle:{color:VOL_MA_COLORS[ci%VOL_MA_COLORS.length]},
          yAxisIndex:0
        });
        ci++;
      }
    }
  }

  chartVolume.clear();
  chartVolume.setOption({
    backgroundColor:'#0d1117',animation:false,
    tooltip:{trigger:'axis',backgroundColor:'#161b22',borderColor:'#30363d',textStyle:{color:'#e6edf3',fontSize:11}},
    legend:{top:2,right:70,textStyle:{color:'#8b949e',fontSize:11},data:series.map(s=>s.name)},
    grid:{left:'60px',right:'60px',top:series.length>1?'28px':'4px',bottom:'48px'},
    xAxis:{type:'category',data:dates,axisLine:{lineStyle:{color:'#30363d'}},axisLabel:{color:'#8b949e',fontSize:10},splitLine:{show:false}},
    yAxis:{type:'value',position:'right',scale:true,axisLabel:{color:'#8b949e',fontSize:10,formatter:v=>v>=1e8?(v/1e8).toFixed(1)+'亿':v>=1e4?(v/1e4).toFixed(0)+'万':v},splitLine:{lineStyle:{color:'#21262d'}}},
    dataZoom:[{type:'slider',xAxisIndex:0,start:sharedZoom.start,end:sharedZoom.end,show:false},{type:'inside',xAxisIndex:0}],
    series
  });
}

/* 策略条件 */
// ⚠️ 必须显式声明，否则首次 addCondition 会执行 undefined['buy'] → TypeError 崩溃
let condIdCounter = 0;
const allConditions = { buy: [], sell: [] };
function addCondition(side){const id=condIdCounter++;allConditions[side].push({id,type:'',params:{},side});renderConditions(side);}
function removeCondition(id,side){allConditions[side]=allConditions[side].filter(c=>c.id!==id);renderConditions(side);}

function renderConditions(side){
  const container=document.getElementById(side==='buy'?'buyConditions':'sellConditions');
  const conds=allConditions[side];
  container.innerHTML=conds.map(c=>{
    const opts=side==='buy'?
      [['ma_cross_golden','MA金叉'],['ma_slope_gt','MA斜率>'],['macd_cross_golden','MACD金叉'],['macd_bar_gt','MACD柱>']]:
      [['ma_cross_dead','MA死叉'],['ma_slope_lt','MA斜率<'],['macd_cross_dead','MACD死叉'],['macd_bar_local_max','MACD柱顶'],['macd_bar_local_min','MACD柱底']];
    const optHtml=opts.map(([v,l])=>'<option value="'+v+'"'+(c.type===v?' selected':'')+'>'+l+'</option>').join('');
    const cid=c.id, s=side;
    return'<div class="cond-card" id="cond-'+cid+'"><span class="cond-remove" onclick="removeCondition('+cid+',\''+s+'\')">x</span><div><select onchange="onCondTypeChange('+cid+',\''+s+'\',this.value)"><option value="">-- 选择条件 --</option>'+optHtml+'</select></div><div id="cond-params-'+cid+'">'+renderCondParams(c)+'</div></div>';
  }).join('');
}

function renderCondParams(c){
  if(!c.type)return '';
  let h='<div style="display:flex;flex-wrap:wrap;gap:6px;align-items:center;">';
  const cid=c.id;
  if(c.type==='ma_cross_golden'||c.type==='ma_cross_dead'){
    h+='<label class="cond-label">快:</label><input type="number" class="cond-param" data-id="'+cid+'" data-param="fast_period" value="'+(c.params.fast_period||5)+'" style="width:45px">';
    h+='<label class="cond-label">慢:</label><input type="number" class="cond-param" data-id="'+cid+'" data-param="slow_period" value="'+(c.params.slow_period||20)+'" style="width:45px">';
  }else if(c.type==='ma_slope_gt'||c.type==='ma_slope_lt'){
    h+='<label class="cond-label">周期:</label><input type="number" class="cond-param" data-id="'+cid+'" data-param="period" value="'+(c.params.period||20)+'" style="width:45px">';
    h+='<label class="cond-label">阈值:</label><input type="number" class="cond-param" data-id="'+cid+'" data-param="threshold" value="'+(c.params.threshold||0)+'" step="0.1" style="width:55px">';
  }else if(c.type==='macd_bar_gt'){
    h+='<label class="cond-label">阈值:</label><input type="number" class="cond-param" data-id="'+cid+'" data-param="threshold" value="'+(c.params.threshold||0)+'" step="0.001" style="width:65px">';
  }else if(c.type==='macd_bar_local_max'||c.type==='macd_bar_local_min'){
    h+='<label class="cond-label">窗口:</label><input type="number" class="cond-param" data-id="'+cid+'" data-param="window" value="'+(c.params.window||2)+'" style="width:45px">';
  }
  h+='</div>';
  return h;
}

function onCondTypeChange(id,side,newType){
  const cond=allConditions[side].find(c=>c.id===id);
  if(!cond)return;
  cond.type=newType;cond.params={};
  if(newType==='ma_cross_golden'||newType==='ma_cross_dead'){cond.params={fast_period:5,slow_period:20};}
  else if(newType==='ma_slope_gt'||newType==='ma_slope_lt'){cond.params={period:20,threshold:0};}
  else if(newType==='macd_cross_golden'||newType==='macd_cross_dead'){cond.params={fast:12,slow:26,signal:9};}
  else if(newType==='macd_bar_gt'){cond.params={threshold:0};}
  else if(newType==='macd_bar_local_max'||newType==='macd_bar_local_min'){cond.params={window:2};}
  renderConditions(side);
}

function onCondParamChange(id,key,value){
  for(const side of['buy','sell']){
    const cond=allConditions[side].find(c=>c.id===id);
    if(cond){cond.params[key]=value;break;}
  }
}

/* 回测 V2 */
async function runBacktestV2(){
  if(!currentCode)return toast('请先加载K线数据','error');
  const buyConds=allConditions.buy.map(c=>Object.assign({type:c.type},c.params));
  const sellConds=allConditions.sell.map(c=>Object.assign({type:c.type},c.params));
  if(!buyConds.length&&!sellConds.length)return toast('请至少添加一条条件','error');
  const start=document.getElementById('startDateInput').value.trim(),end=document.getElementById('endDateInput').value.trim();
  showLoading('运行组合策略回测...');
  try{
    const reqBody={code:currentCode,buy_conditions:buyConds,sell_conditions:sellConds,start_date:start||null,end_date:end||null,limit:currentLimit,adjust:currentAdjust};
    const json=await fetchJSON(API+'/api/backtest',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(reqBody)});
    if(json.error)return toast(json.error,'error');
    currentSignals=json.signals||[];
    if(json.name)currentStockName=json.name;
    renderKline(currentKlineData,currentStockName||currentCode,currentSignals);
    renderVolume(currentKlineData);
    renderMetrics(json.metrics,json.name||currentCode);
    renderEquityChart(json.equity,json.signals);
    toast((json.name||currentCode)+' 回测完成','success');
  }catch(e){toast(e.message,'error');}finally{hideLoading();}
}

function renderMetrics(m,name){
  const grid=document.getElementById('metricsGrid');
  grid.style.display='grid';
  const bhReturn=m.buy_hold_return??0;
  const items=[
    {label:'股票',val:name||'','cls':'neutral'},
    {label:'总收益率',val:(m.total_return??0).toFixed(2)+'%',cls:(m.total_return>=0?'pos':'neg')},
    {label:'资产终值',val:'¥'+(m.final_value??0).toLocaleString('zh-CN',{minimumFractionDigits:2}),cls:'neutral'},
    {label:'年化收益',val:(m.annual_return??0).toFixed(2)+'%',cls:(m.annual_return>=0?'pos':'neg')},
    {label:'最大回撤',val:(m.max_drawdown??0).toFixed(2)+'%',cls:'neg'},
    {label:'夏普比率',val:(m.sharpe_ratio??0).toFixed(3),cls:'neutral'},
    {label:'卡玛比率',val:(m.calmar_ratio??0).toFixed(3),cls:'neutral'},
    {label:'胜率',val:(m.win_rate??0).toFixed(2)+'%',cls:(m.win_rate>=50?'pos':'neg')},
    {label:'盈亏比',val:(m.avg_pnl_pct??0).toFixed(3),cls:'neutral'},
    {label:'交易次数',val:(m.total_trades??0)+'笔',cls:'neutral'},
    {label:'买入持有',val:bhReturn.toFixed(2)+'%',cls:(bhReturn>=0?'pos':'neg')}
  ];
  grid.innerHTML=items.map(i=>'<div class="metric-card"><div class="metric-label">'+i.label+'</div><div class="metric-val '+i.cls+'">'+i.val+'</div></div>').join('');
}

function renderEquityChart(equity,buyHoldEquity){
  if(!equity||!equity.length){console.warn('renderEquityChart: equity为空',equity);return;}
  if(!chartEquity){console.error('chartEquity 未初始化!');return;}
  const el=document.getElementById('chart-equity');
  el.style.display='block';
  let vals=equity.map(d=>d.equity);
  const equityDates=equity.map(d=>d.date);
  const series=[{name:'策略净值',type:'line',data:vals,smooth:false,symbol:'none',lineStyle:{width:2,color:'#58a6ff'},areaStyle:{color:{type:'linear',x:0,y:0,x2:0,y2:1,colorStops:[{offset:0,color:'rgba(88,166,255,.25)'},{offset:1,color:'rgba(88,166,255,0)'}]}}}];
  if(buyHoldEquity&&buyHoldEquity.length){
    series.push({name:'买入持有',type:'line',data:buyHoldEquity.map(d=>d.equity),smooth:false,symbol:'none',lineStyle:{width:1,color:'#8b949e',type:'dashed'}});
  }
  chartEquity.resize();
  chartEquity.setOption({
    backgroundColor:'#0d1117',animation:false,
    title:{text:'策略净值曲线',textStyle:{color:'#8b949e',fontSize:13},left:12,top:6},
    tooltip:{trigger:'axis',backgroundColor:'#161b22',borderColor:'#30363d',textStyle:{color:'#e6edf3',fontSize:11}},
    legend:{top:2,right:70,textStyle:{color:'#8b949e',fontSize:11},data:series.map(s=>s.name)},
    grid:{left:'70px',right:'60px',top:'40px',bottom:'48px'},
    xAxis:{type:'category',data:equityDates,axisLine:{lineStyle:{color:'#30363d'}},axisLabel:{color:'#8b949e',fontSize:10},splitLine:{show:false}},
    yAxis:{type:'value',position:'right',scale:true,axisLabel:{color:'#8b949e',fontSize:11},splitLine:{lineStyle:{color:'#21262d'}}},
    dataZoom:[{type:'slider',xAxisIndex:0,start:sharedZoom.start,end:sharedZoom.end,show:false},{type:'inside',xAxisIndex:0}],
    series:series
  },true);
}

/* 盘后数据下载 */
let _dlAdjust = null;
let _dlTimer = null;
let _dlRunning = false;

/* 启动 */
document.addEventListener('DOMContentLoaded',()=>{
  // 前端版本徽标：确认浏览器实际加载的是哪份 main.js（避免缓存旧版误以为没改）
  console.log('[hqaiquant] 前端版本', APP_VERSION);
  try{var __h1=document.querySelector('.header h1');if(__h1)__h1.insertAdjacentHTML('beforeend',' <span style="font-size:12px;font-weight:400;color:#888;">'+APP_VERSION+'</span>');}catch(e){}
  initCharts();
  // 预填通达信 vipdoc 目录（若存在已保存配置则覆盖默认值）
  fillTdxRootIfEmpty();
  // 默认数据源使用通达信 vipdoc（项目实际行情在 vipdoc，离线CSV默认无数据）
  switchDataSource('tdx');
  // 自动加载（用于分享链接 / 截图校验）：?auto=CHAN&code=sh600000
  const _u=new URLSearchParams(location.search);
  const _auto=_u.get('auto');
  if(_auto){
    const _c=_u.get('code');
    if(_c){const _ci=document.getElementById('stockCodeInput');if(_ci)_ci.value=_c;}
  }
  // 初始化未选择任何标的时，默认显示上证指数（sh000001）
  if(!document.getElementById('stockCodeInput').value.trim()){
    document.getElementById('stockCodeInput').value='sh000001';
  }
  loadKline();
  if(_auto){
    const _names=_auto.split(',');
    setTimeout(()=>{_names.forEach(n=>{try{addIndicator(n);}catch(e){console.error('[auto]',e);}});},2600);
  }
  // 初始化 MA_SLOPE 均线类型切换事件
  document.querySelectorAll('input[name="slope-ma"]').forEach(radio => {
    radio.addEventListener('change', onSlopeMaTypeChange);
  });
  onSlopeMaTypeChange();
  document.addEventListener('input',function(e){
    if(e.target.classList.contains('cond-param')){
      var id=parseInt(e.target.dataset.id);
      var key=e.target.dataset.param;
      var v=parseFloat(e.target.value);
      if(!isNaN(v))onCondParamChange(id,key,v);
    }
  });
});

/* 策略选择 */
function selectStrategy(strategy) {
  currentStrategy = strategy;
  document.querySelectorAll('.strategy-btn').forEach(btn => {
    btn.classList.toggle('active', btn.textContent.includes(strategy === 'macd' ? 'MACD' : strategy));
  });
}

/* BOMA 策略回测 */
async function runBomaBacktest() {
  if (!currentCode) return toast('请先选择股票', 'error');

  // 重新加载全量K线数据（确保和回测数据范围一致）
  showLoading('正在加载全量K线数据...');
  try {
    let url = API + '/api/kline/' + encodeURIComponent(currentCode) + '?adjust=' + currentAdjust + '&limit=0' + '&source=' + currentSource + '&period=' + currentPeriod;
    const _s = document.getElementById('startDateInput').value.trim();
    const _e = document.getElementById('endDateInput').value.trim();
    if (_s) url += '&start_date=' + _s;
    if (_e) url += '&end_date=' + _e;
    const _j = await fetchJSON(url);
    currentKlineData = _j.data;
    currentStockName = _j.name || '';
  } catch(e) {
    toast('加载K线数据失败: ' + e.message, 'error');
    hideLoading();
    return;
  }
  hideLoading();

  const macdFast   = parseInt(document.getElementById('param-boma-fast').value) || 12;
  const macdSlow   = parseInt(document.getElementById('param-boma-slow').value) || 26;
  const macdSignal = parseInt(document.getElementById('param-boma-signal').value) || 9;
  const macdMaType  = document.getElementById('param-boma-macd-ma-type').value;
  const macdAtrNorm = document.getElementById('param-boma-atr-norm').checked;
  const maType    = document.getElementById('param-boma-ma-type').value;
  const maPeriod   = parseInt(document.getElementById('param-boma-ma-period').value) || 200;

  const start = document.getElementById('startDateInput').value.trim() || '2023-01-01';  // 默认从2023-01-01开始（和search()一致）
  const end   = document.getElementById('endDateInput').value.trim();

  showLoading('正在运行BOMA策略回测...');

  try {
    const reqBody = {
      code: currentCode,
      macd_fast: macdFast,
      macd_slow: macdSlow,
      macd_signal: macdSignal,
      macd_ma_type: macdMaType,
      macd_atr_norm: macdAtrNorm,
      ma_type: maType,
      ma_period: maPeriod,
      backtest_start: start || '2023-01-01',  // 回测起始日期（和最优参数搜索一致）
      start_date: start || null,  // K线数据起始日期（可选）
      end_date: end || null,
      limit: 0,  // BOMA 回测必须加载全部数据（和 search() 一致）
      adjust: currentAdjust,
      source: currentSource
    };

    const json = await fetchJSON(API + '/api/backtest/boma', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(reqBody)
    });

    if (json.error) return toast(json.error, 'error');

    currentSignals = json.signals || [];
    if (json.name) currentStockName = json.name;

    // 清除已有的策略指标
    addedIndicators = addedIndicators.filter(i =>
      !i.key || !i.key.includes('_strategy')
    );

    // 从 signals 中构建 MACD 指标数据
    if (json.signals && json.signals.length > 0) {
      const macdData = json.signals.map(s => ({
        date: s.date,
        DIF: s.DIF,
        DEA: s.DEA,
        MACD: s.MACD_BAR
      }));
      addedIndicators.push({
        name: 'MACD',
        params: { fast: macdFast, slow: macdSlow, signal: macdSignal, ma_type: macdMaType, atr_norm: macdAtrNorm },
        data: macdData,
        key: 'MACD_strategy'
      });
    }

    // 从 signals 中构建均线指标数据
    const maCol = ['EMA','MA'].includes(maType)
      ? maType + maPeriod
      : maType + '_' + maPeriod;
    if (json.signals && json.signals.length > 0 && json.signals[0][maCol] !== undefined) {
      const maData = json.signals.map(s => ({
        date: s.date,
        [maType === 'EMA' ? 'EMA' : maType === 'MA' ? 'MA' : maType]: s[maCol]
      }));
      // 找到正确的键名
      const maKey = Object.keys(maData[0]).filter(k => k !== 'date')[0];
      addedIndicators.push({
        name: maType,
        params: { periods: [maPeriod] },
        data: maData,
        key: maType + '_strategy'
      });
    }

    updateAddedList();

    // 显示绩效指标
    displayMetrics(json.metrics, json.name || currentCode);

    // 渲染K线（带买卖信号 + 均线叠加）
    renderKline(currentKlineData, currentStockName || currentCode, currentSignals);

    // 渲染MACD指标窗口
    renderIndicatorWindow('MACD');

    // 渲染净值曲线
    renderEquityChart(json.equity, json.buy_hold_equity);

    toast((json.name || currentCode) + ' 回测完成', 'success');
  } catch (e) {
    toast('回测失败: ' + e.message, 'error');
  } finally {
    hideLoading();
  }
}

/* BOMA 最优参数搜索 */
async function runBomaOptimize() {
  if (!currentCode) return toast('请先选择股票', 'error');

  showLoading('正在搜索最优参数（约10秒）...');
  try {
    // 【修复】读取数据管理界面的开始日期和结束日期
    const startDate = document.getElementById('startDateInput')?.value || '2023-01-01';
    const endDate = document.getElementById('endDateInput')?.value || '';
    
    const json = await fetchJSON(API + '/api/backtest/boma/optimize', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        code: currentCode,
        backtest_start: startDate,
        end_date: endDate,
        top_n: 5,
        source: currentSource   // 必须显式传 tdx（否则后端默认 csv 无数据→空DataFrame→KeyError 'date'）
      })
    });

    if (json.error) return toast(json.error, 'error');

    // 保存 top_results 到全局变量
    window.bomaTopResults = json.top_results || [];

    // 填充下拉列表
    const select = document.getElementById('boma-top-select');
    select.innerHTML = '<option value="">-- 请选择最优参数 --</option>';
    window.bomaTopResults.forEach((r, idx) => {
      const p = r["策略参数"];
      const label = `#${idx+1} 收益${r["收益"]}% 回撤${r["回撤"]}% 交易${r["交易次数"]}笔`;
      const opt = document.createElement('option');
      opt.value = JSON.stringify(p);
      opt.textContent = label;
      select.appendChild(opt);
    });

    // 【修复】添加下拉列表的 change 事件处理函数（选择不同参数时自动运行回测）
    // 用 onchange 赋值（覆盖旧 handler），避免每次 optimize 都叠加一个 change 监听
    select.onchange = async function() {
      const val = this.value;
      if (!val) return;
      
      // 找到选中的结果
      const idx = this.selectedIndex - 1;
      const result = window.bomaTopResults ? window.bomaTopResults[idx] : null;
      
      if (result) {
        // 更新输入框
        const p = result["策略参数"];
        document.getElementById('param-boma-fast').value   = p["MACD_fast"];
        document.getElementById('param-boma-slow').value   = p["MACD_slow"];
        document.getElementById('param-boma-signal').value = p["MACD_signal"];
        document.getElementById('param-boma-macd-ma-type').value = p["MACD_ma_type"];
        document.getElementById('param-boma-atr-norm').checked  = p["MACD_atr_norm"];
        document.getElementById('param-boma-ma-type').value = p["均线类型"];
        document.getElementById('param-boma-ma-period').value = p["均线周期"][0];
        
        // 【关键】自动运行回测
        toast('参数已更新，正在运行回测...', 'info');
        await runBomaBacktest();
      }
    }

    // 显示下拉列表
    document.getElementById('boma-optimize-section').style.display = 'block';

    // 【关键】自动选择 Top1 并立即显示回测结果
    select.value = JSON.stringify(window.bomaTopResults[0]["策略参数"]);
    await displayBomaBacktestResult(window.bomaTopResults[0]);

    toast('最优参数搜索完成！已显示 Top1 结果，可在下拉列表选择其他参数', 'success');
  } catch (e) {
    toast('最优参数搜索失败: ' + e.message, 'error');
  } finally {
    hideLoading();
  }
}

/* 显示 BOMA 回测结果（绩效指标 + K线买卖点 + MACD窗口 + 净值曲线） */
async function displayBomaBacktestResult(result) {
  const p = result["策略参数"];

  // 1. 将参数填充到输入框（MACD + 均线）
  document.getElementById('param-boma-fast').value   = p["MACD_fast"];
  document.getElementById('param-boma-slow').value   = p["MACD_slow"];
  document.getElementById('param-boma-signal').value = p["MACD_signal"];
  document.getElementById('param-boma-macd-ma-type').value = p["MACD_ma_type"];
  document.getElementById('param-boma-atr-norm').checked  = p["MACD_atr_norm"];
  document.getElementById('param-boma-ma-type').value = p["均线类型"];
  document.getElementById('param-boma-ma-period').value = p["均线周期"][0];

      // 2. 【关键】重新加载全量K线数据（从第一根K线开始，确保指标计算正确）
      showLoading('正在加载回测结果...');
      try {
        if (!currentCode) { hideLoading(); return toast('请先选择股票', 'error'); }
        
        // 加载全量K线数据（不传 start_date，从第一根K线开始）
        let klineUrl = API + '/api/kline/' + encodeURIComponent(currentCode) + '?adjust=' + currentAdjust + '&limit=0' + '&source=' + currentSource + '&period=' + currentPeriod;
        const _j = await fetchJSON(klineUrl);
        currentKlineData = _j.data;
        if (_j.name) currentStockName = _j.name;
        
        // 【关键】切片到回测区间
        const _start = result["回测开始日期"];
        const _end = result["回测结束日期"] || "2099-12-31";
        
        // 切片K线数据（只保留回测区间）
        currentKlineData = currentKlineData.filter(d => d.date >= _start && d.date <= _end);
        
        // 切片signals数据（只保留回测区间的信号）
        // 【注意】不直接修改 result["signals"]，因为它是 window.bomaTopResults 的引用
        const signalsFull = result["signals"] || [];
        const signals = signalsFull.filter(s => s.date >= _start && s.date <= _end);
        
        // 3. 从 result 中提取其他数据
        const equity = (result["equity"] || []).filter(e => e.date >= _start && e.date <= _end);
        const buyHoldEquity = (result["buy_hold_equity"] || []).filter(e => e.date >= _start && e.date <= _end);
        const metrics = {
          "total_return": result["收益"],
          "max_drawdown": result["回撤"],
          "annual_return": result["年化"],
          "sharpe_ratio": result["夏普"],
          "calmar_ratio": result["卡玛"],
          "win_rate": result["胜率"],
          "total_trades": result["交易次数"],
          "avg_hold_days": result["平均持仓天数"],
          "final_value": result["最终权益"],
          "buy_hold_return": result["买入持有收益"],
          "buy_hold_drawdown": result["买入持有回撤"],
          "start_date": result["回测开始日期"],
          "end_date": result["回测结束日期"],
        };
        
        // 4. 保存信号数据
        currentSignals = signals;

    // 4. 清除已有的策略指标和同名的普通指标
    //    确保只显示当前策略的指标（避免多个同名指标冲突）
    const strategyIndNames = ['MACD', p["均线类型"]];
    addedIndicators = addedIndicators.filter(i =>
      !(i.key && i.key.includes('_strategy')) && !strategyIndNames.includes(i.name)
    );

    // 5. 从 signals 中构建 MACD 指标数据
    if (signals && signals.length > 0) {
      const macdData = signals.map(s => ({
        date: s.date,
        DIF: s.DIF,
        DEA: s.DEA,
        MACD: s.MACD_BAR
      }));
      addedIndicators.push({
        name: 'MACD',
        params: { fast: p["MACD_fast"], slow: p["MACD_slow"], signal: p["MACD_signal"], ma_type: p["MACD_ma_type"], atr_norm: p["MACD_atr_norm"] },
        data: macdData,
        key: 'MACD_strategy'
      });
    }

    // 6. 从 signals 中构建均线指标数据
    const maCol = ['EMA','MA'].includes(p["均线类型"])
      ? p["均线类型"] + p["均线周期"][0]
      : p["均线类型"] + '_' + p["均线周期"][0];
    if (signals && signals.length > 0 && signals[0][maCol] !== undefined) {
      const maData = signals.map(s => ({
        date: s.date,
        [p["均线类型"] === 'EMA' ? 'EMA' : p["均线类型"] === 'MA' ? 'MA' : p["均线类型"]]: s[maCol]
      }));
      const maKey = Object.keys(maData[0]).filter(k => k !== 'date')[0];
      addedIndicators.push({
        name: p["均线类型"],
        params: { periods: [p["均线周期"][0]] },
        data: maData,
        key: p["均线类型"] + '_strategy'
      });
    }

    updateAddedList();

    // 7. 显示绩效指标
    displayMetrics(metrics, currentCode);

    // 8. 保存 equity 数据到全局变量（用于指标窗口渲染）
    window.currentEquityData = equity || [];
    window.currentBuyHoldEquity = buyHoldEquity || [];

    // 9. 渲染K线（带买卖信号 + 均线叠加）
    renderKline(currentKlineData, currentStockName || currentCode, currentSignals);

    // 10. 渲染MACD指标窗口
    renderIndicatorWindow('MACD');

    // 11. 渲染净值曲线窗口
    renderEquityWindow();

    toast(`已显示回测结果: 收益 ${metrics.total_return}%`, 'success');
  } catch (e) {
    toast('加载回测结果失败: ' + e.message, 'error');
  } finally {
    hideLoading();
  }
}

/* 显示绩效指标（在K线图上方） */
function displayMetrics(m, name) {
  const display = document.getElementById('metricsDisplay');
  const grid = document.getElementById('metricsGrid');
  
  if (!m || !display || !grid) return;
  
  const bhReturn = m.buy_hold_return ?? 0;
  const bhDrawdown = m.buy_hold_drawdown ?? 0;
  const startDate = m.start_date || '';
  const endDate = m.end_date || '';
  const backtestPeriod = (startDate && endDate) ? `${startDate} ~ ${endDate}` : '';
  
  const items = [
    {label: '回测区间', val: backtestPeriod, cls: 'neutral'},
    {label: '总收益率', val: (m.total_return ?? 0).toFixed(2) + '%', cls: (m.total_return >= 0 ? 'pos' : 'neg')},
    {label: '资产终值', val: '¥' + (m.final_value ?? 0).toLocaleString('zh-CN', {minimumFractionDigits: 2}), cls: 'neutral'},
    {label: '年化收益', val: (m.annual_return ?? 0).toFixed(2) + '%', cls: (m.annual_return >= 0 ? 'pos' : 'neg')},
    {label: '最大回撤', val: (m.max_drawdown ?? 0).toFixed(2) + '%', cls: 'neg'},
    {label: '夏普比率', val: (m.sharpe_ratio ?? 0).toFixed(3), cls: (m.sharpe_ratio >= 1 ? 'pos' : m.sharpe_ratio >= 0 ? 'neutral' : 'neg')},
    {label: 'Calmar', val: (m.calmar_ratio ?? 0).toFixed(3), cls: (m.calmar_ratio >= 1 ? 'pos' : m.calmar_ratio >= 0 ? 'neutral' : 'neg')},
    {label: '胜率', val: (m.win_rate ?? 0).toFixed(2) + '%', cls: (m.win_rate >= 50 ? 'pos' : 'neg')},
    {label: '平均盈亏', val: (m.avg_pnl_pct ?? 0).toFixed(2) + '%', cls: (m.avg_pnl_pct >= 0 ? 'pos' : 'neg')},
    {label: '交易次数', val: (m.total_trades ?? 0) + '笔', cls: 'neutral'},
    {label: '买入持有收益', val: bhReturn.toFixed(2) + '%', cls: (bhReturn >= 0 ? 'pos' : 'neg')},
    {label: '买入持有回撤', val: bhDrawdown.toFixed(2) + '%', cls: 'neg'},
  ];
  
  grid.innerHTML = items.map(i => {
    return '<div style="text-align:center;padding:8px 10px;background:rgba(255,255,255,0.03);border-radius:6px;border:1px solid var(--border);">' +
      '<div style="font-size:11px;color:var(--text-muted);margin-bottom:4px;">' + i.label + '</div>' +
      '<div style="font-size:15px;font-weight:700;color:' + (i.cls === 'pos' ? 'var(--red)' : i.cls === 'neg' ? 'var(--green)' : 'var(--text)') + ';">' + i.val + '</div>' +
      '</div>';
  }).join('');
  
  display.style.display = 'block';
}

// ========== 用户标注功能 ==========
let userLabels = [];  // 当前股票的标注数据
let contextMenuVisible = false;
let deleteMenuVisible = false;
let selectedDate = null;

// 加载标注数据
async function loadLabels() {
  if (!currentCode) return;
  try {
    const resp = await fetch(`/api/label/${currentCode}`);
    const data = await resp.json();
    userLabels = data.labels || [];
    // 重新渲染K线（会包含用户标注）
    if (currentKlineData && currentKlineData.length) {
      renderKline(currentKlineData);
    }
  } catch (e) {
    console.error('加载标注失败:', e);
  }
}

// 保存标注
async function saveLabel(date, labelType) {
  try {
    await fetch('/api/label', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        code: currentCode,
        date: date,
        label_type: labelType
      })
    });
    await loadLabels();  // 重新加载
  } catch (e) {
    toast('保存标注失败', 'error');
  }
}

// 删除标注
async function deleteLabel(date) {
  try {
    await fetch(`/api/label?code=${currentCode}&date=${date}`, {
      method: 'DELETE'
    });
    await loadLabels();  // 重新加载
  } catch (e) {
    toast('删除标注失败', 'error');
  }
}


// 显示右键菜单
function showContextMenu(x, y, date, hasLabel) {
  hideContextMenu();
  
  const menu = hasLabel ? 
    document.getElementById('deleteMenu') : 
    document.getElementById('contextMenu');
  
  menu.style.display = 'block';
  menu.style.left = x + 'px';
  menu.style.top = y + 'px';
  
  selectedDate = date;
  
  // 绑定菜单项点击事件
  menu.querySelectorAll('.menu-item').forEach(item => {
    item.onclick = () => {
      const type = item.dataset.type;
      if (type === 'cancel') {
        hideContextMenu();
      } else if (type === 'delete') {
        deleteLabel(selectedDate);
        hideContextMenu();
      } else {
        saveLabel(selectedDate, type);
        hideContextMenu();
      }
    };
  });
}

// 隐藏右键菜单
function hideContextMenu() {
  document.getElementById('contextMenu').style.display = 'none';
  document.getElementById('deleteMenu').style.display = 'none';
}

// 初始化右键菜单
function initContextMenu() {
  const chartDom = document.getElementById('chart-kline');
  if (!chartDom) return;
  
  // 方案：给 document 绑定右键事件，判断是否点在K线图上
  document.addEventListener('contextmenu', (e) => {
    // 检查是否点在 chart-kline 区域内
    const rect = chartDom.getBoundingClientRect();
    if (e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom) {
      return;  // 不在K线图区域内，不处理
    }
    
    e.preventDefault();
    e.stopPropagation();
    
    // 用 chartKline.convertFromPixel 获取点击位置对应的数据索引
    // 注意：需要用相对于 chart-kline 的坐标
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;
    
    try {
      const point = chartKline.convertFromPixel({ seriesIndex: 0 }, [x, y]);
      if (!point || point[0] === undefined) return;
      
      const dataIndex = Math.round(point[0]);
      if (dataIndex < 0 || dataIndex >= currentKlineData.length) return;
      
      const date = currentKlineData[dataIndex].date;
      
      // 检查是否已有标注
      const hasLabel = userLabels.some(l => l.date === date);
      
      showContextMenu(e.clientX, e.clientY, date, hasLabel);
    } catch(err) {
      console.error('右键菜单错误：', err);
    }
  }, true);  // 捕获阶段
  
  // 点击其他地方隐藏菜单
  document.addEventListener('click', () => {
    hideContextMenu();
  });
}



// 包装 loadKline，加载完成后加载标注并初始化右键菜单
(function(){
  const _orig = window.loadKline;
  window.loadKline = async function(limit){
    await _orig.call(this, limit);
    await loadLabels();
    // initContextMenu 只执行一次
    if(!window._ctxMenuInited){
      initContextMenu();
      window._ctxMenuInited = true;
    }
  };
})();
