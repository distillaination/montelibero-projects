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
  if(item.canDelete){
    const del=node('button','Удалить','link remove');
    del.onclick=()=>{
      if(confirm('Удалить дело «'+item.body.slice(0,100)+'»?')) load({action:'delete',id:item.id,version:item.version});
    };
    actions.append(del);
  }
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
  $('count').textContent=data.ideas.length;
  const list=$('list');
  list.replaceChildren();
  if(!data.ideas.length){
    const empty=node('div','','empty');
    empty.append(node('strong','Предложений пока нет'),node('p','Вы можете предложить первое дело, даже если сами не планируете участвовать.'));
    list.append(empty);
  }
  for(const item of data.ideas){
    const card=node('article','');
    const date=new Date((item.updated ?? item.created)*1000).toLocaleString('ru',{day:'numeric',month:'long',year:'numeric',hour:'2-digit',minute:'2-digit'});
    card.append(node('div',item.author+' · последнее обновление — '+date,'meta'),node('p',item.body,'body'));
    if(item.benefit) card.append(node('p',item.benefit,'benefit'));
    additions(card,item);
    const foot=node('footer','');
    const btn=node('button',item.joined?'Отозвать участие':'Готов участвовать',item.joined?'light':'');
    btn.onclick=()=>me?load({action:'participate',id:item.id,version:item.version,join:!item.joined}):login.click();
    foot.append(node('span',item.people.length?'Готовы участвовать · '+item.people.join(', '):'Пока никто не записался'),btn);
    card.append(foot);
    list.append(card);
  }
}
async function load(payload){
  if(busy) return;
  busy=true;
  $('error').hidden=true;
  document.querySelectorAll('button').forEach(b=>b.disabled=true);
  try{
    let res=await fetch('/projects/account',payload?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)}:{redirect:'manual'});
    if(!payload && !res.ok) res=await fetch('list');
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
    if(payload?.action==='create'){form.reset();toggle(false)}
  }catch(e){
    if(!payload) $('list').textContent='';
    $('error').textContent=e.message==='refreshed'?'Карточка изменилась. Список обновлён. Проверьте изменения и повторите действие.':
      e.message==='409'?'Карточка изменилась. Обновите страницу.':e.message==='429'?'Слишком много предложений. Подождите минуту.':
      payload?'Не удалось сохранить. Проверьте вход через Stellar и повторите попытку.':'Не удалось загрузить список. Обновите страницу.';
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
async function subscription(op){
  if(checking || $('profile').hidden)return;
  checking=true;
  $('subscription').disabled=true;
  try{
    const response=await fetch('/projects/account',{method:'POST',redirect:'manual',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({action:'notify',op})});
    if(!response.ok)throw Error();
    const result=await response.json();
    if(op==='status'&&!result.allowed&&!$('botLink').hidden)return;
    showSubscription(result.allowed);
    if(op==='link'&&result.token){
      $('botLink').href='https://t.me/MonteNetBot?start=projects_'+result.token;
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
  $('new').onclick=()=>me?toggle(form.hidden):login.click();
  $('cancel').onclick=()=>toggle(false);
  $('body').oninput=()=>$('body').setCustomValidity('');
  form.onsubmit=e=>{
    e.preventDefault();
    const body=$('body').value.trim();
    if(!body){$('body').setCustomValidity('Опишите дело.');form.reportValidity();return}
    load({action:'create',body,benefit:$('benefit').value.trim()});
  };
  load();
}
