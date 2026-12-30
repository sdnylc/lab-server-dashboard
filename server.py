#!/usr/bin/env python3
"""Read-only Slurm/GPU dashboard with no external Python dependencies."""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import shlex
import socket
import subprocess
import threading
import time
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional
from urllib.parse import urlparse


BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DEFAULT_CONFIG_PATH = BASE_DIR / "config.json"
DEFAULT_SECRETS_PATH = BASE_DIR / "secrets.json"
USER_NAMES_PATH = BASE_DIR / "user_names.json"
CHINESE_NAMES_PATH = BASE_DIR / "chinese_names.json"
CHINESE_NAMES_LOCK = threading.Lock()
EXPECT_SSH_PATH = BASE_DIR / "scripts" / "ssh_password.exp"

DEFAULT_CONFIG: Dict[str, Any] = {
    "nodes": ["gpu0", "gpu1", "gpu2", "gpu3", "gpu4"],
    "bind_host": "127.0.0.1",
    "port": 8787,
    "gpu_models": {
        "gpu0": "4090",
        "gpu1": "4090",
        "gpu2": "L40",
        "gpu3": "L40",
        "gpu4": "H200",
    },
    "max_workers": 5,
    "command_timeout_seconds": 15,
    "slurm_timeout_seconds": 6,
    "ssh": {
        "enabled": True,
        "user": "um202474315",
        "slurm_host": "222.20.98.89",
        "node_access": {
            "gpu0": {"host": "222.20.98.89"},
            "gpu1": {"host": "222.20.98.110"},
            "gpu2": {"host": "gpu2", "jump_host": "222.20.98.89", "mode": "proxyjump", "user": "ubuntu", "password_ref": "gpu_nodes_ubuntu"},
            "gpu3": {"host": "gpu3", "jump_host": "222.20.98.89", "mode": "proxyjump", "user": "ubuntu", "password_ref": "gpu_nodes_ubuntu"},
            "gpu4": {"host": "gpu4", "jump_host": "222.20.98.89", "mode": "proxyjump", "user": "ubuntu", "password_ref": "gpu_nodes_ubuntu"},
        },
        "connect_timeout_seconds": 3,
        "options": ["BatchMode=yes", "StrictHostKeyChecking=no"],
    },
}

USER_NAMES_LOCK = threading.Lock()


def deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(path: Path) -> Dict[str, Any]:
    if not path.exists():
        config = dict(DEFAULT_CONFIG)
    else:
        with path.open("r", encoding="utf-8") as fh:
            config = deep_merge(DEFAULT_CONFIG, json.load(fh))
    secret_path = Path(config.get("ssh", {}).get("secret_file") or DEFAULT_SECRETS_PATH)
    if not secret_path.is_absolute():
        secret_path = BASE_DIR / secret_path
    if secret_path.exists():
        with secret_path.open("r", encoding="utf-8") as fh:
            config.setdefault("ssh", {})["secrets"] = json.load(fh)
    return config


def run_command(command: Any, timeout: int) -> Dict[str, Any]:
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    if isinstance(command, dict):
        args = command.get("args", [])
        env.update(command.get("env", {}))
    else:
        args = command
    try:
        proc = subprocess.run(
            args,
            text=True,
            capture_output=True,
            timeout=timeout,
            env=env,
        )
        return {
            "ok": proc.returncode == 0,
            "stdout": proc.stdout,
            "stderr": proc.stderr.strip(),
            "returncode": proc.returncode,
        }
    except FileNotFoundError as exc:
        return {"ok": False, "stdout": "", "stderr": str(exc), "returncode": 127}
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "stdout": "",
            "stderr": f"command timed out after {timeout}s",
            "returncode": 124,
        }
    except Exception as exc:  # pragma: no cover - defensive around platform failures.
        return {"ok": False, "stdout": "", "stderr": repr(exc), "returncode": 1}


def ssh_target(host: str, config: Dict[str, Any], user: Optional[str] = None) -> str:
    if "@" in host:
        return host
    ssh_user = user if user is not None else config.get("ssh", {}).get("user")
    return f"{ssh_user}@{host}" if ssh_user else host


def ssh_option_args(config: Dict[str, Any], allow_password: bool = False) -> List[str]:
    ssh_config = config.get("ssh", {})
    args: List[str] = []
    for option in ssh_config.get("options", []):
        if allow_password and str(option).lower().startswith("batchmode="):
            continue
        args.extend(["-o", option])
    connect_timeout = ssh_config.get("connect_timeout_seconds", 3)
    args.extend(["-o", f"ConnectTimeout={connect_timeout}"])
    return args


def ssh_password_ref(config: Dict[str, Any], ref: Optional[str]) -> Optional[str]:
    if not ref:
        return None
    secret = config.get("ssh", {}).get("secrets", {}).get(ref)
    if isinstance(secret, dict):
        return secret.get("password")
    if isinstance(secret, str):
        return secret
    return None


def wrap_password_ssh(args: List[str], password: Optional[str]) -> Any:
    if not password:
        return args
    return {
        "args": ["/usr/bin/expect", str(EXPECT_SSH_PATH), "--", *args],
        "env": {"LAB_DASHBOARD_SSH_PASSWORD": password},
    }


def remote_shell_args(
    host: str,
    script: str,
    config: Dict[str, Any],
    user: Optional[str] = None,
    password_ref: Optional[str] = None,
) -> Any:
    password = ssh_password_ref(config, password_ref)
    args = ["ssh", *ssh_option_args(config, bool(password)), ssh_target(host, config, user)]
    args.append("bash -lc " + shlex.quote(script))
    return wrap_password_ssh(args, password)


