'use strict';
const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt = (value, digits=0) => value === null || value === undefined || !Number.isFinite(Number(value)) ? 'N/A' : Number(value).toLocaleString(undefined,{maximumFractionDigits:digits,minimumFractionDigits:digits});
const stamp = ts => ts ? new Date(ts*1000).toLocaleString() : 'No successful sample';
const timeLabel = ts => new Date(ts*1000).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit',second:'2-digit'});
let csrf='', authenticated=false, current=null, selectedGpu='', activeView='overview', historyData=null, overviewData=null, lastContact=0, failedConnection=false, preferences=null, lastEventId=0, lastHistoryFetch=0, liveBusy=false, historyBusy=false, eventRequest=0;
const chartSpecs=[['temperature','GPU core temperature','°C',0,100],['utilization','GPU utilization','%',0,100],['power','GPU power draw','W',0,null],['clock','GPU core clock','MHz',0,null],['vram_used','Dedicated VRAM used','GiB',0,null],['cpu.utilization','CPU utilization','%',0,100],['cpu.temperature','CPU package temperature','°C',0,110],['ram.used','System RAM used','GiB',0,null]];

async function api(path, options={}) {
  const response = await fetch(path,{credentials:'same-origin',cache:'no-store',...options,headers:{...(options.body?{'Content-Type':'application/json'}:{}),...(options.method && options.method!=='GET'?{'X-CSRF-Token':csrf}:{}),...options.headers},signal:options.signal || AbortSignal.timeout(8000)});
  if(response.status===401 && path!=='/api/login' && path!=='/api/session' && authenticated) {
    authenticated=false; $('app-view').hidden=true; $('login-view').hidden=false; void loadSession();
  }
  if(!response.ok) { let message=`Request failed (${response.status})`; try { const payload=await response.json(); message=typeof payload.detail==='string'?payload.detail:JSON.stringify(payload.detail); } catch {} throw new Error(message); }
  return response.json();
}
function flash(message, warning=false) { $('flash').textContent=message; $('flash').className='notice'+(warning?' warning':''); $('flash').hidden=false; clearTimeout(flash.timer); flash.timer=setTimeout(()=>$('flash').hidden=true,12000); }
function badge(label,level='neutral') {return `<span class="badge ${esc(level)}">${esc(label)}</span>`;}
function reading(metric,digits=0) {return metric?.value==null?'N/A':typeof metric.value==='string'?esc(metric.value):fmt(metric.value,digits);}
function statusOf(metric) {return metric?.status==='ok'?'':metric?.status==='unsupported'?'Not supported':metric?.status==='stale'?'Stale reading':'Temporarily unavailable';}
function metricItem(label,r,digits=0) {return `<div class="metric-item ${r?.status!=='ok'?'unavailable':''}" title="${esc(r?.detail || statusOf(r))}"><span class="label">${esc(label)}${r?.status==='stale'?' · STALE':''}</span><strong>${reading(r,digits)}<small>${esc(r?.unit||'')}</small></strong>${r?.value==null?`<small class="fine">${esc(statusOf(r))}</small>`:''}</div>`;}
function selectedDevice() { const devices=current?.gpu?.devices || []; return devices.find(g=>g.id===selectedGpu)||devices[0]; }
function bar(value) {return `<div class="bar"><span data-width="${Math.max(0,Math.min(100,Number(value)||0))}"></span></div>`;}
function applyBars() {document.querySelectorAll('[data-width]').forEach(e=>e.style.width=e.dataset.width+'%');}
function updateHeartbeat() {
  if(!authenticated) return;
  $('clock').textContent=new Date().toLocaleTimeString();
  const age=current?.ts ? (current.age_seconds||0)+(performance.now()-lastContact)/1000 : Infinity;
  const stale=age>Math.max(10,(current?.sample_interval||2)*3);
  let state=failedConnection?'Connection lost':!current?.ts?'Connecting':stale?'Stale data':current.status==='degraded'?'Telemetry degraded':'Connected';
  $('connection').textContent=state; $('connection').className='badge '+(failedConnection?'critical':stale||current?.status==='degraded'?'warning':'');
  $('live-metrics').classList.toggle('stale',failedConnection||stale);
  const show=failedConnection || (current?.ts && stale);
  $('connection-notice').hidden=!show;
  if(show) $('connection-notice').textContent=`${state}. Last valid measurement: ${stamp(current?.ts)}. Displayed readings are historical. A frozen, powered-off, or disconnected PC cannot report telemetry.`;
}
async function loadSession() {
  try {const session=await api('/api/session'); csrf=session.csrf; authenticated=session.authenticated;
    $('login-view').hidden=authenticated; $('app-view').hidden=!authenticated;
    if(!session.configured) { $('login-message').textContent='Administrator setup required. On this PC, run bash ./setup.sh in the PC Sentinel folder to set your password.'; $('login-form').querySelector('button').disabled=true; }
    if(authenticated) {await refreshLive(); await Promise.allSettled([loadHistory(),loadEvents(),loadSettings()]);}
  } catch(error) {$('login-message').textContent='Cannot reach PC Sentinel. '+error.message;}
}
$('login-form').addEventListener('submit',async event=>{event.preventDefault(); const button=event.submitter; button.disabled=true;
  try {const session=await api('/api/login',{method:'POST',body:JSON.stringify({password:$('password').value})}); csrf=session.csrf; $('password').value=''; await loadSession();}
  catch(error) {$('login-message').textContent=error.message;} finally {button.disabled=false;}
});
$('logout').addEventListener('click',async()=>{try {await api('/api/logout',{method:'POST'}); authenticated=false; current=null; await loadSession();} catch(error){flash(error.message,true);}});
document.querySelectorAll('[data-view]').forEach(button=>button.addEventListener('click',()=>changeView(button.dataset.view)));
function changeView(view) {activeView=view; document.querySelectorAll('.view').forEach(e=>e.hidden=e.id!=='view-'+view); document.querySelectorAll('nav button').forEach(e=>e.classList.toggle('selected',e.dataset.view===view)); if(view==='history')loadHistory(); if(view==='events')loadEvents(); if(view==='settings')loadSettings(); drawCharts(); window.scrollTo({top:0,behavior:'instant'});}

