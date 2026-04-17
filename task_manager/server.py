"""
Claude Code 多任务管理工具 - 主服务
HTTP API (端口 9753) + WebSocket 终端 (端口 9754)
"""

import json
import os
import sqlite3
import threading
import uuid
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, unquote
import asyncio
import sys

IS_WINDOWS = sys.platform == "win32"

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tasks.db")
HTTP_PORT = 9753
WS_PORT = 9754

BUFFER_MAX = 50 * 1024  # 50KB rolling buffer for PTY output replay


if not IS_WINDOWS:
    import pty as pty_mod
    import shlex
    import select
    import fcntl
    import struct
    import termios
    import signal

    class UnixPtyProcess:
        """PTY wrapper for macOS/Linux, compatible with winpty.PtyProcess interface."""

        def __init__(self, pid, fd):
            self._pid = pid
            self._fd = fd
            self._alive = True

        @classmethod
        def spawn(cls, cmd, cwd=None, dimensions=(30, 120)):
            rows, cols = dimensions
            pid, fd = pty_mod.fork()
            if pid == 0:
                # Child process
                if cwd:
                    os.chdir(cwd)
                winsize = struct.pack("HHHH", rows, cols, 0, 0)
                fcntl.ioctl(0, termios.TIOCSWINSZ, winsize)
                args = shlex.split(cmd) if isinstance(cmd, str) else cmd
                os.execvp(args[0], args)
            else:
                # Parent process
                winsize = struct.pack("HHHH", rows, cols, 0, 0)
                try:
                    fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)
                except Exception:
                    pass
                return cls(pid, fd)

        @property
        def pid(self):
            return self._pid

        def isalive(self):
            if not self._alive:
                return False
            try:
                result, _ = os.waitpid(self._pid, os.WNOHANG)
                if result != 0:
                    self._alive = False
                    return False
            except ChildProcessError:
                self._alive = False
                return False
            return True

        def read(self, size=4096):
            try:
                ready, _, _ = select.select([self._fd], [], [], 0.1)
                if ready:
                    data = os.read(self._fd, size)
                    if not data:
                        raise EOFError
                    return data
                return b""
            except OSError:
                raise EOFError

        def write(self, data):
            if isinstance(data, str):
                data = data.encode("utf-8")
            os.write(self._fd, data)

        def setwinsize(self, rows, cols):
            winsize = struct.pack("HHHH", rows, cols, 0, 0)
            fcntl.ioctl(self._fd, termios.TIOCSWINSZ, winsize)


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS tasks (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            description TEXT DEFAULT '',
            importance TEXT DEFAULT 'medium' CHECK(importance IN ('high','medium','low')),
            status TEXT DEFAULT 'todo' CHECK(status IN ('todo','in_progress','done')),
            sort_order REAL DEFAULT 0,
            summary TEXT DEFAULT '',
            session_id TEXT DEFAULT '',
            created_at TEXT DEFAULT (datetime('now')),
            updated_at TEXT DEFAULT (datetime('now')),
            completed_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS sessions (
            id TEXT PRIMARY KEY,
            pid INTEGER DEFAULT 0,
            working_directory TEXT DEFAULT '',
            started_at TEXT DEFAULT (datetime('now')),
            is_active INTEGER DEFAULT 1
        );
    """)
    conn.commit()
    conn.close()


def dict_from_row(row):
    return dict(row) if row else None


MAIN_PAGE_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Claude Code 任务管理</title>
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#0d1117;color:#c9d1d9;min-height:100vh}
.header{background:#161b22;border-bottom:1px solid #30363d;padding:16px 24px;display:flex;align-items:center;justify-content:space-between}
.header h1{font-size:20px;color:#f0f6fc}
.btn{padding:8px 16px;border-radius:6px;border:1px solid #30363d;background:#21262d;color:#c9d1d9;cursor:pointer;font-size:14px;transition:all .15s}
.btn:hover{background:#30363d;border-color:#8b949e}
.btn-primary{background:#238636;border-color:#238636;color:#fff}
.btn-primary:hover{background:#2ea043}
.btn-sm{padding:4px 10px;font-size:12px}
.btn-danger{background:#da3633;border-color:#da3633;color:#fff}
.btn-danger:hover{background:#f85149}
.container{max-width:960px;margin:0 auto;padding:24px}
.filters{display:flex;gap:8px;margin-bottom:16px}
.filter-btn{padding:6px 14px;border-radius:20px;border:1px solid #30363d;background:transparent;color:#8b949e;cursor:pointer;font-size:13px}
.filter-btn.active{background:rgba(56,139,253,0.15);color:#58a6ff;border-color:#388bfd}
.task-list{display:flex;flex-direction:column;gap:8px}
.task-card{background:#161b22;border:1px solid #30363d;border-radius:8px;padding:16px;cursor:grab;transition:all .15s;position:relative}
.task-card:hover{border-color:#58a6ff}
.task-card.dragging{opacity:.5}
.task-card.drag-over{border-top:2px solid #58a6ff}
.importance-bar{position:absolute;left:0;top:0;bottom:0;width:4px;border-radius:8px 0 0 8px}
.importance-high .importance-bar{background:#f85149}
.importance-medium .importance-bar{background:#d29922}
.importance-low .importance-bar{background:#3fb950}
.task-header{display:flex;align-items:center;gap:8px;margin-left:8px}
.task-title{font-size:15px;font-weight:600;color:#f0f6fc;flex:1}
.status-badge{padding:2px 8px;border-radius:12px;font-size:11px;font-weight:500}
.status-todo{background:#30363d;color:#8b949e}
.status-in_progress{background:rgba(56,139,253,0.15);color:#58a6ff}
.status-done{background:rgba(35,134,54,0.15);color:#3fb950}
.task-desc{margin:8px 0 0 8px;font-size:13px;color:#8b949e}
.task-actions{margin:10px 0 0 8px;display:flex;gap:6px;align-items:center}
.task-summary{margin:10px 0 0 8px;padding:10px;background:#0d1117;border-radius:6px;font-size:13px;color:#8b949e;border-left:3px solid #3fb950}
.task-meta{margin:6px 0 0 8px;font-size:11px;color:#484f58}
.session-info{display:inline-flex;align-items:center;gap:4px;color:#58a6ff;font-size:12px}
.modal-overlay{display:none;position:fixed;top:0;left:0;right:0;bottom:0;background:rgba(0,0,0,.6);z-index:100;align-items:center;justify-content:center}
.modal-overlay.show{display:flex}
.modal{background:#161b22;border:1px solid #30363d;border-radius:12px;padding:24px;width:480px;max-width:90vw}
.modal h2{margin-bottom:16px;color:#f0f6fc;font-size:18px}
.form-group{margin-bottom:14px}
.form-group label{display:block;font-size:13px;color:#8b949e;margin-bottom:4px}
.form-group input,.form-group textarea,.form-group select{width:100%;padding:8px 12px;background:#0d1117;border:1px solid #30363d;border-radius:6px;color:#c9d1d9;font-size:14px;font-family:inherit}
.form-group textarea{height:80px;resize:vertical}
.modal-actions{display:flex;gap:8px;justify-content:flex-end;margin-top:16px}
.sessions-panel{margin-top:24px}
.sessions-panel h3{font-size:15px;color:#8b949e;margin-bottom:8px}
.session-card{background:#161b22;border:1px solid #30363d;border-radius:6px;padding:10px 14px;margin-bottom:6px;display:flex;align-items:center;justify-content:space-between}
.session-id-text{font-family:monospace;font-size:13px;color:#58a6ff}
</style>
</head>
<body>
<div class="header">
    <h1>Claude Code 任务管理</h1>
    <div class="actions">
        <button class="btn btn-primary" onclick="showCreateModal()">+ 新建任务</button>
    </div>
</div>
<div class="container">
    <div class="filters">
        <button class="filter-btn active" data-filter="all" onclick="setFilter('all')">全部</button>
        <button class="filter-btn" data-filter="todo" onclick="setFilter('todo')">待办</button>
        <button class="filter-btn" data-filter="in_progress" onclick="setFilter('in_progress')">进行中</button>
        <button class="filter-btn" data-filter="done" onclick="setFilter('done')">已完成</button>
    </div>
    <div class="task-list" id="taskList"></div>
    <div class="sessions-panel">
        <h3>活跃会话</h3>
        <div id="sessionList"></div>
    </div>
</div>
<div class="modal-overlay" id="modalOverlay">
    <div class="modal">
        <h2 id="modalTitle">新建任务</h2>
        <input type="hidden" id="editTaskId">
        <div class="form-group"><label>标题</label><input type="text" id="taskTitleInput" placeholder="任务标题..."></div>
        <div class="form-group"><label>描述</label><textarea id="taskDescInput" placeholder="任务描述（可选）..."></textarea></div>
        <div class="form-group"><label>重要性</label><select id="taskImportanceInput"><option value="high">高</option><option value="medium" selected>中</option><option value="low">低</option></select></div>
        <div class="modal-actions">
            <button class="btn" onclick="hideModal()">取消</button>
            <button class="btn btn-primary" onclick="saveTask()">保存</button>
        </div>
    </div>
</div>
<div class="modal-overlay" id="launchModalOverlay">
    <div class="modal">
        <h2>启动新会话</h2>
        <input type="hidden" id="launchTaskId">
        <div class="form-group">
            <label>工作目录</label>
            <select id="launchDirSelect" onchange="onDirSelectChange()">
                <option value="">加载中...</option>
            </select>
        </div>
        <div class="form-group" id="customDirGroup" style="display:none">
            <label>自定义路径</label>
            <input type="text" id="launchCustomDir" placeholder="输入完整路径...">
        </div>
        <div class="modal-actions">
            <button class="btn" onclick="hideLaunchModal()">取消</button>
            <button class="btn btn-primary" onclick="doLaunchSession()">启动</button>
        </div>
    </div>
</div>
<script>
let currentFilter='all',tasks=[],dragSrcId=null;
function setFilter(f){currentFilter=f;document.querySelectorAll('.filter-btn').forEach(b=>b.classList.toggle('active',b.dataset.filter===f));renderTasks()}
async function fetchTasks(){const r=await fetch('/api/tasks');tasks=await r.json();renderTasks()}
async function fetchSessions(){const r=await fetch('/api/sessions');const s=await r.json();const el=document.getElementById('sessionList');if(!s.length){el.innerHTML='<div style="color:#484f58;font-size:13px;">暂无活跃会话</div>';return}el.innerHTML=s.map(x=>`<div class="session-card"><span class="session-id-text">${x.id.substring(0,12)}...</span><span style="font-size:12px;color:#8b949e">PID:${x.pid}|${x.working_directory||'—'}</span><button class="btn btn-sm" onclick="openTerminal('${x.id}')">打开终端</button></div>`).join('')}
function renderTasks(){const fl=currentFilter==='all'?tasks:tasks.filter(t=>t.status===currentFilter);const el=document.getElementById('taskList');if(!fl.length){el.innerHTML='<div style="text-align:center;color:#484f58;padding:40px">暂无任务</div>';return}el.innerHTML=fl.map(t=>{const sl={todo:'待办',in_progress:'进行中',done:'已完成'}[t.status];let act='';if(t.status==='todo')act=`<button class="btn btn-sm" onclick="launchSession('${t.id}')">启动新会话</button><button class="btn btn-sm" onclick="showEditModal('${t.id}')">编辑</button><button class="btn btn-sm btn-danger" onclick="deleteTask('${t.id}')">删除</button>`;else if(t.status==='in_progress')act=`<button class="btn btn-sm btn-primary" onclick="openTerminal('${t.session_id}')">打开终端</button><button class="btn btn-sm" onclick="completeTask('${t.id}')">标记完成</button>`;let sm=t.status==='done'&&t.summary?`<div class="task-summary">${esc(t.summary)}</div>`:'';let si=t.session_id?`<span class="session-info">\u25cf ${t.session_id.substring(0,8)}</span>`:'';return`<div class="task-card importance-${t.importance}" draggable="true" data-id="${t.id}" ondragstart="onDS(event)" ondragover="onDO(event)" ondragleave="onDL(event)" ondrop="onDR(event)" ondragend="onDE(event)"><div class="importance-bar"></div><div class="task-header"><span class="task-title">${esc(t.title)}</span><span class="status-badge status-${t.status}">${sl}</span>${si}</div>${t.description?`<div class="task-desc">${esc(t.description)}</div>`:''}<div class="task-actions">${act}</div>${sm}<div class="task-meta">创建:${t.created_at||'—'}${t.completed_at?'|完成:'+t.completed_at:''}</div></div>`}).join('')}
function esc(s){return s?s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'):''}
function onDS(e){dragSrcId=e.currentTarget.dataset.id;e.currentTarget.classList.add('dragging');e.dataTransfer.effectAllowed='move'}
function onDO(e){e.preventDefault();e.currentTarget.classList.add('drag-over')}
function onDL(e){e.currentTarget.classList.remove('drag-over')}
function onDE(e){document.querySelectorAll('.task-card').forEach(c=>c.classList.remove('dragging','drag-over'))}
async function onDR(e){e.preventDefault();e.currentTarget.classList.remove('drag-over');const tid=e.currentTarget.dataset.id;if(dragSrcId&&dragSrcId!==tid){const o=tasks.map(t=>t.id);const si=o.indexOf(dragSrcId);const ti=o.indexOf(tid);o.splice(si,1);o.splice(ti,0,dragSrcId);await fetch('/api/tasks/reorder',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({order:o})});fetchTasks()}}
function showCreateModal(){document.getElementById('modalTitle').textContent='新建任务';document.getElementById('editTaskId').value='';document.getElementById('taskTitleInput').value='';document.getElementById('taskDescInput').value='';document.getElementById('taskImportanceInput').value='medium';document.getElementById('modalOverlay').classList.add('show')}
function showEditModal(id){const t=tasks.find(x=>x.id===id);if(!t)return;document.getElementById('modalTitle').textContent='编辑任务';document.getElementById('editTaskId').value=id;document.getElementById('taskTitleInput').value=t.title;document.getElementById('taskDescInput').value=t.description||'';document.getElementById('taskImportanceInput').value=t.importance;document.getElementById('modalOverlay').classList.add('show')}
function hideModal(){document.getElementById('modalOverlay').classList.remove('show')}
async function saveTask(){const id=document.getElementById('editTaskId').value;const d={title:document.getElementById('taskTitleInput').value.trim(),description:document.getElementById('taskDescInput').value.trim(),importance:document.getElementById('taskImportanceInput').value};if(!d.title){alert('请输入标题');return}if(id)await fetch(`/api/tasks/${id}`,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(d)});else await fetch('/api/tasks',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(d)});hideModal();fetchTasks()}
async function deleteTask(id){if(!confirm('确定删除？'))return;await fetch(`/api/tasks/${id}`,{method:'DELETE'});fetchTasks()}
async function completeTask(id){const s=prompt('完成总结（可选）：','');await fetch(`/api/tasks/${id}/complete`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({summary:s||''})});fetchTasks()}
function openTerminal(sid){if(!sid){alert('无关联会话');return}window.open(`/terminal/${sid}`,'_blank')}
async function launchSession(tid){
    document.getElementById('launchTaskId').value=tid;
    const sel=document.getElementById('launchDirSelect');
    sel.innerHTML='<option value="">加载中...</option>';
    document.getElementById('customDirGroup').style.display='none';
    document.getElementById('launchCustomDir').value='';
    document.getElementById('launchModalOverlay').classList.add('show');
    try{
        const r=await fetch('/api/recent-dirs');
        const dirs=await r.json();
        sel.innerHTML='';
        dirs.forEach(d=>{const o=document.createElement('option');o.value=d;o.textContent=d;sel.appendChild(o)});
        const custom=document.createElement('option');custom.value='__custom__';custom.textContent='自定义路径...';sel.appendChild(custom);
    }catch(e){sel.innerHTML='<option value="">无法加载目录</option>'}
}
function onDirSelectChange(){
    const v=document.getElementById('launchDirSelect').value;
    document.getElementById('customDirGroup').style.display=v==='__custom__'?'block':'none';
}
function hideLaunchModal(){document.getElementById('launchModalOverlay').classList.remove('show')}
function doLaunchSession(){
    const tid=document.getElementById('launchTaskId').value;
    const sel=document.getElementById('launchDirSelect').value;
    let cwd=sel==='__custom__'?document.getElementById('launchCustomDir').value.trim():sel;
    hideLaunchModal();
    const params=new URLSearchParams({task_id:tid});
    if(cwd)params.set('cwd',cwd);
    window.open(`/terminal/new?${params.toString()}`,'_blank');
}
setInterval(()=>{fetchTasks();fetchSessions()},2000);fetchTasks();fetchSessions();
document.getElementById('modalOverlay').addEventListener('click',e=>{if(e.target===e.currentTarget)hideModal()});
document.getElementById('launchModalOverlay').addEventListener('click',e=>{if(e.target===e.currentTarget)hideLaunchModal()});
</script>
</body>
</html>"""


TERMINAL_PAGE_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8"><title>Claude Code 终端</title>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/@xterm/xterm@5.5.0/css/xterm.min.css">
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{background:#0d1117;color:#c9d1d9;font-family:-apple-system,sans-serif;height:100vh;display:flex;flex-direction:column}
.top-bar{background:#161b22;border-bottom:1px solid #30363d;padding:8px 16px;display:flex;align-items:center;gap:12px;flex-shrink:0}
.top-bar .label{font-size:13px;color:#8b949e}
.top-bar .value{font-size:13px;color:#58a6ff;font-family:monospace}
.status-dot{width:8px;height:8px;border-radius:50%;background:#484f58}
.status-dot.connected{background:#3fb950}
#terminal-container{flex:1;padding:4px}
</style>
</head>
<body>
<div class="top-bar">
    <div class="status-dot" id="statusDot"></div>
    <span class="label">会话:</span><span class="value" id="sessionIdText">—</span>
    <span class="label">任务:</span><span class="value" id="taskNameText">—</span>
</div>
<div id="terminal-container"></div>
<script src="https://cdn.jsdelivr.net/npm/@xterm/xterm@5.5.0/lib/xterm.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/@xterm/addon-fit@0.10.0/lib/addon-fit.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/@xterm/addon-webgl@0.18.0/lib/addon-webgl.min.js"></script>
<script>
const path=window.location.pathname,params=new URLSearchParams(window.location.search),taskId=params.get('task_id')||'',cwdParam=params.get('cwd')||'';
const parts=path.split('/');let sessionId=parts[parts.length-1];
document.getElementById('sessionIdText').textContent=sessionId;
const term=new Terminal({cursorBlink:true,fontSize:14,fontFamily:"'Cascadia Code','Consolas',monospace",theme:{background:'#0d1117',foreground:'#c9d1d9',cursor:'#58a6ff',selectionBackground:'#388bfd44'},allowProposedApi:true});
const fitAddon=new FitAddon.FitAddon();term.loadAddon(fitAddon);
term.open(document.getElementById('terminal-container'));
try{term.loadAddon(new WebglAddon.WebglAddon())}catch(e){}
fitAddon.fit();
let ws=null,rTimer=null;
function connect(){let u=`ws://${window.location.hostname}:""" + str(WS_PORT) + r"""/terminal/${sessionId}?task_id=${taskId}&cols=${term.cols}&rows=${term.rows}`;
if(cwdParam)u+=`&cwd=${encodeURIComponent(cwdParam)}`;
ws=new WebSocket(u);ws.binaryType='arraybuffer';
ws.onopen=()=>{document.getElementById('statusDot').classList.add('connected');if(rTimer){clearInterval(rTimer);rTimer=null}};
ws.onmessage=evt=>{if(typeof evt.data==='string'){try{const m=JSON.parse(evt.data);if(m.type==='session_info'){sessionId=m.session_id||sessionId;document.getElementById('sessionIdText').textContent=sessionId;if(m.task_title)document.getElementById('taskNameText').textContent=m.task_title}}catch(e){term.write(evt.data)}}else term.write(new Uint8Array(evt.data))};
ws.onclose=()=>{document.getElementById('statusDot').classList.remove('connected');if(!rTimer)rTimer=setInterval(()=>connect(),3000)};
ws.onerror=()=>ws.close()}
term.onData(d=>{if(ws&&ws.readyState===WebSocket.OPEN)ws.send(d)});
term.onResize(({cols,rows})=>{if(ws&&ws.readyState===WebSocket.OPEN)ws.send(JSON.stringify({type:'resize',cols,rows}))});
window.addEventListener('resize',()=>fitAddon.fit());
connect();
</script>
</body>
</html>"""


class TaskHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False, default=str).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', len(body))
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html, status=200):
        body = html.encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', len(body))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        length = int(self.headers.get('Content-Length', 0))
        return json.loads(self.rfile.read(length)) if length else {}

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, PUT, DELETE, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip('/')
        if path == '' or path == '/':
            self._send_html(MAIN_PAGE_HTML)
        elif path.startswith('/terminal/'):
            self._send_html(TERMINAL_PAGE_HTML)
        elif path == '/api/tasks':
            self._handle_list_tasks()
        elif path == '/api/sessions':
            self._handle_list_sessions()
        elif path == '/api/recent-dirs':
            self._handle_recent_dirs()
        else:
            self.send_error(404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip('/')
        if path == '/api/tasks':
            self._handle_create_task()
        elif path == '/api/tasks/reorder':
            self._handle_reorder()
        elif path.startswith('/api/tasks/') and path.endswith('/complete'):
            task_id = path.split('/')[3]
            self._handle_complete_task(task_id)
        else:
            self.send_error(404)

    def do_PUT(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip('/')
        if path.startswith('/api/tasks/'):
            task_id = path.split('/')[3]
            self._handle_update_task(task_id)
        else:
            self.send_error(404)

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip('/')
        if path.startswith('/api/tasks/'):
            task_id = path.split('/')[3]
            self._handle_delete_task(task_id)
        else:
            self.send_error(404)

    def _handle_list_tasks(self):
        conn = get_db()
        rows = conn.execute("SELECT * FROM tasks ORDER BY sort_order, created_at").fetchall()
        conn.close()
        self._send_json([dict_from_row(r) for r in rows])

    def _handle_create_task(self):
        data = self._read_body()
        task_id = uuid.uuid4().hex[:12]
        conn = get_db()
        max_order = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM tasks").fetchone()[0]
        conn.execute(
            "INSERT INTO tasks (id, title, description, importance, sort_order) VALUES (?, ?, ?, ?, ?)",
            (task_id, data.get('title', ''), data.get('description', ''),
             data.get('importance', 'medium'), max_order + 1)
        )
        conn.commit()
        task = dict_from_row(conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())
        conn.close()
        self._send_json(task, 201)

    def _handle_update_task(self, task_id):
        data = self._read_body()
        conn = get_db()
        fields, values = [], []
        for key in ('title', 'description', 'importance', 'status', 'session_id', 'summary'):
            if key in data:
                fields.append(f"{key}=?")
                values.append(data[key])
        if fields:
            fields.append("updated_at=datetime('now')")
            values.append(task_id)
            conn.execute(f"UPDATE tasks SET {', '.join(fields)} WHERE id=?", values)
            conn.commit()
        task = dict_from_row(conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())
        conn.close()
        self._send_json(task)

    def _handle_complete_task(self, task_id):
        data = self._read_body()
        conn = get_db()
        conn.execute(
            "UPDATE tasks SET status='done', summary=?, completed_at=datetime('now'), updated_at=datetime('now') WHERE id=?",
            (data.get('summary', ''), task_id)
        )
        conn.commit()
        task = dict_from_row(conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())
        conn.close()
        self._send_json(task)

    def _handle_delete_task(self, task_id):
        conn = get_db()
        conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        conn.commit()
        conn.close()
        self._send_json({"ok": True})

    def _handle_reorder(self):
        data = self._read_body()
        order = data.get('order', [])
        conn = get_db()
        for i, task_id in enumerate(order):
            conn.execute("UPDATE tasks SET sort_order=? WHERE id=?", (i, task_id))
        conn.commit()
        conn.close()
        self._send_json({"ok": True})

    def _handle_list_sessions(self):
        conn = get_db()
        rows = conn.execute("SELECT * FROM sessions WHERE is_active=1 ORDER BY started_at DESC").fetchall()
        conn.close()
        self._send_json([dict_from_row(r) for r in rows])

    def _handle_recent_dirs(self):
        conn = get_db()
        rows = conn.execute(
            "SELECT DISTINCT working_directory FROM sessions "
            "WHERE working_directory != '' ORDER BY started_at DESC LIMIT 20"
        ).fetchall()
        conn.close()
        dirs = [r['working_directory'] for r in rows]
        home_dir = os.path.expanduser('~')
        server_dir = os.getcwd()
        for d in [server_dir, home_dir]:
            if d and d not in dirs:
                dirs.append(d)
        self._send_json(dirs)


async def run_ws_server():
    try:
        import websockets
    except ImportError:
        print("[WARN] websockets not installed, terminal feature disabled")
        while True:
            await asyncio.sleep(3600)
        return

    HAS_PTY = False
    if IS_WINDOWS:
        try:
            import winpty
            HAS_PTY = True
            print("[PTY] Using pywinpty (Windows)")
        except ImportError:
            print("[WARN] pywinpty not installed, terminal feature disabled")
    else:
        HAS_PTY = True
        print("[PTY] Using native pty (Unix)")

    # Startup cleanup: mark all sessions as inactive
    conn = get_db()
    conn.execute("UPDATE sessions SET is_active=0")
    conn.commit()
    conn.close()
    print("[Cleanup] Marked all stale sessions as inactive")

    # {session_id: {pty, subscribers, buffer, reader_task}}
    pty_processes = {}

    async def pty_reader(session_id, entry):
        """Background task: reads PTY output, buffers it, broadcasts to all subscribers."""
        pty_process = entry["pty"]
        loop = asyncio.get_event_loop()
        try:
            while pty_process.isalive():
                try:
                    data = await loop.run_in_executor(None, lambda: pty_process.read(4096))
                    if not data:
                        continue
                    if isinstance(data, str):
                        data_bytes = data.encode("utf-8", errors="replace")
                    else:
                        data_bytes = data
                    # Rolling buffer
                    entry["buffer"].extend(data_bytes)
                    if len(entry["buffer"]) > BUFFER_MAX:
                        entry["buffer"] = entry["buffer"][-BUFFER_MAX:]
                    # Broadcast to all subscribers
                    dead = set()
                    for ws in list(entry["subscribers"]):
                        try:
                            await ws.send(data)
                        except Exception:
                            dead.add(ws)
                    entry["subscribers"] -= dead
                except EOFError:
                    break
                except Exception:
                    break
        except asyncio.CancelledError:
            pass
        finally:
            print(f"[PTY] Session {session_id} PTY exited, cleaning up")
            pty_processes.pop(session_id, None)
            try:
                db = get_db()
                db.execute("UPDATE sessions SET is_active=0 WHERE id=?", (session_id,))
                db.commit()
                db.close()
            except Exception:
                pass

    def spawn_pty(session_id, cmd, cwd, rows, cols):
        """Spawn a new PTY, register it, and start the background reader."""
        if IS_WINDOWS:
            pty_process = winpty.PtyProcess.spawn(cmd, cwd=cwd, dimensions=(rows, cols))
        else:
            pty_process = UnixPtyProcess.spawn(cmd, cwd=cwd, dimensions=(rows, cols))
        entry = {
            "pty": pty_process,
            "subscribers": set(),
            "buffer": bytearray(),
            "reader_task": None,
        }
        pty_processes[session_id] = entry
        entry["reader_task"] = asyncio.create_task(pty_reader(session_id, entry))
        return entry
    async def terminal_handler(websocket):
        req_path = websocket.request.path if hasattr(websocket, "request") else websocket.path
        parts = req_path.split("?")[0].split("/")
        session_id = parts[-1] if len(parts) >= 3 else "new"

        query_str = req_path.split("?")[1] if "?" in req_path else ""
        qparams = dict(p.split("=", 1) for p in query_str.split("&") if "=" in p)
        task_id = qparams.get("task_id", "")
        cols = int(qparams.get("cols", "120"))
        rows = int(qparams.get("rows", "30"))
        cwd = unquote(qparams.get("cwd", "")) if qparams.get("cwd") else ""

        # Resolve task title
        task_title = ""
        if task_id:
            db = get_db()
            row = db.execute("SELECT title FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row:
                task_title = row["title"]
            db.close()

        if not HAS_PTY:
            await websocket.send("\r\nPTY not available. Install pywinpty (Windows) for terminal support.\r\n")
            return

        # === Three paths: new / reconnect live / resume dead ===

        if session_id == "new":
            # --- Path 1: New session ---
            session_id = str(uuid.uuid4())
            cmd = f"claude --session-id {session_id}"
            if cwd and not os.path.isdir(cwd):
                cwd = ""
            try:
                entry = spawn_pty(session_id, cmd, cwd=cwd or None, rows=rows, cols=cols)
            except Exception as e:
                await websocket.send(f"\r\nError starting terminal: {e}\r\n")
                return
            # DB: register session + update task
            db = get_db()
            db.execute(
                "INSERT OR REPLACE INTO sessions (id, pid, working_directory, is_active) VALUES (?, ?, ?, 1)",
                (session_id, getattr(entry["pty"], "pid", 0), cwd or os.getcwd())
            )
            if task_id:
                db.execute(
                    "UPDATE tasks SET status='in_progress', session_id=?, updated_at=datetime('now') WHERE id=?",
                    (session_id, task_id)
                )
            db.commit()
            db.close()
            entry["subscribers"].add(websocket)

        elif session_id in pty_processes and pty_processes[session_id]["pty"].isalive():
            # --- Path 2: Reconnect to live PTY ---
            entry = pty_processes[session_id]
            entry["subscribers"].add(websocket)
            # Replay buffer
            if entry["buffer"]:
                try:
                    await websocket.send(bytes(entry["buffer"]))
                except Exception:
                    pass

        else:
            # --- Path 3: Resume dead session ---
            cmd = f"claude --resume {session_id}"
            if cwd and not os.path.isdir(cwd):
                cwd = ""
            if not cwd:
                db = get_db()
                row = db.execute("SELECT working_directory FROM sessions WHERE id=?", (session_id,)).fetchone()
                if row and row["working_directory"] and os.path.isdir(row["working_directory"]):
                    cwd = row["working_directory"]
                db.close()
            try:
                entry = spawn_pty(session_id, cmd, cwd=cwd or None, rows=rows, cols=cols)
            except Exception as e:
                await websocket.send(f"\r\nError resuming session: {e}\r\n")
                return
            db = get_db()
            db.execute(
                "INSERT OR REPLACE INTO sessions (id, pid, working_directory, is_active) VALUES (?, ?, ?, 1)",
                (session_id, getattr(entry["pty"], "pid", 0), cwd or os.getcwd())
            )
            db.commit()
            db.close()
            entry["subscribers"].add(websocket)
        # Send session info to client
        await websocket.send(json.dumps({
            "type": "session_info",
            "session_id": session_id,
            "task_title": task_title,
        }))

        # Input forwarding loop
        try:
            async for message in websocket:
                if session_id not in pty_processes:
                    break
                pty_proc = pty_processes[session_id]["pty"]
                if not pty_proc.isalive():
                    break
                if isinstance(message, str):
                    try:
                        msg = json.loads(message)
                        if msg.get("type") == "resize":
                            pty_proc.setwinsize(msg["rows"], msg["cols"])
                            continue
                    except (json.JSONDecodeError, ValueError):
                        pass
                    pty_proc.write(message)
                else:
                    pty_proc.write(message.decode("utf-8", errors="replace"))
        except Exception:
            pass
        finally:
            # WebSocket closed: remove subscriber, do NOT kill PTY
            if session_id in pty_processes:
                pty_processes[session_id]["subscribers"].discard(websocket)

    print(f"[WebSocket] Terminal server starting on ws://127.0.0.1:{WS_PORT}")
    async with websockets.serve(terminal_handler, "127.0.0.1", WS_PORT):
        await asyncio.Future()

def run_http_server():
    server = HTTPServer(("127.0.0.1", HTTP_PORT), TaskHandler)
    print(f"[HTTP] Server running at http://127.0.0.1:{HTTP_PORT}")
    server.serve_forever()


def main():
    init_db()
    print(f"[DB] SQLite initialized at {DB_PATH}")
    http_thread = threading.Thread(target=run_http_server, daemon=True)
    http_thread.start()
    try:
        asyncio.run(run_ws_server())
    except KeyboardInterrupt:
        print("\n[Shutdown] Server stopped.")


if __name__ == "__main__":
    main()
