"""
Claude Code 多任务管理工具 - MCP Server
提供任务管理工具供 Claude Code 调用
"""

import atexit
import json
import os
import sqlite3
import sys

DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tasks.db")


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def dict_from_row(row):
    return dict(row) if row else None


def get_session_id():
    """Get current Claude Code session ID."""
    sid = os.environ.get('CLAUDE_SESSION_ID', '')
    if sid:
        return sid
    # Fallback: try to read from parent process info
    ppid = os.getppid()
    session_dir = os.path.expanduser('~/.claude/sessions')
    session_file = os.path.join(session_dir, f'{ppid}.json')
    if os.path.exists(session_file):
        try:
            with open(session_file, 'r') as f:
                data = json.load(f)
                return data.get('session_id', f'pid-{ppid}')
        except Exception:
            pass
    return f'pid-{ppid}'


def register_session():
    """Register current session in the database."""
    sid = get_session_id()
    pid = os.getpid()
    cwd = os.getcwd()
    try:
        conn = get_db()
        conn.execute(
            "INSERT OR REPLACE INTO sessions (id, pid, working_directory, started_at, is_active) "
            "VALUES (?, ?, ?, datetime('now'), 1)",
            (sid, pid, cwd)
        )
        conn.commit()
        conn.close()
    except Exception:
        pass


def unregister_session():
    """Mark session as inactive on exit."""
    sid = get_session_id()
    try:
        conn = get_db()
        conn.execute("UPDATE sessions SET is_active=0 WHERE id=?", (sid,))
        conn.commit()
        conn.close()
    except Exception:
        pass


# --- MCP Tool implementations ---

def list_tasks():
    """List all pending and in-progress tasks."""
    conn = get_db()
    rows = conn.execute(
        "SELECT * FROM tasks WHERE status IN ('todo', 'in_progress') ORDER BY sort_order, created_at"
    ).fetchall()
    conn.close()
    result = []
    for r in rows:
        d = dict_from_row(r)
        result.append(d)
    if not result:
        return "No pending tasks."
    lines = []
    for t in result:
        imp = {'high': '[!]', 'medium': '[-]', 'low': '[.]'}.get(t['importance'], '[ ]')
        status = {'todo': '待办', 'in_progress': '进行中'}.get(t['status'], t['status'])
        session = f" [会话: {t['session_id'][:8]}]" if t['session_id'] else ""
        lines.append(f"{imp} [{t['id']}] {t['title']} ({status}){session}")
    return "\n".join(lines)


def claim_task(task_id):
    """Claim a task and bind it to the current session."""
    sid = get_session_id()
    conn = get_db()
    task = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not task:
        conn.close()
        return f"Task {task_id} not found."
    conn.execute(
        "UPDATE tasks SET status='in_progress', session_id=?, updated_at=datetime('now') WHERE id=?",
        (sid, task_id)
    )
    conn.commit()
    task = dict_from_row(conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())
    conn.close()
    return f"Claimed task: {task['title']}\nDescription: {task['description']}\nImportance: {task['importance']}"


def complete_task(task_id, summary=""):
    """Complete a task with an optional summary."""
    conn = get_db()
    task = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not task:
        conn.close()
        return f"Task {task_id} not found."
    conn.execute(
        "UPDATE tasks SET status='done', summary=?, completed_at=datetime('now'), updated_at=datetime('now') WHERE id=?",
        (summary, task_id)
    )
    conn.commit()
    conn.close()
    return f"Task completed: {dict_from_row(task)['title']}"


def create_task(title, description="", importance="medium"):
    """Create a new task."""
    import uuid
    task_id = uuid.uuid4().hex[:12]
    conn = get_db()
    max_order = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM tasks").fetchone()[0]
    conn.execute(
        "INSERT INTO tasks (id, title, description, importance, sort_order) VALUES (?, ?, ?, ?, ?)",
        (task_id, title, description, importance, max_order + 1)
    )
    conn.commit()
    conn.close()
    return f"Task created: [{task_id}] {title}"


def update_task(task_id, **kwargs):
    """Update task fields."""
    conn = get_db()
    fields = []
    values = []
    for key in ('title', 'description', 'importance', 'status'):
        if key in kwargs and kwargs[key] is not None:
            fields.append(f"{key}=?")
            values.append(kwargs[key])
    if not fields:
        conn.close()
        return "No fields to update."
    fields.append("updated_at=datetime('now')")
    values.append(task_id)
    conn.execute(f"UPDATE tasks SET {', '.join(fields)} WHERE id=?", values)
    conn.commit()
    task = dict_from_row(conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())
    conn.close()
    return f"Task updated: {task['title']} (status: {task['status']})"


# --- MCP Server Protocol ---

def main():
    """Run as MCP stdio server."""
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError:
        print("Error: mcp package not installed. Run: pip install mcp", file=sys.stderr)
        sys.exit(1)

    mcp = FastMCP("task-manager", instructions="Claude Code 多任务管理工具 - 管理任务优先级和状态")

    @mcp.tool()
    def tool_list_tasks() -> str:
        """查看所有待办和进行中的任务。返回任务列表，包含ID、标题、状态和重要性。"""
        return list_tasks()

    @mcp.tool()
    def tool_claim_task(task_id: str) -> str:
        """认领一个任务，将其状态改为进行中并绑定当前会话。
        
        Args:
            task_id: 要认领的任务ID
        """
        return claim_task(task_id)

    @mcp.tool()
    def tool_complete_task(task_id: str, summary: str = "") -> str:
        """完成一个任务，并附带可选的完成总结。
        
        Args:
            task_id: 要完成的任务ID
            summary: 任务完成总结（AI生成的摘要）
        """
        return complete_task(task_id, summary)

    @mcp.tool()
    def tool_create_task(title: str, description: str = "", importance: str = "medium") -> str:
        """创建一个新任务。
        
        Args:
            title: 任务标题
            description: 任务详细描述
            importance: 重要性级别 (high/medium/low)
        """
        return create_task(title, description, importance)

    @mcp.tool()
    def tool_update_task(task_id: str, title: str = None, description: str = None,
                         importance: str = None, status: str = None) -> str:
        """更新任务的字段。
        
        Args:
            task_id: 要更新的任务ID
            title: 新标题（可选）
            description: 新描述（可选）
            importance: 新重要性 high/medium/low（可选）
            status: 新状态 todo/in_progress/done（可选）
        """
        kwargs = {}
        if title is not None:
            kwargs['title'] = title
        if description is not None:
            kwargs['description'] = description
        if importance is not None:
            kwargs['importance'] = importance
        if status is not None:
            kwargs['status'] = status
        return update_task(task_id, **kwargs)

    # Register session on startup
    register_session()
    atexit.register(unregister_session)

    # Run MCP server
    mcp.run()


if __name__ == "__main__":
    main()