async function refreshLive() {
  if(!authenticated || liveBusy)return; liveBusy=true;
  try {current=await api('/api/live'); lastContact=performance.now(); failedConnection=false; if(current.ts) renderLive(); updateHeartbeat();}
  catch(error) {failedConnection=true; updateHeartbeat();} finally {liveBusy=false;}
}
function renderLive() {
  const d=current, devices=d.gpu?.devices||[];
  ['gpu-content','cpu-content','ram-content','storage-content'].forEach(id=>$(id).classList.remove('empty'));
  $('hostname').textContent=d.identity?.hostname||'PC Sentinel';
  $('last-sample').textContent=timeLabel(d.ts); $('last-sample').title=stamp(d.ts);
  const up=d.uptime_seconds||0; $('uptime').textContent=`${Math.floor(up/86400)}d ${Math.floor(up%86400/3600)}h ${Math.floor(up%3600/60)}m`;
  const health={normal:['Within configured limits',''],degraded:['Monitoring degraded','warning'],warning:['Warning active','warning'],critical:['Critical warning','critical']}[d.health]||['Waiting','neutral'];
  $('health').textContent=health[0]; $('health').className='badge '+health[1];
  $('logging-status').textContent=d.database?.status==='ok'?'● SQLite · recording':'⚠ SQLite · write failure';
  $('logging-status').className=d.database?.status==='ok'?'':'critical-text';
  $('alert-banner').hidden=!d.active_alerts?.length;
  if(d.active_alerts?.length) $('alert-banner').textContent=d.active_alerts.map(a=>`${a.severity.toUpperCase()}: ${a.key} — ${a.condition}${a.measurement_unavailable?' (measurement now unavailable; warning retained)':''}`).join(' · ');
  const options=devices.map(g=>`<option value="${esc(g.id)}">${esc(g.name)}</option>`).join('');
  if($('gpu-select').innerHTML!==options) $('gpu-select').innerHTML=options;
  if(!devices.some(g=>g.id===selectedGpu))selectedGpu=devices[0]?.id||''; $('gpu-select').value=selectedGpu;
  renderGPU(); renderCPU(); renderRAM(); renderStorage(); renderHealth(); renderSensors(); applyBars();
}
$('gpu-select').addEventListener('change',()=>{selectedGpu=$('gpu-select').value; renderGPU(); drawCharts();});
function renderGPU() {
  const g=selectedDevice();
  if(!g) {$('gpu-content').innerHTML=`<div class="empty">${current.gpu?.status==='backend_failure'?'GPU monitoring backend failed.':'GPU telemetry temporarily unavailable.'}<br>${esc(current.gpu?.detail||'No NVIDIA GPU was detected.')}<br>CPU and RAM monitoring continue. Safe reinitialization is attempted after a 30-second backoff.</div>`; $('gpu-details').textContent='No GPU sensor details available.'; return;}
  const m=g.metrics, tempClass=m.temperature.value>= (preferences?.gpu_critical||88)?'critical-text':m.temperature.value>=(preferences?.gpu_warning||80)?'warning-text':'';
  const thermal=g.clock_reasons?.filter(x=>/thermal|slowdown|brake/i.test(x))||[];
  $('gpu-content').innerHTML=`<div class="gpu-name">${esc(g.name)} · ${reading(m.vram_total,1)} GiB dedicated VRAM</div><div class="hero-row"><div><div class="hero-metric ${tempClass} ${m.temperature.status!=='ok'?'unavailable':''}">${reading(m.temperature)}<span class="unit">°C</span></div><div class="metric-caption">GPU CORE TEMPERATURE ${m.temperature.status!=='ok'?'· '+esc(statusOf(m.temperature)):''}</div></div><div class="hero-aside"><strong>${reading(m.utilization)}<span class="muted">%</span></strong><small>GPU utilization</small></div></div><div class="metric-grid">${metricItem('Power draw',m.power,1)}${metricItem('VRAM used',m.vram_used,1)}${metricItem('Fan speed',m.fan)}${metricItem('Core clock',m.clock)}${metricItem('Memory clock',m.memory_clock)}${metricItem('VRAM occupancy',m.vram_percent,1)}</div><div class="gpu-footer">${badge(m.throttle_mask.value==null?'Throttle status N/A':thermal.length?'Slowdown reported':'No thermal slowdown',thermal.length?'warning':'neutral')}<span class="muted">${esc(g.clock_reasons?.join(' · ')||'No clock limit reported')}${m.pstate.value?' · '+esc(m.pstate.value):''}</span></div>`;
  $('gpu-details').innerHTML=`<h3>${esc(g.name)}</h3><div class="sensor-grid">${Object.entries(m).map(([key,r])=>`<div class="sensor"><small>${esc(key.replaceAll('_',' '))}</small><strong>${reading(r,typeof r.value==='number'&&r.value%1?1:0)} ${esc(r.unit)}</strong><small>${esc(statusOf(r)||'Available')}${r.detail?' · '+esc(r.detail):''}</small></div>`).join('')}</div><p class="fine">VRAM occupancy measures capacity in use. Memory-controller utilization measures controller activity. Per-process VRAM availability depends on the driver.</p><h3>Active compute processes</h3>${g.processes?.value?.length?g.processes.value.map(p=>`<div class="summary-line"><span>PID ${p.pid}</span><span>${fmt(p.vram_gib,2)} GiB</span></div>`).join(''):`<p class="muted">${g.processes?.status==='ok'?'No compute processes reported.':esc(statusOf(g.processes))}</p>`}`;
}
function renderCPU() {
  const c=current.cpu||{}, id=current.identity||{};
  $('cpu-model-short').textContent=id.cpu_model||'Unknown CPU';
  $('cpu-content').innerHTML=`<div class="hero-row"><div class="hero-metric">${fmt(c.utilization)}<span class="unit">%</span></div><div class="hero-aside"><strong>${reading(c.temperature)}<span class="muted"> °C</span></strong><small>Package ${c.temperature?.status==='ok'?'temperature':'unavailable'}</small></div></div><div class="core-grid" aria-label="Logical processor utilization">${(c.cores||[]).map((v,i)=>`<div class="core" title="Logical processor ${i+1}: ${v==null?'N/A':fmt(v,1)+'%'}"><span data-width="100" data-height="${v==null?0:Math.max(2,v)}"></span></div>`).join('')}</div><div class="cpu-stats"><span>${id.physical_cores||'?'} cores / ${id.logical_cores||'?'} threads</span><span>${fmt(c.clock)} MHz</span><span>${c.process_count||0} processes</span></div>${c.temperature?.status!=='ok'?'<p class="fine">CPU package temperature unavailable. Check Linux hardware sensor mappings.</p>':''}`;
  document.querySelectorAll('[data-height]').forEach(e=>e.style.height=e.dataset.height+'%');
  $('process-content').innerHTML='<h3>Top CPU processes · share of whole CPU</h3><p class="fine">Updated every 10 seconds. The first scan establishes a baseline.</p>'+(c.top_processes||[]).map(p=>`<div class="summary-line"><span>${esc(p.name)} <small class="muted">${p.pid}</small></span><span>${fmt(p.cpu_percent,1)}%</span></div>`).join('');
}
function renderRAM() {const r=current.ram||{}; $('ram-content').innerHTML=`<div class="ram-head"><div class="medium-value">${fmt(r.used,1)} <small>/ ${fmt(r.total,1)} GiB</small></div><span class="muted">${fmt(r.percent)}%</span></div>${bar(r.percent)}<div class="mini-info"><span>${fmt(r.available,1)} GiB available</span><span>Pressure: ${esc(r.pressure||'N/A')}</span></div><div class="mini-info divider"></div><div class="mini-info"><span>Swap ${fmt(r.swap_used,1)} / ${fmt(r.swap_total,1)} GiB</span><span>${fmt(r.swap_percent)}% used</span></div>`;}
function renderStorage() {
  const s=current.storage||{}; $('disk-throughput').textContent=`R ${fmt(s.read_mib_s,1)} · W ${fmt(s.write_mib_s,1)} MiB/s`;
  $('disk-throughput').title='All physical disks combined';
  $('storage-content').innerHTML=(s.drives||[]).map(d=>`<div class="drive"><div class="drive-head"><strong>${esc(d.drive)} <span class="muted">${esc(d.name||d.filesystem)}</span></strong><span>${fmt(d.percent)}%</span></div>${bar(d.percent)}<div class="mini-info"><span>${fmt(d.used,1)} / ${fmt(d.total,1)} GiB</span><span>${fmt(d.free,1)} GiB free</span></div></div>`).join('')||'No accessible logical drives.';
  const physical=current.physical_disks||{};
  $('physical-content').innerHTML=(physical.disks||[]).map(d=>`<div class="drive"><div class="drive-head"><strong>${esc(d.name)}</strong>${badge(d.health||'Health N/A',d.health==='Healthy'?'neutral':'warning')}</div><p class="fine">Disk ${esc(d.id)} · ${esc(d.media_type)} · ${esc(d.bus)} · ${fmt(d.size_gib,1)} GiB<br>Temperature ${fmt(d.temperature)} °C · Uncorrected read/write errors ${fmt(d.read_errors)} / ${fmt(d.write_errors)} · Wear ${fmt(d.wear)}%${d.media_errors!=null?` · Media errors ${fmt(d.media_errors)}`:''}</p></div>`).join('')||`<p class="fine">Physical disk health unavailable. SMART readings depend on disk support and permissions. No self-test is run. ${esc(physical.detail||'')}</p>`;
}
function renderHealth() {
  const w=current.linux||{}, errors=current.errors||{};
  $('system-health').innerHTML=`<div class="summary-line"><span>Linux kernel journal</span>${badge(w.status==='ok'?'Monitoring':w.status||'Waiting',w.status==='ok'?'neutral':'warning')}</div><p class="fine">${w.status==='ok'?`${(w.events||[]).length} relevant events found in the last 24 hours.`:esc(w.detail||'Waiting for event provider.')}</p>${Object.entries(errors).map(([component,error])=>`<div class="summary-line"><span>${esc(component)}</span><span class="muted warning-text">${esc(error)}</span></div>`).join('')}`;
}
function renderSensors() {
  const l=current.hwmon||{};
  const relevant=l.sensors||[];
  $('cooling-content').innerHTML=l.status==='ok'?`<div class="sensor-grid">${relevant.map(s=>`<div class="sensor"><small>${esc(s.path)}</small><strong>${reading(s,1)} ${esc(s.unit)}</strong><small>${esc(statusOf(s))}</small></div>`).join('')}</div>`:`<p class="muted">${esc(l.detail||'Waiting for Linux hardware sensors.')}</p>`;
  $('sensor-discovery').innerHTML=l.sensors?.length?`<div class="sensor-grid">${l.sensors.map(s=>`<div class="sensor"><small>${esc(s.path)}</small><strong>${reading(s,1)} ${esc(s.unit)}</strong><code>${esc(s.id)}</code></div>`).join('')}</div>`:'<p class="muted">No sensors discovered. Enable Linux hardware sensors and check that the kernel exposes readings.</p>';
}
function makeCharts(container,specs,prefix) {$(container).innerHTML=specs.map(s=>`<article class="panel chart-panel"><div class="chart-heading"><h3>${esc(s[1])}</h3><strong id="${prefix}-${s[0]}-value">—</strong></div><canvas class="chart-canvas" data-series="${s[0]}" data-chart-group="${prefix}" role="img" aria-label="${esc(s[1])} history in ${esc(s[2])}"></canvas><div class="chart-readout">Waiting for stored measurements</div></article>`).join('');}
makeCharts('overview-charts',chartSpecs.slice(0,3),'overview'); makeCharts('history-charts',chartSpecs,'history');
function seriesKey(spec) {return spec[0].includes('.')?spec[0]:'gpu.'+(selectedDevice()?.id||selectedGpu)+'.'+spec[0];}
async function loadHistory() {
  if(!authenticated||historyBusy)return;historyBusy=true;
  const seconds=Number($('history-range').value);
  try { const results=await Promise.all([api('/api/history?seconds='+seconds),seconds===300?Promise.resolve(null):api('/api/history?seconds=300')]);if(!authenticated||seconds!==Number($('history-range').value))return;historyData=results[0];overviewData=results[1]||historyData; lastHistoryFetch=performance.now(); $('history-resolution').textContent=`${historyData.resolution} · ${historyData.points.length} points · ${stamp(historyData.start)} — ${stamp(historyData.end)}`;drawCharts();}
  catch(error){if(authenticated&&seconds===Number($('history-range').value))$('history-resolution').textContent=error.message;}
  finally{historyBusy=false;if(authenticated&&seconds!==Number($('history-range').value))void loadHistory();}
}
$('history-range').addEventListener('change',loadHistory);
function drawCharts() {document.querySelectorAll('.chart-canvas').forEach(canvas=>{if(canvas.closest('.view').hidden)return; const spec=chartSpecs.find(s=>s[0]===canvas.dataset.series),data=canvas.dataset.chartGroup==='overview'?overviewData:historyData;drawChart(canvas,spec,data);});}
function drawChart(canvas,spec,data) {
  canvas.onpointermove=null;
  const ratio=Math.min(window.devicePixelRatio||1,2), width=canvas.clientWidth, height=canvas.clientHeight;if(!width)return;canvas.width=width*ratio;canvas.height=height*ratio;
  const ctx=canvas.getContext('2d');ctx.scale(ratio,ratio);ctx.clearRect(0,0,width,height); const key=seriesKey(spec), points=data?.points||[], valid=points.filter(p=>p.values[key]!=null);
  const readout=canvas.nextElementSibling; const latest=valid.at(-1); $(canvas.dataset.chartGroup+'-'+spec[0]+'-value').textContent=latest?fmt(latest.values[key],spec[2]==='GiB'?1:0)+' '+spec[2]:'N/A';
  const left=36,right=9,top=18,bottom=27,w=width-left-right,h=height-top-bottom;
  const peak=Math.max(0,...valid.map(p=>p.max[key]??p.values[key]));
  const ymax=Math.max(spec[4]??Math.max(10,peak)*1.15,peak), ymin=Math.min(spec[3]??0,...valid.map(p=>p.min[key]??p.values[key]));
  ctx.font='9px -apple-system, Segoe UI, sans-serif';ctx.lineWidth=1;
  for(let i=0;i<4;i++){let y=top+h*i/3;ctx.strokeStyle='#2b3340';ctx.beginPath();ctx.moveTo(left,y);ctx.lineTo(width-right,y);ctx.stroke();ctx.fillStyle='#7f8b9d';ctx.textAlign='right';ctx.fillText(fmt(ymax-(ymax-ymin)*i/3,ymax<20?1:0),left-7,y+3);}
  if(!valid.length){ctx.textAlign='center';ctx.fillStyle='#929dad';ctx.fillText(spec[0]==='cpu.temperature'?'CPU package sensor unavailable':'No recorded readings in this range',left+w/2,top+h/2);readout.textContent='N/A · no values are fabricated';return;}
  const x=p=>left+w*Math.max(0,Math.min(1,(p.ts-data.start)/(data.end-data.start))), y=v=>top+h*(1-(v-ymin)/(ymax-ymin));
  const gap=Math.max(8,(data.end-data.start)/Math.max(1,points.length)*3); const segments=[];let segment=[];
  for(const point of points){if(point.values[key]==null || (segment.length && point.ts-segment.at(-1).ts>gap)){if(segment.length)segments.push(segment);segment=[];}if(point.values[key]!=null)segment.push(point);}if(segment.length)segments.push(segment);
  for(const group of segments){ctx.beginPath();group.forEach((p,i)=>{const xx=x(p),yy=y(p.max[key]??p.values[key]);i?ctx.lineTo(xx,yy):ctx.moveTo(xx,yy);});[...group].reverse().forEach(p=>ctx.lineTo(x(p),y(p.min[key]??p.values[key])));ctx.closePath();ctx.fillStyle='#7da9f72c';ctx.fill();ctx.beginPath();group.forEach((p,i)=>i?ctx.lineTo(x(p),y(p.values[key])):ctx.moveTo(x(p),y(p.values[key])));ctx.strokeStyle='#8ab2ff';ctx.lineWidth=1.8;ctx.stroke();if(group.length===1){ctx.beginPath();ctx.arc(x(group[0]),y(group[0].values[key]),2,0,Math.PI*2);ctx.fillStyle='#8ab2ff';ctx.fill();}}
  ctx.fillStyle='#7f8b9d';ctx.textAlign='left';ctx.fillText(timeLabel(data.start),left,height-7);ctx.textAlign='right';ctx.fillText(timeLabel(data.end),width-right,height-7);
  readout.textContent=`Latest ${timeLabel(latest.ts)} · peak ${fmt(Math.max(...valid.map(p=>p.max[key]??p.values[key])),1)} ${spec[2]}`;
  canvas.onpointermove=event=>{const fraction=Math.max(0,Math.min(1,(event.clientX-canvas.getBoundingClientRect().left-left)/w));const ts=data.start+(data.end-data.start)*fraction;const nearest=valid.reduce((a,b)=>Math.abs(a.ts-ts)<Math.abs(b.ts-ts)?a:b);readout.textContent=`${timeLabel(nearest.ts)} · ${fmt(nearest.values[key],1)} ${spec[2]} · min ${fmt(nearest.min[key],1)} / max ${fmt(nearest.max[key],1)}`;};
}
let resizeTimer;window.addEventListener('resize',()=>{clearTimeout(resizeTimer);resizeTimer=setTimeout(drawCharts,120);});

