'use strict';
const $=id=>document.getElementById(id);
const form=$('editor'), login=$('login');
let me, busy=false;
function node(tag,text,cls=''){
  const n=document.createElement(tag);
  n.textContent=text;
  n.className=cls;
  return n;
}
// The first line of a card is its title, here and in GTM.
function short(text){
  const title=text.split('\n')[0];
  return title.length>90?title.slice(0,89).trimEnd()+'…':title;
}
function toggle(open){
  form.hidden=!open;
  $('new').setAttribute('aria-expanded',String(open));
  if(open) $('body').focus();
  else $('new').focus();
}
const drafts=new Map();
function additions(card,item){
  for(const note of item.notes){
    const block=node('div','','note');
    const date=new Date(note.created*1000).toLocaleDateString('ru');
    block.append(node('div',note.author+' · '+date,'meta'),node('p',note.body,'benefit'));
    card.append(block);
  }
  const actions=node('div','','actions');
  const add=node('button','Добавить уточнение или предложение','link');
  actions.append(add);
  const editor=node('form','','note');
  const label=node('label','Уточнение или предложение');
  const input=node('textarea','');
  input.required=true;
  input.maxLength=1000;
  input.rows=3;
  input.value=drafts.get(item.id)||'';
  input.oninput=()=>{input.setCustomValidity('');drafts.set(item.id,input.value)};
  label.append(input);
  const cancel=node('button','Отмена','light');
  cancel.type='button';
  editor.append(label,node('button','Добавить'),' ',cancel);
  function open(show){
    editor.hidden=!show;
    add.setAttribute('aria-expanded',String(show));
  }
  open(drafts.has(item.id));
  add.onclick=()=>{
    if(!me) return login.click();
    open(true);
    input.focus();
  };
  cancel.onclick=()=>{drafts.delete(item.id);input.value='';open(false);add.focus()};
  editor.onsubmit=e=>{
    e.preventDefault();
    const body=input.value.trim();
    if(!body){input.setCustomValidity('Введите текст.');input.reportValidity();return}
    load({action:'note',id:item.id,version:item.version,body});
  };
  card.append(actions,editor);
  pathActions(actions,item);
  if(item.canDelete){
    const del=node('button','Удалить','link remove');
    del.onclick=()=>{
      if(confirm('Удалить дело «'+short(item.body)+'»?')) load({action:'delete',id:item.id,version:item.version});
    };
    actions.append(del);
  }
  nextSteps(card,item);
}
const accountButton=$('accountButton'),accountLinks=$('accountLinks');
function menu(open){
  accountLinks.hidden=!open;
  accountButton.setAttribute('aria-expanded',String(open));
}
accountButton.onclick=()=>menu(accountLinks.hidden);
document.addEventListener('click',e=>{if(!$('accountMenu').contains(e.target))menu(false)});
document.addEventListener('focusin',e=>{if(!$('accountMenu').contains(e.target))menu(false)});
document.addEventListener('keydown',e=>{
  if(e.key==='Escape'&&!accountLinks.hidden){menu(false);accountButton.focus()}
});
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload()});
function renderAccount(data){
  me=data.me;
  menu(false);
  $('accountMenu').hidden=!me;
  login.hidden=!!me;
  $('accountName').textContent=me||'';
  $('adminLink')?.remove();
  if(data.admin){
    const link=node('a','Панель администратора');
    link.id='adminLink';
    link.href='/projects/admin/';
    $('logout').before(link);
  }
}
function render(data){
  renderAccount(data);
  drawBanners(data.banners, data.ideas);
  drawPath(data.ideas);
  if(me)refresh();
}
function drawCard(item){
  const card=node('article','');
  card.id='project-'+item.id;
  const date=new Date((item.updated ?? item.created)*1000).toLocaleString('ru',{day:'numeric',month:'long',year:'numeric',hour:'2-digit',minute:'2-digit'});
  const meta=node('div','','meta');
  meta.append(node('span',phases[item.phase].one,'tag '+item.phase),item.author+' · последнее обновление — '+date);
  const [title,...details]=item.body.split('\n');
  card.append(meta,node('p',title,'body'));
  if(details.length)card.append(node('p',details.join('\n').trim(),'benefit'));
  if(item.benefit) card.append(node('p',item.benefit,'benefit'));
  relations(card,item);
  additions(card,item);
  const foot=node('footer','');
  const btn=node('button',item.joined?'Отозвать участие':'Готов участвовать',item.joined?'light':'');
  btn.onclick=()=>me?load({action:'participate',id:item.id,version:item.version,join:!item.joined}):login.click();
  const people=node('span',item.people.length?'Готовы участвовать · '+item.people.join(', '):'Пока никто не записался');
  people.append(node('span','','power'));
  foot.append(people,btn);
  card.append(foot);
  return card;
}
function failure(code,payload){
  if(!payload)return 'Не удалось загрузить список. Обновите страницу.';
  if(code==='refreshed')return payload.action==='create'?
    'Такое дело у вас уже есть, или связанная карточка изменилась. Список обновлён.':
    'Карточка изменилась. Список обновлён. Проверьте изменения и повторите действие.';
  if(code==='409')return 'Карточка изменилась. Обновите страницу.';
  if(code==='400'&&payload.action==='attach')return 'Задачи с таким номером в ГТМ нет.';
  if(code==='429')return payload.action?'Слишком много изменений. Подождите минуту.':
    'Сегодня создано уже много задач. Прикрепите существующую или вернитесь завтра.';
  if(code==='503')return 'ГТМ сейчас не отвечает. Попробуйте позже.';
  return 'Не удалось сохранить. Проверьте вход через Stellar и повторите попытку.';
}
async function load(payload,url='/projects/account'){
  if(busy) return;
  busy=true;
  $('error').hidden=true;
  document.querySelectorAll('button').forEach(b=>b.disabled=true);
  try{
    let res=await fetch(url,payload?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)}:{redirect:'manual'});
    if(!payload && !res.ok){
      const guest=res.status===401||res.type==='opaqueredirect';
      res=await fetch('list',guest?{headers:{'X-Projects-Guest':'1'}}:{});
    }
    if(payload && res.status===409){
      const fresh=await fetch('/projects/account',{cache:'no-store',redirect:'manual'});
      if(fresh.ok){
        render(await fresh.json());
        throw Error('refreshed');
      }
    }
    if(!res.ok) throw Error(res.status);
    const data=await res.json();
    if(['note','delete'].includes(payload?.action)) drafts.delete(payload.id);
    render(data);
    if(payload?.action==='create'){
      form.reset();
      toggle(false);
      const id=Math.max(...data.ideas.map(item=>item.id));
      if(relation)go('?focus='+id);
      else reveal(id);
    }else if(payload){
      // The card moves up in the list, and a new type moves it to another filter.
      const {focus,view}=current();
      if(payload.action==='phase'&&!focus&&phases[view])go('?view='+payload.phase);
      $('project-'+payload.id)?.scrollIntoView({block:'nearest'});
    }
  }catch(e){
    if(!payload) $('list').textContent='';
    $('error').textContent=failure(e.message,payload);
    $('error').hidden=false;
    $('error').scrollIntoView({block:'nearest'});
  }finally{
    busy=false;
    document.querySelectorAll('button').forEach(b=>b.disabled=false);
  }
}
let subscribed=false,checking=false;
function showSubscription(allowed){
  subscribed=allowed;
  $('permission').textContent=allowed?'Подписка включена.':'Вы не подписаны.';
  $('subscription').textContent=allowed?'Отписаться':'Получить ссылку для подписки';
  $('botLink').hidden=$('linkInfo').hidden=true;
  $('botLink').removeAttribute('href');
}
async function notifyRequest(op){
    const response=await fetch('/projects/account',{method:'POST',redirect:'manual',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action:'notify',op})});
    if(!response.ok)throw Error();
    return response.json();
}
function botUrl(token){
  if(!/^[a-zA-Z0-9_-]{32}$/.test(token))throw Error();
  return 'https://t.me/MonteNetBot?start=projects_'+token;
}
async function openTelegram(button,status){
  if(button.disabled)return;
  button.disabled=true;
  status.textContent='Открываем Telegram…';
  try{
    const result=await notifyRequest('link');
    if(result.allowed){
      status.textContent='Подписка уже включена.';
      button.hidden=true;
      return;
    }
    location.assign(botUrl(result.token));
  }catch{
    button.disabled=false;
    status.textContent='Не удалось получить ссылку. Попробуйте ещё раз.';
  }
}
async function subscription(op){
  if(checking || $('profile').hidden)return;
  checking=true;
  $('subscription').disabled=true;
  try{
    const result=await notifyRequest(op);
    if(op==='status'&&!result.allowed&&!$('botLink').hidden)return;
    showSubscription(result.allowed);
    if(op==='link'&&result.token){
      $('botLink').href=botUrl(result.token);
      $('botLink').hidden=$('linkInfo').hidden=false;
      $('subscription').textContent='Обновить ссылку';
    }
  }catch{
    $('permission').textContent='Не удалось проверить подписку. Обновите страницу.';
  }finally{checking=false;$('subscription').disabled=false}
}
async function loadProfile(){
  try{
    const response=await fetch('/projects/account',{redirect:'manual',cache:'no-store'});
    if(!response.ok)throw Error();
    const data=await response.json();
    if(!data.profile)throw Error();
    renderAccount(data);
    $('profileName').textContent=me;
    $('registered').textContent=new Date(data.profile.registeredAt*1000).toLocaleDateString('ru',
      {day:'numeric',month:'long',year:'numeric'});
    $('userId').textContent=data.profile.userId;
    showSubscription(data.notifyAllowed);
    $('profile').hidden=false;
  }catch{
    login.hidden=false;
    $('error').textContent='Не удалось загрузить профиль. Проверьте вход через Stellar.';
    $('error').hidden=false;
  }
}
if($('profile')){
  $('subscription').onclick=()=>subscription(subscribed?'revoke':'link');
  window.addEventListener('focus',()=>subscription('status'));
  loadProfile();
}else{
  startPath();
  $('new').onclick=()=>{
    if(!me)return login.click();
    if(form.hidden)propose(phases[current().view]?current().view:'solution');
    else toggle(false);
  };
  $('cancel').onclick=()=>toggle(false);
  $('body').oninput=()=>$('body').setCustomValidity('');
  form.onsubmit=e=>{
    e.preventDefault();
    const body=$('body').value.trim();
    if(!body){$('body').setCustomValidity('Опишите дело.');form.reportValidity();return}
    load({action:'create',phase:$('phase').value,...relation,body,benefit:$('benefit').value.trim()});
  };
  load().then(revealHash);
}

