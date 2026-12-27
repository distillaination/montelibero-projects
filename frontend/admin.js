'use strict';
const $=id=>document.getElementById(id);
let data=null;
function el(tag,text,cls=''){
  const n=document.createElement(tag);
  n.className=cls;
  n.textContent=text;
  return n;
}
const date=t=>new Date(t*1000).toLocaleString('ru',{dateStyle:'medium',timeStyle:'short'});
function draw(){
  if(!data)return;
  const rows=data.ideas;
  const q=$('query').value.toLowerCase().trim();
  const shown=rows.filter(i=>({all:true,new:!i.reviewed,seen:i.reviewed,empty:!i.people.length,notes:i.notes.length}[$('filter').value]) &&
    [i.author,i.body,i.benefit,...i.people,...i.notes.flatMap(n=>[n.body,n.author])].join(' ').toLowerCase().includes(q));
  $('count').textContent='Показано '+shown.length+' из '+rows.length;
  $('items').replaceChildren();
  if(!shown.length)$('items').append(el('p','Нет подходящих карточек','empty'));
  for(const i of shown){
    const card=el('article','');
    card.append(el('div',i.author+' · обновлено '+date(i.updated),'meta'),el('p',i.body,'body'));
    if(i.benefit)card.append(el('p',i.benefit,'benefit'));
    for(const n of i.notes){
      const note=el('div','','note');
      note.append(el('div',n.author+' · '+date(n.created),'meta'),el('p',n.body,'benefit'));
      card.append(note);
    }
    const foot=el('footer','');
    const btn=el('button',i.reviewed?'Вернуть к проверке':'Отметить проверенной',i.reviewed?'light':'');
    btn.onclick=()=>load({id:i.id,version:i.version,updated:i.updated,reviewed:!i.reviewed});
    foot.append(el('span',i.people.length?'Участвуют · '+i.people.join(', '):'Без участников'),btn);
    card.append(foot);
    $('items').append(card);
  }
}
async function load(body){
  $('error').hidden=true;
  document.querySelectorAll('button,input,select').forEach(n=>n.disabled=true);
  try{
    const res=await fetch('/projects/admin/data',{redirect:'manual',cache:'no-store',...(body?{
      method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})});
    if(!res.ok)throw Error(res.status);
    data=await res.json();
    draw();
    $('guests24h').textContent=data.guests24h??'—';
    drawUsers();
    setModes(data.bannerModes);
  }catch(e){
    data=null;
    $('guests24h').textContent='—';
    for(const id of ['items','count','users'])$(id).replaceChildren();
    $('error').textContent=e.message==='409'?'Карточка изменилась. Обновите список.':'Панель недоступна. Проверьте вход и обновите страницу.';
    $('error').hidden=false;
  }finally{document.querySelectorAll('button,input,select').forEach(n=>n.disabled=false)}
}
$('query').oninput=draw;
$('filter').onchange=draw;
$('reload').onclick=()=>load();
window.onpageshow=e=>{if(e.persisted)location.reload()};
load();
function daysSinceVisit(timestamp,now=new Date()){
  if(timestamp==null)return '—';
  const day=d=>Date.UTC(d.getFullYear(),d.getMonth(),d.getDate());
  return Math.max(0,(day(now)-day(new Date(timestamp*1000)))/86400000);
}
function drawUsers(){
  if(!data)return;
  const query=$('person').value.trim().toLowerCase();
  const names={create:'Предложено дело',note:'Добавлено уточнение',join:'Запись в участники',leave:'Отзыв участия',delete:'Удалено дело',
    phase:'Изменён тип',link:'Связано с другим делом',unlink:'Убрана связь',attach:'Прикреплена задача ГТМ',detach:'Откреплена задача ГТМ'};
  const cards=new Map(data.ideas.map(i=>[i.id,i.body]));
  $('users').replaceChildren();
  for(const u of data.users){
    if(!(u.name+' '+u.address+' '+(u.telegram?'@'+u.telegram:'')).toLowerCase().includes(query))continue;
    const row=el('tr','');
    const who=el('td',u.name+(u.self?' · вы':''));
    if(u.address!==u.name)who.append(el('small',u.address));
    const tg=el('td','—');
    tg.dataset.label='Telegram';
    if(u.telegram && /^[a-z][a-z0-9_]{3,31}$/i.test(u.telegram)){
      const link=el('a','@'+u.telegram);
      link.href='https://t.me/'+u.telegram;
      link.rel='noopener noreferrer';
      link.target='_blank';
      tg.replaceChildren(link);
    }
    const bot=el('td','');
    if(u.dialog===true){
      const mark=el('span','✓');
      mark.title='Подтверждено личное обращение к MonteNetBot';
      mark.setAttribute('role','img');
      mark.setAttribute('aria-label',mark.title);
      bot.append(mark);
    }
    if(u.notifyAllowed)bot.append(el('small','Уведомления разрешены'));
    bot.dataset.label='MonteNetBot';
    row.append(who,tg,bot);
    for(const [key,label] of [['last','Дней с визита'],['ideas','Дела'],['notes','Уточнения'],['joined','Участия']]){
      const cell=el('td',key==='last'?daysSinceVisit(u.last):u[key]);
      cell.dataset.label=label;
      row.append(cell);
    }
    const log=el('td','');
    if(u.actions.length){
      const details=el('details','');
      details.append(el('summary',names[u.actions[0].kind]+' · '+u.actions.length));
      for(const event of u.actions){
        const body=cards.get(event.id);
        const item=el('p',names[event.kind]+' №'+event.id);
        item.append(el('small',date(event.at)));
        if(body)item.append(document.createTextNode(body.slice(0,100)+(body.length>100?'…':'')));
        details.append(item);
      }
      log.append(details);
    }else log.textContent='Нет записанных действий';
    row.append(log);
    $('users').append(row);
  }
  $('noUsers').hidden=!!$('users').childElementCount;
}
function tab(selected){
  for(const name of ['cards','users','events','banners']){
    $(name+'View').hidden=name!==selected;
    $(name+'Tab').setAttribute('aria-pressed',String(name===selected));
  }
  if(selected==='events')refreshEvents();
}
for(const name of ['cards','users','events','banners'])$(name+'Tab').onclick=()=>tab(name);
$('person').oninput=drawUsers;
$('refreshUsers').onclick=()=>load();

