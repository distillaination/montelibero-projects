import tempfile,threading,urllib.request,urllib.error,json
import socket, time, uvicorn
from backend import bootstrap as app, settings
from backend.infrastructure.persistence import sqlite_store
from backend.infrastructure.integrations import consent,gtm
import sqlite3
from contextlib import closing
from pathlib import Path
from unittest import mock
from backend.server import create_app
from playwright.sync_api import sync_playwright
settings.ADMIN='G'+'C'*55
a='G'+'A'*55
b='G'+'B'*55
with tempfile.TemporaryDirectory() as d,sync_playwright() as p:
    settings.DB=d+'/test.db'
    settings.CONTACT_DIR=Path(d)
    settings.GRAPH=Path(d+'/graph')
    settings.GRAPH.write_text(json.dumps({'nodes':[dict(id=a,n='Тест')]}))
    sqlite_store.init()
    sock=socket.socket()
    sock.bind(('127.0.0.1',0))
    settings.ORIGIN='http://127.0.0.1:'+str(sock.getsockname()[1])
    server=uvicorn.Server(uvicorn.Config(create_app('/projects'),log_level='error',proxy_headers=False))
    thread=threading.Thread(target=server.run,kwargs={'sockets':[sock]},daemon=True)
    thread.start()
    for _ in range(500):
        if server.started:break
        time.sleep(.01)
    assert server.started
    url=settings.ORIGIN+'/projects/'
    for user,origin,code in [('',settings.ORIGIN,401),(a,'https://other.invalid',403),(a,settings.ORIGIN,400)]:
        try:
            urllib.request.urlopen(urllib.request.Request(url+'account',b'{"action":"create","body":" "}',{'X-Auth-Account':user,'Origin':origin,'Content-Type':'application/json'}))
            assert False
        except urllib.error.HTTPError as e: assert e.code==code
    browser=p.chromium.launch()
    context=browser.new_context(viewport=dict(width=360,height=800))
    page=context.new_page()
    page.set_default_timeout(4000)
    page.goto(url)
    page.wait_for_selector('#new:enabled')
    assert not page.locator('#profile').count()
    assert not page.locator('#accountButton').is_visible()
    page.reload()
    page.wait_for_selector('#new:enabled')
    visitor=browser.new_page()
    visitor.goto(url)
    visitor.wait_for_selector('#new:enabled')
    visitor.close()
    assert 'guests24h' not in page.request.get(url+'list').json()
    for path in ('profile','profile/'):
        assert page.request.get(url+path).status==401
    page.set_extra_http_headers({'X-Auth-Account':a})
    for known in [False,True]:
        (settings.CONTACT_DIR/'known.json').write_text(json.dumps({a:known}))
        page.reload()
        page.wait_for_selector('#accountButton')
        assert not page.locator('#subscription').count()
    page.click('#accountButton')
    assert page.locator('#profileLink').is_visible()
    assert page.locator('#logout').get_attribute('href')=='/gate/logout'
    page.keyboard.press('Escape')
    assert not page.locator('#accountLinks').is_visible()
    page.click('#accountButton')
    page.click('#profileLink')
    page.wait_for_url(url+'profile/')
    page.wait_for_selector('#profile:visible')
    assert len(page.inner_text('#userId'))==36
    assert not page.locator('#list').count()
    page.click('#subscription')
    page.wait_for_selector('#botLink:visible')
    href=page.locator('#botLink').get_attribute('href')
    assert href.startswith('https://t.me/MonteNetBot?start=projects_')
    key=href.split('projects_')[1]
    with closing(sqlite3.connect(settings.DB)) as db:
        def reply(op,accounts):
            return consent.respond(db,dict(op=op,accounts=accounts,token=key))['status']
        assert reply('check',[b])=='different'
        assert not consent.active(db,a)
        assert reply('check',[b,a])=='yes' and reply('check',[a])=='expired'
        assert consent.active(db,a)
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    page.wait_for_selector('text=Подписка включена.')
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
    page.click('#subscription')
    page.wait_for_selector('text=Вы не подписаны.')
    with closing(sqlite3.connect(settings.DB)) as db:
        assert not consent.active(db,a)
        key=consent.issue(db,a)['token']
        db.execute('UPDATE notify_links SET expires=0')
        db.commit()
        assert reply('check',[a])=='expired'
    page.click('#backToProjects')
    page.wait_for_selector('#new:enabled')
    with closing(sqlite3.connect(settings.DB)) as db:
        key=consent.issue(db,a)['token']
        page.reload()
        page.wait_for_selector('.banner.telegram .bannerAction')
        assert db.execute('SELECT digest FROM notify_links WHERE account=?',(a,)).fetchone()[0]=='start:'+consent.digest(key)
        page.route('https://t.me/**',lambda route: route.fulfill(status=200,content_type='text/plain',body='mock bot'))
        page.click('.banner.telegram .bannerAction')
        page.wait_for_url('https://t.me/MonteNetBot?start=projects_*')
        key=page.url.split('projects_')[1]
        assert reply('check',[a])=='yes' and reply('check',[a])=='expired'
        page.goto(url)
        page.wait_for_selector('#new:enabled')
        assert not page.locator('.banner.telegram').count()
        consent.revoke(db,a)
    print('PASS: banner opens a one-time Telegram link directly, no token rotation on render')
    print('PASS: private profile, one-step Telegram subscription, mismatch, replay and revoke')
    page.click('#new')
    page.fill('#body','<b>Предложение</b>')
    page.click('text=Опубликовать')
    page.wait_for_selector('article')
    assert page.inner_text('.body')=='<b>Предложение</b>' and 'Тест' in page.inner_text('article .meta')
    assert 'никто' in page.inner_text('footer') and not page.locator('.benefit').count()
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
    page.set_extra_http_headers({'X-Auth-Account':b})
    page.reload()
    page.click('text=Готов участвовать')
    page.wait_for_selector('text=Отозвать участие')
    assert 'GBBBB' in page.inner_text('footer')
    page.reload()
    page.click('text=Отозвать участие')
    page.wait_for_selector('text=Пока никто не записался')
    def deletion(user,code):
        req=urllib.request.Request(url+'account',b'{"action":"delete","id":1}',
            {'X-Auth-Account':user,'Origin':settings.ORIGIN,'Content-Type':'application/json'})
        try:
            urllib.request.urlopen(req)
            assert False
        except urllib.error.HTTPError as e: assert e.code==code
    deletion(b,403)
    assert not page.locator('.remove').count()
    page.click('text=Готов участвовать')
    page.wait_for_selector('text=Отозвать участие')
    deletion(a,409)
    page.click('text=Отозвать участие')
    page.wait_for_selector('text=Пока никто не записался')
    page.click('.actions .link')
    page.fill('article textarea','<b>Уточнение</b>')
    other=page.context.new_page()
    other.set_extra_http_headers({'X-Auth-Account':a})
    other.goto(url)
    other.click('text=Готов участвовать')
    other.wait_for_selector('text=Отозвать участие')
    other.close()
    with page.expect_response(lambda r:r.request.method=='POST' and r.url==url+'account') as stale:
        page.click('article form button:first-of-type')
    assert stale.value.status==409
    page.wait_for_selector('#error:visible')
    assert 'Список обновлён' in page.inner_text('#error')
    assert page.input_value('article textarea')=='<b>Уточнение</b>'
    assert not page.locator('div.note').count()
    page.click('article form button:first-of-type')
    page.wait_for_selector('div.note')
    deletion(a,409)
    page.set_extra_http_headers({'X-Auth-Account':a})
    page.reload()
    page.wait_for_selector('div.note')
    assert page.inner_text('div.note p')=='<b>Уточнение</b>'
    assert not page.locator('.remove').count()
    page.click('#new')
    page.fill('#body','Второе дело')
    page.click('text=Опубликовать')
    page.wait_for_selector('.remove')
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
    page.once('dialog',lambda dialog:dialog.accept())
    page.click('.remove')
    page.wait_for_selector('.remove',state='detached')
    page.reload()
    page.wait_for_selector('div.note')
    assert page.locator('article').count()==1
    print('PASS: additions, authorship, protected delete, confirmation, persistence')
    assert not page.locator('#adminLink').count()
    for path in ('admin','admin/','admin/data','admin/data?monitor=1','admin/ui.js','admin/ui.css'):
        for who in ('',a,b):
            resp=page.request.get(url+path,headers={'X-Auth-Account':who})
            assert resp.status==403,(path,who,resp.status)
    assert page.request.post(url+'admin/data',headers={'X-Auth-Account':a,'Origin':settings.ORIGIN},data={'id':1}).status==403
    page.set_extra_http_headers({'X-Auth-Account':settings.ADMIN})
    page.goto(settings.ORIGIN+'/projects/')
    page.click('#accountButton')
    page.click('#adminLink')
    page.wait_for_selector('article')
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
    page.fill('#query','несуществующее слово')
    assert not page.locator('article').count()
    page.fill('#query','Уточнение')
    page.click('text=Отметить проверенной')
    page.wait_for_selector('text=Вернуть к проверке')
    page.reload()
    page.wait_for_selector('text=Вернуть к проверке')
    page.select_option('#filter','new')
    assert not page.locator('article').count()
    public=page.request.get(url+'list').json()
    assert not public['admin'] and 'reviewed' not in public['ideas'][0]
    assert page.request.post(url+'account',headers={'X-Auth-Account':b,'Origin':settings.ORIGIN},data={'action':'note','id':1,'body':'Ещё одно'}).ok
    stale={'id':1,'updated':public['ideas'][0]['updated'],'reviewed':True}
    assert page.request.post(url+'admin/data',headers={'X-Auth-Account':settings.ADMIN,'Origin':settings.ORIGIN},data=stale).status==409
    page.click('#reload')
    page.wait_for_selector('text=Отметить проверенной')
    print('PASS: admin access, anonymous and non-owner denial, private marks, mobile, search, stale updates')
    assert 'users' not in public
    assert 'users' not in page.request.get(url+'account',headers={'X-Auth-Account':a}).json()
    (settings.CONTACT_DIR/'public.json').write_text(json.dumps({a:'public_test'}))
    def person():
        rows=page.request.get(url+'admin/data',headers={'X-Auth-Account':settings.ADMIN}).json()['users']
        return next(x for x in rows if x['name']=='Тест')
    assert person()['telegram']=='public_test' and person()['dialog'] is None
    (settings.CONTACT_DIR/'contacts.json').write_text(json.dumps({
        settings.ADMIN:dict(granted='self',nick='self_test',dialog=True),
        b:dict(granted='self',nick='invalid_test',dialog=True)}))
    users=page.request.get(url+'admin/data',headers={'X-Auth-Account':settings.ADMIN}).json()['users']
    assert any(x['self'] and x['telegram']=='self_test' and x['dialog'] for x in users)
    assert all(not x['dialog'] and x['telegram']!='invalid_test' for x in users if not x['self'])
    assert page.request.post(url+'account',headers={'X-Auth-Account':a,'Origin':settings.ORIGIN},
            data={'action':'telegram','share':True}).status==400
    page.reload()
    page.click('#usersTab')
    assert page.inner_text('#guests24h')=='2'
    assert 'guests24h' not in page.request.get(url+'account',headers={'X-Auth-Account':a}).json()
    page.wait_for_selector('#users tr')
    assert page.locator('#users tr:first-child td').count()==8
    assert page.locator('#users tr:first-child td:nth-child(4)').inner_text()=='0'
    assert page.evaluate('''() => [null, 0, 1, 23].map(n=>daysSinceVisit(
        n===null?null:new Date(2026,11,19-n,23,59).getTime()/1000,
        new Date(2026,11,19,23,59)))''')==['—',0,1,23]
    assert page.locator('#users tr').count()==3
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
    page.fill('#person','@public_test')
    assert page.inner_text('#users td:nth-child(3)')==''
    assert page.locator('#users a').get_attribute('href')=='https://t.me/public_test'
    page.fill('#person','GBBBB')
    assert page.locator('#users tr').count()==1
    page.click('#users summary')
    assert 'Отзыв участия' in page.inner_text('#users')
    assert 'Запись в участники' in page.inner_text('#users')
    page.fill('#person','Тест')
    assert page.locator('#users tr').count()==1
    page.click('#users summary')
    assert 'Удалено дело' in page.inner_text('#users')
    page.fill('#person','')
    page.set_viewport_size({'width':1280,'height':800})
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
    page.click('#cardsTab')
    page.wait_for_selector('article')
    print('PASS: restricted users, names, history, responsive table')
    page.click('#eventsTab')
    page.wait_for_selector('#traceRows details')
    assert page.locator('#queues .queueBox').count()==2
    page.locator('#traceRows summary').first.click()
    page.locator('#traceRows button').first.click()
    page.wait_for_selector('text=Этапы цепочки в порядке выполнения.')
    assert len(page.input_value('#chain'))==36
    page.set_viewport_size({'width':360,'height':800})
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
    page.fill('#chain','invalid')
    page.click('#traceForm button:first-of-type')
    page.wait_for_selector('text=Введите корректный UUID цепочки.')
    page.click('#resetChain')
    page.wait_for_selector('#traceRows details')
    assert page.request.get(url+'account?monitor=1',headers={'X-Auth-Account':a}).status==403
    print('PASS: admin-only queue metrics, trace lookup, mobile and invalid UUID')
    page.click('#bannersTab')
    for kind in ('news','name','telegram'):
        page.select_option('#mode-'+kind,'show')
    page.click('#bannerForm button:first-of-type')
    page.wait_for_selector('text=Настройки сохранены.')
    page.goto(url)
    page.wait_for_selector('.banner.news .testTag')
    assert page.locator('.banner .testTag').count()==3
    assert page.locator('.banner .never').count()==2
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
    page.click('.banner.name .never')
    assert page.locator('.banner.name').count()==0
    page.reload()
    page.wait_for_selector('.banner.name .testTag')
    page.goto(url+'admin/')
    page.click('#bannersTab')
    page.click('#resetModes')
    page.wait_for_selector('text=Восстановлен автоматический показ.')
    page.goto(url)
    page.wait_for_selector('.banner.telegram')
    assert page.locator('.testTag').count()==0
    page.click('.banner.telegram .dismiss')
    page.wait_for_selector('.banner.telegram',state='detached')
    page.reload()
    page.wait_for_selector('.banner.name')
    assert page.locator('.banner.telegram').count()==0
    print('PASS: personal banner preview, reset, dismissal and mobile layout')
    for path,code in (('flow.js',200),('missing.js',404)):
        answer=page.request.get(url+path)
        assert answer.status==code and answer.headers['cache-control']=='no-store'
    for path in ('resources','tasks'):
        for headers,code in [({},401),({'X-Auth-Account':b},403),({'X-Auth-Account':b,'X-Auth-Role':'level0'},403)]:
            assert page.request.get(url+path,headers=headers).status==code
    trusted={'X-Auth-Account':b,'X-Auth-Role':'level1'}
    assert page.request.get(url+'resources',headers=trusted).json()['all']==dict(people=1,labr=None,mtlrect=None)
    assert page.request.get(url+'tasks',headers=trusted).json()==dict(canCreate=False,statuses={})
    assert page.request.post(url+'tasks',headers={**trusted,'Origin':settings.ORIGIN},data={'id':1,'version':1}).status==409
    settings.BALANCES=Path(d+'/balances.json')
    settings.BALANCES.write_text(json.dumps(dict(at=1798300000,holdings={a:[15000000,20000000],b:[5000000,0]})))
    settings.GTM_SOCKET='mock'
    states={101:'in progress'}
    def make(card,body,benefit,account):
        assert (body,benefit,account)==('Проблема\n\nПодробности','',b)
        states[102]='not started'
        return 102
    def fits():
        return page.evaluate('document.documentElement.scrollWidth<=innerWidth')
    def steps():
        return [x.split()[-1] for x in page.locator('.step').all_inner_texts()]
    with mock.patch.object(gtm,'exists',lambda task:task in states), \
            mock.patch.object(gtm,'statuses',lambda tasks:{str(task):states[task] for task in tasks}), \
            mock.patch.object(gtm,'create',make):
        page.set_extra_http_headers(trusted)
        page.goto(url)
        page.wait_for_selector('#totals:visible')
        assert page.inner_text('#total').replace('\xa0',' ')=='Участники 1 · LABR 1,5 · MTLRECT 2'
        page.click('#new')
        page.select_option('#phase','problem')
        page.fill('#body','Проблема\n\nПодробности')
        page.click('text=Опубликовать')
        page.click('text=Предложить решение')
        assert '«Проблема»' in page.inner_text('#relation')
        assert page.locator('#phase option:disabled').all_inner_texts()==['Проблема']
        page.fill('#body','Шаг')
        page.click('text=Опубликовать')
        page.wait_for_url('**/projects/?focus=*')
        assert steps()==['Проблемы','Решения'] and fits()
        def card(name):
            return page.locator('article').filter(has=page.locator('.body').get_by_text(name,exact=True))
        card('Шаг').get_by_text('Готов участвовать').click()
        page.wait_for_selector('#total:has-text("LABR 0,5")')
        assert 'LABR 0,5' in card('Шаг').locator('footer').inner_text().replace('\xa0',' ')
        card('Шаг').get_by_text('Сделать проектом').click()
        card('Шаг').get_by_text('Включить в программу').click()
        page.fill('#body','Цель')
        page.click('text=Опубликовать')
        card('Цель').wait_for()
        assert steps()==['Проблемы','Проекты','Программы']
        card('Шаг').get_by_text('Прикрепить задачу').click()
        task=card('Шаг').get_by_label('Номер задачи')
        task.fill('999')
        task.press('Enter')
        page.wait_for_selector('text=Задачи с таким номером в ГТМ нет.')
        task.fill('https://task.eurmtl.me/task/101')
        task.press('Enter')
        page.wait_for_selector('text=Задача ГТМ №101 — в работе')
        asked=[]
        page.once('dialog',lambda dialog:(asked.append(dialog.message),dialog.accept()))
        card('Проблема').get_by_text('Создать задачу в ГТМ').click()
        page.wait_for_selector('text=Задача ГТМ №102 — не начата')
        assert asked[0].startswith('Создать в ГТМ задачу «Проблема»?')
        assert fits()
        card('Шаг').get_by_label('Убрать связь').last.click()
        card('Шаг').wait_for(state='detached')
        page.click('#views a[data-view=program]')
        assert page.locator('article').count()==1 and page.url.endswith('?view=program')
        card('Цель').get_by_text('Добавить проект').click()
        card('Цель').get_by_label('Какой проект?').select_option(label='Шаг')
        card('Цель').get_by_role('button',name='Добавить',exact=True).click()
        card('Цель').get_by_text('Вся цепочка · 3').click()
        assert steps()==['Проблемы','Проекты','Программы']
        page.go_back()
        assert page.locator('#views a[aria-current]').get_attribute('data-view')=='program'
        page.click('#views a[data-view=waiting]')
        assert card('Цель').count()==0
        page.click('#views a[data-view=all]')
        page.select_option('#sort','mtlrect')
        assert '<b>Предложение</b>'==page.locator('.body').first.inner_text() and fits()
        page.set_extra_http_headers({'X-Auth-Account':a})
        page.reload()
        page.wait_for_selector('text=Задача ГТМ №101')
        assert not page.locator('#totals').is_visible() and not page.locator('.createTask:visible').count()
        assert not page.locator('.unlink').count() and page.get_by_text('Изменить тип').count()==1
    print('PASS: path from a problem to a program, balances and tasks from level 1, filters and history')
    browser.close()
    server.should_exit=True
    thread.join(5)
    assert not thread.is_alive()
    print('PASS: auth, origin, validation, mobile, BSN, optional field, escaping, join, reload, withdraw')