async function loadEvents() {
  if(!authenticated)return;const request=++eventRequest;try {const filter=$('event-filter').value; const result=await api('/api/events'+(filter?'?kind='+filter:''));if(!authenticated||request!==eventRequest)return;const events=result.events;
    $('events-content').innerHTML=events.length?events.map(e=>`<article class="event"><div class="event-time"><span>${new Date(e.ts*1000).toLocaleDateString()}</span><span>${timeLabel(e.ts)}</span></div><div><h3>${esc(e.component)} ${badge(e.detail?.recovery?'Recovered':e.severity,e.severity==='critical'?'critical':e.severity==='warning'?'warning':'neutral')} <span class="event-tag">${esc(e.kind)}${e.detail?.event_id?' · ID '+e.detail.event_id:''}</span></h3><p>${esc(e.message)}</p>${e.detail?.value!=null?`<p>${fmt(e.detail.value,1)} ${esc(e.detail.unit)} · threshold ${fmt(e.detail.threshold)} ${esc(e.detail.unit)}</p>`:''}${e.detail?.interpretation?`<p class="fine">${esc(e.detail.interpretation)}</p>`:''}</div></article>`).join(''):'<div class="empty">No hardware warnings or matching events recorded in this range.</div>';
    $('event-count').textContent=events.filter(e=>e.severity==='critical'||e.severity==='warning').length||'';
    if(lastEventId && 'Notification' in window && Notification.permission==='granted')events.filter(e=>e.id>lastEventId&&e.kind==='alert'&&e.severity!=='info').slice(0,3).forEach(e=>new Notification('PC Sentinel · '+e.component,{body:e.message,tag:String(e.id)}));
    lastEventId=Math.max(lastEventId,...events.map(e=>e.id));
  }catch(error){if(authenticated&&request===eventRequest)$('events-content').textContent=error.message;}
}
$('event-filter').addEventListener('change',loadEvents);
$('notifications').addEventListener('click',async()=>{if(!('Notification' in window)||!window.isSecureContext){flash('Notifications require browser support and a secure HTTPS context. iPad Safari may require a Home Screen app. In-app alerts remain available.',true);return;}const result=await Notification.requestPermission();flash('Browser notifications: '+result);});

