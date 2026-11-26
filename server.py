import json
import os
import re
import select
import socketserver
import sqlite3
import subprocess
import threading
import time
import uuid
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

ROOT = Path(os.environ.get('PALM_STATE', '/var/lib/palm-dsh'))
WEB = Path(__file__).parent / 'web'
SOCKET = Path(os.environ.get('PALM_SOCKET', '/run/palm-dsh/app.sock'))
ORIGIN = os.environ.get('PALM_ORIGIN', 'https://dsh.wiseliang.autos')
DSH = ['/opt/deepseek-harness/node/bin/node',
       '/opt/deepseek-harness/app/node_modules/@deepseek-ai/dsh/lib/bin.js',
       '--profile', 'sdk']
QUEUE = threading.Lock()
LIMIT = 10 * 1024 * 1024
ID = r'[a-f0-9]{32}'

@contextmanager
def db():
    connection = sqlite3.connect(ROOT / 'app.sqlite')
    try:
        with connection:
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA foreign_keys=ON')
            yield connection
    finally:
        connection.close()

def initialize():
    with db() as c:
        c.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS project(id TEXT PRIMARY KEY,name TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS session(id TEXT PRIMARY KEY, project TEXT REFERENCES project(id),
            title TEXT NOT NULL, ready INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS task(id TEXT PRIMARY KEY, session TEXT REFERENCES session(id),
            prompt TEXT NOT NULL, state TEXT NOT NULL, reply TEXT NOT NULL DEFAULT '',
            stage TEXT NOT NULL DEFAULT '', created REAL NOT NULL);
        UPDATE task SET state='failed', stage='服务重启，任务已中断' WHERE state='running';
        """)
        if not c.execute('SELECT 1 FROM project').fetchone():
            create_project(c, '我的工作台')

def workspace(project):
    return ROOT / 'projects' / project

def create_project(c, name):
    key = uuid.uuid4().hex
    dest = workspace(key)
    for folder in ('inbox', 'outbox'):
        (dest / folder).mkdir(parents=True, exist_ok=True)
    (dest / 'AGENTS.md').write_text('只处理当前项目。用户上传的文件在 inbox/。把交付物写入 outbox/。')
    c.execute('INSERT INTO project VALUES (?,?)', (key, name))
    return key

def run_task(key, session, project, prompt, ready):
    proc = None
    state, stage = 'failed', 'Harness 执行失败，详情见服务日志'
    terminal = None
    try:
        env = dict(os.environ, DSH_HOME=str(ROOT / 'harness'))
        work = workspace(project)
        proc = subprocess.Popen(DSH, cwd=work, env=env, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, bufsize=0)
        buffer = b''
        seq = 0
        deadline = time.monotonic() + 900

        def request(method, params=None):
            nonlocal seq, buffer, terminal
            seq += 1
            req = dict(jsonrpc='2.0', id=seq, method=method)
            if params is not None:
                req['params'] = params
            proc.stdin.write((json.dumps(req)+'\n').encode())
            while True:
                if b'\n' not in buffer:
                    left = deadline - time.monotonic()
                    if left <= 0 or not select.select([proc.stdout], [], [], left)[0]:
                        raise TimeoutError('Harness task timed out')
                    chunk = os.read(proc.stdout.fileno(), 65536)
                    if not chunk:
                        raise RuntimeError('Harness exited')
                    buffer += chunk
                    if len(buffer) > 16 * LIMIT:
                        raise RuntimeError('RPC frame too large')
                    continue
                line, buffer = buffer.split(b'\n', 1)
                message = json.loads(line)
                if message.get('id') == seq and 'method' not in message:
                    if 'error' in message:
                        raise RuntimeError(message['error'].get('message', 'RPC error'))
                    return message.get('result')
                if message.get('method') != 'session.event':
                    continue
                payload = message['params']
                if payload.get('sessionId') != session:
                    continue
                evt = payload['event']
                kind, data = evt['type'], evt.get('data') or {}
                if kind == 'assistant/message':
                    text = '\n'.join(b.get('text','') for b in data.get('message', {}).get('content', []) if b.get('type') == 'text')
                    if text:
                        with db() as c:
                            c.execute("UPDATE task SET reply=CASE WHEN reply='' THEN ? ELSE reply||char(10)||? END WHERE id=?",(text,text,key))
                if kind in ('turn/start','step/start','turn/end'):
                    progress = '正在执行' if kind == 'turn/start' else f"正在处理第 {data.get('step',1)} 步" if kind == 'step/start' else '正在保存结果'
                    with db() as c:
                        c.execute('UPDATE task SET stage=? WHERE id=?',(progress,key))
                if kind == 'turn/end':
                    terminal = data.get('reason', {}).get('kind')

        route = dict(provider='deepseek-account', model='deepseek-flash', cwd=str(work), maxTokens=8192)
        request('initialize', route)
        if ready:
            request('session/resume', dict(sessionId=session))
        message = ('项目文件在当前工作目录。请使用 inbox/ 中用户指定的附件，'
                   '如需交付文件，请写入 outbox/，并在答复中给出文件名。\n\n'+prompt)
        request('session/prompt', dict(sessionId=session, timeZone='Asia/Shanghai',
                                       contentBlocks=[dict(type='text', text=message)]))
        with db() as c:
            c.execute('UPDATE session SET ready=1 WHERE id=?',(session,))
        request('session/wait', dict(sessionId=session))
        if terminal == 'completed':
            state, stage = 'done', '已完成'
        elif terminal == 'aborted':
            state, stage = 'failed', '任务已中断'
        request('shutdown')
    except Exception as e:
        print(f'Task {key}: {type(e).__name__}: {str(e)[:300]}', flush=True)
        if isinstance(e, TimeoutError):
            stage = '执行超时'
    finally:
        try:
            if proc:
                proc.stdin.close()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
            with db() as c:
                c.execute('UPDATE task SET state=?,stage=? WHERE id=?',(state,stage,key))
        finally:
            QUEUE.release()

def regular_file(folder, filename):
    if Path(filename).name != filename or filename in ('.','..'):
        return None
    path = folder / filename
    if folder.parent.is_symlink() or folder.is_symlink() or path.is_symlink():
        return None
    if path.is_file() and path.resolve().parent == folder:
        return path
    return None

class Problem(Exception):
    def __init__(self, status, message):
        self.status, self.message = status, message

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def setup(self):
        self.request.settimeout(30)
        super().setup()

    def send(self, status, body, content='application/json; charset=utf-8', **headers):
        self.send_response(status)
        self.send_header('Content-Type', content)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'private, no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        for k,v in headers.items():
            self.send_header(k,v)
        self.end_headers()
        self.wfile.write(body)

    def reply(self, value, status=200):
        self.send(status, json.dumps(value, ensure_ascii=False).encode())

    def body(self, limit):
        try:
            size = int(self.headers.get('Content-Length','0'))
        except ValueError:
            raise Problem(400,'请求格式不正确')
        if size < 1 or size > limit:
            raise Problem(413,'请求内容为空或超过大小限制')
        data = self.rfile.read(size)
        if len(data) != size:
            raise Problem(400,'上传不完整，请重试')
        return data

    def obj(self):
        x = json.loads(self.body(65536))
        if not isinstance(x,dict):
            raise Problem(400,'请求格式不正确')
        return x

    def dispatch(self):
        path = urlsplit(self.path)
        route = path.path
        write = self.command == 'POST'
        if write and self.headers.get('Origin') != ORIGIN:
            raise Problem(403,'请从客户端页面提交')
        static = {'/': ('index.html','text/html; charset=utf-8'),
                  '/app.js': ('app.js','text/javascript; charset=utf-8'),
                  '/style.css': ('style.css','text/css; charset=utf-8'),
                  '/manifest.webmanifest': ('manifest.webmanifest','application/manifest+json'),
                  '/icon.png': ('icon.png','image/png'),
                  '/icon-512.png': ('icon-512.png','image/png')}
        if route in static and not write:
            name, mime = static[route]
            return self.send(200,(WEB/name).read_bytes(),mime)
        if route == '/api/projects':
            with db() as c:
                if write:
                    name = str(self.obj().get('name','')).strip()
                    if not 1 <= len(name) <= 60:
                        raise Problem(400,'项目名应为 1 至 60 字')
                    key = create_project(c,name)
                    c.commit()
                    return self.reply({'id':key},201)
                return self.reply([dict(r) for r in c.execute('SELECT * FROM project ORDER BY rowid DESC')])
        m = re.fullmatch(f'/api/projects/({ID})/(sessions|files|upload|download)',route)
        if m:
            pid, kind = m.groups()
            with db() as c:
                if not c.execute('SELECT 1 FROM project WHERE id=?',(pid,)).fetchone():
                    raise Problem(404,'找不到项目')
                if kind == 'sessions' and write:
                    sid = uuid.uuid4().hex
                    c.execute("INSERT INTO session(id,project,title) VALUES (?,?,'新会话')",(sid,pid))
                    c.commit()
                    return self.reply({'id':sid},201)
                if kind == 'sessions':
                    return self.reply([dict(r) for r in c.execute('SELECT id,title FROM session WHERE project=? ORDER BY rowid DESC',(pid,))])
            work = workspace(pid)
            if kind == 'files' and not write:
                files = []
                for sub in ('inbox','outbox'):
                    folder = work/sub
                    if folder.is_dir() and not folder.is_symlink():
                        for item in sorted(folder.iterdir()):
                            f = regular_file(folder,item.name)
                            if f:
                                files.append(dict(name=f.name,folder=sub,size=f.stat().st_size))
                return self.reply(files)
            if kind == 'upload' and write:
                name = unquote(self.headers.get('X-File-Name','')).strip()
                if not name or len(name.encode()) > 200 or Path(name).name != name or name.startswith('.') or any(ord(x)<32 for x in name):
                    raise Problem(400,'文件名不受支持')
                inbox = work/'inbox'
                if inbox.is_symlink() or work.is_symlink():
                    raise Problem(400,'项目文件夹不可用')
                content = self.body(LIMIT)
                try:
                    with (inbox/name).open('xb') as f:
                        f.write(content)
                except FileExistsError:
                    raise Problem(409,'已有同名文件，请改名后上传')
                return self.reply({'name':name},201)
            if kind == 'download' and not write:
                q = parse_qs(path.query)
                folder, name = q.get('folder',[''])[0],q.get('name',[''])[0]
                f = regular_file(work/folder,name) if folder in ('inbox','outbox') else None
                if not f:
                    raise Problem(404,'找不到文件')
                with f.open('rb') as stream:
                    size = os.fstat(stream.fileno()).st_size
                    self.send_response(200)
                    self.send_header('Content-Type','application/octet-stream')
                    self.send_header('X-Content-Type-Options','nosniff')
                    self.send_header('Cache-Control','private, no-store')
                    self.send_header('Content-Disposition',"attachment; filename*=UTF-8''"+quote(f.name))
                    self.send_header('Content-Length',str(size))
                    self.end_headers()
                    while part := stream.read(65536):
                        self.wfile.write(part)
                return
        m = re.fullmatch(f'/api/sessions/({ID})/tasks',route)
        if m:
            sid = m.group(1)
            with db() as c:
                session = c.execute('SELECT * FROM session WHERE id=?',(sid,)).fetchone()
                if not session:
                    raise Problem(404,'找不到会话')
                if not write:
                    return self.reply([dict(r) for r in c.execute('SELECT * FROM task WHERE session=? ORDER BY rowid',(sid,))])
            data = self.obj()
            prompt = str(data.get('prompt','')).strip()
            key = data.get('id','')
            if not prompt or len(prompt)>12000 or not isinstance(key,str) or not re.fullmatch(ID,key):
                raise Problem(400,'任务内容为空或太长')
            with db() as c:
                old = c.execute('SELECT id,session,prompt FROM task WHERE id=?',(key,)).fetchone()
                if old:
                    if old['session'] != sid or old['prompt'] != prompt:
                        raise Problem(409,'任务编号已使用')
                    return self.reply({'id':key},202)
            if not QUEUE.acquire(blocking=False):
                raise Problem(409,'已有任务正在执行，请稍后再发送')
            try:
                with db() as c:
                    session = c.execute('SELECT * FROM session WHERE id=?',(sid,)).fetchone()
                    c.execute("INSERT INTO task(id,session,prompt,state,stage,created) VALUES (?,?,?,'running','正在连接 Harness',?)",(key,sid,prompt,time.time()))
                    if session['title']=='新会话':
                        c.execute('UPDATE session SET title=? WHERE id=?',(prompt.splitlines()[0][:36],sid))
                threading.Thread(target=run_task,args=(key,sid,session['project'],prompt,session['ready']),daemon=True).start()
            except Exception:
                QUEUE.release()
                raise
            return self.reply({'id':key},202)
        raise Problem(404,'找不到请求的内容')

    def do_GET(self):
        try:
            self.dispatch()
        except Problem as e:
            self.reply({'error':e.message},e.status)
        except (json.JSONDecodeError, UnicodeError):
            self.reply({'error':'请求格式不正确'},400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            print(type(e).__name__, str(e)[:300],flush=True)
            self.reply({'error':'服务暂时无法处理请求'},500)

    do_POST = do_GET

if __name__ == '__main__':
    initialize()
    SOCKET.unlink(missing_ok=True)
    with socketserver.ThreadingUnixStreamServer(str(SOCKET), Handler) as server:
        server.daemon_threads = True
        SOCKET.chmod(0o660)
        server.serve_forever()