let bannerCards=[],lastActivity=Date.now(),bannerBusy=false;
const titles={news:'Пока вас не было',name:'Как к вам обращаться?',telegram:'Уведомления в Telegram'};
const categories={create:'Новые дела',note:'Уточнения в ваших делах и делах с вашим участием',join:'Новые участники ваших дел'};
function drawBanners(state,cards){
  if(cards){bannerCards=cards;lastActivity=Date.now()}
  const root=$('banners');
  root.dataset.visit=state?.visit||'';
  root.replaceChildren();
  root.hidden=!state?.items?.length;
  if(root.hidden)return;
  for(const item of state.items){
    const box=node('section','','banner '+item.kind);
    box.dataset.kind=item.kind;
    const close=node('button','×','dismiss');
    close.setAttribute('aria-label','Закрыть: '+titles[item.kind]);
    const dismiss=permanent=>{
      if(item.test){box.remove();root.hidden=!root.children.length;return}
      sendBanner({action:'dismissBanner',visit:state.visit,kind:item.kind,permanent});
    };
    close.onclick=()=>dismiss(false);
    box.append(close,node('h2',titles[item.kind]));
    if(item.test)box.append(node('span',item.changes?.some(c=>!c.id)?'Тест · пример данных':'Тест','testTag'));
    if(item.kind==='news'){
      for(const [key,label] of Object.entries(categories)){
        const rows=item.changes.filter(c=>c.action===key);
        if(!rows.length)continue;
        const total=rows.reduce((n,r)=>n+r.count,0);
        const details=node('details','');
        const text=label+' · '+total;
        if(!rows[0].id){box.append(node('p',text));continue}
        details.append(node('summary',text));
        for(const row of rows){
          const card=bannerCards.find(i=>i.id===row.id);
          const link=node('a',(card?short(card.body):'Дело №'+row.id)+(row.count>1?' · '+row.count:''));
          link.href='#project-'+row.id;
          details.append(link);
        }
        box.append(details);
      }
    }else{
      const name=item.kind==='name';
      box.append(node('p',name?'Укажите имя в BSN, чтобы участники видели его вместо адреса Stellar.':
        'Подпишитесь на новые дела и изменения. Рассылка пока не запущена.'));
      if(name){
        const link=node('a','Указать имя в BSN','bannerAction');
        link.href='https://bsn.expert/editor/profile';
        link.target='_blank';
        link.rel='noopener noreferrer';
        box.append(link);
      }else{
        const button=node('button','Подписаться в Telegram','bannerAction');
        const status=node('span','');
        status.setAttribute('role','status');
        button.onclick=()=>openTelegram(button,status);
        box.append(button,status);
      }
    }
    if(item.kind!=='telegram'){
      const never=node('button','Больше не показывать','link never');
      never.onclick=()=>dismiss(true);
      box.append(never);
    }
    root.append(box);
  }
}
async function sendBanner(payload){
  if(!me||!$('banners'))return;
  if(bannerBusy){await bannerBusy;return sendBanner(payload)}
  let finish;
  bannerBusy=new Promise(resolve=>{finish=resolve});
  try{
    const r=await fetch('/projects/account',{method:'POST',redirect:'manual',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    if(!r.ok)throw Error();
    const state=await r.json();
    if(payload.action==='dismissBanner'||state.visit!==$('banners').dataset.visit)drawBanners(state);
    $('banners').dataset.visit=state.visit;
    lastActivity=Date.now();
  }catch{
    if(payload.action==='dismissBanner'){
      $('error').textContent='Не удалось закрыть баннер. Обновите страницу.';
      $('error').hidden=false;
    }
  }finally{bannerBusy=false;finish()}
}
if($('banners')){
  const active=()=>{
    if(!me||document.hidden||busy||bannerBusy)return;
    const gap=Date.now()-lastActivity;
    if(gap>=1800000){lastActivity=Date.now();load()}
    else if(gap>=60000)sendBanner({action:'bannerActivity'});
  };
  for(const event of ['pointerdown','keydown','scroll','focus'])window.addEventListener(event,active,{passive:true});
  document.addEventListener('visibilitychange',active);
}
