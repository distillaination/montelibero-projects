'use strict';
// The path from problems to programs, balances behind the cards and tasks in GTM.
const phases={
  problem:{one:'Проблема',many:'Проблемы',fresh:'Новая проблема',wait:'Ждёт решения',
    hint:'Что мешает движению. На одну проблему может быть несколько решений.',
    body:'Что мешает движению или участникам?',benefit:'Кого это касается и как?'},
  solution:{one:'Решение',many:'Решения',fresh:'Новое решение',wait:'Ждёт проекта',
    hint:'Что можно сделать. Решение, за которое берутся, становится проектом.',
    body:'Что предлагаете сделать?',benefit:'Чем полезно для движения или участников движения?'},
  project:{one:'Проект',many:'Проекты',fresh:'Новый проект',wait:'Ждёт задач в ГТМ',
    hint:'Решения в работе. Проект делится на задачи в ГТМ, проекты с общей целью собираются в программу.',
    body:'Что и к какому сроку будет сделано?',benefit:'По чему поймём, что проект удался?'},
  program:{one:'Программа',many:'Программы',fresh:'Новая программа',wait:'Ждёт проектов',
    hint:'Проекты с общей целью.',
    body:'Какой общей цели служат проекты программы?',benefit:'По чему поймём, что цель достигнута?'}
};
const order=Object.keys(phases);
const views={
  all:{hint:'Проблема получает решения, решение становится проектом, проекты собираются в программу.',has:()=>true},
  waiting:{hint:'Проблемы без решений, решения без проектов, проекты без задач ГТМ и программы без проектов.',
    has:item=>item.waiting}
};
for(const phase of order)views[phase]={hint:phases[phase].hint,has:item=>item.phase===phase};
const statuses={'not started':'не начата','accepted by coordinator':'согласована координатором',
  'accepted by executor':'принята исполнителем','in progress':'в работе','done':'выполнена',
  'result approved':'результат принят','canceled':'отменена'};
const sorts={updated:item=>item.updated,people:item=>item.people.length,
  labr:item=>resources?.cards[item.id]?.labr??0,mtlrect:item=>resources?.cards[item.id]?.mtlrect??0};
let ideas=[],resources=null,tasks=null,relation=null,refreshes=0,drawn='';

