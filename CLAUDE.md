## Shell Environment

This project supports both Windows and macOS/Linux. When executing commands:
- Prefer dedicated tools over Bash tool whenever possible:
  - Use Glob tool instead of find/ls
  - Use Grep tool instead of grep/rg
  - Use Read tool instead of cat/head/tail
  - Use Edit tool instead of sed/awk
  - Use Write tool instead of echo/cat heredoc
- On Windows: use PowerShell-compatible syntax (pwsh -Command), use `python` (not `python3`)
- On macOS/Linux: use standard shell syntax, use `python3`