const states={queued:'В очереди',delivered:'Доставлено',duplicate:'Дубль пропущен',
  dead:'Не доставлено',retry:'Повтор назначен',requeued:'Возвращено в очередь'};
const seconds=n=>n==null?'—':n<60?n+' с':n<3600?Math.floor(n/60)+' мин':Math.floor(n/3600)+' ч';
const eventTime=t=>new Date(t*1000).toLocaleString('ru',{dateStyle:'short',timeStyle:'medium'});
function queueCard(q){
  const box=el('section','','queueBox');
  const stale=q.heartbeat_seconds==null||q.heartbeat_seconds>15;
  box.append(el('h3',q.subscriber),el('p',q.heartbeat_seconds==null?'Нет сигнала обработчика':
    'Последняя проверка '+seconds(q.heartbeat_seconds)+' назад',stale?'warning':'meta'));
  const list=el('dl','');
  for(const [label,value] of [
    ['В очереди',q.pending],['Из них с повтором',q.retrying],['Старейшее в очереди',seconds(q.oldest_seconds)],
    ['Недоставлено',q.dead],['Доставлено за сутки',q.delivered],['Ошибок за сутки',q.failures],
    ['Дублей за сутки',q.duplicates],['Среднее время обработки за сутки',q.avg_ms==null?'—':q.avg_ms+' мс']
  ])list.append(el('dt',label),el('dd',value,label==='Недоставлено'&&value?'warning':''));
  box.append(list);
  return box;
}
function traceRow(row){
  const box=el('details','','traceRow');
  const title=el('summary',(states[row.state]||'Не доставлено')+' · '+row.kind);
  title.append(el('small',eventTime(row.at??row.failed_at)+' · '+row.subscriber));
  box.append(title);
  for(const [label,value] of [['Доставка',row.delivery_id],['Событие',row.event_id],
    ['Причина',row.causation_id],['Попытка',row.attempt??row.attempts],
    ['Ошибка',row.error_type],['Время обработки, мс',row.elapsed_ms]]){
    if(value!=null&&value!==0)box.append(el('p',label+' · '+value));
  }
  if(row.correlation_id){
    const link=el('button','Цепочка · '+row.correlation_id,'link');
    link.onclick=()=>{$('chain').value=row.correlation_id;findChain();$('traceForm').scrollIntoView({block:'center'})};
    box.append(link);
  }
  return box;
}
let traceId='',monitorRequest=0;
function findChain(){
  traceId=$('chain').value.trim();
  refreshEvents();
}
async function refreshEvents(){
  const request=++monitorRequest;
  const params=new URLSearchParams({monitor:'1'});
  if(traceId)params.set('correlation_id',traceId);
  try{
    const response=await fetch('/projects/admin/data?'+params,{redirect:'manual',cache:'no-store'});
    if(!response.ok)throw Error(response.status);
    const result=await response.json();
    if(request!==monitorRequest||$('eventsView').hidden)return;
    $('eventTime').textContent='Обновлено '+eventTime(result.at)+'. Автообновление каждые 15 секунд.';
    $('queues').replaceChildren(...result.queues.map(queueCard));
    if(!result.queues.length)$('queues').append(el('p','Пока нет данных об очередях.'));
    $('deadSection').hidden=!result.dead.length;
    $('deadRows').replaceChildren(...result.dead.map(traceRow));
    $('traceHint').textContent=!result.trace.length?'За последние 30 дней записей не найдено.':
      traceId?(result.truncated?'Первые 500 записей цепочки.':'Этапы цепочки в порядке выполнения.'):'Последние 50 записей за 30 дней. Откройте запись для просмотра цепочки.';
    const open=new Set([...$('traceRows').querySelectorAll('details[open]')].map(n=>n.dataset.key));
    $('traceRows').replaceChildren(...result.trace.map(row=>{
      const item=traceRow(row);
      item.dataset.key=[row.delivery_id,row.state,row.at].join('/');
      item.open=open.has(item.dataset.key);
      return item;
    }));
  }catch(e){
    if(request!==monitorRequest)return;
    $('eventTime').textContent=e.message==='400'?'Введите корректный UUID цепочки.':'Диагностика недоступна. Проверьте вход и обновите данные.';
    for(const id of ['queues','deadRows','traceRows','traceHint'])$(id).replaceChildren();
    $('deadSection').hidden=true;
  }
}
$('traceForm').onsubmit=e=>{e.preventDefault();findChain()};
$('resetChain').onclick=()=>{$('chain').value='';findChain()};
$('refreshEvents').onclick=refreshEvents;
setInterval(()=>{if(!document.hidden&&!$('eventsView').hidden)refreshEvents()},15000);

