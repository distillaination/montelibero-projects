import tempfile,threading,urllib.request,urllib.error,json
import socket, time, uvicorn
from backend import app
from backend.server import create_app
from playwright.sync_api import sync_playwright
app.ADMIN='G'+'C'*55
a='G'+'A'*55
b='G'+'B'*55
with tempfile.TemporaryDirectory() as d,sync_playwright() as p:
    app.DB=d+'/test.db'
    app.CONTACT_DIR=app.Path(d)
    app.GRAPH=app.Path(d+'/graph')
    app.GRAPH.write_text(json.dumps({'nodes':[dict(id=a,n='Тест')]}))
    app.init()
    sock=socket.socket()
    sock.bind(('127.0.0.1',0))
    app.ORIGIN='http://127.0.0.1:'+str(sock.getsockname()[1])
    server=uvicorn.Server(uvicorn.Config(create_app('/projects'),log_level='error',proxy_headers=False))
    thread=threading.Thread(target=server.run,kwargs={'sockets':[sock]},daemon=True)
    thread.start()
    for _ in range(500):
        if server.started:break
        time.sleep(.01)
    assert server.started
    url=app.ORIGIN+'/projects/'
    for user,origin,code in [('',app.ORIGIN,401),(a,'https://other.invalid',403),(a,app.ORIGIN,400)]:
        try:
            urllib.request.urlopen(urllib.request.Request(url+'account',b'{"action":"create","body":" "}',{'X-Auth-Account':user,'Origin':origin,'Content-Type':'application/json'}))
            assert False
        except urllib.error.HTTPError as e: assert e.code==code
    browser=p.chromium.launch()
    page=browser.new_page(viewport=dict(width=360,height=800))
    page.set_default_timeout(4000)
    page.goto(url)
    page.wait_for_selector('#new:enabled')
    def no_prompt():
        page.wait_for_selector('#new:enabled')
        assert not page.locator('#notice,#controls,#showNotice,#connect,#notifyStatus').count()
        assert 'MonteNetBot' not in page.inner_text('body')
    no_prompt()
    page.set_extra_http_headers({'X-Auth-Account':a})
    for known in [False,True]:
        (app.CONTACT_DIR/'known.json').write_text(json.dumps({a:known}))
        page.reload()
        no_prompt()
    with app.closing(app.sqlite3.connect(app.DB)) as db:
        key=app.consent.issue(db,a)['token']
        def reply(op,account=a):
            return app.consent.respond(db,dict(op=op,accounts=[account],token=key,nick='name_test'))['status']
        assert reply('yes',b)=='different'
        assert reply('check')=='ready' and not app.consent.active(db,a)
        assert reply('no')=='no' and reply('yes')=='expired'
        key=app.consent.issue(db,a)['token']
        db.execute('UPDATE notify_links SET expires=0')
        db.commit()
        assert reply('yes')=='expired'
        key=app.consent.issue(db,a)['token']
        assert reply('yes')=='yes' and reply('yes')=='expired'
        assert app.consent.active(db,a)
    page.goto(url)
    no_prompt()
    with app.closing(app.sqlite3.connect(app.DB)) as db:
        assert app.consent.active(db,a)
        app.consent.revoke(db,a)
        assert not app.consent.active(db,a)
    print('PASS: no Telegram prompt, existing permission preserved, consent API')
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
            {'X-Auth-Account':user,'Origin':app.ORIGIN,'Content-Type':'application/json'})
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
    for path in ('admin','admin/','admin/data','admin/ui.js','admin/ui.css'):
        for who in ('',a,b):
            resp=page.request.get(url+path,headers={'X-Auth-Account':who})
            assert resp.status==403,(path,who,resp.status)
    assert page.request.post(url+'admin/data',headers={'X-Auth-Account':a,'Origin':app.ORIGIN},data={'id':1}).status==403
    page.set_extra_http_headers({'X-Auth-Account':app.ADMIN})
    page.goto(app.ORIGIN+'/projects/')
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
    assert page.request.post(url+'account',headers={'X-Auth-Account':b,'Origin':app.ORIGIN},data={'action':'note','id':1,'body':'Ещё одно'}).ok
    stale={'id':1,'updated':public['ideas'][0]['updated'],'reviewed':True}
    assert page.request.post(url+'admin/data',headers={'X-Auth-Account':app.ADMIN,'Origin':app.ORIGIN},data=stale).status==409
    page.click('#reload')
    page.wait_for_selector('text=Отметить проверенной')
    print('PASS: admin access, anonymous and non-owner denial, private marks, mobile, search, stale updates')
    assert 'users' not in public
    assert 'users' not in page.request.get(url+'account',headers={'X-Auth-Account':a}).json()
    (app.CONTACT_DIR/'public.json').write_text(json.dumps({a:'public_test'}))
    def person():
        rows=page.request.get(url+'admin/data',headers={'X-Auth-Account':app.ADMIN}).json()['users']
        return next(x for x in rows if x['name']=='Тест')
    assert person()['telegram']=='public_test' and person()['dialog'] is None
    (app.CONTACT_DIR/'contacts.json').write_text(json.dumps({
        app.ADMIN:dict(granted='self',nick='self_test',dialog=True),
        b:dict(granted='self',nick='invalid_test',dialog=True)}))
    users=page.request.get(url+'admin/data',headers={'X-Auth-Account':app.ADMIN}).json()['users']
    assert any(x['self'] and x['telegram']=='self_test' and x['dialog'] for x in users)
    assert all(not x['dialog'] and x['telegram']!='invalid_test' for x in users if not x['self'])
    assert page.request.post(url+'account',headers={'X-Auth-Account':a,'Origin':app.ORIGIN},
            data={'action':'telegram','share':True}).status==400
    page.reload()
    page.click('#usersTab')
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
    browser.close()
    server.should_exit=True
    thread.join(5)
    assert not thread.is_alive()
    print('PASS: auth, origin, validation, mobile, BSN, optional field, escaping, join, reload, withdraw')

