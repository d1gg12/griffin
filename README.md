# Claude Code Task Manager

一个基于 Web 的 Claude Code 多任务管理工具，支持任务看板、终端会话管理和 MCP 集成。

![Python](https://img.shields.io/badge/Python-3.10+-blue)
![License](https://img.shields.io/badge/License-MIT-green)
![Platform](https://img.shields.io/badge/Platform-Windows-lightgrey)

## 功能特性

- **任务看板**：创建、编辑、拖拽排序任务，按状态（待办/进行中/已完成）筛选
- **终端会话管理**：基于 xterm.js + WebSocket 的浏览器内终端
  - 持久化 PTY：关闭浏览器标签页后 PTY 继续运行，重连时回放历史输出
  - 会话恢复：服务重启后通过 `claude --resume` 恢复已有会话
  - 多客户端：多个浏览器窗口可同时连接同一终端会话
- **工作目录选择**：启动新会话时可选择工作目录，记忆最近使用的目录
- **MCP 集成**：通过 MCP 协议让 Claude Code 自主管理任务

## 快速开始

### 环境要求

- Windows 10/11
- Python 3.10+
- [Claude Code CLI](https://docs.anthropic.com/en/docs/claude-code)

### 安装

```bash
# 克隆仓库
git clone <your-repo-url>
cd claude-code-task-manager

# 安装依赖
pip install -r requirements.txt
```

### 启动服务

```bash
python task_manager/server.py
```

服务启动后访问 http://127.0.0.1:9753 打开任务管理面板。

### MCP 集成（可选）

在 Claude Code 的 MCP 配置中添加：

```json
{
  "mcpServers": {
    "task-manager": {
      "command": "python",
      "args": ["task_manager/mcp_server.py"]
    }
  }
}
```

这样 Claude Code 就可以通过 MCP 工具自主查看和管理任务。

## 架构概览

```
┌─────────────┐     HTTP :9753      ┌──────────────────┐
│   浏览器     │◄──────────────────►│   TaskHandler     │
│  (任务面板)  │                     │   (REST API)      │
└──────┬──────┘                     └────────┬─────────┘
       │                                      │
       │  WebSocket :9754                     │  SQLite
       │                                      │
┌──────▼──────┐                     ┌────────▼─────────┐
│   xterm.js   │◄──────────────────►│  terminal_handler │
│  (终端 UI)   │                     │  (PTY 管理)       │
└─────────────┘                     └────────┬─────────┘
                                              │
                                     ┌────────▼─────────┐
                                     │  winpty / claude  │
                                     │  (PTY 进程)       │
                                     └──────────────────┘
```

### 端口说明

| 端口 | 协议 | 用途 |
|------|------|------|
| 9753 | HTTP | Web UI + REST API |
| 9754 | WebSocket | 终端数据流 |

### API 端点

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/` | 任务管理主页 |
| GET | `/terminal/{session_id}` | 终端页面 |
| GET | `/api/tasks` | 获取所有任务 |
| POST | `/api/tasks` | 创建任务 |
| PUT | `/api/tasks/{id}` | 更新任务 |
| DELETE | `/api/tasks/{id}` | 删除任务 |
| POST | `/api/tasks/{id}/complete` | 完成任务 |
| POST | `/api/tasks/reorder` | 重新排序 |
| GET | `/api/sessions` | 获取活跃会话 |
| GET | `/api/recent-dirs` | 获取最近使用的工作目录 |

## 项目结构

```
task_manager/
├── server.py          # 主服务：HTTP API + WebSocket 终端
├── mcp_server.py      # MCP 服务器：Claude Code 集成
└── tasks.db           # SQLite 数据库（自动创建）
```

## 许可证

[MIT License](LICENSE)