const bannerKinds=['news','name','telegram'];
for(const kind of bannerKinds){
  for(const [key,title] of [['auto','Автоматически'],['show','Показывать'],['hide','Скрывать']]){
    $('mode-'+kind).add(new Option(title,key));
  }
}
function setModes(values){
  for(const kind of bannerKinds)$('mode-'+kind).value=values[kind];
}
async function saveModes(reset){
  const modes=Object.fromEntries(bannerKinds.map(k=>[k,reset?'auto':$('mode-'+k).value]));
  const controls=$('bannerForm').querySelectorAll('button,select');
  controls.forEach(n=>n.disabled=true);
  try{
    const r=await fetch('/projects/admin/data',{method:'POST',redirect:'manual',
      headers:{'Content-Type':'application/json'},body:JSON.stringify({action:'previewBanners',modes})});
    if(!r.ok)throw Error();
    const result=await r.json();
    setModes(result.bannerModes);
    $('modeMessage').textContent=reset?'Восстановлен автоматический показ.':'Настройки сохранены.';
  }catch{$('modeMessage').textContent='Не удалось сохранить. Обновите страницу.'}
  finally{controls.forEach(n=>n.disabled=false)}
}
$('bannerForm').onsubmit=e=>{e.preventDefault();saveModes(false)};
$('resetModes').onclick=()=>saveModes(true);