with tempfile.TemporaryDirectory() as d:
    app.DB=d+'/old.db'
    app.init()
    db=app.sqlite3.connect(app.DB)
    db.executescript('''
        DROP TABLE activity;
        DROP TABLE migrations;
        INSERT INTO ideas VALUES(1,'A','one','',1),(2,'B','two','',2);
        INSERT INTO notes VALUES(1,'B','old note',3);
    ''')
    app.init()
    app.init()
    assert db.execute('SELECT count(*) FROM events').fetchone()[0]==3
    assert db.execute('SELECT count(*) FROM visits').fetchone()[0]==0
    def order():
        rows=app.listing(db,'')['ideas']
        db.rollback()
        return [r['id'] for r in rows]
    assert order()==[1,2]
    def act(action,id,**kw):
        assert app.change(db,'A',dict(action=action,id=id,**kw))==200
    act('participate',2,join=True)
    assert order()==[2,1]
    act('note',1,body='new note')
    assert order()==[1,2]
    act('participate',2,join=True)
    assert order()==[1,2]
    act('participate',2,join=False)
    act('note',1,body='new note')
    app.init()
    assert order()==[2,1]
    act('create',None,body='three')
    assert order()==[3,2,1]
    db.close()
    print('PASS: migration, participation, new notes, no-op requests, restart, creation')

import runpy
sync=runpy.run_path('backend/contacts.py')
assert sync['clean']('https://t.me/Test_01')=='Test_01'
assert not sync['clean']('https://wrong.test')
with app.closing(app.sqlite3.connect(':memory:')) as db:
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
        'PROJECTS_DATA':folder, 'PROJECTS_ADMIN':app.ADMIN,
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
        assert request('app.js')==app.Path('frontend/app.js').read_bytes()
        assert request('admin/data','-o','/dev/null','-w','%{http_code}')==b'403'
        assert request('admin/data','-H','X-Auth-Account: '+app.ADMIN,'-H','X-Auth-Account: '+a,
                       '-o','/dev/null','-w','%{http_code}')==b'403'
    finally:
        proc.terminate()
        proc.wait(timeout=10)
print('PASS: production socket, proxy prefix, public assets, duplicate identity rejection')