def nested_remote_shell_args(
    jump_host: str,
    target_host: str,
    script: str,
    config: Dict[str, Any],
    target_user: Optional[str] = None,
    password_ref: Optional[str] = None,
) -> Any:
    password = ssh_password_ref(config, password_ref)
    inner = [
        "ssh",
        *ssh_option_args(config, bool(password)),
        ssh_target(target_host, config, target_user),
        "bash -lc " + shlex.quote(script),
    ]
    return remote_shell_args(jump_host, shlex.join(inner), config, password_ref=password_ref)


def slurm_command_args(args: List[str], config: Dict[str, Any]) -> List[str]:
    ssh_config = config.get("ssh", {})
    if not ssh_config.get("enabled", True):
        return args
    slurm_host = ssh_config.get("slurm_host")
    if not slurm_host:
        return args
    return remote_shell_args(str(slurm_host), shlex.join(args), config)


def clean_number(value: str) -> Optional[float]:
    text = value.strip().replace("%", "")
    if text in {"", "N/A", "[N/A]", "nan"}:
        return None
    try:
        number = float(text)
        return number if math.isfinite(number) else None
    except ValueError:
        return None


def clean_int(value: str) -> Optional[int]:
    number = clean_number(value)
    return None if number is None else int(number)


def percent(used: Optional[float], total: Optional[float]) -> Optional[float]:
    if total in (None, 0) or used is None:
        return None
    return round((used / total) * 100, 1)


def parse_memory_value_mb(value: str) -> Optional[float]:
    text = str(value or "").strip()
    if not text or text in {"N/A", "(null)"}:
        return None
    match = re.match(r"^([0-9.]+)([KkMmGgTt]?)$", text)
    if not match:
        return clean_number(text)
    number = clean_number(match.group(1))
    if number is None:
        return None
    unit = match.group(2).upper()
    if unit == "K":
        return number / 1024
    if unit in {"", "M"}:
        return number
    if unit == "G":
        return number * 1024
    if unit == "T":
        return number * 1024 * 1024
    return number


def compact_gpu_model(name: Optional[str]) -> str:
    text = (name or "").strip()
    if not text:
        return "未知型号"
    upper = text.upper()
    for token in ["H200", "H100", "A100", "A800", "A6000", "A5000", "L40S", "L40", "4090", "3090", "3080"]:
        if token in upper:
            return token
    text = re.sub(r"^NVIDIA\s+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^GEFORCE\s+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^RTX\s+", "", text, flags=re.IGNORECASE)
    return text[:24] if text else "未知型号"


def local_hostnames() -> set:
    fqdn = socket.getfqdn()
    short = socket.gethostname().split(".")[0]
    names = {fqdn, short, "localhost", "127.0.0.1"}
    if "." in fqdn:
        names.add(fqdn.split(".")[0])
    return names | {name.lower() for name in names} | {name.upper() for name in names}


def build_node_script() -> str:
    return f"""
set +e
export LC_ALL=C
echo '===LAB_DASHBOARD:HOSTNAME==='
hostname -s 2>/dev/null || hostname 2>/dev/null || true
echo '===LAB_DASHBOARD:MEMORY==='
free -m 2>&1 || true
echo '===LAB_DASHBOARD:GPU==='
nvidia-smi --query-gpu=index,name,uuid,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,power.limit --format=csv,noheader,nounits 2>&1 || true
echo '===LAB_DASHBOARD:GPU_PROCS==='
gpu_procs=$(nvidia-smi --query-compute-apps=gpu_uuid,pid,process_name,used_memory --format=csv,noheader,nounits 2>&1 || true)
printf '%s\n' "$gpu_procs"
echo '===LAB_DASHBOARD:GPU_PROCESS_META==='
missing_job=0
for pid in $(printf '%s\n' "$gpu_procs" | awk -F, '$2 ~ /^ *[0-9]+ *$/ {{print $2+0}}' | sort -u); do
    uid=$(ps -o uid= -p "$pid" 2>/dev/null | tr -d ' ')
    [ -n "$uid" ] || continue
    passwd_entry=$(getent passwd "$uid" 2>/dev/null || true)
    user=$(printf '%s' "$passwd_entry" | cut -d: -f1)
    display_user=$(printf '%s' "$passwd_entry" | cut -d: -f5 | cut -d, -f1)
    job_id=$(grep -Eo 'job_[0-9]+' "/proc/$pid/cgroup" 2>/dev/null | head -n 1 | cut -d_ -f2)
    [ -n "$job_id" ] || missing_job=1
    printf '%s|%s|%s|%s\n' "$pid" "$user" "$display_user" "$job_id"
done
if [ "$missing_job" = 1 ]; then
    echo '===LAB_DASHBOARD:SLURM_PIDS==='
    timeout 2s scontrol listpids 2>/dev/null || true
fi
echo '===LAB_DASHBOARD:PS==='
ps -eo pid=,user:32=,etime=,comm= 2>&1 || true
"""


def split_sections(output: str) -> Dict[str, str]:
    sections: Dict[str, List[str]] = {}
    current: Optional[str] = None
    marker = re.compile(r"^===LAB_DASHBOARD:([A-Z_]+)===$")
    for line in output.splitlines():
        match = marker.match(line.strip())
        if match:
            current = match.group(1).lower()
            sections[current] = []
            continue
        if current:
            sections[current].append(line)
    return {key: "\n".join(lines).strip() for key, lines in sections.items()}


