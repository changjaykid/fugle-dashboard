'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const timeValue = v => typeof v === 'string' && /(?:Z|[+-]\d\d:\d\d)$/.test(v) ? Date.parse(v) : NaN;
  const clockText = v => v && Number.isFinite(timeValue(v)) ? new Date(v).toLocaleString('zh-TW',{timeZone:'Asia/Taipei',hour12:false}) : '尚未取得';
  let data = null, busy = false;

  function system() {
    const health=data.health?.length?data.health:[{name:'資料來源',status:'pending',detail:'等待主機提供完整資料狀態'}];
    $('health').innerHTML=health.map(h=>`<article class="health-card"><div class="health-title">${esc(h.name)}<span class="tag ${h.status==='ok'?'sweet':h.status==='blocked'||h.status==='error'?'blocked':''}">${esc({ok:'正常',blocked:'受阻',error:'異常',pending:'待確認',stale:'過期',partial:'部分完成'}[h.status]||'待確認')}</span></div><p>${esc(h.detail||'尚未提供說明')}</p>${h.as_of?`<p>${clockText(h.as_of)}</p>`:''}</article>`).join('');
  }

  // --- Encrypted payload -------------------------------------------------------------------------
  // The host is GitHub Pages, so every published file answers 200 to anyone with its URL. A password
  // prompt in script would therefore protect nothing: the data would already have been fetched, and
  // the password would be in this file. So the payload itself is AES-256-GCM ciphertext and the key is
  // derived here, from what is typed, with WebCrypto. The password never leaves the browser and is in
  // no published file. The protection is only as strong as the password: this stops crawlers, search
  // engines and anyone who merely has the link, not someone who sets out to attack eight digits.
  const KEY_CACHE='radar.key';
  let vaultKey=null;
  const b64bytes=t=>Uint8Array.from(atob(t),c=>c.charCodeAt(0));
  const bytesb64=a=>btoa(String.fromCharCode(...new Uint8Array(a)));
  async function deriveKey(password,salt,iterations){
    const material=await crypto.subtle.importKey('raw',new TextEncoder().encode(password),'PBKDF2',false,['deriveKey']);
    return crypto.subtle.deriveKey({name:'PBKDF2',salt,iterations,hash:'SHA-256'},material,
      {name:'AES-GCM',length:256},true,['decrypt']);
  }
  async function openEnvelope(envelope,key){
    if(envelope.v!==1||envelope.cipher!=='AES-256-GCM')throw new Error('資料格式不相容，等待主機更新');
    const plain=await crypto.subtle.decrypt({name:'AES-GCM',iv:b64bytes(envelope.iv)},key,b64bytes(envelope.ct));
    let bytes=new Uint8Array(plain);
    if(envelope.compression==='gzip'){
      const stream=new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
      bytes=new Uint8Array(await new Response(stream).arrayBuffer());
    }
    return JSON.parse(new TextDecoder().decode(bytes));
  }
  async function fetchEnvelope(){
    const res=await fetch(`radar.enc.json?t=${Date.now()}`,{cache:'no-store',signal:AbortSignal.timeout(20000)});
    if(!res.ok)throw new Error(`雷達資料讀取失敗 (${res.status})`);
    return res.json();
  }
  // The derived key is kept on this device for thirty days, so neither a refresh nor closing the tab
  // asks for the password again (the user, 2026-10-15). It works across publishes because the payload
  // is now encrypted with one fixed salt; before that, every publish changed the key and a kept key
  // opened nothing, which showed as a blank page. A key that no longer opens the file is dropped and
  // the password asked for, never a blank page.
  const KEY_DAYS=30;
  function forget(){vaultKey=null;try{localStorage.removeItem(KEY_CACHE);sessionStorage.removeItem(KEY_CACHE);}catch(e){}}
  async function cachedKey(){
    if(vaultKey)return vaultKey;
    let stored=null;
    try{stored=JSON.parse(localStorage.getItem(KEY_CACHE)||'null');}catch(e){stored=null;}
    if(!stored||!stored.k||!(stored.until>Date.now())){forget();return null;}
    try{
      vaultKey=await crypto.subtle.importKey('raw',b64bytes(stored.k),{name:'AES-GCM',length:256},true,['decrypt']);
      return vaultKey;
    }catch(e){forget();return null;}
  }
  async function unlock(password){
    const envelope=await fetchEnvelope();
    const key=await deriveKey(password,b64bytes(envelope.salt),envelope.iterations);
    const payload=await openEnvelope(envelope,key);   // throws on a wrong password: GCM authenticates
    vaultKey=key;
    try{localStorage.setItem(KEY_CACHE,JSON.stringify({k:bytesb64(await crypto.subtle.exportKey('raw',key)),
                                                        until:Date.now()+KEY_DAYS*86400000}));}catch(e){}
    return payload;
  }
  function showLocked(message){
    // Locked means there is nothing in the page to read, not merely that something is covering it:
    // the payload is dropped and everything drawn from it is blanked.
    data=null;
    ['agents','agents-note','diary-tabs','diary-learned','diary-list','health','orders-stamp','orders-tabs','orders-list','orders-rule','find-result','paper-accounts','paper-holdings','paper-note'].forEach(id=>{$(id).innerHTML='';});
    ['agents-section','diary-section','orders-section','paper-section'].forEach(id=>{$(id).hidden=true;});
    $('lock').hidden=false;document.querySelector('main').hidden=true;
    const err=$('lock-error');
    if(message){err.hidden=false;err.textContent=message;}else{err.hidden=true;}
    $('lock-go').disabled=false;$('lock-input').disabled=false;$('lock-input').focus();$('lock-input').select();
  }
  function showUnlocked(){$('lock').hidden=true;document.querySelector('main').hidden=false;}

  // --- Simulated account -------------------------------------------------------------------------
  const money=n=>n==null?'—':Math.round(n).toLocaleString('zh-TW');
  const pct=n=>n==null?'—':`${n>=0?'+':''}${n.toFixed(2)}%`;
  const swing=n=>n==null?'':n>=0?'paper-up':'paper-down';
  function paperTable(head,rows){
    if(!rows.length)return '';
    return `<div class="paper-scroll"><table class="paper-table"><thead><tr>${head.map(h=>`<th>${esc(h)}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
  }
  const num=(n,d=2)=>n==null?'—':Number(n).toLocaleString('zh-TW',{maximumFractionDigits:d});
  const growth=n=>n==null?'—':`${n>0?'+':''}${num(n*100,1)}%`;
  const label=x=>`${esc(x.name)} ${esc(x.symbol)}`;
  const warned=x=>(x.events||[]).map(e=>`<span class="paper-tag">${esc(e)}</span>`).join('');

  const why={stop:'停損',rebalance:'換股'};
  const day=d=>d?d.slice(5).replace('-','/'):'—';
  const joined=(list,most)=>list.length>most?`${list.slice(0,most).map(label).join('、')}…共 ${list.length} 檔`:list.map(label).join('、');

  // --- Is the account working, and what does it do next ----------------------------------------------
  function status(a,p){
    const f=a.performance,buys=p.orders.filter(x=>x.account===a.key),sells=p.sells.filter(x=>x.account===a.key);
    const tag=a.current?`<span class="tag sweet">運作中</span>`:`<span class="tag blocked">沒有更新</span>`;
    let next;
    if(buys.length||sells.length)next=`<strong>${day(a.rebalance)} 開盤：買進 ${buys.length} 檔、賣出 ${sells.length} 檔</strong>，晚上 6 點後看得到成交價。`+
      (sells.length?`<br>要賣：${joined(sells,12)}`:'')+(buys.length?`<br>要買：${joined(buys,12)}`:'');
    else if(a.listed)next=`<strong>${day(a.rebalance)} 檢查過，沒有要換的股票</strong>，全部續抱。`;
    else{
      const waiting=(a.market&&a.market.day===a.rebalance?a.market.rows:[]).filter(x=>x.account==='buy').length;
      next=`<strong>下次買賣：${day(a.rebalance)} 開盤</strong>`+(waiting?`，目前看會買進 ${waiting} 檔，早上 6 點半定案。`:'。');
    }
    const acts=a.activity.map(t=>`<li><span>${day(t.day)}</span><b class="${t.side==='buy'?'act-buy':'act-sell'}">${t.side==='buy'?'買進':'賣出'}</b>`+
      `<span>${label(t)}　${num(t.shares)} 股，${num(t.price)} 元${t.side==='sell'?`，<span class="${swing(t.profit)}">${t.profit>0?'+':''}${money(t.profit)} 元</span>（${esc(why[t.reason]||t.reason)}）`:''}</span></li>`).join('');
    return `<article class="account"><div class="account-head"><h3>${esc(a.name)}</h3>${tag}</div>`+
      `<div class="paper-head"><span class="paper-equity">${money(f.net_equity)} 元</span><span class="paper-gain ${swing(f.total_return_pct)}">${pct(f.total_return_pct)}</span>`+
      `<span class="paper-bench">起始 ${money(f.starting_cash)} 元</span></div>`+
      `<dl class="agent-grid"><div><dt>持股</dt><dd>${f.open_positions} 檔<small>市值 ${money(f.holdings_value)} 元</small></dd></div>`+
      `<div><dt>現金</dt><dd>${money(f.cash)} 元</dd></div>`+
      `<div><dt>已結交易</dt><dd>${f.closed_trades} 筆<small>${f.win_rate_pct==null?'還沒有':`勝 ${f.wins} 敗 ${f.losses}`}</small></dd></div></dl>`+
      `<p class="account-next">${next}</p>`+
      `<p class="muted">${a.daily?'每個交易日檢查一次名單':'每月營收公布後換股一次'}，上次結算 ${day(a.day)} 收盤。</p>`+
      (acts?`<h4 class="paper-sub">最近買賣</h4><ul class="acts">${acts}</ul>`:'')+`</article>`;
  }

  // --- Which stocks may be bought, and any stock's own answer ------------------------------------------
  const CAN={yes:['可以買','sweet'],hold:['有的續抱','buy'],no:['先不要買','blocked']};
  let board='revenue',more=false;
  const chip=x=>`<span class="tag ${CAN[x.can][1]}">${CAN[x.can][0]}</span>`;
  const mine=x=>x.account==='held'?'<span class="paper-tag">帳戶持有</span>':x.account==='buy'?'<span class="paper-tag">帳戶要買</span>':'';
  function row(x,a,p){
    const open=x.can==='yes';
    return `<article class="card"><div class="buy-head"><span class="buy-name">${label(x)}</span>${chip(x)}${mine(x)}${warned(x)}<span class="buy-industry">${esc(x.industry||'')}</span></div>`+
      `<p class="buy-why">${esc(x.why)}</p>`+
      `<dl class="buy-grid"><div><dt>昨收</dt><dd>${num(x.close)}</dd></div>`+
      (open?`<div><dt>最高買到</dt><dd>${num(x.cap)}</dd></div><div><dt>停損</dt><dd>${num(x.cap*(1-p.rule.stop_pct/100),1)}</dd></div>`:'')+
      `<div><dt>月營收年增</dt><dd>${growth(x.growth)}</dd></div><div><dt>離一年高點</dt><dd>${x.high>=1?'就在最高':`−${num((1-x.high)*100,1)}%`}</dd></div>`+
      (open&&x.pe?`<div><dt>本益比</dt><dd>${num(x.pe)}</dd></div>`:'')+`</dl>`+
      (x.business?`<p class="buy-business">${esc(x.business)}</p>`:'')+`</article>`;
  }
  function stocks(p){
    const a=p.accounts.find(x=>x.key===board)||p.accounts[0],m=a.market;
    $('orders-tabs').innerHTML=p.accounts.map(x=>`<button type="button" data-board="${esc(x.key)}" aria-pressed="${x===a}">${esc(x.name.slice(0,2))}</button>`).join('');
    if(!m){$('orders-stamp').textContent='';$('orders-list').innerHTML='<p class="muted">名單還沒有產生，下一個交易日早上 6 點半會有。</p>';$('orders-rule').textContent='';return;}
    const yes=m.rows.filter(x=>x.can==='yes');
    $('orders-stamp').textContent=`${day(m.day)} 開盤適用，依 ${day(m.closed)} 收盤價`;
    $('orders-list').innerHTML=`<div class="buys">${(more?yes:yes.slice(0,12)).map(x=>row(x,a,p)).join('')}</div>`+
      (yes.length>12?`<button type="button" class="quiet load-more" id="orders-more">${more?'只看前 12 檔':`看全部 ${yes.length} 檔`}</button>`:'');
    $('orders-rule').textContent=`從成交量最大的${a.name.slice(0,2)}股票裡，挑月營收比自己過去一年突出、股價又接近一年最高點的前 ${p.rule.top} 檔。`+
      `開盤超過「最高買到」就不追；買進後跌 ${num(p.rule.stop_pct)}% 停損；掉出前 ${a.keep} 名才賣。`;
  }
  function find(){
    const p=data&&data.paper,box=$('find-result'),q=$('find-input').value.trim();
    if(!p||!q){box.innerHTML='';return;}
    const hits=p.accounts.flatMap(a=>(a.market?a.market.rows:[]).filter(x=>x.symbol===q||x.name.includes(q)||(/^\d{2,}$/.test(q)&&x.symbol.startsWith(q))).map(x=>[x,a])).slice(0,8);
    box.innerHTML=hits.length?`<div class="buys">${hits.map(([x,a])=>row(x,a,p)).join('')}</div>`
      :`<p class="muted">「${esc(q)}」不在選股範圍：成交量不夠大、月營收資料不滿一年，或不是一般股票。助理不會買，也沒有判斷。</p>`;
  }

  // --- What the accounts hold and have closed --------------------------------------------------------
  function holdings(a,p){
    const held=p.positions.filter(x=>x.account===a.key).sort((x,y)=>y.return_pct-x.return_pct).map(x=>
      `<tr><td title="${esc(x.business||'')}">${label(x)}${warned(x)}</td><td>${num(x.mark)}</td><td class="${swing(x.return_pct)}">${pct(x.return_pct)}</td>`+
      `<td class="${swing(x.profit)}">${money(x.profit)}</td><td>${num(x.entry)}</td><td>${num(x.stop)}</td><td>${num(x.shares)}</td>`+
      `<td>${growth(x.growth)}</td><td>${esc(x.industry||'')}</td><td>${esc(x.entry_day)}</td></tr>`);
    const closed=a.closed.slice().reverse().map(x=>
      `<tr><td>${label(x)}</td><td>${esc(x.entry_day)} → ${esc(x.exit_day)}</td><td>${num(x.shares)}</td>`+
      `<td>${num(x.entry)} → ${num(x.exit)}</td><td class="${swing(x.profit)}">${money(x.profit)}</td>`+
      `<td class="${swing(x.return_pct)}">${pct(x.return_pct)}</td><td>${esc(why[x.exit_reason]||x.exit_reason)}</td></tr>`);
    return (held.length?`<h4 class="paper-sub">${esc(a.name)}：目前持股 ${held.length} 檔</h4>`+paperTable(['股票','現價','報酬','未實現','成本','停損','股數','月營收年增','產業','買進日'],held):'')+
      (closed.length?`<h4 class="paper-sub">${esc(a.name)}：已結交易（最近 60 筆）</h4>`+paperTable(['股票','進出日期','股數','進出價','損益','報酬','原因'],closed):'');
  }
  function paper() {
    const p=data.paper;
    ['orders-section','paper-section'].forEach(id=>{$(id).hidden=!p;});
    if(!p)return;
    $('paper-accounts').innerHTML=p.accounts.map(a=>status(a,p)).join('');
    $('paper-holdings').innerHTML=p.accounts.map(a=>holdings(a,p)).join('');
    stocks(p);find();
    const r=p.retired;
    $('paper-note').textContent='這是模擬帳戶，沒有真實下單；報酬已扣手續費與證交稅。'+
      (r?`原本的波段帳戶（${r.started_day} 起）已在 ${r.day} 停用：${r.trades} 筆賺 ${r.wins} 筆，共虧 ${money(-r.net)} 元，剩下的 ${money(r.cash)} 元平分到這兩個帳戶。`:'');
  }

  // --- The three agents (scoreboard.py) ------------------------------------------------------------
  // One card each, in the order of a trading journal: what it made, how often it won, what a trade is
  // worth on average, the deepest fall from a high, and the curve. A record that could not be read says
  // so; it is never drawn as an agent with no trades.
  function curveSvg(curve){
    if(!curve||curve.length<2)return '';
    const pts=[[null,0],...curve],w=300,h=70,ys=pts.map(p=>p[1]);
    const lo=Math.min(0,...ys),hi=Math.max(0,...ys),span=(hi-lo)||1;
    const x=i=>(i/(pts.length-1))*w,y=v=>h-4-((v-lo)/span)*(h-8);
    const line=pts.map((p,i)=>`${i?'L':'M'}${x(i).toFixed(1)},${y(p[1]).toFixed(1)}`).join('');
    const end=ys[ys.length-1];
    return `<svg class="agent-curve" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" role="img" aria-label="累計損益曲線">`+
      `<line x1="0" x2="${w}" y1="${y(0)}" y2="${y(0)}" class="agent-zero"/>`+
      `<path d="${line}" class="${end>=0?'agent-line-up':'agent-line-down'}"/></svg>`;
  }
  function agents(){
    const list=data.agents,box=$('agents-section');
    if(!Array.isArray(list)||!list.length){box.hidden=true;return;}
    box.hidden=false;
    const signed=(n,d=2)=>n==null?'—':`${n>0?'+':''}${num(n,d)}`;
    const cell=(label,value,cls)=>`<div><dt>${esc(label)}</dt><dd class="${cls||''}">${value}</dd></div>`;
    $('agents').innerHTML=list.map(a=>{
      const head=`<div class="agent-head"><span class="agent-name">${esc(a.name)}</span><span class="tag ${a.money==='真錢'?'buy':''}">${esc(a.money)}</span></div>`;
      if(a.status==='error')return `<article class="agent">${head}<p class="agent-note paper-down">紀錄讀取失敗：${esc(a.detail)}</p></article>`;
      if(a.status==='not_started')return `<article class="agent">${head}<p class="agent-note">帳戶還沒有開始交易。</p></article>`;
      const per=a.avg_r!=null?`${signed(a.avg_r)} 份`:a.avg_pct!=null?`${signed(a.avg_pct,1)}%`:'—';
      const top=a.equity!=null
        ? `<span class="agent-big">${money(a.equity)} 元</span><span class="${swing(a.return_pct)}">${pct(a.return_pct)}</span>`
        : `<span class="agent-big ${swing(a.net)}">${signed(a.net)} ${esc(a.unit)}</span><span class="muted">累計已實現損益</span>`;
      const amount=n=>a.unit==='元'?(n>0?'+':'')+money(n):signed(n);
      const rows=(a.recent||[]).slice(0,5).map(t=>`<tr><td>${esc(t.day.slice(5))}</td><td>${esc(t.symbol)}${a.unit==='元'||!t.side?'':`・${esc(t.side)}`}</td>`+
        `<td class="${swing(t.net)}">${amount(t.net)}</td><td>${t.r!=null?signed(t.r)+' 份':t.pct!=null?signed(t.pct,1)+'%':'—'}</td></tr>`).join('');
      return `<article class="agent">${head}<div class="agent-top">${top}</div>`+
        `<dl class="agent-grid">`+
        cell('交易筆數',a.trades?`${a.trades} 筆`:'0 筆',)+
        cell('勝率',a.win_pct==null?'—':`${num(a.win_pct,1)}%<small>勝 ${a.wins}／敗 ${a.losses}</small>`)+
        cell('獲利因子',a.profit_factor==null?'—':num(a.profit_factor),a.profit_factor==null?'':a.profit_factor>=1?'paper-up':'paper-down')+
        cell('平均每筆',per,swing(a.avg_r??a.avg_pct))+
        cell('最大回撤',a.trades?`${a.unit==='元'?money(a.max_drawdown):num(a.max_drawdown)} ${esc(a.unit)}${a.max_drawdown_pct!=null?`<small>起始資金的 ${num(a.max_drawdown_pct,1)}%</small>`:''}`:'—')+
        cell('起算日',esc(a.started_day||a.first_day||'—'))+
        `</dl>${curveSvg(a.curve)}${weekStrip(a)}`+
        (rows?`<div class="paper-scroll"><table class="paper-table"><thead><tr><th>日期</th><th>${a.unit==='元'?'股票':'商品・方向'}</th><th>損益</th><th>${a.unit==='元'?'報酬':'份'}</th></tr></thead><tbody>${rows}</tbody></table></div>`:'<p class="agent-note">還沒有已結束的交易。</p>')+
        `</article>`;
    }).join('');
    $('agents-note').textContent='獲利因子＝總獲利除以總虧損，大於 1 才是賺錢。平均每筆的「份」是以每筆原本設定的最大虧損為 1 份；台股模擬帳戶沒有固定虧損額，改用每筆報酬率。外匯是券商模擬帳戶，台股兩個也是模擬帳戶，只有幣安是真錢。';
  }

  // --- The diary (stock_radar/diary.py): every trade, step by step, and what it taught ------------------
  const CAUSE={cost:'行情幾乎沒走，賠在手續費和點差',market:'進場後行情變了',rule:'方向沒變，先被打到停損',unknown:'資料不夠，無法判斷'};
  let teller=null,allTrades=false;
  const at=t=>new Date(t*1000).toLocaleString('zh-TW',{timeZone:'Asia/Taipei',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
  const plus=(n,unit)=>n==null?'—':`${n>0?'+':''}${unit==='元'?money(n):num(n)} ${esc(unit)}`;
  function weekStrip(a){
    const w=a.weeks||[];
    if(!w.length)return '';
    const met=w.filter(x=>x[1]>0).length,now=w[w.length-1];
    const bars=w.map(([d,n],i)=>`<li class="${n>0?'met':n<0?'missed':''}"><b>${n>0?'✓':n<0?'✗':'–'}</b><span>${esc(day(d))}</span><em>${n?plus(n,a.unit).replace(/ .*/,''):'0'}</em>${i===w.length-1?'<i>本週</i>':''}</li>`).join('');
    return `<h4 class="paper-sub">每週目標：本金成長</h4><p class="agent-note">本週目前 <span class="${swing(now[1])}">${plus(now[1],a.unit)}</span>；最近 ${w.length} 週有 ${met} 週成長。</p><ul class="weeks">${bars}</ul>`;
  }
  function trade(t){
    const line=(k,v)=>v?`<div><dt>${k}</dt><dd>${v}</dd></div>`:'';
    const result=t.closed?`<span class="${swing(t.net)}">${plus(t.net,t.unit)}</span>`:'<span class="tag buy">持有中</span>';
    const risk=t.risk?`（碰到約賠 ${t.unit==='元'?money(t.risk):num(t.risk)} ${esc(t.unit)}${t.risk_pct!=null?`，帳戶的 ${num(t.risk_pct,1)}%`:''}）`:'';
    return `<details class="trade"><summary><span class="trade-at">${at(t.opened)}</span><span class="trade-what"><strong>${esc(t.name)}</strong> ${esc(t.side||'')}<small>${esc(t.rule||'')}</small></span>${result}</summary>`+
      `<dl>${line('為什麼',esc(t.why))}${line('數量',esc(t.size))}${line('進場',t.entry?num(t.entry,8):'')}${line('停損',t.stop?num(t.stop,8)+risk:'')}${line('停利',esc(t.take))}${line('移動停損',esc(t.trail))}`+
      (t.closed?line('出場',`${t.exit_price?num(t.exit_price,8)+'，':''}${esc(t.exit_why)}`):'')+
      line('復盤',t.review?esc(t.review.lesson):'')+`</dl>`+
      `<ol class="steps">${t.steps.map(s=>`<li><span>${at(s[0])}</span>${esc(s[1])}</li>`).join('')}</ol></details>`;
  }
  function diary(){
    const list=(data.agents||[]).filter(a=>a.diary),box=$('diary-section');
    box.hidden=!list.length;
    if(!list.length)return;
    const a=list.find(x=>x.key===teller)||list[0];
    $('diary-tabs').innerHTML=list.map(x=>`<button type="button" data-teller="${esc(x.key)}" aria-pressed="${x===a}">${esc(x.name)}</button>`).join('');
    const rows=(a.learned||[]).map(r=>`<tr><td>${esc(r.rule)}${r.avg_best!=null?`<small>平均最多曾賺 ${num(r.avg_best)} 份</small>`:''}${r.cause?`<small>賠錢多半因為：${CAUSE[r.cause]}（${r.cause_count}／${r.causes} 筆）</small>`:''}</td><td>${r.trades} 筆<small>勝 ${num(r.wins/r.trades*100,0)}%</small></td>`+
      `<td class="${swing(r.net)}">${plus(r.net,'')}</td><td>${r.avg_r==null?'—':`${r.avg_r>0?'+':''}${num(r.avg_r)} 份`}</td></tr>`);
    $('diary-learned').innerHTML=rows.length?`<h4 class="paper-sub">每套打法學到什麼</h4>`+paperTable(['打法','筆數','損益','平均實拿'],rows):'';
    const some=allTrades?a.diary:a.diary.slice(0,15);
    $('diary-list').innerHTML=(some.length?some.map(trade).join(''):'<p class="muted">還沒有交易。</p>')+
      (a.diary.length>15?`<button type="button" class="quiet load-more" id="diary-more">${allTrades?'只看前 15 筆':`看全部 ${a.diary.length} 筆`}</button>`:'');
  }

  function draw(){
    $('last-scan').textContent=`最後更新 ${clockText(data.generated_at)}`;
    $('market-date').textContent=`${new Date().toLocaleDateString('zh-TW',{timeZone:'Asia/Taipei'})} · 台北`;
    $('notice').hidden=true;
    agents();diary();paper();system();
  }
  function accept(next){
    if(next.schema_version!==2||!['live','simulation','initializing'].includes(next.mode))throw new Error('資料格式不相容，等待主機更新');
    return next;
  }

  async function load() {
    if(busy)return;busy=true;$('refresh').disabled=true;
    try {
      const key=await cachedKey();
      if(!key){showLocked();return;}
      let opened;
      try{opened=await openEnvelope(await fetchEnvelope(),key);}
      catch(e){if(e&&e.name==='OperationError'){forget();showLocked('資料已更新，請重新輸入一次密碼。');return;}throw e;}
      data=accept(opened);
      draw();
    } catch(e) {
      $('notice').hidden=false;$('notice').className='notice error';
      $('notice').textContent=`${e.message}。${data?'目前保留上次資料。':'目前無可用資料，請稍後重新整理。'}`;
    } finally {busy=false;$('refresh').disabled=false;}
  }
  $('refresh').addEventListener('click',load);
  $('find-input').addEventListener('input',find);
  $('diary-section').addEventListener('click',e=>{
    const tab=e.target.closest('[data-teller]');
    if(tab){teller=tab.dataset.teller;allTrades=false;}else if(e.target.id==='diary-more')allTrades=!allTrades;else return;
    diary();
  });
  $('orders-section').addEventListener('click',e=>{
    const tab=e.target.closest('[data-board]');
    if(tab){board=tab.dataset.board;more=false;}else if(e.target.id==='orders-more')more=!more;else return;
    stocks(data.paper);
  });
  $('lock-form').addEventListener('submit',async e=>{
    e.preventDefault();
    const password=$('lock-input').value;
    if(!password)return;
    $('lock-go').disabled=true;$('lock-input').disabled=true;$('lock-error').hidden=true;$('lock-go').textContent='解開中…';
    try{
      data=accept(await unlock(password));
      $('lock-input').value='';$('lock-go').textContent='解鎖';
      showUnlocked();draw();
      setInterval(load,60000);
    }catch(err){
      $('lock-go').textContent='解鎖';
      showLocked(err?.name==='OperationError'?'密碼不對。':`無法解開：${err.message}`);
    }
  });
  (async()=>{
    if(await cachedKey()){showUnlocked();await load();setInterval(load,60000);}
    else showLocked();
  })();
})();
