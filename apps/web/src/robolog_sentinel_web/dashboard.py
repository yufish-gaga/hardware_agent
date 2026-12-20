# ruff: noqa: E501, RUF001
"""Dependency-free Week 8 operations console served by FastAPI."""

DASHBOARD_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#07131d">
  <title>RoboLog Sentinel · Operations Console</title>
  <style>
    :root {
      color-scheme: dark; --bg:#07131d; --surface:#0d1d29; --surface-2:#122634;
      --line:#213c4d; --text:#edf7fb; --muted:#89a4b5; --cyan:#49e0ce;
      --blue:#65a7ff; --orange:#ffb45d; --red:#ff707c; --green:#63d59a;
      --shadow:0 22px 70px rgba(0,0,0,.28);
    }
    * { box-sizing:border-box; }
    html { scroll-behavior:smooth; }
    body { margin:0; color:var(--text); background:
      radial-gradient(circle at 90% -10%,rgba(33,115,128,.27),transparent 30%),
      radial-gradient(circle at 0 45%,rgba(25,70,101,.18),transparent 27%),var(--bg);
      font:14px/1.5 Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif; }
    button,input,select,textarea { font:inherit; }
    button,a.button { border:1px solid #326372; border-radius:9px; padding:8px 12px;
      background:#12333d; color:var(--text); cursor:pointer; text-decoration:none; transition:.18s; }
    button:hover,a.button:hover { border-color:var(--cyan); transform:translateY(-1px); }
    button:focus-visible,a:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible {
      outline:2px solid var(--cyan); outline-offset:2px; }
    button.secondary { background:transparent; border-color:var(--line); }
    button.danger { background:#3a1d27; border-color:#6f3342; }
    button[disabled] { opacity:.55; cursor:wait; transform:none; }
    .shell { width:min(1440px,calc(100% - 36px)); margin:auto; }
    .topbar { position:sticky; top:0; z-index:10; border-bottom:1px solid rgba(53,89,108,.62);
      background:rgba(7,19,29,.88); backdrop-filter:blur(14px); }
    .topbar .shell { min-height:72px; display:flex; align-items:center; justify-content:space-between; gap:20px; }
    .brand { display:flex; align-items:center; gap:12px; }
    .mark { width:36px; height:36px; border:1px solid #3d7f85; border-radius:10px; display:grid;
      place-items:center; background:linear-gradient(145deg,#173c48,#0c222d); box-shadow:0 0 28px rgba(73,224,206,.12); }
    .mark::before { content:""; width:12px; height:12px; border:3px solid var(--cyan); border-radius:50%;
      box-shadow:9px -7px 0 -4px var(--blue),-8px 7px 0 -4px var(--orange); }
    h1,h2,h3,p { margin-top:0; } h1 { margin:0; font-size:17px; letter-spacing:.035em; }
    h2 { margin-bottom:5px; font-size:20px; } h3 { margin-bottom:10px; font-size:14px; }
    .eyebrow { color:var(--cyan); text-transform:uppercase; letter-spacing:.14em; font-size:10px; font-weight:800; }
    .muted,.subtitle { color:var(--muted); } .subtitle { font-size:12px; }
    .actions { display:flex; align-items:center; gap:8px; }
    .health { display:inline-flex; align-items:center; gap:7px; color:var(--muted); font-size:12px; }
    .health::before { content:""; width:7px; height:7px; border-radius:50%; background:var(--orange); }
    .health.ok::before { background:var(--green); box-shadow:0 0 10px var(--green); }
    main { padding:30px 0 46px; }
    .intro { display:flex; justify-content:space-between; align-items:end; gap:24px; margin-bottom:18px; }
    .intro p { margin:0; max-width:680px; }
    .nav { display:flex; gap:6px; padding:5px; background:rgba(13,29,41,.8); border:1px solid var(--line); border-radius:11px; }
    .nav button { border:0; padding:6px 11px; background:transparent; color:var(--muted); }
    .nav button:hover { color:var(--text); transform:none; }
    .cards { display:grid; grid-template-columns:repeat(6,1fr); gap:12px; margin-bottom:16px; }
    .card,.panel { position:relative; overflow:hidden; background:linear-gradient(145deg,rgba(17,38,52,.95),rgba(10,27,39,.96));
      border:1px solid var(--line); border-radius:14px; box-shadow:var(--shadow); }
    .card { padding:16px; min-height:105px; }
    .card::after { content:""; position:absolute; inset:auto -18px -32px auto; width:72px; height:72px;
      border-radius:50%; background:var(--accent,var(--cyan)); opacity:.055; }
    .value { margin-top:8px; font-size:25px; font-weight:750; letter-spacing:-.025em; color:var(--accent,var(--cyan)); }
    .label { color:var(--muted); font-size:11px; letter-spacing:.035em; }
    .card.orange { --accent:var(--orange); } .card.blue { --accent:var(--blue); }
    .card.red { --accent:var(--red); } .card.green { --accent:var(--green); }
    .grid { display:grid; grid-template-columns:minmax(0,1.55fr) minmax(320px,.75fr); gap:16px; }
    .panel { padding:18px; margin-bottom:16px; }
    .panel-head { display:flex; justify-content:space-between; align-items:start; gap:16px; margin-bottom:14px; }
    .panel-head p { margin:0; }
    .toolbar { display:flex; flex-wrap:wrap; align-items:center; gap:8px; }
    input,select,textarea { border:1px solid var(--line); border-radius:8px; background:#091924; color:var(--text); padding:8px 10px; }
    input::placeholder,textarea::placeholder { color:#607d8f; }
    input[type="search"] { min-width:210px; }
    table { width:100%; border-collapse:collapse; }
    th,td { text-align:left; padding:11px 9px; border-bottom:1px solid rgba(33,60,77,.78); vertical-align:top; }
    th { color:var(--muted); font-size:10px; font-weight:700; letter-spacing:.08em; text-transform:uppercase; }
    tbody tr { transition:.15s; } tbody tr:hover { background:rgba(72,135,151,.07); }
    tbody tr:last-child td { border-bottom:0; }
    .table-wrap { overflow:auto; }
    .clickable { cursor:pointer; }
    .mono { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:12px; }
    .stack { display:flex; flex-direction:column; gap:2px; }
    .badge { display:inline-flex; align-items:center; width:max-content; padding:2px 8px; border:1px solid #345064;
      border-radius:999px; background:#172c39; color:#bdd1dc; font-size:11px; text-transform:capitalize; }
    .badge.critical,.badge.failed { border-color:#713a46; background:#351e28; color:#ff9ba5; }
    .badge.error,.badge.high,.badge.open { border-color:#7c4a37; background:#35261f; color:#ffc18a; }
    .badge.warning,.badge.medium,.badge.pending { border-color:#715f32; background:#322c1c; color:#ffd37b; }
    .badge.info,.badge.low,.badge.sent,.badge.success,.badge.active,.badge.investigating { border-color:#2d6b62; background:#17322f; color:#7de4cb; }
    .badge.closed,.badge.resolved,.badge.suppressed,.badge.deprecated { color:var(--muted); }
    .empty { padding:28px 12px!important; text-align:center!important; color:var(--muted); }
    .stat-list { display:grid; gap:4px; }
    .stat-row { display:grid; grid-template-columns:1fr auto; gap:14px; padding:10px 0; border-bottom:1px solid var(--line); }
    .stat-row:last-child { border:0; }
    .bar { height:5px; background:#172c38; border-radius:9px; overflow:hidden; margin-top:6px; }
    .bar span { display:block; height:100%; border-radius:inherit; background:var(--cyan); }
    .section-anchor { scroll-margin-top:90px; }
    dialog { width:min(920px,calc(100% - 24px)); max-height:88vh; padding:0; overflow:hidden;
      color:var(--text); background:var(--surface); border:1px solid var(--line); border-radius:16px; box-shadow:0 30px 120px #000; }
    dialog::backdrop { background:rgba(1,8,13,.75); backdrop-filter:blur(4px); }
    .dialog-head { position:sticky; top:0; z-index:2; display:flex; justify-content:space-between; align-items:start;
      padding:19px 22px; border-bottom:1px solid var(--line); background:rgba(13,29,41,.96); }
    .dialog-head h2 { margin:2px 0 0; }
    .dialog-body { padding:22px; overflow:auto; max-height:calc(88vh - 77px); }
    .detail-grid { display:grid; grid-template-columns:1fr 1fr; gap:14px; margin-bottom:18px; }
    .detail-card { padding:14px; border:1px solid var(--line); border-radius:11px; background:rgba(7,19,29,.54); }
    .detail-card p:last-child { margin-bottom:0; }
    .cause { border-left:3px solid var(--cyan); }
    .timeline { position:relative; display:grid; gap:12px; padding-left:20px; }
    .timeline::before { content:""; position:absolute; left:5px; top:8px; bottom:8px; width:1px; background:var(--line); }
    .timeline-item { position:relative; padding:10px 12px; border:1px solid var(--line); border-radius:9px; background:#0a1923; }
    .timeline-item::before { content:""; position:absolute; left:-19px; top:16px; width:7px; height:7px; border-radius:50%; background:var(--cyan); }
    .timeline-meta { display:flex; justify-content:space-between; gap:12px; color:var(--muted); font-size:11px; }
    .tags { display:flex; flex-wrap:wrap; gap:6px; margin-top:8px; }
    .tag { padding:2px 7px; border-radius:5px; background:#183040; color:#a9c5d4; font-size:11px; }
    ul.clean { margin:0; padding-left:19px; } ul.clean li+li { margin-top:6px; }
    .feedback { display:grid; grid-template-columns:1fr 1fr; gap:10px; }
    .feedback .wide { grid-column:1/-1; } textarea { width:100%; min-height:76px; resize:vertical; }
    .field { display:grid; gap:5px; } .field label { color:var(--muted); font-size:11px; }
    pre { white-space:pre-wrap; word-break:break-word; color:#b6cbd6; font:12px/1.55 ui-monospace,monospace; }
    details { margin-top:15px; } summary { color:var(--muted); cursor:pointer; }
    .toast { position:fixed; right:20px; bottom:20px; z-index:50; max-width:380px; padding:11px 14px;
      border:1px solid var(--line); border-radius:10px; background:#102735; box-shadow:var(--shadow); opacity:0;
      transform:translateY(12px); pointer-events:none; transition:.2s; }
    .toast.show { opacity:1; transform:none; }
    .toast.error { border-color:#6f3342; background:#341e27; }
    @media(max-width:1100px){.cards{grid-template-columns:repeat(3,1fr)}.grid{grid-template-columns:1fr}}
    @media(max-width:720px){.shell{width:min(100% - 22px,1440px)}.topbar .shell{min-height:64px}.health,.api-link{display:none}
      .intro{align-items:start;flex-direction:column}.nav{width:100%;overflow:auto}.cards{grid-template-columns:repeat(2,1fr)}
      .card{min-height:92px}.panel{padding:14px}.panel-head{flex-direction:column}.toolbar{width:100%}.toolbar>*{flex:1}
      input[type="search"]{min-width:0}.detail-grid,.feedback{grid-template-columns:1fr}.feedback .wide{grid-column:auto}
      .dialog-head,.dialog-body{padding:16px} th,td{padding:10px 7px}.hide-mobile{display:none}}
  </style>
</head>
<body>
  <header class="topbar">
    <div class="shell">
      <div class="brand"><span class="mark" aria-hidden="true"></span><div><h1>RoboLog Sentinel</h1><div class="subtitle">机器人硬件日志智能分析</div></div></div>
      <div class="actions"><span class="health" id="health">系统检查中</span><a class="button secondary api-link" href="/docs">API 文档</a><button type="button" class="secondary" id="autoRefresh">暂停刷新</button><button type="button" id="refresh">立即刷新</button></div>
    </div>
  </header>
  <main class="shell">
    <section class="intro">
      <div><div class="eyebrow">Week 8 · Operations Console</div><h2>运行态势总览</h2><p class="muted">从日志接入到事故研判的真实链路；页面数据直接来自控制面 API，不使用演示占位值。</p></div>
      <nav class="nav" aria-label="控制台区域"><button type="button" data-target="overview">总览</button><button type="button" data-target="incidentSection">事故</button><button type="button" data-target="logSection">日志</button><button type="button" data-target="operatorSection">算子</button></nav>
    </section>

    <section id="overview" class="cards section-anchor" aria-label="关键指标">
      <article class="card"><div class="label">已接收日志</div><div class="value" id="accepted">—</div><div class="subtitle" id="jobSummary">等待数据</div></article>
      <article class="card green"><div class="label">解析成功率</div><div class="value" id="parseRate">—</div><div class="subtitle">正式算子输出</div></article>
      <article class="card blue"><div class="label">实时吞吐</div><div class="value" id="throughput">—</div><div class="subtitle">logs / second</div></article>
      <article class="card orange"><div class="label">端到端 P95</div><div class="value" id="p95">—</div><div class="subtitle">接入至处理完成</div></article>
      <article class="card red"><div class="label">事故总数</div><div class="value" id="incidentCount">—</div><div class="subtitle" id="criticalSummary">等待数据</div></article>
      <article class="card blue"><div class="label">模型成本</div><div class="value" id="modelCost">—</div><div class="subtitle" id="tokenSummary">等待数据</div></article>
    </section>

    <div class="grid">
      <section class="panel section-anchor" id="incidentSection">
        <div class="panel-head"><div><h2>事故研判</h2><p class="muted">选择事故查看根因、事件时间线和完整证据链</p></div>
          <div class="toolbar"><input id="incidentSearch" type="search" placeholder="搜索机器人或事故" aria-label="搜索事故"><select id="severityFilter" aria-label="按等级筛选"><option value="">全部等级</option><option value="critical">Critical</option><option value="error">Error</option><option value="warning">Warning</option><option value="info">Info</option></select><select id="statusFilter" aria-label="按状态筛选"><option value="">全部状态</option><option value="open">待处理</option><option value="investigating">调查中</option><option value="resolved">已解决</option><option value="closed">已关闭</option></select></div>
        </div>
        <div class="table-wrap"><table><thead><tr><th>发生时间</th><th>机器人</th><th>事故 / 根因</th><th>等级</th><th>状态</th><th></th></tr></thead><tbody id="incidentRows"></tbody></table></div>
      </section>
      <aside>
        <section class="panel"><div class="panel-head"><div><h2>链路状态</h2><p class="muted">当前服务窗口</p></div></div><div class="stat-list" id="runtimeRows"></div></section>
        <section class="panel"><div class="panel-head"><div><h2>需人工处理</h2><p class="muted">死信任务可直接重放</p></div><span class="badge failed" id="deadCount">0</span></div><div id="deadLetterRows"></div></section>
        <section class="panel"><div class="panel-head"><div><h2>待发送通知</h2><p class="muted">持久化 outbox</p></div><span class="badge pending" id="pendingCount">0</span></div><div id="notificationRows"></div></section>
      </aside>
    </div>

    <section class="panel section-anchor" id="logSection">
      <div class="panel-head"><div><h2>标准日志流</h2><p class="muted">最近 50 条归一化结果及实际算子版本</p></div><div class="toolbar"><input id="logSearch" type="search" placeholder="筛选机器人或组件" aria-label="筛选标准日志"><select id="hardwareFilter" aria-label="按硬件筛选"><option value="">全部硬件</option><option value="motor">Motor</option><option value="imu">IMU</option><option value="camera">Camera</option></select></div></div>
      <div class="table-wrap"><table><thead><tr><th>事件时间</th><th>机器人 / 组件</th><th>硬件</th><th>正文</th><th>算子</th><th>解析</th></tr></thead><tbody id="logRows"></tbody></table></div>
    </section>

    <section class="panel section-anchor" id="operatorSection">
      <div class="panel-head"><div><h2>算子注册表</h2><p class="muted">版本、质量门禁和内容哈希均来自注册表</p></div></div>
      <div class="table-wrap"><table><thead><tr><th>Parser</th><th>版本</th><th>匹配目标</th><th>状态</th><th>自测</th><th>内容哈希</th><th></th></tr></thead><tbody id="operatorRows"></tbody></table></div>
    </section>
    <p class="muted" id="updated" role="status">正在加载…</p>
  </main>

  <dialog id="evidenceDialog" aria-labelledby="evidenceTitle"><div class="dialog-head"><div><div class="eyebrow">Incident Evidence</div><h2 id="evidenceTitle">事故证据链</h2></div><button type="button" class="secondary" data-close="evidenceDialog">关闭</button></div><div class="dialog-body" id="evidenceBody"></div></dialog>
  <dialog id="operatorDialog" aria-labelledby="operatorTitle"><div class="dialog-head"><div><div class="eyebrow">ParserSpec</div><h2 id="operatorTitle">算子详情</h2></div><button type="button" class="secondary" data-close="operatorDialog">关闭</button></div><div class="dialog-body"><div id="operatorBody" style="white-space:pre-wrap"></div></div></dialog>
  <div class="toast" id="toast" role="status" aria-live="polite"></div>

  <script>
    const $ = id => document.getElementById(id);
    const state = { metrics:null, incidents:[], notifications:[], jobs:[], logs:[], operators:[], autoRefresh:true, selectedIncidentId:null };
    const labels = { open:'待处理',investigating:'调查中',resolved:'已解决',closed:'已关闭',critical:'严重',error:'错误',warning:'警告',info:'信息',pending:'待发送',sent:'已发送',failed:'失败',dead_letter:'死信',suppressed:'已抑制',active:'已激活',approved:'已审批',draft:'草稿',deprecated:'已停用',success:'成功',partial:'部分成功' };
    const el = (tag, value='', cls='') => { const node=document.createElement(tag); if(value!==null) node.textContent=String(value); if(cls) node.className=cls; return node; };
    const td = (value, cls='') => el('td',value,cls);
    const badge = value => el('span',labels[value]||value,`badge ${value}`);
    const fmtTime = value => value ? new Intl.DateTimeFormat('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false}).format(new Date(value)) : '—';
    const fmtPercent = value => `${(Number(value||0)*100).toFixed(1)}%`;
    const short = (value,max=38) => { const text=String(value||'—'); return text.length>max ? text.slice(0,max-1)+'…' : text; };
    const replace = (target,nodes) => $(target).replaceChildren(...nodes);
    const emptyRow = (message,span) => { const tr=el('tr'),cell=td(message,'empty');cell.colSpan=span;tr.append(cell);return tr; };
    const getJSON = async url => { const response=await fetch(url,{headers:{accept:'application/json'}}); const data=await response.json().catch(()=>null); if(!response.ok) throw new Error(data?.error?.message||`${response.status} ${url}`); return data; };
    const sendJSON = async (url,body) => { const response=await fetch(url,{method:'POST',headers:{'content-type':'application/json',accept:'application/json'},body:JSON.stringify(body)}); const data=await response.json().catch(()=>null); if(!response.ok) throw new Error(data?.error?.message||`${response.status} ${url}`); return data; };
    let toastTimer;
    function toast(message,isError=false){const node=$('toast');node.textContent=message;node.className=`toast show${isError?' error':''}`;clearTimeout(toastTimer);toastTimer=setTimeout(()=>node.className='toast',3200);}

    function renderMetrics(m){
      $('accepted').textContent=m.accepted_logs.toLocaleString();
      $('parseRate').textContent=fmtPercent(m.parse_success_rate);
      $('throughput').textContent=Number(m.throughput_logs_per_second).toFixed(1);
      $('p95').textContent=`${Number(m.latency.p95_ms).toFixed(0)} ms`;
      $('incidentCount').textContent=m.incidents.toLocaleString();
      $('modelCost').textContent=m.model_usage.pricing_configured ? `$${m.model_usage.estimated_cost_usd.toFixed(4)}` : '未配置';
      $('jobSummary').textContent=`${m.succeeded_jobs} 成功 · ${m.retrying_jobs} 重试 · ${m.dead_letter_jobs} 死信`;
      const critical=state.incidents.filter(item=>item.incident.severity==='critical').length;
      $('criticalSummary').textContent=`当前列表 ${critical} 个严重事故`;
      $('tokenSummary').textContent=`${m.model_usage.calls} 次调用 · ${(m.model_usage.input_tokens+m.model_usage.output_tokens).toLocaleString()} tokens`;
      const indexJobs=m.knowledge_index_jobs||{},consumerNames={log:'日志消费者',diagnosis:'诊断消费者',dispatcher:'派发器',index:'索引消费者'},states={running:'运行中',stale:'心跳过期',missing:'无心跳',disabled:'未启用'};
      const runtime=[
        ['模型 / 检索',`${m.model_configured?'模型已配置':'规则诊断'} / ${m.rag_enabled?'RAG 开启':'RAG 关闭'}`,0],
        ['诊断积压',`${(m.diagnosis_jobs?.pending||0)+(m.diagnosis_jobs?.running||0)} · 最老 ${Number(m.diagnosis_oldest_pending_age_seconds||0).toFixed(1)} s`,0],
        ['索引积压',`${(indexJobs.pending||0)+(indexJobs.running||0)} · 最老 ${Number(m.knowledge_index_oldest_pending_age_seconds||0).toFixed(1)} s`,0],
        ['累计索引失败',indexJobs.failed||0,0],
        ...Object.entries(m.consumers||{}).map(([role,value])=>[consumerNames[role]||role,`${states[value.state]||value.state}${value.last_seen_at?' · '+new Date(value.last_seen_at).toLocaleTimeString():''}`,value.state==='running'?100:0]),
        ['队列积压',m.pending_jobs+m.processing_jobs,Math.min(100,(m.pending_jobs+m.processing_jobs)*10)],
        ['最老积压',`${m.oldest_pending_age_seconds.toFixed(1)} s`,Math.min(100,m.oldest_pending_age_seconds)],
        ['候选事件',m.candidate_events,Math.min(100,m.candidate_events*4)],
        ['标准日志',m.canonical_logs,Math.min(100,m.accepted_logs ? m.canonical_logs/m.accepted_logs*100 : 0)],
        ['P50 延迟',`${m.latency.p50_ms.toFixed(0)} ms`,Math.min(100,m.latency.p50_ms/20)],
        ['P99 延迟',`${m.latency.p99_ms.toFixed(0)} ms`,Math.min(100,m.latency.p99_ms/20)]
      ];
      replace('runtimeRows',runtime.map(([name,value,width])=>{const row=el('div','','stat-row'),left=el('div'),top=el('div');top.append(el('span',name,'muted'),el('strong',value));top.style.display='flex';top.style.justifyContent='space-between';const bar=el('div','','bar'),fill=el('span');fill.style.width=`${width}%`;bar.append(fill);left.append(top,bar);row.append(left);return row;}));
    }

    function renderDeadLetters(){
      $('deadCount').textContent=String(state.jobs.length);
      replace('deadLetterRows',state.jobs.length?state.jobs.map(job=>{const box=el('div','','detail-card'),title=el('strong',job.raw_log_id||job.job_id),detail=el('div',job.error?.message||'等待人工重放','muted'),button=el('button','重新入队','secondary');button.type='button';button.style.marginTop='10px';button.onclick=async()=>{button.disabled=true;try{await sendJSON(`/v1/ingestions/${encodeURIComponent(job.job_id)}/retry`,{});toast('任务已重新入队');await refresh();}catch(error){toast(`重放失败：${error.message}`,true);button.disabled=false;}};box.append(title,detail,button);return box;}):[el('p','没有需要人工处理的任务','empty')]);
    }

    function filteredIncidents(){const query=$('incidentSearch').value.trim().toLowerCase(),severity=$('severityFilter').value,status=$('statusFilter').value;return state.incidents.filter(({incident:i})=>(!query||i.robot_id.toLowerCase().includes(query)||i.title.toLowerCase().includes(query))&&(!severity||i.severity===severity)&&(!status||i.status===status));}
    function renderIncidents(){const items=filteredIncidents();replace('incidentRows',items.length?items.map(item=>{const i=item.incident,tr=el('tr','','clickable');tr.tabIndex=0;tr.setAttribute('aria-label',`查看事故 ${i.title}`);const cause=i.root_causes?.[0];const summary=el('td'),stack=el('div','','stack');stack.append(el('strong',i.title),el('span',cause?`${cause.code} · ${fmtPercent(cause.score)}`:'无根因','muted'));summary.append(stack);const level=el('td');level.append(badge(i.severity));const status=el('td');status.append(badge(i.status));const action=el('td'),button=el('button','查看','secondary');button.type='button';button.onclick=event=>{event.stopPropagation();showEvidence(i.incident_id);};action.append(button);tr.append(td(fmtTime(i.start_time)),td(i.robot_id,'mono'),summary,level,status,action);tr.onclick=()=>showEvidence(i.incident_id);tr.onkeydown=event=>{if(event.key==='Enter')showEvidence(i.incident_id);};return tr;}):[emptyRow('没有符合筛选条件的事故',6)]);}

    function renderNotifications(){
      $('pendingCount').textContent=String(state.notifications.length);
      replace('notificationRows',state.notifications.length?state.notifications.map(item=>{const box=el('div','','detail-card'),head=el('div');head.style.display='flex';head.style.justifyContent='space-between';head.style.gap='12px';const title=el('div');title.append(el('strong',item.title),el('div',item.robot_id,'muted mono'));const level=badge(item.severity);head.append(title,level);const foot=el('div');foot.style.marginTop='12px';foot.style.display='flex';foot.style.justifyContent='space-between';foot.style.alignItems='center';foot.append(el('span',item.notification.channel,'tag'));const button=el('button','标记已发送');button.type='button';button.onclick=()=>markNotification(item,button);foot.append(button);box.append(head,foot);return box;}):[el('p','暂无待发送通知','empty')]);
    }
    async function markNotification(item,button){button.disabled=true;try{await sendJSON(`/v1/incidents/${encodeURIComponent(item.incident_id)}/notifications/${encodeURIComponent(item.notification.channel)}`,{status:'sent'});toast('通知已标记为发送');await refresh();}catch(error){toast(`通知更新失败：${error.message}`,true);button.disabled=false;}}

    function filteredLogs(){const query=$('logSearch').value.trim().toLowerCase(),hardware=$('hardwareFilter').value;return state.logs.filter(({canonical:l})=>(!query||l.robot_id.toLowerCase().includes(query)||l.component_id.toLowerCase().includes(query))&&(!hardware||l.hardware_type===hardware));}
    function renderLogs(){const items=filteredLogs();replace('logRows',items.length?items.map(({canonical:l})=>{const tr=el('tr'),identity=el('td'),stack=el('div','','stack');stack.append(el('strong',l.robot_id),el('span',l.component_id,'muted mono'));identity.append(stack);const parse=el('td');parse.append(badge(l.parse_status));tr.append(td(fmtTime(l.event_time)),identity,td(l.hardware_type),td(short(l.body,58)),td(`${l.operator_id}@${l.operator_version}`,'mono'),parse);return tr;}):[emptyRow('没有符合筛选条件的标准日志',6)]);}

    function renderOperators(){replace('operatorRows',state.operators.length?state.operators.map(item=>{const tr=el('tr'),target=item.spec?.matcher ? `${item.spec.matcher.vendor} / ${item.spec.matcher.hardware_type}`:'—',status=el('td');status.append(badge(item.status));const report=item.test_report||{},action=el('td'),button=el('button','详情','secondary');button.type='button';button.onclick=()=>showOperator(item);action.append(button);tr.append(td(item.parser_id,'mono'),td(item.version),td(target),status,td(`${report.passed||0} 通过 / ${report.failed||0} 失败`),td(`${item.content_hash.slice(0,12)}…`,'mono'),action);return tr;}):[emptyRow('注册表中暂无算子',7)]);}
    function showOperator(item){$('operatorTitle').textContent=`${item.parser_id} @ ${item.version}`;$('operatorBody').textContent=JSON.stringify(item,null,2);$('operatorDialog').showModal();}

    function detailSection(title,content,cls=''){const card=el('section','',`detail-card ${cls}`.trim());card.append(el('h3',title));if(Array.isArray(content))card.append(...content);else card.append(content);return card;}
    function keyValue(label,value){const row=el('div','','stat-row');row.append(el('span',label,'muted'),el('strong',value));return row;}
    async function showEvidence(id){
      state.selectedIncidentId=id;$('evidenceTitle').textContent='事故证据链';replace('evidenceBody',[el('p','正在加载证据…','muted')]);$('evidenceDialog').showModal();
      try{const data=await getJSON(`/v1/incidents/${encodeURIComponent(id)}/evidence`);renderEvidence(data);}catch(error){replace('evidenceBody',[el('p',`证据加载失败：${error.message}`,'muted')]);}
    }
    function renderEvidence(data){
      const i=data.incident,body=$('evidenceBody');$('evidenceTitle').textContent=i.title;
      const summary=el('div','','detail-grid'),overview=detailSection('事故概况',[keyValue('机器人',i.robot_id),keyValue('状态',labels[i.status]||i.status),keyValue('诊断状态',i.diagnosis_status||'pending'),keyValue('策略评分（未校准）',i.decision_score==null?'规则结论':fmtPercent(i.decision_score)),keyValue('模型自评分',i.model_confidence==null?'—':fmtPercent(i.model_confidence)),keyValue('事件窗口',`${fmtTime(i.start_time)} — ${fmtTime(i.end_time)}`)]),lineage=detailSection('决策血缘',[keyValue('关联引擎',i.lineage.correlation_engine_version),keyValue('决策策略',i.lineage.decision_policy_version),keyValue('模型',i.lineage.model_name||'规则降级'),keyValue('Prompt 版本',i.lineage.prompt_version||'—'),keyValue('Graph Run',i.lineage.graph_run_id||'—')]);summary.append(overview,lineage);
      const rootTitle=el('h3','根因排序'),causes=el('div','','detail-grid');(i.root_causes||[]).forEach(cause=>{const card=detailSection(`${cause.code} · ${fmtPercent(cause.score)}`,[el('p',cause.explanation),el('div',cause.component_id,'tag'),el('div',`${cause.evidence_event_ids.length} 条事件证据`,'muted')],'cause');causes.append(card);});
      const timelineTitle=el('h3','候选事件时间线'),timeline=el('div','','timeline');(data.candidate_events||[]).sort((a,b)=>new Date(a.start_time)-new Date(b.start_time)).forEach(event=>{const item=el('article','','timeline-item'),meta=el('div','','timeline-meta');meta.append(el('span',fmtTime(event.start_time)),el('span',`${fmtPercent(event.anomaly_score)} 异常分`));const tags=el('div','','tags');event.component_ids.forEach(value=>tags.append(el('span',value,'tag')));tags.append(el('span',event.detector_id,'tag'));item.append(meta,el('strong',event.event_type),tags);timeline.append(item);});if(!data.candidate_events.length)timeline.append(el('p','无候选事件','muted'));
      const lower=el('div','','detail-grid'),actionList=el('ul','','clean');(i.recommended_actions||[]).forEach(value=>actionList.append(el('li',value)));const actions=detailSection('建议处置',i.recommended_actions?.length?actionList:el('p','暂无建议','muted')),conflicts=detailSection(`冲突信号 · ${i.conflicts?.length||0}`,i.conflicts?.length?i.conflicts.map(value=>{const p=el('p');p.append(badge(value.conflict_type),document.createTextNode(` ${value.description}`));return p;}):el('p','未发现冲突','muted'));lower.append(actions,conflicts);
      const knowledge=detailSection('知识依据与诊断状态',el('p',i.retrieval_reason||'检索结果可在下方查看','muted'));
      if(i.fallback_reason)knowledge.append(el('p',i.fallback_reason,'muted'));
      if(i.review_required)knowledge.append(el('p','诊断建议需要人工复核','tag'));
      (i.knowledge_refs||[]).forEach(ref=>{const card=el('div','','detail-card'),button=el('button',`${ref.source} @ ${ref.source_version} · ${ref.source_page?`第 ${ref.source_page} 页 · `:''}行 ${ref.start_line}–${ref.end_line}`,'secondary');button.type='button';button.onclick=async()=>{try{const doc=await getJSON(`/v1/knowledge/documents/${encodeURIComponent(ref.document_id)}`);$('operatorTitle').textContent=ref.source;$('operatorBody').textContent=doc.document.content;$('operatorDialog').showModal();}catch(error){toast(error.message,true);}};card.append(button,el('p',ref.quote),el('p',`片段 ${ref.chunk_id} · SHA-256 ${ref.content_hash}`,'muted mono'));knowledge.append(card);});
      if(!(i.knowledge_refs||[]).length)knowledge.append(el('p','未找到已引用的适用知识','muted'));
      const status=el('div','','muted');knowledge.append(status);getJSON(`/v1/incidents/${encodeURIComponent(i.incident_id)}/diagnoses`).then(jobs=>{if(jobs.length){const job=jobs[0];status.textContent=`最新任务 ${job.status} · 证据版本 ${job.evidence_version} · 尝试 ${job.attempts}${job.error?' · '+job.error:''}${job.queue_error?' · 队列发布待恢复: '+job.queue_error:''}`;if(['failed','fallback'].includes(job.status)&&!(i.feedback||[]).length&&i.status!=='closed'){const retry=el('button','重试当前诊断','secondary');retry.type='button';retry.onclick=async()=>{retry.disabled=true;try{await sendJSON(`/v1/diagnoses/${encodeURIComponent(job.job_id)}/retry`,{});toast('新诊断已排队');renderEvidence(await getJSON(`/v1/incidents/${encodeURIComponent(i.incident_id)}/evidence`));}catch(error){toast(error.message,true);retry.disabled=false;}};status.append(retry);}}}).catch(()=>{});
      const importButton=el('button','导入 PDF 或文本','secondary');importButton.type='button';importButton.onclick=showDocumentImport;knowledge.append(importButton);const reviewButton=el('button','审核知识案例','secondary');reviewButton.type='button';reviewButton.onclick=showKnowledgeReview;knowledge.append(reviewButton);
      const feedbackTitle=el('h3','人工反馈'),feedback=buildFeedbackForm(i),raw=el('details'),summaryNode=el('summary',`查看原始证据 JSON · ${data.canonical_logs.length} 条标准日志`),pre=el('pre',JSON.stringify(data,null,2));raw.append(summaryNode,pre);
      body.replaceChildren(summary,rootTitle,causes,timelineTitle,timeline,lower,knowledge,feedbackTitle,feedback,raw);
    }
    async function showKnowledgeReview(){
      try{
        const docs=await getJSON('/v1/knowledge/documents');$('operatorTitle').textContent='知识审核与索引';const body=$('operatorBody');body.replaceChildren();
        const add=el('button','导入 PDF 或文本'),refresh=el('button','刷新索引状态','secondary');add.type='button';refresh.type='button';add.onclick=showDocumentImport;refresh.onclick=showKnowledgeReview;body.append(add,refresh);
        docs.forEach(row=>{
          const card=el('section','','detail-card'),content=el('pre',row.document.content),actor=el('input');actor.value='operator-demo';actor.setAttribute('aria-label','审核人');
          const approve=el('button',row.index_job?.status==='failed'?'重新审核并索引':'审核通过并排队索引'),reject=el('button','拒绝','secondary');
          card.append(el('h3',`${row.document.source} · ${row.review_status} · ${row.active_index_version?'已发布索引':'未发布索引'}`));
          if(row.index_job){card.append(el('p',`索引任务 ${row.index_job.status} · 尝试 ${row.index_job.attempts}`));if(row.index_job.error)card.append(el('pre',row.index_job.error));}
          if(!state.metrics?.rag_enabled)card.append(el('p','当前 RAG 未开启；已审核文档需要启用索引消费者才能参与检索。','muted'));
          card.append(content,actor,approve,reject);
          [approve,reject].forEach((button,index)=>{button.onclick=async()=>{button.disabled=true;try{await sendJSON(`/v1/knowledge/documents/${encodeURIComponent(row.document_id)}/review`,{approved:index===0,actor_id:actor.value.trim()});toast(index===0?'已审核；等待索引消费者':'已拒绝');await showKnowledgeReview();}catch(error){toast(error.message,true);button.disabled=false;}};});body.append(card);
        });
        if(!docs.length)body.append(el('p','暂无知识文档；人工纠正后可在这里审核'));if(!$('operatorDialog').open)$('operatorDialog').showModal();
      }catch(error){toast(error.message,true);}
    }
    function showDocumentImport(){
      $('operatorTitle').textContent='导入文档';const body=$('operatorBody'),form=el('form','','detail-card feedback');body.replaceChildren(form);
      function inputField(label,value,type='text'){const box=el('div','','field'),node=el('input');node.type=type;node.value=value;node.required=true;box.append(el('label',label),node);form.append(box);return node;}
      const mode=el('select');[['knowledge','故障知识'],['vendor','厂商协议与解析草稿']].forEach(([value,label])=>{const option=el('option',label);option.value=value;mode.append(option);});const modeBox=el('div','','field');modeBox.append(el('label','文档用途'),mode);form.append(modeBox);
      const file=inputField('PDF、Markdown 或 UTF-8 文本','','file');file.accept='.pdf,.md,.txt';
      const vendor=inputField('厂商','aurora'),model=inputField('型号','AR-M1'),firmware=inputField('固件起始版本','1.2.0'),maximum=inputField('固件上限（不包含，可空）','2.0.0'),version=inputField('文档版本','1');maximum.required=false;
      const hardware=el('select');['motor','imu','camera'].forEach(value=>{const option=el('option',value);option.value=value;hardware.append(option);});const hardwareBox=el('div','','field');hardwareBox.append(el('label','部件类型'),hardware);form.append(hardwareBox);
      const format=el('select');['application/json','text/plain'].forEach(value=>{const option=el('option',value);option.value=value;format.append(option);});const formatBox=el('div','','field');formatBox.append(el('label','设备日志格式'),format);form.append(formatBox);
      const samples=el('textarea'),samplesBox=el('div','','field wide');samples.placeholder='[{"rpm":1200}] 或 ["rpm=1200|status=RUNNING"]';samplesBox.append(el('label','独立设备样例（JSON 数组，最多 20 个）'),samples);form.append(samplesBox);
      const ocr=el('input');ocr.type='checkbox';ocr.checked=true;const ocrBox=el('label','扫描页使用中文/英文 OCR');ocrBox.prepend(ocr);form.append(ocrBox,el('p','文件上限 10 MiB、100 页。提取内容和 OCR 结果仍需审核。','muted'));
      const submit=el('button','导入文档');submit.type='submit';form.append(submit);mode.onchange=()=>{formatBox.hidden=mode.value!=='vendor';samplesBox.hidden=mode.value!=='vendor';samples.required=mode.value==='vendor';};mode.onchange();
      form.onsubmit=async event=>{event.preventDefault();const selected=file.files[0];if(!selected)return;if(selected.size>10*1024*1024){toast('文件超过 10 MiB',true);return;}submit.disabled=true;
        try{const encoded=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(String(reader.result).split(',')[1]);reader.onerror=()=>reject(new Error('文件读取失败'));reader.readAsDataURL(selected);});const payload={filename:selected.name,file_base64:encoded,media_type:selected.name.toLowerCase().endsWith('.pdf')?'application/pdf':'text/plain',use_ocr:ocr.checked,ocr_language:'chi_sim+eng',vendor:vendor.value.trim(),hardware_type:hardware.value,model:model.value.trim()};
          if(mode.value==='knowledge'){payload.source=selected.name;payload.source_version=version.value.trim();payload.firmware={min_version:firmware.value.trim()};if(maximum.value.trim())payload.firmware.max_version_exclusive=maximum.value.trim();await sendJSON('/v1/knowledge/documents/file',payload);toast('文档已导入，等待审核');await showKnowledgeReview();}
          else{payload.firmware=firmware.value.trim();payload.content_type=format.value;payload.sample_payloads=JSON.parse(samples.value);if(!Array.isArray(payload.sample_payloads)||!payload.sample_payloads.length||payload.sample_payloads.length>20)throw new Error('请提供 1 至 20 个独立样例');const result=await sendJSON('/v1/vendor-documents/file',payload);const next=el('button','生成待审批解析草稿');next.type='button';body.replaceChildren(el('p','厂商协议已导入'),next);next.onclick=async()=>{next.disabled=true;try{const report=await sendJSON('/v1/operators/generate',{document_id:result.document_id});showParserDraft(report);}catch(error){toast(error.message,true);next.disabled=false;}};}
        }catch(error){toast(error.message,true);submit.disabled=false;}};
      if(!$('operatorDialog').open)$('operatorDialog').showModal();
    }
    function showParserDraft(report){
      const body=$('operatorBody');body.replaceChildren(el('p',`状态 ${report.status} · Prompt ${report.prompt_version} · 文档 ${report.document_hash||'—'} · ${report.context_mode==='retrieved'?'分段检索':'全文抽取'}`),el('pre',JSON.stringify(report,null,2)));
      const independent=report.test_report?.uploaded_samples;body.append(el('p',independent?.total?`独立样例：${independent.total} 个，${independent.failed} 个失败`:'未提供独立样例；请补充实际输入验证后再审核。','muted'));
      if(report.status==='approved'&&report.parser_spec){const activate=el('button','激活此版本');activate.type='button';activate.onclick=async()=>{activate.disabled=true;try{await sendJSON(`/v1/operators/${encodeURIComponent(report.parser_spec.metadata.parser_id)}/activate`,{version:report.parser_spec.metadata.version});toast('算子版本已激活');await refresh(false);}catch(error){toast(error.message,true);activate.disabled=false;}};body.append(activate);}
      if(report.status==='review_required'){const actor=el('input');actor.value='operator-demo';actor.setAttribute('aria-label','审核人');const approve=el('button','批准草稿'),reject=el('button','拒绝草稿','secondary');body.append(actor,approve,reject);[approve,reject].forEach((button,index)=>{button.onclick=async()=>{button.disabled=true;try{const updated=await sendJSON(`/v1/operators/${encodeURIComponent(report.run_id)}/approve`,{approved:index===0,reviewer_id:actor.value.trim()});showParserDraft(updated);toast('审核结果已保存；算子激活仍需单独操作');}catch(error){toast(error.message,true);button.disabled=false;}};});}
    }
    function buildFeedbackForm(incident){
      const form=el('form','','detail-card feedback'),verdictField=el('div','','field'),verdictLabel=el('label','反馈结论'),verdict=el('select');verdict.name='verdict';[['confirmed','确认根因'],['false_positive','标记误报'],['root_cause_corrected','修正根因']].forEach(([value,label])=>{const option=el('option',label);option.value=value;verdict.append(option);});verdictField.append(verdictLabel,verdict);
      const actorField=el('div','','field'),actorLabel=el('label','操作人'),actor=el('input');actor.name='actor_id';actor.value='operator-demo';actor.required=true;actor.pattern='[a-zA-Z0-9_.:-]+';actorField.append(actorLabel,actor);
      const causeField=el('div','','field wide');causeField.hidden=true;const causeLabel=el('label','修正后的根因代码'),cause=el('input');cause.name='corrected_root_cause';cause.placeholder='例如 MOTOR_STALL';cause.pattern='[a-zA-Z0-9_.:-]+';causeField.append(causeLabel,cause);
      const noteField=el('div','','field wide'),noteLabel=el('label','备注（可选）'),note=el('textarea');note.name='note';note.maxLength=2000;note.placeholder='记录现场确认或修正依据';noteField.append(noteLabel,note);
      const submit=el('button','提交反馈');submit.type='submit';verdict.onchange=()=>{causeField.hidden=verdict.value!=='root_cause_corrected';cause.required=!causeField.hidden;};
      form.append(verdictField,actorField,causeField,noteField,submit);form.onsubmit=async event=>{event.preventDefault();submit.disabled=true;const payload={verdict:verdict.value,actor_id:actor.value.trim()};if(note.value.trim())payload.note=note.value.trim();if(verdict.value==='root_cause_corrected')payload.corrected_root_cause=cause.value.trim();try{await sendJSON(`/v1/incidents/${encodeURIComponent(incident.incident_id)}/feedback`,payload);toast(payload.verdict==='root_cause_corrected'?'反馈已保存；知识案例等待审核':'人工反馈已保存');const data=await getJSON(`/v1/incidents/${encodeURIComponent(incident.incident_id)}/evidence`);renderEvidence(data);await refresh(false);}catch(error){toast(`反馈失败：${error.message}`,true);submit.disabled=false;}};return form;
    }

    async function refresh(announce=true){
      $('updated').textContent='正在刷新…';$('refresh').disabled=true;
      try{const [health,metrics,incidents,notifications,jobs,logs,operators]=await Promise.all([getJSON('/health/ready'),getJSON('/v1/metrics/summary'),getJSON('/v1/incidents?limit=50'),getJSON('/v1/notifications?status=pending&limit=20'),getJSON('/v1/ingestions?status=dead_letter&limit=20'),getJSON('/v1/canonical-logs?limit=50'),getJSON('/v1/operators')]);Object.assign(state,{metrics,incidents:incidents.items,notifications:notifications.items,jobs:jobs.items,logs:logs.items,operators:operators.items});$('health').textContent=`数据库 ${health.database} · 日志 Worker ${health.worker} · 诊断 ${metrics.diagnosis_jobs?.pending||0} 待处理 / ${metrics.diagnosis_jobs?.running||0} 运行中`;$('health').className=health.worker==='stale'||Object.values(metrics.consumers||{}).some(item=>item.state==='missing'||item.state==='stale')?'health':'health ok';renderMetrics(metrics);renderIncidents();renderNotifications();renderDeadLetters();renderLogs();renderOperators();$('updated').textContent=`最后更新：${new Date().toLocaleString('zh-CN')} · 每 5 秒自动刷新`;if(announce)toast('控制台数据已刷新');}
      catch(error){$('health').textContent='系统连接异常';$('health').className='health';$('updated').textContent=`加载失败：${error.message}`;toast(`加载失败：${error.message}`,true);}finally{$('refresh').disabled=false;}
    }
    $('refresh').onclick=()=>refresh();
    $('autoRefresh').onclick=()=>{state.autoRefresh=!state.autoRefresh;$('autoRefresh').textContent=state.autoRefresh?'暂停刷新':'恢复刷新';toast(state.autoRefresh?'已恢复自动刷新':'已暂停自动刷新');};
    ['incidentSearch','severityFilter','statusFilter'].forEach(id=>$(id).oninput=renderIncidents);
    ['logSearch','hardwareFilter'].forEach(id=>$(id).oninput=renderLogs);
    document.querySelectorAll('[data-close]').forEach(button=>button.onclick=()=>$(button.dataset.close).close());
    document.querySelectorAll('[data-target]').forEach(button=>button.onclick=()=>$(button.dataset.target).scrollIntoView({behavior:'smooth'}));
    document.querySelectorAll('dialog').forEach(dialog=>dialog.addEventListener('click',event=>{if(event.target===dialog)dialog.close();}));
    refresh(false);setInterval(()=>{if(state.autoRefresh&&!document.hidden)refresh(false);},5000);
  </script>
</body>
</html>"""
