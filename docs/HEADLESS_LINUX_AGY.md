# 无头 Linux + Windows 11 Edge + `agy` 生产运维指南

本文档面向「Windows 11 Edge 宿主机 + SSH/tmux 登录无头 Linux 服务器 + `agy` CLI」部署形态，涵盖**账号切换、自动/手动续期、跨服务器部署与全机免初始化 `agy` 接入**的标准作业流程。

---

## 1. 切换 Google 账户

### 方式 A：彻底切换到新账号（推荐）

1. 在 Windows 11 打开 **Edge 无痕窗口（InPrivate）**，登录目标 Google 账号并打开 `https://gemini.google.com/agent`。
2. 按 `F12` 打开 DevTools → 切到 **Network** 面板 → 刷新页面 → 右键任意发往 `gemini.google.com` 的请求 → **Copy → Copy as cURL**（bash 或 cmd 格式均可）。
3. **直接关闭无痕窗口**（严禁在网页里点「退出登录」，否则会立即吊销服务端会话）。
4. 在 Linux 终端执行以下命令，粘贴 cURL 后按 `Ctrl-D`：

```bash
rm -f ~/.config/agx/session_state.json
agx login --from-stdin && agx use -m carbon -e max && agx status
```

或在 Windows 11 PowerShell 直接一键推送（敏感凭证走 SSH stdin，绝不出现在远端进程命令行）：

```powershell
.\scripts\win11_sync_cookie.ps1 -HostAlias <your-ssh-host>
```

> 说明：切换账号后**无需重启 `agy` 或 `agx-keepalive.timer`**。`agx mcp-serve` 与后台保活任务每次均实时读取 `~/.config/agx/cookie.txt`（`0600`）与 `session_state.json`（`0600`）。

### 方式 B：同一浏览器多账号槽位切换（`/u/0`、`/u/1`）

若同一浏览器已登录多个 Google 账号：
- 复制目标槽位（如 `https://gemini.google.com/u/1/agent`）的 `Copy as cURL` 执行 `agx login --from-stdin`（会自动识别 `authuser`）；
- 若 Cookie 已包含多账号态，可直接切换槽位并重同步：

```bash
agx sync --authuser 1 && agx status
```

### 方式 C：多账号并行隔离（`AGX_HOME`）

如需在同一台机器上同时维护多套独立账号凭证，通过 `AGX_HOME` 隔离配置目录：

```bash
AGX_HOME="$HOME/.config/agx-acct2" agx login --from-stdin
AGX_HOME="$HOME/.config/agx-acct2" agx status
```

---

## 2. Cookie 保活与续期

### 自动双层保活机制（日常无需人工干预）

1. **被动响应回写层**：所有请求（`chat` / `sync` / `mcp-serve` / WebChannel）均通过 `curl dump-header` 捕获服务端下发的 `Set-Cookie`，在排他文件锁保护下按白名单原子写回 `~/.config/agx/cookie.txt`（`0600`），实时跟进滚动的 `__Secure-1PSIDCC`、`__Secure-3PSIDCC`、`SIDCC`、`NID`。
2. **主动续期层（1061 自愈 + 定时保活）**：
   - 运行时遇到 `1061` 会话轮换过期时，自动调用 `accounts.google.com/RotateCookies` 刷新 `__Secure-1PSIDTS` 并重同步 XSRF/SNlM0e 后自动重试；
   - `systemd --user` 定时器 `agx-keepalive.timer` 每 18 分钟（+0~120s 随机抖动）静默执行 `agx keepalive --once`，跨周末空闲也可持续维持会话活性。

### 手动立即续期与健康检查

```bash
# 手动触发一次 RotateCookies 续期并查看脱敏日志
agx keepalive --once && tail -n 5 ~/.config/agx/keepalive.log

# 联网校验当前登录态、账号邮箱与可用模型列表
agx status --verify

# 检查 systemd 保活定时器运行状态
systemctl --user status agx-keepalive.timer --no-pager
systemctl --user list-timers agx-keepalive.timer --no-pager
```

### 硬失效恢复（何时需要人工重新导入）

当出现以下情况之一时，`RotateCookies` 无法继续续期（`keepalive.log` 记录 `FAIL` 或 `agx status --verify` 报错被重定向至 Google 登录/校验页）：
- 主会话 `__Secure-1PSID` 超过服务端最长有效期或被风控撤销；
- Google 账号修改了密码或触发异地/代理二次验证；
- 在原浏览器窗口中点击了「退出登录」。