const settingGroups=[['Sampling & retention',[
  ['sample_interval','Sampling interval (seconds)','number','1','60'],['full_retention_days','Full-resolution retention (days)','number','1','30'],['summary_retention_days','Minute-summary retention (days)','number','1','365']]],
  ['Temperature alerts',[
  ['gpu_warning','GPU warning (°C)','number','40','95'],['gpu_critical','GPU critical (°C)','number','45','100'],['cpu_warning','CPU warning (°C)','number','40','110'],['cpu_critical','CPU critical (°C)','number','45','115'],['confirmation_samples','Consecutive samples','number','1','30'],['hysteresis','Recovery hysteresis (°C)','number','1','15'],['cooldown_seconds','Alert cooldown (seconds)','number','10','3600']]],
  ['Optional providers',[
  ['hwmon_enabled','Linux hardware sensors enabled','checkbox']]]];
async function loadSettings() {if(!authenticated)return;try {const data=await api('/api/settings');preferences=data.preferences;
  $('settings-fields').innerHTML=settingGroups.map(([title,fields])=>`<div class="settings-group"><h2>${title}</h2><div class="settings-grid">${fields.map(([key,label,type,min,max])=>type==='checkbox'?`<div class="check-field"><input id="set-${key}" name="${key}" type="checkbox" ${preferences[key]?'checked':''}><label for="set-${key}">${label}</label></div>`:`<div><label for="set-${key}">${label}</label><input id="set-${key}" name="${key}" type="${type}" value="${esc(preferences[key])}" ${min?`min="${min}" max="${max}" step="${key==='sample_interval'?'.5':'1'}"`:''} required></div>`).join('')}</div>${title==='Temperature alerts'?'<p class="field-hint">Conservative starting values are reminders, not hardware limits. Check the specific device specification. Recovery requires confirmed readings below the threshold minus hysteresis.</p>':''}</div>`).join('')+`<label for="set-mappings">Preferred sensor mappings (JSON object)</label><textarea id="set-mappings" spellcheck="false">${esc(JSON.stringify(preferences.sensor_mappings,null,2))}</textarea><p class="field-hint">Example: {"cpu_package": "devices/platform/coretemp.0/coretemp/temp1_input"}. Use discovered IDs below. Verify the sensor’s actual name and unit; do not map a CCD sensor as CPU package.</p><p class="fine">Bind ${esc(data.host)}:${data.port}. Cookie Secure ${data.cookie_secure?'enabled':'disabled (trusted LAN HTTP)'}.</p>`;
  }catch(error){flash(error.message,true);}}
