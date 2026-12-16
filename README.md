# Intrebid 实验室服务器集群监控

这是一个只读的 Slurm GPU 集群监控面板，用于查看 `gpu0` 到 `gpu4` 的节点状态、CPU/内存/GPU 占用，以及当前运行或排队的 Slurm 任务。

项目没有外部 Python 依赖，后端使用 Python 标准库提供 HTTP 服务，前端是原生 HTML/CSS/JavaScript。服务现在设计为运行在本机电脑上，通过 SSH 到实验室服务器采集数据。

## 功能

- 节点总览：显示每台 GPU 节点的 Slurm 状态、CPU 分配、内存分配、GPU 使用情况和当前 GPU 用户占用。
- Slurm 任务：显示任务 ID、任务名、用户、状态、GPU 数量、节点或排队原因、运行时间和 QOS。
- 总览页面每 1 分钟自动更新一次；Slurm 任务列表每 10 秒自动更新一次。刷新按钮会立即更新当前页面。
- 深色总览按每人每节点的 GPU 数量着色，1 卡绿色、2 卡蓝色、3 卡紫色、4 卡红色。ChenLiu 保留橘黄描边。
- 右上角的姓名表会合并 Slurm 和登录节点的实验室账号，优先显示待补全的用户。中文名按账号 ID 存在私有仓库的 `chinese_names.json` 中。

这个面板不提供提交、取消、修改 Slurm 任务的接口或按钮。

## 文件说明

```text
.
├── server.py            # 后端服务：采集 Slurm/节点信息并提供页面与 JSON 接口
├── config.json          # 节点、端口、SSH 等配置
├── run_background.sh    # 后台启动脚本
├── static/
│   ├── index.html       # 页面结构
│   ├── styles.css       # 页面样式和响应式布局
│   ├── names.js         # 姓名表和新用户提醒
│   └── app.js           # 前端数据请求和监控渲染
└── README.md            # 使用说明
```

`dashboard.log` 和 `dashboard.pid` 是后台运行时生成的文件，不属于源码；它们已在 `.gitignore` 中忽略。
`user_names.json` 是自动维护的用户 ID 与用户名缓存；新用户首次出现时才会查询并写入该文件。

## 多端共享姓名表

在其他设备首次拉取前，若已有本地 `chinese_names.json`，请先将其备份到仓库外，拉取后按账号核对并补回本地独有的记录。
平时编辑前先运行 `git pull --ff-only`，再打开姓名表。页面保存只更新本地文件，修改后运行以下命令发布姓名表：

```bash
git commit -m "Update Chinese names" -- chinese_names.json
git push origin main
```

其他设备拉取后重新打开姓名表即可生效。仓库含账号和真实姓名，请保持私有。

## 运行条件

运行服务的账号需要能在服务器上执行以下命令：

- 本机可以免密 SSH 到登录节点 `um202474315@222.20.98.89` 或 `um202474315@222.20.98.110`
- 登录节点上可以执行 `sinfo`、`scontrol show nodes`、`squeue`、`getent passwd`
- 各节点上的 `nvidia-smi`、`free`、`ps`
- 本机可以通过登录节点跳转到 `ubuntu@gpu2`、`ubuntu@gpu3`、`ubuntu@gpu4`，用于采集每卡 `nvidia-smi` 指标

如果 SSH 不可用，也可以使用 `--no-ssh` 只监控当前机器。

## 配置

编辑 `config.json`：