**恢复方法**：按第 1 节「方式 A」在 Windows 11 Edge 无痕窗口重新复制一次 `Copy as cURL` 并执行 `agx login --from-stdin` 即可恢复，无需重新配置代理、定时器或 `agy`。

---

## 3. 在其他无头 Linux 服务器上配置

> 环境前置要求：Python 3.10+（零第三方依赖）、系统 `curl`、`git`。

### 推荐：一键幂等初始化脚本（可重复安全执行）

仓库内置了幂等部署脚本 [`scripts/setup_headless_linux.sh`](../scripts/setup_headless_linux.sh)，一次执行即可完成：**单测 → 单文件构建与安装 → 代理持久化 → 默认锁定 `4 Carbon (max)` → 创建并启用 `systemd --user` 保活定时器（无 systemd 自动回退幂等 `crontab`）→ 全机免初始化 `agy` 接入（MCP + 全局 `carbon-web` 子代理 + 全局 `carbon-offload` 技能，零 `~/.agents/rules/` 污染）**。

```bash
git clone <你的 agx 仓库地址> ~/workspace/agx
cd ~/workspace/agx

# 自动沿用当前 Shell 的 HTTPS_PROXY/ALL_PROXY；如需显式指定代理可加 --proxy http://127.0.0.1:17890
./scripts/setup_headless_linux.sh
```

常用可选参数（均为幂等，已部署过的服务器可直接重跑补齐缺失的 systemd 定时器或 `agy` 配置）：
- `--proxy <URL|auto|none>`：显式固化出站代理，或传 `none` 跳过代理配置
- `--skip-tests`：跳过本地离线单测（加快重复执行）
- `--no-build`：已有 `bin/agx` 时跳过重建
- `--no-keepalive` / `--no-agy`：按需跳过定时器或 `agy` 集成

脚本执行完毕后，若该服务器尚未导入 Cookie，运行提示的 1 行激活命令即可（Win11 Edge 无痕窗口复制 `Copy as cURL` 后粘贴按 `Ctrl-D`）：

```bash
agx login --from-stdin && agx use -m carbon -e max && agx status
```

---

### 手动分步参考（若需逐项排查或自定义）

#### Step 1：拉取源码、验证测试并安装单文件程序

```bash
git clone <你的 agx 仓库地址> ~/workspace/agx
cd ~/workspace/agx
python3 -m unittest discover -s tests -v
./build.sh && ./install.sh
```

验证安装结果（确保 `~/.local/bin` 在 `PATH` 中）：

```bash
agx --help
```

### Step 2：固化出站代理（如需代理访问 Google）

`agy` 拉起 `agx mcp-serve` 子进程时可能处于干净环境（不含 Shell 代理变量），因此务必将代理持久化写入 `~/.config/agx/config.json`（`0600`）：

```bash
# 按目标服务器的实际代理地址填写；直连海外网络可跳过此步
agx config --proxy "http://127.0.0.1:17890"
agx config --show
```

### Step 3：导入 Cookie 与 Win11 Edge User-Agent 并锁定默认模型

在 Windows 11 Edge 无痕窗口登录 `https://gemini.google.com/agent` 复制 `Copy as cURL`，在目标服务器执行（粘贴后按 `Ctrl-D`）：

```bash
agx login --from-stdin && agx use -m carbon -e max && agx status
```

`agx login` 会自动提取真实 Windows 11 Edge `User-Agent` 持久化至 `session_state.json`，并自动记录环境代理（若尚未配置）。

### Step 4：启用后台保活定时器

#### 方案 4A：`systemd --user`（推荐，Ubuntu / Debian / RHEL 常规服务器）

```bash
mkdir -p ~/.config/systemd/user

cat > ~/.config/systemd/user/agx-keepalive.service <<EOF
[Unit]
Description=agx headless Google RotateCookies keepalive (oneshot)
After=network-online.target

[Service]
Type=oneshot
ExecStart=$HOME/.local/bin/agx keepalive --once
Nice=10
IOSchedulingClass=idle
EOF

cat > ~/.config/systemd/user/agx-keepalive.timer <<EOF
[Unit]
Description=Periodic agx RotateCookies keepalive timer

[Timer]
OnBootSec=5m
OnUnitActiveSec=18m
RandomizedDelaySec=120
Persistent=true
Unit=agx-keepalive.service

[Install]
WantedBy=timers.target
EOF

systemctl --user daemon-reload
systemctl --user enable --now agx-keepalive.timer
systemctl --user start agx-keepalive.service
tail -n 3 ~/.config/agx/keepalive.log
```