$('settings-form').addEventListener('submit',async event=>{event.preventDefault();if(!preferences)return;const values={...preferences};
  try {for(const [,fields] of settingGroups)for(const [key,,type] of fields){const input=$('set-'+key);values[key]=type==='checkbox'?input.checked:type==='number'?Number(input.value):input.value;}values.sensor_mappings=JSON.parse($('set-mappings').value);
    await api('/api/settings',{method:'POST',body:JSON.stringify(values)});preferences=values;flash('Settings saved. Sensor discovery will refresh.');
  }catch(error){flash(error.message,true);}
});
$('refresh-sensors').addEventListener('click',async()=>{try{const result=await api('/api/sensors/refresh',{method:'POST'});flash(result.detail);}catch(error){flash(error.message,true);}});
document.querySelectorAll('.export-button').forEach(button=>button.addEventListener('click',async()=>{
  const seconds=activeView==='history'?Number($('history-range').value):3600;button.disabled=true;
  try{const response=await fetch('/api/export?seconds='+seconds,{credentials:'same-origin',signal:AbortSignal.timeout(60000)});if(!response.ok)throw new Error('Export failed. Check authentication and storage.');const blob=await response.blob(),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download=response.headers.get('content-disposition')?.match(/filename="?([^";]+)"?/)?.[1]||'pc-sentinel-diagnostics.zip';a.click();setTimeout(()=>URL.revokeObjectURL(url),30000);flash('Diagnostic ZIP exported. It contains the selected range and no authentication secrets.');}catch(error){flash(error.message,true);}finally{button.disabled=false;}
}));
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&authenticated){refreshLive();loadHistory();loadEvents();}});
setInterval(updateHeartbeat,1000);setInterval(refreshLive,2000);
setInterval(()=>{if(authenticated&&!document.hidden){loadEvents();if(performance.now()-lastHistoryFetch>(Number($('history-range').value)>3600?60000:10000))loadHistory();}},10000);
loadSession();
