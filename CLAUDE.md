## Shell Environment

This project runs on Windows. When executing commands:
- Do NOT use Linux-only commands (e.g., ls, find, grep, sed, awk, cat, head, tail, echo)
- Use Glob tool instead of find/ls
- Use Grep tool instead of grep/rg
- Use Read tool instead of cat/head/tail
- Use Edit tool instead of sed/awk
- Use Write tool instead of echo/cat heredoc
- When shell commands are truly necessary, use PowerShell-compatible syntax (pwsh -Command)
- Prefer dedicated tools over Bash tool whenever possible
- IMPORTANT: Use `python` instead of `python3`. Windows does not have `python3` command, using it will trigger Windows Store popup
