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
    drawUsers();
  }catch(e){
    data=null;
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
  const names={create:'Предложено дело',note:'Добавлено уточнение',join:'Запись в участники',leave:'Отзыв участия',delete:'Удалено дело'};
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
function tab(users){
  $('usersView').hidden=!users;
  $('cardsView').hidden=users;
  $('cardsTab').setAttribute('aria-pressed',String(!users));
  $('usersTab').setAttribute('aria-pressed',String(users));
}
$('cardsTab').onclick=()=>tab(false);
$('usersTab').onclick=()=>tab(true);
$('person').oninput=drawUsers;
$('refreshUsers').onclick=()=>load();