const byId=id=>ideas.find(item=>item.id===id);
const short=text=>text.length>90?text.slice(0,89).trimEnd()+'…':text;
const precedes=(a,b)=>order.indexOf(a.phase)<order.indexOf(b.phase);
const pair=(a,b)=>precedes(a,b)?[a,b]:[b,a];
const linked=(earlier,later)=>later.sources.some(source=>source.id===earlier.id);
const laterThan=item=>ideas.filter(other=>linked(item,other));
function current(){
  const query=new URLSearchParams(location.search);
  const focus=byId(Number(query.get('focus'))),view=query.get('view');
  return {focus,view:Object.hasOwn(views,view)?view:'all'};
}
function go(query){
  history.pushState(null,'',location.pathname+query);
  drawPath();
  $('views').scrollIntoView({block:'nearest'});
}
// The address keeps the choice, so a filter or a chain can be shared and opened in a new tab.
function transition(link,query){
  link.href=location.pathname+query;
  link.onclick=e=>{
    if(e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;
    e.preventDefault();
    go(query);
  };
  return link;
}
function reveal(id){
  if(!byId(id))return;
  if(!$('project-'+id))go('?focus='+id);
  $('project-'+id).scrollIntoView({block:'center'});
}
function revealHash(){
  const id=location.hash.match(/^#project-(\d+)$/);
  if(id)reveal(Number(id[1]));
}

function drawPath(list=ideas){
  ideas=list;
  drawn=location.search;
  const {focus,view}=current();
  for(const link of document.querySelectorAll('#views a')){
    const key=link.dataset.view;
    link.querySelector('b').textContent=ideas.filter(views[key].has).length;
    if(!focus&&key===view)link.setAttribute('aria-current','true');
    else link.removeAttribute('aria-current');
  }
  $('hint').replaceChildren(...focus?['Цепочка дела «'+short(focus.body)+'». ',
    transition(node('a','Показать все дела'),'')]:[views[view].hint]);
  const sorting=sorts[$('sort').value];
  const shown=ideas.filter(focus?item=>focus.chain.includes(item.id):views[view].has)
    .sort((a,b)=>sorting(b)-sorting(a));
  const root=$('list');
  root.replaceChildren();
  if(focus){
    for(const phase of order){
      const step=shown.filter(item=>item.phase===phase);
      if(step.length)root.append(node('h3',phases[phase].many,'step'),...step.map(drawCard));
    }
    $('project-'+focus.id).classList.add('focused');
  }else root.append(...shown.map(drawCard));
  if(!shown.length){
    const empty=node('div','','empty');
    empty.append(...ideas.length?[node('strong','Здесь пока пусто'),node('p',view==='waiting'?
      'Каждое дело уже получило следующий шаг.':'Вы можете предложить первое дело.')]:
      [node('strong','Предложений пока нет'),
        node('p','Вы можете предложить первое дело, даже если сами не планируете участвовать.')]);
    root.append(empty);
  }
  showResources();
  showTasks();
}

function relations(card,item){
  const box=node('div','','path');
  const row=(text,link,removal,label)=>{
    const line=node('p',text);
    line.append(link);
    if(removal){
      const button=node('button','×','unlink');
      button.title=label;
      button.setAttribute('aria-label',label);
      button.onclick=()=>load(removal);
      line.append(' ',button);
    }
    box.append(line);
  };
  const related=(arrow,other)=>{
    const [earlier,later]=pair(item,other);
    row(arrow+' '+phases[other.phase].one+': ',transition(node('a',short(other.body)),'?focus='+other.id),
      later.sources.find(source=>source.id===earlier.id).canRemove&&
      {action:'unlink',id:later.id,source:earlier.id,version:later.version},'Убрать связь');
  };
  for(const {id} of item.sources)related('←',byId(id));
  for(const other of laterThan(item))related('→',other);
  for(const {id,canRemove} of item.tasks){
    const task=node('span','');
    const link=node('a','Задача ГТМ №'+id);
    link.href='https://task.eurmtl.me/task/'+id;
    link.target='_blank';
    link.rel='noopener noreferrer';
    const status=node('span','');
    status.dataset.task=id;
    task.append(link,status);
    row('',task,canRemove&&{action:'detach',id:item.id,task:id,version:item.version},'Открепить задачу №'+id);
  }
  if(item.chain.length>1&&current().focus!==item){
    box.append(transition(node('a','Вся цепочка · '+item.chain.length),'?focus='+item.id));
  }
  if(box.children.length)card.append(box);
}

// A new card on the path, before or after the given one.
function continueWith(phase,item){
  propose(phase,{[precedes({phase},item)?'target':'source']:item.id});
}
// A button with a small form under its row. The form is built on the first click.
function action(row,text,style,label,build,verb,submit){
  const button=node('button',text,style);
  let box,input;
  const show=open=>{box.hidden=!open;button.setAttribute('aria-expanded',String(open))};
  button.setAttribute('aria-expanded','false');
  button.onclick=()=>{
    if(!me)return login.click();
    if(!box){
      box=node('form','','note');
      input=build();
      const caption=node('label',label);
      caption.append(input);
      const cancel=node('button','Отмена','light');
      cancel.type='button';
      cancel.onclick=()=>{show(false);button.focus()};
      box.append(caption,node('button',verb),' ',cancel);
      box.onsubmit=e=>{e.preventDefault();submit(input)};
      row.after(box);
    }
    show(true);
    input.focus();
  };
  row.append(button);
}
const available=(item,phase)=>ideas.filter(other=>other.phase===phase&&!linked(...pair(item,other)));
function choice(item,among){
  const select=node('select','');
  const blank=new Option('Выберите дело','',true,true);
  blank.disabled=true;
  select.required=true;
  select.append(blank);
  for(const phase of among){
    const group=node('optgroup','');
    group.label=phases[phase].many;
    group.append(...available(item,phase).map(other=>new Option(short(other.body),other.id)),
      new Option('＋ '+phases[phase].fresh,phase));
    select.append(group);
  }
  return select;
}
function connect(item,select){
  const other=byId(Number(select.value));
  if(!other)return continueWith(select.value,item);
  const [earlier,later]=pair(item,other);
  load({action:'link',id:later.id,source:earlier.id,version:later.version});
}
function pathActions(row,item){
  action(row,'Связать с делом','link','С чем связать?',
    ()=>choice(item,order.filter(phase=>phase!==item.phase)),'Связать',select=>connect(item,select));
  action(row,'Прикрепить задачу','link','Номер задачи ГТМ или ссылка на неё',()=>{
    const input=node('input','');
    input.required=true;
    input.oninput=()=>input.setCustomValidity('');
    return input;
  },'Прикрепить',input=>{
    const found=input.value.trim().match(/^(?:[№#]\s*|https:\/\/task\.eurmtl\.me\/task\/)?(\d{1,9})(?:[/?#].*)?$/);
    if(!found){input.setCustomValidity('Укажите номер задачи или ссылку на неё.');input.reportValidity();return}
    load({action:'attach',id:item.id,task:Number(found[1]),version:item.version});
  });
  if(item.canMove)action(row,'Изменить тип','link','Тип карточки',()=>{
    const select=node('select','');
    for(const phase of order){
      const option=new Option(phases[phase].one,phase,false,phase===item.phase);
      option.disabled=!item.sources.every(({id})=>precedes(byId(id),{phase}))||
        !laterThan(item).every(other=>precedes({phase},other));
      select.append(option);
    }
    return select;
  },'Изменить',select=>load({action:'phase',id:item.id,phase:select.value,version:item.version}));
}
// One operation at a time: the next card, a new type, a link or a task.
function nextSteps(card,item){
  const row=node('div','','next');
  card.append(row);
  const add=(text,run)=>{
    const button=node('button',text,'light');
    button.onclick=()=>me?run():login.click();
    row.append(button);
    return button;
  };
  const join=(phase,text,label,verb)=>available(item,phase).length?
    action(row,text,'light',label,()=>choice(item,[phase]),verb,select=>connect(item,select)):
    add(text,()=>continueWith(phase,item));
  const grown=phase=>laterThan(item).some(other=>other.phase===phase);
  if(item.waiting)row.append(node('span',phases[item.phase].wait,'wait'));
  if(item.phase==='problem')add('Предложить решение',()=>continueWith('solution',item));
  if(item.phase==='solution'){
    if(item.canMove&&!grown('project')){
      add('Сделать проектом',()=>load({action:'phase',id:item.id,phase:'project',version:item.version}));
    }else add('Начать проект',()=>continueWith('project',item));
    if(!item.sources.length)join('problem','Указать проблему','Какую проблему решает?','Указать');
  }
  if(item.phase==='project'&&!grown('program'))join('program','Включить в программу','В какую программу?','Включить');
  if(item.phase==='program')join('project','Добавить проект','Какой проект?','Добавить');
  if(!item.tasks.length){
    const create=add('Создать задачу в ГТМ',()=>{
      const question='Создать в ГТМ задачу «'+short(item.body)+'»?\n\n'+
        'Заказчиком будете вы, если к вашему счёту привязан Telegram и он есть в ГТМ.';
      if(confirm(question))load({id:item.id,version:item.version},'/projects/tasks');
    });
    create.classList.add('createTask');
    create.hidden=true;
  }
}

function propose(phase,related=null){
  relation=related;
  const other=byId(related?.source??related?.target);
  for(const option of $('phase').options){
    const own={phase:option.value};
    option.disabled=!!other&&!(related.source?precedes(other,own):precedes(own,other));
  }
  $('phase').value=phase;
  $('relation').textContent=other?'Связано: '+phases[other.phase].one.toLowerCase()+' «'+short(other.body)+'»':'';
  $('relation').hidden=!other;
  labels();
  toggle(true);
}
function labels(){
  const phase=phases[$('phase').value];
  $('bodyLabel').textContent=phase.body;
  $('benefitLabel').textContent=phase.benefit;
}

function power(box,parts){
  box.textContent='';
  for(const [label,value] of parts){
    if(box.firstChild)box.append(' · ');
    box.append(label+'\u00a0',node('b',value==null?'—':
      value.toLocaleString('ru-RU',{maximumFractionDigits:Math.abs(value)<100?2:0})));
  }
}
function showResources(){
  $('totals').hidden=!resources;
  for(const option of $('sort').options)option.disabled=!resources&&['labr','mtlrect'].includes(option.value);
  if(!resources)return;
  const {focus,view}=current();
  const total=focus?resources.chains[focus.id]??resources.cards[focus.id]:resources.phases[view]??resources[view];
  if(total)power($('total'),[['Участники',total.people],['LABR',total.labr],['MTLRECT',total.mtlrect]]);
  $('balancesAt').textContent=resources.at==null?'Балансы пока недоступны.':'Балансы на '+
    new Date(resources.at*1000).toLocaleString('ru',{day:'numeric',month:'long',hour:'2-digit',minute:'2-digit',timeZone:'UTC'})+' UTC.';
  for(const item of ideas){
    const box=$('project-'+item.id)?.querySelector('.power'),sum=resources.cards[item.id];
    if(box&&item.people.length&&sum)power(box,[['LABR',sum.labr],['MTLRECT',sum.mtlrect]]);
  }
}
function showTasks(){
  for(const button of document.querySelectorAll('.createTask'))button.hidden=!tasks?.canCreate;
  for(const place of document.querySelectorAll('[data-task]')){
    const status=tasks?.statuses[place.dataset.task];
    place.textContent=status?' — '+(statuses[status]??status):'';
  }
}
// Open from level 1. Everyone else keeps the list without balances and task statuses.
async function refresh(){
  const turn=++refreshes;
  const read=async path=>{
    try{
      const response=await fetch('/projects/'+path,{redirect:'manual',cache:'no-store'});
      return response.ok&&turn===refreshes?await response.json():null;
    }catch{return null}
  };
  const balances=await read('resources');
  if(!balances)return;
  resources=balances;
  if(['labr','mtlrect'].includes($('sort').value))drawPath();
  else showResources();
  tasks=await read('tasks')??tasks;
  showTasks();
}

function startPath(){
  for(const link of document.querySelectorAll('#views a'))transition(link,link.search);
  $('sort').onchange=()=>drawPath();
  $('phase').onchange=labels;
  window.addEventListener('popstate',()=>{if(location.search!==drawn)drawPath()});
  window.addEventListener('hashchange',revealHash);
}