def parse_memory(output: str) -> Dict[str, Optional[float]]:
    for line in output.splitlines():
        if not line.startswith("Mem:"):
            continue
        parts = line.split()
        if len(parts) < 7:
            continue
        total = clean_number(parts[1])
        used = clean_number(parts[2])
        available = clean_number(parts[6])
        return {
            "total_mb": total,
            "used_mb": used,
            "available_mb": available,
            "percent": percent(used, total),
        }
    return {"total_mb": None, "used_mb": None, "available_mb": None, "percent": None}


def parse_elapsed_seconds(value: str) -> Optional[int]:
    text = value.strip()
    if not text:
        return None
    days = 0
    if "-" in text:
        day_text, text = text.split("-", 1)
        if day_text.isdigit():
            days = int(day_text)
    parts = text.split(":")
    try:
        nums = [int(part) for part in parts]
    except ValueError:
        return None
    if len(nums) == 3:
        hours, minutes, seconds = nums
    elif len(nums) == 2:
        hours, minutes, seconds = 0, nums[0], nums[1]
    elif len(nums) == 1:
        hours, minutes, seconds = 0, 0, nums[0]
    else:
        return None
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def parse_ps(output: str) -> Dict[int, Dict[str, Any]]:
    processes: Dict[int, Dict[str, Any]] = {}
    for line in output.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        command = parts[3] if len(parts) > 3 else ""
        processes[pid] = {
            "pid": pid,
            "user": parts[1],
            "elapsed": parts[2],
            "elapsed_seconds": parse_elapsed_seconds(parts[2]),
            "process_name": os.path.basename(command),
        }
    return processes


def parse_gpu_process_meta(output: str, slurm_pids: str = "") -> Dict[int, Dict[str, str]]:
    metadata: Dict[int, Dict[str, str]] = {}
    for line in output.splitlines():
        parts = line.split("|", 3)
        if len(parts) != 4 or not parts[0].strip().isdigit():
            continue
        pid, user, display_user, job_id = [part.strip() for part in parts]
        metadata[int(pid)] = {
            "user": user,
            "display_user": display_user,
            "job_id": job_id,
        }
    for line in slurm_pids.splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0].isdigit() and fields[1].isdigit():
            entry = metadata.setdefault(int(fields[0]), {})
            if not entry.get("job_id"):
                entry["job_id"] = fields[1]
    return metadata


def csv_rows(output: str) -> Iterable[List[str]]:
    lines = [
        line
        for line in output.splitlines()
        if line.strip()
        and "No running processes" not in line
        and "has failed" not in line
        and "command not found" not in line
        and "NVIDIA-SMI" not in line
    ]
    return csv.reader(lines)


def parse_gpu_processes(
    output: str,
    ps_table: Dict[int, Dict[str, Any]],
    process_meta: Dict[int, Dict[str, str]],
) -> Dict[str, List[Dict[str, Any]]]:
    by_uuid: Dict[str, List[Dict[str, Any]]] = {}
    for row in csv_rows(output):
        if len(row) < 4:
            continue
        gpu_uuid, pid_text, process_name, used_memory = [item.strip() for item in row[:4]]
        if not pid_text.isdigit():
            continue
        pid = int(pid_text)
        ps_entry = ps_table.get(pid, {})
        metadata = process_meta.get(pid, {})
        proc = {
            "pid": pid,
            "user": metadata.get("user") or ps_entry.get("user", "unknown"),
            "display_user": metadata.get("display_user") or metadata.get("user") or ps_entry.get("user", "unknown"),
            "elapsed": ps_entry.get("elapsed"),
            "elapsed_seconds": ps_entry.get("elapsed_seconds"),
            "process_name": os.path.basename(process_name) or ps_entry.get("process_name") or "process",
            "used_memory_mb": clean_int(used_memory),
            "job_id": metadata.get("job_id") or None,
        }
        by_uuid.setdefault(gpu_uuid, []).append(proc)
    return by_uuid