```json
{
  "nodes": ["gpu0", "gpu1", "gpu2", "gpu3", "gpu4"],
  "bind_host": "127.0.0.1",
  "port": 8787,
  "gpu_models": {
    "gpu0": "4090",
    "gpu1": "4090",
    "gpu2": "L40",
    "gpu3": "L40",
    "gpu4": "H200"
  },
  "max_workers": 5,
  "command_timeout_seconds": 15,
  "slurm_timeout_seconds": 6,
  "ssh": {
    "enabled": true,
    "user": "um202474315",
    "slurm_host": "222.20.98.89",
    "secret_file": "secrets.json",
    "node_access": {
      "gpu0": { "host": "222.20.98.89" },
      "gpu1": { "host": "222.20.98.110" },
      "gpu2": { "host": "gpu2", "jump_host": "222.20.98.89", "mode": "proxyjump", "user": "ubuntu", "password_ref": "gpu_nodes_ubuntu" },
      "gpu3": { "host": "gpu3", "jump_host": "222.20.98.89", "mode": "proxyjump", "user": "ubuntu", "password_ref": "gpu_nodes_ubuntu" },
      "gpu4": { "host": "gpu4", "jump_host": "222.20.98.89", "mode": "proxyjump", "user": "ubuntu", "password_ref": "gpu_nodes_ubuntu" }
    },
    "connect_timeout_seconds": 3,
    "options": [
      "BatchMode=yes",
      "StrictHostKeyChecking=no"
    ]
  }
}
```

常用字段：

- `nodes`：需要展示的 GPU 节点列表。
- `bind_host` / `port`：服务监听地址和端口。默认只绑定 `127.0.0.1`。
- `gpu_models`：当节点无法返回 GPU 型号时，用这里的配置兜底展示。
- `max_workers`：并发采集节点数量。
- `command_timeout_seconds`：节点采集命令超时时间。
- `slurm_timeout_seconds`：Slurm 命令超时时间。
- `ssh.enabled`：是否通过 SSH 采集远程指标。
- `ssh.user`：SSH 用户名。
- `ssh.slurm_host`：执行 Slurm 命令的登录节点。
- `ssh.secret_file`：保存密码型登录 secret 的本地 JSON 文件，默认 `secrets.json`，已在 `.gitignore` 中忽略。
- `ssh.node_access`：每个展示节点的采集路径。`gpu0` 和 `gpu1` 直连登录节点 IP；`gpu2` 到 `gpu4` 通过 `222.20.98.89` 作为跳板，以 `ubuntu` 用户登录并执行 `nvidia-smi`、`free` 和 `ps` 采集实时指标。

`secrets.json` 示例：

```json
{
  "gpu_nodes_ubuntu": {
    "user": "ubuntu",
    "password": "替换为实际密码"
  }
}
```

建议将 `secrets.json` 权限设为 `600`。

## 前台启动

```bash
cd /Users/luanyun/lab-server-dashboard
python3 server.py --host 127.0.0.1 --port 8787
```

启动后打开：

```text
http://127.0.0.1:8787
```

保持 `--host 127.0.0.1` 可以避免把面板暴露到局域网或公网。

## 后台启动

```bash
cd /Users/luanyun/lab-server-dashboard
./run_background.sh
```

后台脚本会生成：

- `dashboard.pid`：后台进程 PID
- `dashboard.log`：服务日志

停止后台服务：

```bash
./run_background.sh stop
```

查看日志：

```bash
tail -f dashboard.log
```

## 从本机电脑访问

服务直接运行在本机电脑上，启动后在本机浏览器打开：

```text
http://localhost:8787
```

## 只监控当前机器

当节点间 SSH 不可用时：

```bash
python3 server.py --host 127.0.0.1 --port 8787 --no-ssh
```

这种模式会忽略 `config.json` 里的 `nodes`，只采集当前主机。

## HTTP 接口

- `GET /`：监控页面。
- `GET /api/snapshot`：完整监控快照，供总览页面每分钟刷新。
- `GET /api/jobs`：Slurm 任务列表，供任务页面每 10 秒刷新。
- `GET /healthz`：健康检查，返回 `{"ok": true}`。

## 常见问题

如果页面顶部显示错误提示，通常是后端采集命令失败。可以先看 `dashboard.log`，再手动检查：

```bash
sinfo
squeue
scontrol show nodes
ssh um202474315@222.20.98.89 nvidia-smi
```

如果浏览器看到旧样式，刷新页面或清理缓存；静态资源路径里带有版本参数，例如 `/static/styles.css?v=7`。