with tempfile.TemporaryDirectory() as d:
    settings.DB=d+'/old.db'
    sqlite_store.init()
    db=sqlite3.connect(settings.DB)
    db.executescript(f'''
        DROP TABLE activity;
        DROP TABLE migrations;
        INSERT INTO ideas VALUES(1,'{a}','one','',1),(2,'{b}','two','',2);
        INSERT INTO notes VALUES(1,'{b}','old note',3);
    ''')
    sqlite_store.init()
    sqlite_store.init()
    assert db.execute('SELECT count(*) FROM events').fetchone()[0]==3
    assert db.execute('SELECT count(*) FROM visits').fetchone()[0]==0
    def order():
        rows=app.public_list()['ideas']
        db.rollback()
        return [r['id'] for r in rows]
    assert order()==[1,2]
    assert [r['version'] for r in app.public_list()['ideas']]==[1,1]
    def act(action,id,**kw):
        app.account(a,False,dict(action=action,id=id,**kw))
    act('participate',2,join=True)
    assert order()==[2,1]
    act('note',1,body='new note')
    assert order()==[1,2]
    act('participate',2,join=True)
    assert order()==[1,2]
    act('participate',2,join=False)
    act('note',1,body='new note')
    sqlite_store.init()
    assert order()==[2,1]
    act('create',None,body='three')
    assert order()==[3,2,1]
    before = db.execute('SELECT * FROM events').fetchall()
    act('create',None,body=' three ')
    assert db.execute('SELECT * FROM events').fetchall() == before
    assert order()==[3,2,1]
    db.execute("""CREATE TRIGGER reject_event BEFORE INSERT ON events
                  BEGIN SELECT RAISE(ABORT, 'test failure'); END""")
    try:
        act('create',None,body='must be rolled back')
    except sqlite3.IntegrityError as exc:
        assert 'test failure' in str(exc)
    else:
        raise AssertionError('Expected write failure')
    assert order()==[3,2,1]
    assert db.execute('SELECT count(*) FROM activity').fetchone()[0]==3
    db.close()
    print('PASS: migration, participation, new notes, no-op requests, restart, creation')

