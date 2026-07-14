// 用 Node 模拟浏览器环境，加载 main.js 的 renderKline 逻辑，验证指标数据能否生成 series
const fs = require('fs');
const vm = require('vm');
const http = require('http');

function getJSON(path, method, body) {
  return new Promise((resolve, reject) => {
    const data = body ? JSON.stringify(body) : null;
    const req = http.request({host:'localhost',port:8888,path,method:method||'GET',
      headers:{'Content-Type':'application/json'}}, res => {
      let buf=''; res.on('data',c=>buf+=c); res.on('end',()=>resolve(JSON.parse(buf)));
    });
    if(data) req.write(data); req.end();
  });
}

// 收集 setOption 调用
let lastSeries = null;
function makeChart() {
  return {
    setOption(opt){ if(opt && opt.series) lastSeries = opt.series; },
    on(){}, resize(){}, dispose(){}, isDisposed(){return false;},
    getOption(){return {dataZoom:[{start:0,end:100}]};},
    clear(){}, dispatchAction(){}, convertFromPixel(){return [0];}
  };
}

const charts = {};
const documentStub = {
  getElementById(id){ return {style:{}, classList:{add(){},remove(){},toggle(){},contains(){return false;}},
    textContent:'', innerHTML:'', value:'', checked:true, addEventListener(){}, querySelectorAll(){return [];},
    parentNode:{insertBefore(){}}, getAttribute(){return null;}, dataset:{}}; },
  querySelectorAll(){return [];}, addEventListener(){}, createElement(){return {style:{},classList:{add(){},remove(){}},dataset:{}};}
};
const echartsStub = { init(){ return makeChart(); } };
// 让所有 getElementById 返回一个通用元素；chartKline 需要能 setOption
const ctx = {
  document: documentStub,
  echarts: echartsStub,
  window: {},
  fetch: ()=>Promise.resolve({json:()=>Promise.resolve({})}),
  console,
  setTimeout, clearTimeout,
  AbortController: class { abort(){} },
  encodeURIComponent,
  JSON, Math, Date, Object, Array, String, Number, Set, isNaN, parseFloat, parseInt
};
ctx.window = ctx;
vm.createContext(ctx);

// 读取 main.js 并去掉 DOMContentLoaded 自动执行（用 IIFE 包裹），避免真实 DOM 依赖
let code = fs.readFileSync('/Users/celerychen2024/hqaiquant/frontend/main.js','utf8');
// 注入：初始化图表对象 + 把指标数据写入脚本作用域（main.js 用 let 声明，外部不可直接覆盖）
code += '\nchartKline = echarts.init(document.getElementById("chart-kline"));\n';
code += 'if (typeof __zz !== "undefined") zigzagData = __zz;\n';
code += 'if (typeof __ch !== "undefined") chanData = __ch;\n';
vm.runInContext(code, ctx, {filename:'main.js'});

(async () => {
  // 1) 加载 K 线（模拟 loadKline 取数）
  const k = await getJSON('/api/kline/sh600000?limit=750&adjust=qfq');
  // 2) 取指标
  const zz = await getJSON('/api/indicator','POST',{code:'sh600000',indicator:'ZIGZAG',params:{depth:12,deviation:5,backstep:3},limit:750,adjust:'qfq',start_date:k.data[0].date,end_date:k.data[k.data.length-1].date});
  const ch = await getJSON('/api/indicator','POST',{code:'sh600000',indicator:'CHAN',params:{bi_min_bars:5,zhongshu_min_bi:3,show_signals:true},limit:750,adjust:'qfq',start_date:k.data[0].date,end_date:k.data[k.data.length-1].date});

  ctx.currentKlineData = k.data;
  ctx.currentStockName = k.name;
  ctx.__zz = zz.data;
  ctx.__ch = ch.data;
  // 在脚本作用域内赋值（main.js 用 let 声明，需在同一 context 内赋值）
  vm.runInContext('zigzagData = __zz; chanData = __ch;', ctx);

  // 直接调用 renderKline
  ctx.renderKline(k.data, k.name);

  console.log('=== series 名称 ===');
  lastSeries.forEach((s,i) => {
    console.log('['+i+']', s.name || '(unnamed)', '| type=', s.type, '| 点数=', Array.isArray(s.data)?s.data.length:'(n/a)');
    if(!s.name){ console.log('   完整内容:', JSON.stringify(s).slice(0,300)); }
  });
  const hasZZ = lastSeries.some(s=>s.name==='ZigZag');
  const hasChan = lastSeries.some(s=>s.name==='缠论线段');
  console.log('\nZigZag series 存在:', hasZZ);
  console.log('缠论线段 series 存在:', hasChan);

  // ── 对比：前端 markArea vs 后端真实中枢 ──
  const chanSeries = lastSeries.find(s=>s.name==='缠论线段');
  const areas = chanSeries && chanSeries.markArea ? chanSeries.markArea.data : [];
  console.log('\n=== 前端生成的 markArea 中枢矩形 (', areas.length, '个) ===');
  areas.forEach((a,i)=>{
    const p0=a[0], p1=a[1];
    console.log(`  [${i}] x:[${p0.xAxis} ~ ${p1.xAxis}]  y:[${p0.yAxis} ~ ${p1.yAxis}]`);
  });

  // 后端真实中枢（从 sid/slow/shigh/eid/elow/ehigh 重建），过滤退化
  const sidMap={}, eidMap={};
  ch.data.forEach(d=>{
    if(d.zhongshu_sid!=null) sidMap[d.zhongshu_sid]={date:d.date,low:d.zhongshu_slow,high:d.zhongshu_shigh};
    if(d.zhongshu_eid!=null) eidMap[d.zhongshu_eid]={date:d.date,low:d.zhongshu_elow,high:d.zhongshu_ehigh};
  });
  const ids=new Set([...Object.keys(sidMap),...Object.keys(eidMap)]);
  console.log('\n=== 后端真实中枢 (', ids.size, '个) ===');
  ids.forEach(id=>{
    const st=sidMap[id], en=eidMap[id];
    const lo=Math.min(st?st.low:9e9, en?en.low:9e9), hi=Math.max(st?st.high:-9e9, en?en.high:-9e9);
    console.log(`  id${id}: x:[${st?st.date:'(clipped)'} ~ ${en?en.date:'(clipped)'}]  y:[${lo} ~ ${hi}]`);
  });

  // 校验：每个后端中枢都应在前端矩形里出现（x 起止 + y 一致）
  let mismatch=0;
  ids.forEach(id=>{
    const st=sidMap[id], en=eidMap[id];
    const lo=Math.min(st?st.low:9e9, en?en.low:9e9), hi=Math.max(st?st.high:-9e9, en?en.high:-9e9);
    const found=areas.some(a=>{
      const ax0=a[0].xAxis, ax1=a[1].xAxis, ay0=a[0].yAxis, ay1=a[1].yAxis;
      const yl=Math.min(ay0,ay1), yh=Math.max(ay0,ay1);
      const xMatch = (st?st.date:null)==null || ax0===st.date || ax0===k.data[0].date;
      const xMatch2 = (en?en.date:null)==null || ax1===en.date || ax1===k.data[k.data.length-1].date;
      return Math.abs(yl-lo)<1e-3 && Math.abs(yh-hi)<1e-3 && (xMatch||xMatch2);
    });
    if(!found){ mismatch++; console.log('  ⚠️ 后端中枢 id'+id+' 未在前端矩形中找到匹配'); }
  });
  console.log('\n匹配校验: 后端中枢数', ids.size, '前端矩形数', areas.length, '未匹配', mismatch);
})();
