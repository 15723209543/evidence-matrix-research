import base64
import hashlib
import hmac
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs, quote
import engine

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.environ.get('EM_DATA_DIR', str(ROOT/'data')))
DATA.mkdir(parents=True, exist_ok=True)
DB = DATA/'evidence.db'
ADMIN = '15723209543'
SESSIONS = {}
CODES = {}
LOCK = threading.RLock()


# 每次请求单独打开连接，避免多个请求共用游标。
def open_database():
    conn = sqlite3.connect(DB, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    return conn


def hash_password(value, salt=None):
    # 每个账号单独生成盐，数据库里只保存散列值。
    salt = salt or secrets.token_hex(16)
    return salt + ':' + hashlib.pbkdf2_hmac('sha256', value.encode(), bytes.fromhex(salt), 200000).hex()

# 登录时用账号保存的盐重新计算密码散列。
def check_password(value, saved):
    return hmac.compare_digest(hash_password(value, saved.split(':')[0]), saved)


# 首次启动时建表，并补上固定管理员账号。
def init_database():
    with open_database() as c:
        # 建表和管理员初始化放在同一个事务里。
        c.executescript('''
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, pwd TEXT NOT NULL, role TEXT NOT NULL, created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS projects(id INTEGER PRIMARY KEY, owner INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, title TEXT NOT NULL, detail TEXT NOT NULL, created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sources(id INTEGER PRIMARY KEY, project INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE, title TEXT NOT NULL, text TEXT NOT NULL, fingerprint TEXT NOT NULL, created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY, project INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE, query TEXT NOT NULL, payload TEXT NOT NULL, created TEXT NOT NULL);
        ''')
        # 管理员账号只在不存在时创建，重复启动不会重置密码。
        row = c.execute('SELECT id FROM users WHERE name=?',(ADMIN,)).fetchone()
        if not row:
            c.execute('INSERT INTO users(name,pwd,role,created) VALUES(?,?,?,?)',(ADMIN,hash_password('123456'),'admin',engine.get_local_time()))

# 账号规则在注册和修改时共用。
def validate_account_name(name):
    if not re.fullmatch(r'[\w\u4e00-\u9fff.-]{3,30}',name):
        raise ValueError('账号需为3至30位字母、数字、中文或下划线等')

# 密码长度统一在服务端检查。
def validate_password(pwd):
    if not 6 <= len(pwd) <= 128:
        raise ValueError('密码长度须为6至128位')

# 接口返回前把数据库行转成普通字典。
def convert_row(row):
    return dict(row) if row else None


# 把一次分析结果整理成可下载的 Markdown 报告。
def build_markdown_report(project_info, payload):
    lines = ['# EvidenceMatrix 多源证据核验与冲突分析系统', '', '项目：'+project_info['title'], '查询：'+payload['query'], '生成时间：'+payload['generated_at'], '分析引擎：'+payload['engine'], f"综合质量分：{payload['overall_score']}", '', '## 证据矩阵']
    for e in payload['evidence']:
        lines.extend([f"- [{e['source_id']}#{e['chunk_id']}] {e['source_title']}（{e.get('locator','')}）", '  '+e['text']])
    lines.append('\n## 冲突与人工复核')
    for item in payload['conflicts']:
        lines.extend([
            f"### {item['conflict_id']} {item['kind']} — {item['subject']}",
            f"- A [{item['left'].get('source_id')}#{item['left'].get('chunk_id')}]: {item['left'].get('quote', '')}",
            f"- B [{item['right'].get('source_id')}#{item['right'].get('chunk_id')}]: {item['right'].get('quote', '')}",
            '- 复核：' + item.get('status', '待复核') + ' ' + item.get('note', '')
        ])
    lines.append('\n## 指标明细')
    lines.extend(f"- {m['id']} {m['name']}：{m['score']}（权重 {m.get('weight',1)}）" for m in payload['metrics'])
    lines.append('\n## 信息缺口与来源')
    lines.extend('- '+g for g in payload.get('gaps',[])+payload.get('warnings',[]))
    lines.extend(f"- {s.get('source_id',s.get('id'))} {s['title']} 指纹：{s.get('fingerprint','')}" for s in payload['sources'])
    lines.append('\n规则分析结果不构成事实真实性认定。')
    return '\n'.join(lines)


class Handler(BaseHTTPRequestHandler):
    def write_log_message(self, fmt, *args):
        print('[网站]', fmt % args, flush=True)

    def send_json(self, data, status=200, kind='application/json; charset=utf-8', headers=None):
        if not isinstance(data, bytes):
            data = json.dumps(data,ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type',kind)
        self.send_header('Content-Length',str(len(data)))
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Cache-Control','no-store')
        for k,v in (headers or {}).items():
            self.send_header(k,v)
        self.end_headers()
        self.wfile.write(data)
    # 读取请求体时先检查长度，避免接收过大的数据。
    def read_request_body(self):
        size = int(self.headers.get('Content-Length','0'))
        if size > 12*1024*1024:
            raise ValueError('请求过大')
        return json.loads(self.rfile.read(size) or b'{}')
    # 从请求头中取出当前会话令牌。
    def get_session_token(self):
        return self.headers.get('Authorization','').removeprefix('Bearer ')

    def get_current_user(self, c):
        session = SESSIONS.get(self.get_session_token())
        if not session or session[1] < time.time():
            raise PermissionError('请先登录')
        user = c.execute('SELECT id,name,role,created FROM users WHERE id=?',(session[0],)).fetchone()
        if not user:
            raise PermissionError('账号不存在')
        return dict(user)

    # 只有项目所属用户或管理员能继续操作。
    def get_owned_project(self,conn,current_user,pid):
        project_row = conn.execute('SELECT * FROM projects WHERE id=? AND owner=?',(int(pid),current_user['id'])).fetchone()
        if not project_row:
            raise PermissionError('没有该项目的访问权限')
        return dict(project_row)

    def get_analysis_run(self,conn,current_user,rid):
        run_row = conn.execute('SELECT * FROM runs WHERE id=?',(int(rid),)).fetchone()
        if not run_row:
            raise ValueError('记录不存在')
        project_row = self.get_owned_project(conn,current_user,run_row['project'])
        return run_row,project_row,json.loads(run_row['payload'])
    def do_GET(self):
        self.handle_api_request('GET')

    def do_POST(self):
        self.handle_api_request('POST')

    def handle_api_request(self, method):
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            if not path.startswith('/api/'):
                if method!='GET':
                    raise ValueError('无效请求')
                files = {'/':'index.html','/index.html':'index.html','/style.css':'style.css','/app.js':'app.js'}
                if path not in files:
                    return self.send_json({'error':'页面不存在'},404)
                file = ROOT/'2-front'/files[path]
                return self.send_json(file.read_bytes(),kind=(mimetypes.guess_type(file)[0] or 'text/plain')+'; charset=utf-8')
            args = self.read_request_body() if method=='POST' else {k:v[0] for k,v in parse_qs(parsed.query).items()}
            with open_database() as conn:
                api_result = self.parse_api_path(conn, path, method, args)
            if api_result is not None:
                self.send_json(api_result)
        except PermissionError as exc:
            self.send_json({'error':str(exc)},403)
        except (ValueError,KeyError,TypeError,sqlite3.IntegrityError,is_zipfile_error()) as exc:
            self.send_json({'error': '账号已存在或数据重复' if isinstance(exc,sqlite3.IntegrityError) else str(exc)},400)
        except Exception as exc:
            print(type(exc).__name__,str(exc),flush=True)
            self.send_json({'error':'处理失败：'+str(exc)[:300]},500)
    def parse_api_path(self,conn,path,method,args):
        if path=='/api/health':
            return {'ok':True,'original':engine.is_original_engine_ready()}
        if path=='/api/captcha' and method=='GET':
            code = ''.join(secrets.choice('23456789ABCDEFGHJKLMNPQRSTUVWXYZ') for _ in range(5))
            key = secrets.token_urlsafe(18)
            with LOCK:
                for old, val in list(CODES.items()):
                    if val[1]<time.time():
                        CODES.pop(old,None)
                CODES[key]=(code,time.time()+180)
            # SVG仅含系统随机字符，不从外部拼接内容。
            svg = (
                '<svg xmlns="http://www.w3.org/2000/svg" width="145" height="48">'
                '<rect width="145" height="48" rx="6" fill="#e6f0ff"/>'
                + ''.join(
                    f'<path d="M0 {secrets.randbelow(48)} L145 {secrets.randbelow(48)}" '
                    'stroke="#9bb9d9"/>'
                    for _ in range(5)
                )
                + ''.join(
                    f'<text x="{12 + index * 25}" y="34" font-size="27" '
                    f'font-family="monospace" fill="#174b89" '
                    f'transform="rotate({secrets.randbelow(19) - 9} '
                    f'{12 + index * 25} 34)">{char}</text>'
                    for index, char in enumerate(code)
                )
                + '</svg>'
            )
            return {'id':key,'image':'data:image/svg+xml;base64,'+base64.b64encode(svg.encode()).decode()}
        if path in ('/api/login','/api/register') and method=='POST':
            with LOCK:
                code = CODES.pop(args.get('captcha_id',''),None)
            if not code or code[1]<time.time() or not hmac.compare_digest(code[0],str(args.get('captcha','')).upper()):
                raise ValueError('验证码错误或已失效')
            name,pwd = str(args['name']).strip(),str(args['password'])
            if path.endswith('register'):
                validate_account_name(name)
                validate_password(pwd)
                if name==ADMIN:
                    raise ValueError('管理员账号不可注册')
                conn.execute('INSERT INTO users(name,pwd,role,created) VALUES(?,?,?,?)',(name,hash_password(pwd),'user',engine.get_local_time()))
                return {'ok':True}
            current_user = conn.execute('SELECT * FROM users WHERE name=?',(name,)).fetchone()
            if not current_user or not check_password(pwd,current_user['pwd']):
                raise ValueError('账号或密码错误')
            token = secrets.token_urlsafe(32)
            SESSIONS[token]=(current_user['id'],time.time()+12*3600)
            return {'token':token,'user':{'id':current_user['id'],'name':current_user['name'],'role':current_user['role']}}
        current_user = self.get_current_user(conn)
        if path=='/api/me' and method=='GET':
            return current_user
        if path=='/api/logout' and method=='POST':
            SESSIONS.pop(self.get_session_token(),None)
            return {'ok':True}
        if path=='/api/projects':
            if method=='GET':
                rows = conn.execute(
                    'SELECT p.*, '
                    '(SELECT count(*) FROM sources WHERE project=p.id) AS source_count, '
                    '(SELECT count(*) FROM runs WHERE project=p.id) AS run_count '
                    'FROM projects p WHERE owner=? ORDER BY id DESC',
                    (current_user['id'],)
                )
                return [dict(row) for row in rows]
            title=str(args['title']).strip()[:100]
            if not title:
                raise ValueError('请输入项目名称')
            cur=conn.execute('INSERT INTO projects(owner,title,detail,created) VALUES(?,?,?,?)',(current_user['id'],title,str(args.get('detail',''))[:2000],engine.get_local_time()))
            return {'id':cur.lastrowid}
        if path=='/api/project_update' and method=='POST':
            project_row=self.get_owned_project(conn,current_user,args['id'])
            title=str(args['title']).strip()[:100]
            if not title:
                raise ValueError('请输入项目名称')
            conn.execute('UPDATE projects SET title=?,detail=? WHERE id=?',(title,str(args.get('detail',''))[:2000],project_row['id']))
            return {'ok':True}
        if path=='/api/project_delete' and method=='POST':
            project_row=self.get_owned_project(conn,current_user,args['id'])
            conn.execute('DELETE FROM projects WHERE id=?',(project_row['id'],))
            return {'ok':True}
        if path=='/api/sources':
            project_row=self.get_owned_project(conn,current_user,args['project'])
            if method=='GET':
                return [dict(analysis_row) for analysis_row in conn.execute('SELECT * FROM sources WHERE project=? ORDER BY id',(project_row['id'],))]
            title=str(args['title']).strip()[:180]
            if not title:
                raise ValueError('请输入来源名称')
            text=engine.read_source_text(title,base64.b64decode(args['file'],validate=True)) if 'file' in args else str(args.get('text',''))
            text=engine.clean_text(text)
            if not text or len(text)>500000:
                raise ValueError('材料为空或超过50万字符')
            if conn.execute('SELECT count(*) FROM sources WHERE project=?',(project_row['id'],)).fetchone()[0]>=100:
                raise ValueError('每项目最多100份材料')
            cur=conn.execute('INSERT INTO sources(project,title,text,fingerprint,created) VALUES(?,?,?,?,?)',(project_row['id'],title,text,engine.make_fingerprint(text),engine.get_local_time()))
            return {'id':cur.lastrowid}
        if path=='/api/source_delete' and method=='POST':
            project_row=self.get_owned_project(conn,current_user,args['project'])
            conn.execute('DELETE FROM sources WHERE id=? AND project=?',(args['id'],project_row['id']))
            return {'ok':True}
        # 演示数据只归管理员账号，普通用户不能导入。
        if path=='/api/demo' and method=='POST':
            if current_user['role']!='admin':
                raise PermissionError('仅管理员可以导入演示数据')
            pack=json.loads((ROOT/'5-yanshi_data'/'demo.json').read_text(encoding='utf-8'))
            ids=[]
            seeded=0
            refreshed=0
            for item in pack:
                old=conn.execute('SELECT id FROM projects WHERE owner=? AND title=? ORDER BY id DESC LIMIT 1',(current_user['id'],item['title'])).fetchone()
                if old:
                    pid=old['id']
                    ids.append(pid)
                    old_sources=[row['fingerprint'] for row in conn.execute('SELECT fingerprint FROM sources WHERE project=? ORDER BY id',(pid,))]
                    new_fingerprints=[engine.make_fingerprint(source['text']) for source in item['sources']]
                    old_runs=conn.execute('SELECT COUNT(*) AS n FROM runs WHERE project=?',(pid,)).fetchone()['n']
                    same_data=(old_sources==new_fingerprints)
                    if same_data and old_runs>=3:
                        continue
                    # 仅刷新本系统内置的同名演示项目，避免旧版少量样例残留。
                    conn.execute('DELETE FROM runs WHERE project=?',(pid,))
                    conn.execute('DELETE FROM sources WHERE project=?',(pid,))
                    conn.execute('UPDATE projects SET detail=? WHERE id=?',(item['detail'],pid))
                    refreshed+=1
                else:
                    cur=conn.execute('INSERT INTO projects(owner,title,detail,created) VALUES(?,?,?,?)',(current_user['id'],item['title'],item['detail'],engine.get_local_time()))
                    pid=cur.lastrowid
                    ids.append(pid)
                for source in item['sources']:
                    conn.execute('INSERT INTO sources(project,title,text,fingerprint,created) VALUES(?,?,?,?,?)',(pid,source['title'],source['text'],engine.make_fingerprint(source['text']),engine.get_local_time()))
                source_rows=[dict(row) for row in conn.execute('SELECT * FROM sources WHERE project=? ORDER BY id',(pid,))]
                queries=item.get('demo_queries',[])
                if len(queries)<3:
                    raise ValueError('演示项目必须配置至少3条历史检索问题')
                for query in queries[:3]:
                    payload=engine.run_analysis(query,source_rows,20,'local',[])
                    conn.execute('INSERT INTO runs(project,query,payload,created) VALUES(?,?,?,?)',(pid,query,json.dumps(payload,ensure_ascii=False),engine.get_local_time()))
                    seeded+=1
            return {'ids':ids,'seeded_runs':seeded,'project_count':len(ids),'material_count':sum(len(item['sources']) for item in pack),'history_per_project':3,'refreshed_projects':refreshed}
        if path=='/api/run' and method=='POST':
            project_row=self.get_owned_project(conn,current_user,args['project'])
            query=str(args['query']).strip()
            if not query or len(query)>500:
                raise ValueError('查询需为1至500字符')
            sources=[dict(analysis_row) for analysis_row in conn.execute('SELECT * FROM sources WHERE project=? ORDER BY id',(project_row['id'],))]
            urls=[x.strip() for x in str(args.get('urls','')).splitlines() if x.strip()]
            if len(urls)>10 or not sources and not urls:
                raise ValueError('请先导入材料，网页最多10个')
            top=max(1,min(50,int(args.get('top_k',12))))
            payload=engine.run_analysis(query,sources,top,args.get('mode','local'),urls)
            cur=conn.execute('INSERT INTO runs(project,query,payload,created) VALUES(?,?,?,?)',(project_row['id'],query,json.dumps(payload,ensure_ascii=False),engine.get_local_time()))
            return {'id':cur.lastrowid,'payload':payload}
        if path=='/api/runs' and method=='GET':
            project_row=self.get_owned_project(conn,current_user,args['project'])
            return [dict(analysis_row) for analysis_row in conn.execute('SELECT id,query,created FROM runs WHERE project=? ORDER BY id DESC',(project_row['id'],))]
        if path=='/api/result' and method=='GET':
            analysis_row,project_row,payload=self.get_analysis_run(conn,current_user,args['id'])
            return {'id':analysis_row['id'],'payload':payload}
        if path=='/api/review' and method=='POST':
            analysis_row,project_row,payload=self.get_analysis_run(conn,current_user,args['id'])
            status=args['status']
            if status not in ('待复核','确认冲突','口径差异','已排除','已解释'):
                raise ValueError('无效复核状态')
            item=next((x for x in payload['conflicts'] if x['conflict_id']==args['conflict']),None)
            if item is None:
                raise ValueError('冲突不存在')
            item.update(status=status,note=str(args.get('note',''))[:2000],reviewed_at=engine.get_local_time(),reviewed_by=current_user['name'])
            conn.execute('UPDATE runs SET payload=? WHERE id=?',(json.dumps(payload,ensure_ascii=False),analysis_row['id']))
            return {'payload':payload}
        if path=='/api/run_delete' and method=='POST':
            analysis_row,project_row,payload=self.get_analysis_run(conn,current_user,args['id'])
            conn.execute('DELETE FROM runs WHERE id=?',(analysis_row['id'],))
            return {'ok':True}
        if path=='/api/export' and method=='GET':
            if args.get('id'):
                analysis_row,project_row,payload=self.get_analysis_run(conn,current_user,args['id'])
                name=f"EvidenceMatrix_{analysis_row['id']}"
                if args.get('format')=='json':
                    raw=json.dumps(payload,ensure_ascii=False,indent=2)
                    ext='json'
                elif args.get('format')=='csv':
                    import csv,io
                    f=io.StringIO()
                    w=csv.writer(f)
                    w.writerow(['来源','片段','定位','得分','证据'])
                    for e in payload['evidence']:
                        vals=[e['source_title'],e['chunk_id'],e.get('locator',''),e['score'],e['text']]
                        w.writerow(["'"+v if isinstance(v,str) and v.startswith(('=','+','-','@')) else v for v in vals])
                    raw=f.getvalue()
                    ext='csv'
                else:
                    raw=build_markdown_report(project_row,payload)
                    ext='md'
            else:
                name='EvidenceMatrix_overview'
                ext='json'
                raw=json.dumps([dict(analysis_row) for analysis_row in conn.execute('SELECT id,title,detail,created FROM projects WHERE owner=?',(current_user['id'],))],ensure_ascii=False,indent=2)
            self.send_json(raw.encode('utf-8-sig' if ext=='csv' else 'utf-8'),kind='application/octet-stream',headers={'Content-Disposition':f'attachment; filename="{name}.{ext}"'})
            return None
        if path=='/api/account' and method=='POST':
            if current_user['role']=='admin':
                raise PermissionError('固定管理员账号不可修改')
            old=conn.execute('SELECT pwd FROM users WHERE id=?',(current_user['id'],)).fetchone()[0]
            if not check_password(str(args.get('old','')),old):
                raise ValueError('原密码错误')
            name=str(args.get('name',current_user['name'])).strip()
            validate_account_name(name)
            if name==ADMIN:
                raise ValueError('管理员账号不可使用')
            pwd=str(args.get('password',''))
            if pwd:
                validate_password(pwd)
            conn.execute('UPDATE users SET name=?,pwd=? WHERE id=?',(name,hash_password(pwd) if pwd else old,current_user['id']))
            return {'ok':True}
        if path.startswith('/api/admin/'):
            if current_user['role']!='admin':
                raise PermissionError('需要管理员权限')
            if path=='/api/admin/users' and method=='GET':
                return [dict(analysis_row) for analysis_row in conn.execute('SELECT id,name,role,created,(SELECT count(*) FROM projects WHERE owner=users.id) AS project_count FROM users ORDER BY id')]
            if method=='POST':
                target=conn.execute('SELECT * FROM users WHERE id=?',(int(args['id']),)).fetchone()
                if not target or target['role']=='admin':
                    raise PermissionError('管理员账号不可删除或修改')
                if path.endswith('/delete'):
                    conn.execute('DELETE FROM users WHERE id=?',(target['id'],))
                elif path.endswith('/update'):
                    name=str(args.get('name',target['name'])).strip()
                    validate_account_name(name)
                    if name==ADMIN:
                        raise ValueError('管理员账号不可使用')
                    pwd=str(args.get('password',''))
                    if pwd:
                        validate_password(pwd)
                    conn.execute('UPDATE users SET name=?,pwd=? WHERE id=?',(name,hash_password(pwd) if pwd else target['pwd'],target['id']))
                else:
                    raise ValueError('无效管理操作')
                for token,session in list(SESSIONS.items()):
                    if session[0]==target['id']:
                        SESSIONS.pop(token,None)
                return {'ok':True}
        raise ValueError('接口不存在')

def is_zipfile_error():
    import zipfile
    return zipfile.BadZipFile


if __name__=='__main__':
    init_database()
    port=int(os.environ.get('EM_PORT','8765'))
    server=ThreadingHTTPServer(('127.0.0.1',port),Handler)
    print(f'EvidenceMatrix: http://127.0.0.1:{port}',flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()