> 建议同时检查是否开启了用户态 linger（避免退出所有 SSH 会话后用户级 `systemd` 停止）：
> ```bash
> loginctl show-user "$USER" -p Linger
> # 若为 Linger=no 且具备权限，可执行：
> # loginctl enable-linger "$USER"
> ```

#### 方案 4B：无 `systemd --user`（容器 / 精简镜像）改用 `crontab`

```bash
(crontab -l 2>/dev/null | grep -v 'agx keepalive --once'; echo "*/18 * * * * $HOME/.local/bin/agx keepalive --once >/dev/null 2>&1") | crontab -
```

### Step 5：全机免初始化接入 `agy`（MCP + 全局子代理 + 按需 Skill）

严格遵循**零 `$HOME` `always_on` 规则污染**原则（严禁向 `~/.agents/rules/` 写入 `always_on` 规则）：

```bash
# 1. 注册全局 agx MCP Server（安全合并 ~/.gemini/config/mcp_config.json）
agy mcp add agx "$HOME/.local/bin/agx" mcp-serve
agy mcp list

# 2. 全局安装只读子代理 carbon-web（全机任意项目免初始化共享）
mkdir -p ~/.gemini/config/agents
cp ~/workspace/agx/.agents/agents/carbon-web.md ~/.gemini/config/agents/carbon-web.md

# 3. 全局安装按需加载技能 carbon-offload（覆盖 $HOME 内外所有路径）
mkdir -p ~/.gemini/config/skills/carbon-offload
cat > ~/.gemini/config/skills/carbon-offload/SKILL.md <<'EOF'
---
name: carbon-offload
description: On-demand workflow for delegating deep reasoning, architecture review, and complex debugging to Gemini 4 Carbon via the `carbon-web` subagent and `agx` MCP server.
---

# Carbon Offload Delegation Guide

1. Delegate deep reasoning / code audits to the `carbon-web` subagent (`invoke_subagent`).
2. Locate relevant files and line ranges locally first, then pass `context_files=["path/to/file.py:start-end"]` and `workspace_root` to `agx_task_start` / `agx_task_reply`. Never paste hundreds of lines into `prompt` and never rely on `@file` syntax inside `prompt`.
3. Use `wait_seconds=25` with `agx_task_start` and poll `agx_task_status(task_id=..., wait_seconds=25)` until terminal state.
4. If `status == "needs_approval"` (154 action card), NEVER pass `user_confirmed=true` autonomously; report the verbatim warning and options to the user first.
5. If `agx_auth_status` returns `logged_in: false`, ask the user to refresh credentials via `agx login --from-stdin`.
EOF
```

> 若仅需在单个项目启用子代理而非全机共享，可在目标仓库根目录执行 `agx init-agy` 生成 `.agents/agents/carbon-web.md`。

### Step 6：端到端验收

```bash
agx keepalive --once && tail -n 2 ~/.config/agx/keepalive.log
agx chat "回复 OK"
agy mcp list
```

---

## 4. 多服务器部署安全与稳定建议

1. **避免多台服务器直接复制同一份 `cookie.txt`**：多出口 IP 并发轮换同一份 `__Secure-1PSIDTS` 容易互相覆盖或触发 Google 风控。
   - **推荐方案 1**：每台服务器在 Windows 11 Edge 开一次独立的无痕窗口登录并导入各自独立的 `cookie.txt`。
   - **推荐方案 2**：只在 1 台主力服务器上登录并保活 `agx`，通过 `agx mcp-http start --daemon` + Tailscale Funnel 对其他机器暴露加固型远程 Streamable HTTP MCP。
2. **SSH + tmux 剪贴板穿透**：在 `tmux` 中使用 `agx` TUI 的 `/copy` 时，会自动发送 `OSC 52` DCS 透传序列写回宿主机剪贴板；确保 `~/.tmux.conf` 开启：
   ```tmux
   set -g set-clipboard on
   set -g allow-passthrough on
   ```
3. **文件权限基线**：`~/.config/agx` 目录保持 `0700`，其下 `cookie.txt`、`session_state.json`、`config.json`、`keepalive.log` 与 `mcp_tasks/` 均自动保持 `0600`/`0700`，严禁纳入 Git 仓库。