def parse_gpus(output: str, procs_by_uuid: Dict[str, List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    gpus = []
    for row in csv_rows(output):
        if len(row) < 9:
            continue
        index, name, uuid, util, mem_used, mem_total, temp, power_draw, power_limit = [
            item.strip() for item in row[:9]
        ]
        used = clean_int(mem_used)
        total = clean_int(mem_total)
        processes = procs_by_uuid.get(uuid, [])
        gpus.append(
            {
                "index": clean_int(index),
                "name": name,
                "model": compact_gpu_model(name),
                "uuid": uuid,
                "util_percent": clean_int(util),
                "memory_used_mb": used,
                "memory_total_mb": total,
                "memory_percent": percent(used, total),
                "temperature_c": clean_int(temp),
                "power_w": clean_number(power_draw),
                "power_limit_w": clean_number(power_limit),
                "processes": sorted(
                    processes,
                    key=lambda proc: proc.get("elapsed_seconds") or 0,
                    reverse=True,
                ),
            }
        )
    return gpus


def node_command_args(node: str, config: Dict[str, Any]) -> List[str]:
    script = build_node_script()
    ssh_config = config.get("ssh", {})
    if not ssh_config.get("enabled", True) or node in local_hostnames():
        return ["bash", "-lc", script]
    node_access = ssh_config.get("node_access", {})
    access = node_access.get(node) or node_access.get(node.lower()) or node_access.get(node.upper())
    if isinstance(access, str):
        access = {"host": access}
    if not isinstance(access, dict):
        access = {"host": node}
    host = str(access.get("host") or node)
    jump_host = access.get("jump_host")
    mode = str(access.get("mode") or ("nested" if jump_host else "direct")).lower()
    target_user = access.get("user")
    password_ref = access.get("password_ref")
    if jump_host and mode == "nested":
        return nested_remote_shell_args(str(jump_host), host, script, config, target_user, password_ref)
    if jump_host:
        password = ssh_password_ref(config, password_ref)
        args = [
            "ssh",
            *ssh_option_args(config, bool(password)),
            "-J",
            ssh_target(str(jump_host), config),
            ssh_target(host, config, target_user),
        ]
        args.append("bash -lc " + shlex.quote(script))
        return wrap_password_ssh(args, password)
    return remote_shell_args(host, script, config, target_user, password_ref)


def node_access_mode(node: str, config: Dict[str, Any]) -> str:
    access = config.get("ssh", {}).get("node_access", {}).get(node)
    if not access:
        access = config.get("ssh", {}).get("node_access", {}).get(node.lower())
    if not access:
        access = config.get("ssh", {}).get("node_access", {}).get(node.upper())
    if isinstance(access, dict):
        return str(access.get("mode") or "direct").lower()
    return "direct"


def collect_node(node: str, config: Dict[str, Any]) -> Dict[str, Any]:
    started = time.time()
    node_data: Dict[str, Any] = {
        "name": node,
        "hostname": node,
        "online": False,
        "error": None,
        "memory": {"total_mb": None, "used_mb": None, "available_mb": None, "percent": None},
        "gpus": [],
        "collection_ms": int((time.time() - started) * 1000),
    }
    if config.get("ssh", {}).get("enabled", True) and node_access_mode(node, config) in {"slurm", "slurm_only", "none"}:
        return node_data

    result = run_command(node_command_args(node, config), int(config.get("command_timeout_seconds", 6)))
    node_data["collection_ms"] = int((time.time() - started) * 1000)
    if not result["ok"]:
        node_data["error"] = result["stderr"] or f"command exited {result['returncode']}"
        return node_data

    sections = split_sections(result["stdout"])
    if not sections:
        node_data["error"] = "no monitor output returned"
        return node_data

    hostname = sections.get("hostname", "").splitlines()
    node_data["hostname"] = hostname[0].strip() if hostname else node
    node_data["online"] = True
    node_data["memory"] = parse_memory(sections.get("memory", ""))
    ps_table = parse_ps(sections.get("ps", ""))
    process_meta = parse_gpu_process_meta(sections.get("gpu_process_meta", ""), sections.get("slurm_pids", ""))
    gpu_procs = parse_gpu_processes(sections.get("gpu_procs", ""), ps_table, process_meta)
    node_data["gpus"] = parse_gpus(sections.get("gpu", ""), gpu_procs)
    if not node_data["gpus"]:
        node_data["error"] = "GPU 指标不可用：" + sections.get("gpu", "无返回数据")[:300]
    return node_data


def parse_cpu_alloc(cpu_field: str) -> Dict[str, Optional[int]]:
    parts = cpu_field.strip().split("/")
    if len(parts) != 4:
        return {"allocated": None, "idle": None, "other": None, "total": None}
    values = [clean_int(part) for part in parts]
    return {"allocated": values[0], "idle": values[1], "other": values[2], "total": values[3]}


def parse_gpu_count(text: str) -> Optional[int]:
    field = (text or "").strip()
    if not field or field.lower() in {"(null)", "n/a", "none"}:
        return None
    aggregate = re.search(r"(?:^|,)gres/gpu=(\d+)(?:,|$)", field)
    if aggregate:
        return int(aggregate.group(1))
    counts = re.findall(r"(?:^|,)\s*(?:gres/)?gpu(?::[A-Za-z0-9_.-]+)?[:=](\d+)", field)
    if counts:
        return sum(map(int, counts))
    patterns = [
        r"gpu:[A-Za-z0-9_.-]+:(\d+)",
        r"gpu[:=](\d+)",
        r"gres/gpu[:=](\d+)",
        r"gpu=(\d+)",
    ]
    for pattern in patterns:
        match = re.search(pattern, field)
        if match:
            return int(match.group(1))
    return 1 if "gpu" in field.lower() else None


def parse_sinfo(config: Dict[str, Any]) -> Dict[str, Any]:
    args = slurm_command_args(["sinfo", "-h", "-N", "-o", "%N|%T|%C|%m|%G"], config)
    result = run_command(args, int(config.get("slurm_timeout_seconds", 6)))
    nodes: Dict[str, Dict[str, Any]] = {}
    if not result["ok"]:
        return {"nodes": nodes, "error": result["stderr"] or "sinfo failed"}
    for line in result["stdout"].splitlines():
        parts = line.split("|")
        if len(parts) < 5:
            continue
        name, state, cpus, memory, gres = [part.strip() for part in parts[:5]]
        nodes[name] = {
            "name": name,
            "state": state,
            "cpus": parse_cpu_alloc(cpus),
            "memory_mb": clean_int(memory),
            "gres": gres,
            "gpu_total": parse_gpu_count(gres),
        }
    return {"nodes": nodes, "error": None}


def parse_key_values(text: str) -> Dict[str, str]:
    values: Dict[str, str] = {}
    for key, value in re.findall(r"(\S+?)=(\S+)", text):
        values[key] = value
    return values


def parse_scontrol_nodes(config: Dict[str, Any]) -> Dict[str, Any]:
    result = run_command(slurm_command_args(["scontrol", "show", "node"], config), int(config.get("slurm_timeout_seconds", 6)))
    nodes: Dict[str, Dict[str, Any]] = {}
    if not result["ok"]:
        return {"nodes": nodes, "error": result["stderr"] or "scontrol show node failed"}

    blocks = re.split(r"\n\s*\n", result["stdout"].strip())
    for block in blocks:
        values = parse_key_values(block)
        name = values.get("NodeName")
        if not name:
            continue
        cpu_alloc = clean_int(values.get("CPUAlloc", ""))
        cpu_total = clean_int(values.get("CPUTot", ""))
        mem_used = parse_memory_value_mb(values.get("AllocMem", ""))
        mem_total = parse_memory_value_mb(values.get("RealMemory", ""))
        nodes[name] = {
            "name": name,
            "state": values.get("State", "").lower() or None,
            "cpus": {
                "allocated": cpu_alloc,
                "idle": (cpu_total - cpu_alloc) if cpu_total is not None and cpu_alloc is not None else None,
                "other": None,
                "total": cpu_total,
                "percent": percent(cpu_alloc, cpu_total),
            },
            "memory": {
                "used_mb": mem_used,
                "total_mb": mem_total,
                "available_mb": (mem_total - mem_used) if mem_total is not None and mem_used is not None else None,
                "percent": percent(mem_used, mem_total),
            },
            "gres": values.get("Gres"),
            "gpu_total": parse_gpu_count(values.get("Gres", "")) or parse_gpu_count(values.get("CfgTRES", "")),
        }
    return {"nodes": nodes, "error": None}


def merge_slurm_nodes(sinfo_nodes: Dict[str, Dict[str, Any]], detail_nodes: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    merged = {name: dict(data) for name, data in sinfo_nodes.items()}
    for name in sinfo_nodes.keys() | detail_nodes.keys():
        detail = detail_nodes.get(name, {})
        base = merged.get(name, {})
        # sinfo provides the display state (e.g. drained/draining); retain
        # the full scontrol state, including flags, when sinfo is unavailable.
        display_state = base.get("state") or detail.get("state")
        cpus = dict(base.get("cpus") or {})
        cpus.update({key: value for key, value in (detail.get("cpus") or {}).items() if value is not None})
        base.update({key: value for key, value in detail.items() if value is not None})
        if detail.get("cpus"):
            base["cpus"] = cpus
        if detail.get("memory") or base.get("memory_mb") is not None:
            memory = dict(detail.get("memory") or {})
            total = memory.get("total_mb") or base.get("memory_mb")
            used = memory.get("used_mb")
            memory["total_mb"] = base["memory_mb"] = total
            memory["percent"] = percent(used, total)
            memory["available_mb"] = total - used if total is not None and used is not None else None
            base["memory"] = memory
        if display_state:
            base["state"] = display_state
        merged[name] = base
    return merged


def parse_squeue(config: Dict[str, Any]) -> Dict[str, Any]:
    fmt = "%.18i|%.32u|%.80j|%.18T|%.16M|%.8D|%.80R|%.80b|%.20q|%U"
    result = run_command(slurm_command_args(["squeue", "-h", "-o", fmt], config), int(config.get("slurm_timeout_seconds", 6)))
    jobs: List[Dict[str, Any]] = []
    if not result["ok"]:
        return {
            "jobs": jobs,
            "summary": {"total": 0, "running": 0, "pending": 0, "by_state": {}},
            "error": result["stderr"] or "squeue failed",
        }
    for line in result["stdout"].splitlines():
        parts = [part.strip() for part in line.split("|")]
        if len(parts) < 9:
            continue
        if len(parts) > 10:
            parts = parts[:2] + ["|".join(parts[2:-7])] + parts[-7:]
        job_id, user, name, state, elapsed, nodes, node_or_reason, gres, qos = parts[:9]
        jobs.append(
            {
                "job_id": job_id,
                "user": user,
                "uid": parts[9] if len(parts) > 9 and parts[9].isdigit() else None,
                "name": name,
                "state": state,
                "elapsed": elapsed,
                "node_count": clean_int(nodes),
                "node_or_reason": node_or_reason,
                "gpu_count": parse_gpu_count(gres),
                "qos": qos,
            }
        )
    counts = Counter(job["state"] for job in jobs)
    return {
        "jobs": jobs,
        "summary": {
            "total": len(jobs),
            "running": counts.get("RUNNING", 0),
            "pending": counts.get("PENDING", 0),
            "by_state": dict(counts),
        },
        "error": None,
    }


def read_user_names() -> Dict[str, str]:
    try:
        with USER_NAMES_PATH.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}
    return {str(user): str(name) for user, name in data.items() if isinstance(user, str) and isinstance(name, str)} if isinstance(data, dict) else {}


def write_user_names(names: Dict[str, str]) -> None:
    temp_path = USER_NAMES_PATH.with_suffix(".tmp")
    with temp_path.open("w", encoding="utf-8") as fh:
        json.dump(names, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    temp_path.replace(USER_NAMES_PATH)


def lookup_user_names(users: Iterable[str], timeout: int, config: Dict[str, Any]) -> Dict[str, str]:
    unique_users = sorted({user for user in users if user})
    if not unique_users:
        return {}
    with USER_NAMES_LOCK:
        names = read_user_names()
        missing_users = [user for user in unique_users if user not in names]
        if missing_users:
            result = run_command(slurm_command_args(["getent", "passwd", *missing_users], config), timeout)
            if result["ok"] or result.get("returncode") == 2:
                for line in result["stdout"].splitlines():
                    fields = line.split(":")
                    if len(fields) < 5:
                        continue
                    user = fields[0]
                    if user not in missing_users:
                        continue
                    gecos = fields[4].split(",", 1)[0].strip()
                    names[user] = gecos or user
                write_user_names(names)
    return {user: names.get(user, user) for user in unique_users}


def sync_directory(config):
    timeout = int(config.get("slurm_timeout_seconds", 6))
    command = ["sacctmgr", "-np", "show", "user", "format=User"]
    result = run_command(slurm_command_args(command, config), timeout)
    # Parsable output ends each record with a pipe, unlike the SSH banner.
    accounts = {
        match[1] for line in result["stdout"].splitlines()
        if (match := re.fullmatch(r"([\w.@+-]+)\|", line.strip()))
        and match[1] != "root" and not match[1].isdigit()
    }
    warnings = []
    if not result["ok"] or not accounts:
        warnings.append("Slurm 名单同步失败")
    # Include lab accounts that have no Slurm association yet.
    if config.get("ssh", {}).get("enabled", True):
        script = """getent passwd | awk -F: '$1 ~ /^u[a-z]*[0-9]+$/ {print $1}'"""
        login = run_command(slurm_command_args(["bash", "-c", script], config), timeout)
        ids = {line for line in login["stdout"].splitlines() if re.fullmatch(r"u[a-z]*[0-9]+", line)}
        if not login["ok"] or not ids:
            warnings.append("登录节点名单同步失败")
        accounts.update(ids)
    return lookup_user_names(accounts, timeout, config), "，".join(warnings)


def gpu_allocations(output):
    allocations = {}
    job_id = None
    for line in output.splitlines():
        header = re.match(r"\s*JobId=(\S+)", line)
        if header:
            job_id = header[1]
            continue
        node = re.match(r"\s*Nodes=(\S+).*?\sGRES=(\S+)", line)
        if not node or not job_id:
            continue
        for indices in re.findall(r"\bgpu:[^(),]*\(IDX:([\d,-]+)\)", node[2]):
            for part in indices.split(","):
                bounds = part.split("-", 1)
                if not all(n.isdigit() for n in bounds):
                    continue
                first, last = int(bounds[0]), int(bounds[-1])
                if first <= last < 1024:
                    allocations.setdefault(node[1].lower(), {}).setdefault(job_id, set()).update(range(first, last + 1))
    return {node: {key: sorted(ids) for key, ids in jobs.items()} for node, jobs in allocations.items()}


def collect_slurm(config: Dict[str, Any]) -> Dict[str, Any]:
    sinfo = parse_sinfo(config)
    node_details = parse_scontrol_nodes(config)
    queue = JOB_REFRESH.get(config)
    details = run_command(slurm_command_args(["scontrol", "show", "job", "-d"], config),
                          int(config.get("slurm_timeout_seconds", 6)))
    return {
        "allocations": gpu_allocations(details["stdout"]) if details["ok"] else None,
        "nodes": merge_slurm_nodes(sinfo["nodes"], node_details["nodes"]),
        "jobs": queue["jobs"],
        "summary": queue["summary"],
        "user_names": {job["user"]: job["display_user"] for job in queue["jobs"]},
        "jobs_error": bool(queue["errors"]),
        "errors": [err for err in (sinfo["error"], node_details["error"]) if err] + queue["errors"],
    }


def collect_jobs(config: Dict[str, Any]) -> Dict[str, Any]:
    squeue = parse_squeue(config)
    user_names = lookup_user_names(
        [job.get("user", "") for job in squeue["jobs"]],
        int(config.get("slurm_timeout_seconds", 6)),
        config,
    )
    for job in squeue["jobs"]:
        job["display_user"] = user_names.get(job.get("user", ""), job.get("user", ""))
    return {
        "generated_at": time.time(),
        "jobs": squeue["jobs"],
        "summary": squeue["summary"],
        "errors": [squeue["error"]] if squeue.get("error") else [],
    }


def slurm_node_lookup(slurm_nodes: Dict[str, Dict[str, Any]], node_name: str) -> Optional[Dict[str, Any]]:
    for key in [node_name, node_name.upper(), node_name.lower()]:
        if key in slurm_nodes:
            return slurm_nodes[key]
    lowered = node_name.lower()
    for key, value in slurm_nodes.items():
        if key.lower() == lowered:
            return value
    return None


def normalize_node_name(name: str) -> str:
    return str(name or "").strip().lower()


def job_runs_on_node(job: Dict[str, Any], node_name: str) -> bool:
    if job.get("state") not in {"RUNNING", "COMPLETING"}:
        return False
    target = normalize_node_name(node_name)
    node_field = normalize_node_name(job.get("node_or_reason", ""))
    if not node_field:
        return False
    if node_field == target:
        return True
    for part in re.split(r",(?![^\[]*\])|\s+", node_field):
        if part == target:
            return True
        match = re.fullmatch(r"([^\[]*)\[([^\]]+)\](.*)", part)
        if not match:
            continue
        prefix, ranges, suffix = match.groups()
        for item in ranges.split(","):
            bounds = item.split("-", 1)
            if not all(value.isdigit() for value in bounds):
                continue
            start, end = int(bounds[0]), int(bounds[-1])
            width = len(bounds[0]) if bounds[0].startswith("0") else 0
            digits = re.fullmatch(re.escape(prefix) + r"(\d+)" + re.escape(suffix), target)
            if digits:
                number = int(digits[1])
                if start <= number <= end and digits[1] == f"{number:0{width}d}":
                    return True
    return False


def configured_gpu_model(config: Dict[str, Any], node_name: str, actual_gpus: List[Dict[str, Any]]) -> str:
    if actual_gpus:
        return actual_gpus[0].get("model") or compact_gpu_model(actual_gpus[0].get("name"))
    models = config.get("gpu_models", {})
    for key in [node_name, node_name.lower(), node_name.upper()]:
        if key in models:
            return str(models[key])
    return "未知型号"


def annotate_gpu_process_jobs(gpus: List[Dict[str, Any]], jobs: List[Dict[str, Any]]) -> None:
    for gpu in gpus:
        for proc in gpu.get("processes", []):
            job_id = proc.get("job_id")
            user = proc.get("user")
            if job_id:
                candidates = [job for job in jobs if job["job_id"] == job_id]
                if not candidates:
                    candidates = [job for job in jobs if job["job_id"].startswith(f"{job_id}_")]
            elif user and user != "unknown" and not user.isdigit():
                candidates = [job for job in jobs if job["user"] == user and job.get("gpu_count") != 0]
                gpu_jobs = [job for job in candidates if job.get("gpu_count")]
                if gpu_jobs:
                    candidates = gpu_jobs
            else:
                continue
            if len(candidates) != 1:
                continue
            job = candidates[0]
            proc["job_id"] = job.get("job_id")
            proc["job_name"] = job.get("name")
            # Compute nodes may report a numeric UID for the same Slurm account.
            if job.get("user"):
                proc["user"] = job["user"]
            proc["display_user"] = job.get("display_user") or proc.get("display_user") or proc.get("user")


def build_gpu_nodes(nodes: List[Dict[str, Any]], slurm: Dict[str, Any], config: Dict[str, Any]) -> List[Dict[str, Any]]:
    node_by_name = {normalize_node_name(node["name"]): node for node in nodes}
    slurm_nodes = slurm.get("nodes", {})
    gpu_nodes: List[Dict[str, Any]] = []
    for node_name in config.get("nodes", []):
        display_name = node_name.upper()
        node = node_by_name.get(normalize_node_name(node_name)) or {
            "name": node_name,
            "hostname": node_name,
            "online": False,
            "error": None,
            "cpu": {"load1": None, "load5": None, "load15": None},
            "memory": {"total_mb": None, "used_mb": None, "available_mb": None, "percent": None},
            "gpus": [],
        }
        slurm_node = slurm_node_lookup(slurm_nodes, node_name) or {}
        jobs = [job for job in slurm.get("jobs", []) if job_runs_on_node(job, node_name)]
        actual_gpus = node.get("gpus", [])
        gpu_total = len(actual_gpus) if actual_gpus else slurm_node.get("gpu_total")
        model = configured_gpu_model(config, node_name, actual_gpus)
        # A job's GPU count does not identify its physical GPU indices.
        gpus = actual_gpus
        annotate_gpu_process_jobs(gpus, jobs)
        allocations = (slurm.get("allocations") or {}).get(node_name.lower(), {})
        by_id = {j["job_id"]: j for j in jobs}
        complete = (slurm.get("allocations") is not None and not slurm.get("jobs_error")
                    and all(len(allocations.get(j["job_id"], [])) >= (j.get("gpu_count") or 0) for j in jobs))
        for gpu in gpus:
            gpu["allocated_jobs"] = []
            for job_id, indices in allocations.items():
                if gpu["index"] in indices:
                    job = by_id.get(job_id, {})
                    gpu["allocated_jobs"].append(dict(job_id=job_id, job_name=job.get("name"),
                                                      user=job.get("user"), display_user=job.get("display_user")))
            if gpu.get("processes") or (gpu.get("util_percent") or 0) > 0:
                gpu["status"] = "active"
            elif gpu["allocated_jobs"]:
                gpu["status"] = "allocated"
            else:
                gpu["status"] = "idle" if complete else "unknown"
            gpu["node"] = display_name
            gpu.setdefault("model", model)
            gpu.setdefault("source", "nvidia")
        gpu_used = sum(job.get("gpu_count") or 0 for job in jobs)
        if actual_gpus:
            gpu_used = max(
                gpu_used,
                sum(gpu["status"] in {"active", "allocated"} for gpu in actual_gpus),
            )
        gpu_used = min(gpu_used, gpu_total) if gpu_total else gpu_used
        if slurm.get("jobs_error"):
            gpu_used = None
        memory = slurm_node.get("memory") or {}
        gpu_nodes.append(
            {
                "name": display_name,
                "hostname": node.get("hostname") or display_name,
                "state": slurm_node.get("state"),
                "metrics_online": bool(node.get("online")),
                "source": "nvidia" if actual_gpus else "slurm",
                "error": node.get("error"),
                "gpu_total": gpu_total,
                "gpu_used": gpu_used,
                "gpu_free": max(0, gpu_total - gpu_used) if gpu_total is not None and gpu_used is not None else None,
                "gpu_model": model,
                "cpu": node.get("cpu", {}),
                "memory": memory,
                "memory_source": "allocated",
                "slurm_cpus": slurm_node.get("cpus", {}),
                "jobs": jobs,
                "gpus": gpus,
            }
        )
    return gpu_nodes


def collect_snapshot(config: Dict[str, Any]) -> Dict[str, Any]:
    started = time.time()
    nodes: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, int(config.get("max_workers", 5)))) as pool:
        futures = {pool.submit(collect_node, node, config): node for node in config.get("nodes", [])}
        for future in as_completed(futures):
            node_data = future.result()
            for gpu in node_data.get("gpus", []):
                gpu["node"] = node_data["name"]
            nodes.append(node_data)
    nodes.sort(key=lambda item: item["name"])
    slurm = collect_slurm(config)
    user_names = slurm.get("user_names", {})
    # Resolve compute-node UIDs even when no individual job can be identified.
    accounts = {job["uid"]: job["user"] for job in slurm["jobs"] if job.get("uid")}
    for node in nodes:
        for gpu in node.get("gpus", []):
            for proc in gpu.get("processes", []):
                if proc.get("user") in accounts:
                    proc["user"] = accounts[proc["user"]]
                proc["display_user"] = user_names.get(proc.get("user", ""), proc.get("display_user") or proc.get("user", ""))
    gpu_nodes = build_gpu_nodes(nodes, slurm, config)
    errors = []
    slurm_visible_nodes = {
        normalize_node_name(name)
        for name in slurm.get("nodes", {})
    }
    for node in nodes:
        if node.get("error") and normalize_node_name(node["name"]) not in slurm_visible_nodes:
            errors.append(f"{node['name']}: {node['error']}")
    errors.extend(f"slurm: {err}" for err in slurm.get("errors", []))
    return {
        "generated_at": time.time(),
        "collection_ms": int((time.time() - started) * 1000),
        "config": {
            "nodes": config.get("nodes", []),
            "gpu_models": config.get("gpu_models", {}),
        },
        "nodes": nodes,
        "gpu_nodes": gpu_nodes,
        "slurm": slurm,
        "errors": errors,
    }


class Refresh:
    """Share one in-flight collection across simultaneous HTTP requests."""

    def __init__(self, collect):
        self.collect = collect
        self.lock = threading.Lock()
        self.pending = None

    def get(self, config):
        with self.lock:
            pending = self.pending
            if pending is None:
                self.pending = Future()
        if pending is not None:
            return pending.result()
        try:
            result = self.collect(config)
            self.pending.set_result(result)
            return result
        except Exception as exc:
            self.pending.set_exception(exc)
            raise
        finally:
            with self.lock:
                self.pending = None


JOB_REFRESH = Refresh(collect_jobs)
OVERVIEW_REFRESH = Refresh(collect_snapshot)


def chinese_names(changes=None):
    with CHINESE_NAMES_LOCK:
        try:
            names = json.loads(CHINESE_NAMES_PATH.read_text(encoding="utf-8"))
        except FileNotFoundError:
            names = {}
        if not isinstance(names, dict) or not all(isinstance(v, str) for v in names.values()):
            raise ValueError("Invalid name table")
        if changes:
            for account, name in changes.items():
                if name.strip():
                    names[account] = name.strip()
                else:
                    names.pop(account, None)
            temp = CHINESE_NAMES_PATH.with_suffix(".tmp")
            temp.write_text(json.dumps(names, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            temp.replace(CHINESE_NAMES_PATH)
        return names


class DashboardHandler(SimpleHTTPRequestHandler):
    config: Dict[str, Any] = {}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(STATIC_DIR), **kwargs)

    def translate_path(self, path: str) -> str:
        clean_path = urlparse(path).path
        if clean_path == "/":
            clean_path = "/index.html"
        elif clean_path.startswith("/static/"):
            clean_path = clean_path[len("/static") :]
        return super().translate_path(clean_path)

    def do_POST(self) -> None:
        if self.path != "/api/names":
            self.send_error(404)
            return
        if self.headers.get("X-Dashboard") != "names" or self.headers.get_content_type() != "application/json":
            self.send_error(403)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 65536:
                raise ValueError
            changes = json.loads(self.rfile.read(length))
            if not isinstance(changes, dict) or not all(
                re.fullmatch(r"[\w.@+-]{1,128}", key) and isinstance(value, str)
                and len(value) <= 64 and (not value.strip() or re.search(r"[\u3400-\u9fff]", value))
                for key, value in changes.items()
            ):
                raise ValueError
        except ValueError:
            self.send_error(400)
            return
        self.send_names(changes)

    def send_names(self, changes=None, sync=False):
        try:
            directory, warning = sync_directory(self.config) if sync else ({}, "")
            self.send_json({"english": {**directory, **read_user_names()},
                            "chinese": chinese_names(changes), "warning": warning})
        except (ValueError, OSError):
            self.send_error(500)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/api/names":
            self.send_names(sync=urlparse(self.path).query == "sync=1")
            return
        if path in {"/api/snapshot", "/api/jobs"}:
            collector = JOB_REFRESH if path == "/api/jobs" else OVERVIEW_REFRESH
            try:
                payload = collector.get(self.config)
            except Exception as exc:
                self.log_error("Collection failed: %r", exc)
                self.send_error(503, "Collection failed")
                return
            self.send_json(payload)
            return
        if path == "/healthz":
            self.send_json({"ok": True})
            return
        super().do_GET()

    def send_json(self, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt: str, *args: Any) -> None:
        print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {self.address_string()} {fmt % args}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Read-only Slurm/GPU dashboard")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH), help="Path to config.json")
    parser.add_argument("--host", default=None, help="Bind host. Defaults to config bind_host.")
    parser.add_argument("--port", type=int, default=None, help="Bind port. Defaults to config port.")
    parser.add_argument("--no-ssh", action="store_true", help="Disable ssh collection and monitor only the local host.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_config(Path(args.config))
    if args.no_ssh:
        config["ssh"]["enabled"] = False
        config["nodes"] = [socket.gethostname().split(".")[0]]

    DashboardHandler.config = config

    host = args.host or config.get("bind_host", "127.0.0.1")
    port = args.port or int(config.get("port", 8787))
    server = ThreadingHTTPServer((host, port), DashboardHandler)
    print(f"Dashboard listening on http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