import runpy
sync=runpy.run_path('backend/infrastructure/integrations/contacts.py')
assert sync['clean']('https://t.me/Test_01')=='Test_01'
assert not sync['clean']('https://wrong.test')
with closing(sqlite3.connect(':memory:')) as db:
    db.executescript("""
    CREATE TABLE contacts(tg_id,username,last_source);
    CREATE TABLE bindings(account,tg_id);
    CREATE TABLE contact_log(tg_id,source);
    INSERT INTO contacts VALUES(1,'Test_01','other');
    INSERT INTO bindings VALUES('A',1);
    """)
    assert sync['linked'](db,'A')==dict(nick='Test_01',dialog=None)
    db.execute("INSERT INTO contact_log VALUES(1,'montenet')")
    assert sync['linked'](db,'A')['dialog']
    db.execute("UPDATE bindings SET tg_id=2")
    assert sync['linked'](db,'A')==dict(nick=None,dialog=None)
    db.execute("INSERT INTO contacts VALUES(2,NULL,'montenet')")
    assert sync['linked'](db,'A')==dict(nick=None,dialog=True)
    assert sync['linked'](db,'unknown') is None
print('PASS: contact visibility, handles and bot contact evidence')

# Exercise the internal proxy prefix and the real Unix-socket entry point.
import os, subprocess, sys
with tempfile.TemporaryDirectory() as folder:
    sock_path=folder+'/http.sock'
    proc=subprocess.Popen([sys.executable,'-m','backend.server'],env={
        **{k:v for k,v in os.environ.items() if not k.startswith('PROJECTS_')},
        'PROJECTS_DATA':folder, 'PROJECTS_ADMIN':settings.ADMIN,
    })
    try:
        for _ in range(150):
            if proc.poll() is not None:raise RuntimeError('server exited')
            if os.path.exists(sock_path):break
            time.sleep(.1)
        def request(path,*args):
            return subprocess.check_output(['curl','-sS','--max-time','5','--unix-socket',
                sock_path,'http://localhost/dela/'+path,*args])
        assert json.loads(request('list'))['ideas']==[]
        assert request('app.js')==Path('frontend/app.js').read_bytes()
        assert request('admin/data','-o','/dev/null','-w','%{http_code}')==b'403'
        assert request('admin/data','-H','X-Auth-Account: '+settings.ADMIN,'-H','X-Auth-Account: '+a,
                       '-o','/dev/null','-w','%{http_code}')==b'403'
    finally:
        proc.terminate()
        proc.wait(timeout=10)
print('PASS: production socket, proxy prefix, public assets, duplicate identity rejection')
