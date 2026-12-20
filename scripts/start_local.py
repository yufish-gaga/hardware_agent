"""Start the existing Compose stack and open its frontend using only the standard library."""

# ruff: noqa: RUF001

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PROFILES = ["celery", "observability", "streaming"]
OPTIONAL_SERVICES = [
    "dispatcher",
    "celery-worker",
    "rabbitmq",
    "stream-worker",
    "redpanda-init",
    "redpanda",
    "clickhouse",
    "grafana",
    "prometheus",
    "otel-collector",
    "tempo",
    "loki",
]


def run(
    command: list[str], env: dict[str, str], *, capture: bool = False, check: bool = True
) -> subprocess.CompletedProcess[str]:
    if command[0] == "sudo" and "docker" in command:
        preserved = [
            key for key in env if key.startswith(("ROBOLOG_", "OTEL_", "COMPOSE_", "DOCKER_"))
        ]
        if preserved:
            command = [command[0], "--preserve-env=" + ",".join(sorted(preserved)), *command[1:]]
    return subprocess.run(
        command, cwd=ROOT, env=env, text=True, capture_output=capture, check=check
    )


def docker_command(env: dict[str, str], *, start_daemon: bool) -> list[str]:
    if shutil.which("docker") is None:
        raise RuntimeError("请先安装 Docker Engine 和 Docker Compose v2。")
    if run(["docker", "info"], env, capture=True, check=False).returncode == 0:
        return ["docker"]
    if shutil.which("sudo") is None:
        raise RuntimeError("无法连接 Docker；请启动 Docker 并给当前账号访问权限。")
    privileged = ["sudo", "-n", "docker"]
    if run([*privileged, "info"], env, capture=True, check=False).returncode == 0:
        return privileged
    if not sys.stdin.isatty():
        raise RuntimeError(
            "Docker 未就绪或权限不足。请在本机终端运行 ./start.sh；"
            "脚本会通过 sudo 请求系统授权，密码仅在终端输入。"
        )
    print("Docker 需要系统权限，请在终端完成 sudo 授权。", flush=True)
    run(["sudo", "-v"], env)
    privileged = ["sudo", "docker"]
    if run([*privileged, "info"], env, capture=True, check=False).returncode != 0:
        if start_daemon and sys.platform.startswith("linux") and shutil.which("systemctl"):
            print("启动 Docker 服务……", flush=True)
            run(["sudo", "systemctl", "start", "docker"], env)
        run([*privileged, "info"], env, capture=True)
    return privileged


def compose_command(docker: list[str], *, core: bool, include_default: bool = False) -> list[str]:
    command = [
        *docker,
        "compose",
        "--project-directory",
        str(ROOT),
        "-f",
        str(ROOT / "compose.yaml"),
    ]
    if not core:
        command.extend(["-f", str(ROOT / "compose.celery.yaml")])
        for profile in PROFILES:
            command.extend(["--profile", profile])
        if include_default:
            command.extend(["--profile", "postgres-diagnosis"])
    return command


def config(command: list[str], env: dict[str, str]) -> dict[str, Any]:
    # Resolved config contains credentials; only selected fields are ever displayed.
    resolved: dict[str, Any] = json.loads(
        run([*command, "config", "--format", "json"], env, capture=True).stdout
    )
    return resolved


def service_url(settings: dict[str, Any], service: str, target: int) -> str:
    for port in settings["services"][service].get("ports", []):
        if int(port["target"]) == target and port.get("published"):
            return f"http://localhost:{port['published']}"
    raise RuntimeError(f"{service} 没有配置可访问的 {target} 端口。")


def wait_http(url: str, deadline: float) -> None:
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, TimeoutError):
            pass
        time.sleep(1)
    raise RuntimeError(f"服务等待超时：{url}")


def wait_celery(command: list[str], env: dict[str, str], deadline: float) -> None:
    ping = [
        *command,
        "exec",
        "-T",
        "celery-worker",
        "celery",
        "-A",
        "robolog_sentinel_diagnosis_worker.queue:app",
        "inspect",
        "ping",
        "--timeout",
        "5",
    ]
    while time.monotonic() < deadline:
        if run(ping, env, capture=True, check=False).returncode == 0:
            return
        time.sleep(1)
    raise RuntimeError("Celery 消费者等待超时，请查看 ./start.sh logs。")


def start(args: argparse.Namespace, docker: list[str], env: dict[str, str]) -> None:
    path = ROOT / ".env"
    if not path.exists():
        with path.open("x") as output:
            output.write((ROOT / ".env.example").read_text())
        path.chmod(0o600)
        print("已创建 .env；可在其中配置模型和端口。", flush=True)
    env.setdefault("ROBOLOG_ENABLE_OCR", "true")
    command = compose_command(docker, core=args.core)
    initial = config(command, env)
    api_env = initial["services"]["api"]["environment"]
    rag = str(api_env.get("ROBOLOG_RAG_ENABLED", "false")).lower() in {"1", "true", "yes", "on"}
    if rag:
        env["ROBOLOG_DIAGNOSIS_EXTRAS"] = "rag"
        env["ROBOLOG_CELERY_EXTRAS"] = "queue,rag"
    if not args.core:
        env["OTEL_EXPORTER_OTLP_ENDPOINT"] = (
            api_env.get("OTEL_EXPORTER_OTLP_ENDPOINT") or "http://otel-collector:4318"
        )
    resolved = config(command, env)
    run([*command, "config", "--quiet"], env)
    print("启动主链路……" if args.core else "启动全部组件（包含队列、监控和流式实验）……", flush=True)
    try:
        # Build before stopping the old consumer, so download failures leave it running.
        if not args.no_build:
            run([*command, "build"], env)
        if args.core:
            alternate = compose_command(docker, core=False, include_default=True)
            run([*alternate, "stop", "--timeout", "120", *OPTIONAL_SERVICES], env)
        else:
            run(
                [
                    *compose_command(docker, core=True),
                    "stop",
                    "--timeout",
                    "120",
                    "diagnosis-worker",
                ],
                env,
            )
        up = [*command, "up", "-d", "--no-build", "--wait", "--wait-timeout", str(args.timeout)]
        run(up, env)
        deadline = time.monotonic() + args.timeout
        frontend = service_url(resolved, "api", 8000)
        wait_http(frontend + "/health/ready", deadline)
        urls = [("前端控制台", frontend), ("API 文档", frontend + "/docs")]
        if not args.core:
            grafana = service_url(resolved, "grafana", 3000)
            wait_http(grafana + "/api/health", deadline)
            rabbit = service_url(resolved, "rabbitmq", 15672)
            wait_http(rabbit, deadline)
            wait_celery(command, env, deadline)
            urls.extend(
                [
                    ("Grafana", grafana),
                    ("RabbitMQ 管理", rabbit),
                    ("ClickHouse", service_url(resolved, "clickhouse", 8123) + "/play"),
                ]
            )
        wait_http(frontend + "/health/pipeline", deadline)
        run([*command, "ps"], env)
    except (subprocess.CalledProcessError, RuntimeError):
        print("启动未完成。以下为容器状态；查看日志可运行 ./start.sh logs。", file=sys.stderr)
        run([*command, "ps", "--all"], env, check=False)
        raise
    for label, url in urls:
        print(f"{label}：{url}", flush=True)
    model_configured = all(
        api_env.get(key)
        for key in ("ROBOLOG_MODEL_BASE_URL", "ROBOLOG_MODEL_API_KEY", "ROBOLOG_MODEL_NAME")
    )
    model_status = "已配置" if model_configured else "未配置，使用规则诊断"
    print(f"RAG：{'开启' if rag else '关闭'}；模型：{model_status}。")
    if not args.no_browser:
        if sys.platform.startswith("linux") and not (
            env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")
        ):
            print("当前为无图形会话，请使用上面的地址打开前端。")
            return
        browser_urls = [frontend] if args.core else [frontend, grafana]
        for url in browser_urls:
            try:
                opened = webbrowser.open(url, new=2)
            except webbrowser.Error:
                opened = False
            if not opened:
                print(f"当前会话无法自动打开浏览器，请手动访问 {url}。")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="一键启动本机 RoboLog 依赖与前端（默认全部组件）。"
    )
    parser.add_argument(
        "action", nargs="?", default="start", choices=["start", "status", "stop", "logs"]
    )
    parser.add_argument(
        "--core", action="store_true", help="仅启动 PostgreSQL/API/日志与诊断 Worker"
    )
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--no-build", action="store_true", help="使用已构建镜像")
    parser.add_argument("--timeout", type=int, default=300, help="服务就绪等待秒数（默认 300）")
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        parser.error("--timeout 必须为正整数")
    env = dict(os.environ)
    try:
        docker = docker_command(env, start_daemon=args.action == "start")
        run([*docker, "compose", "version"], env, capture=True)
        if args.action == "start":
            start(args, docker, env)
        else:
            command = compose_command(docker, core=False, include_default=True)
            extra = {
                "status": ["ps", "--all"],
                "stop": ["stop", "--timeout", "120"],
                "logs": ["logs", "--tail", "100", "-f"],
            }[args.action]
            run([*command, *extra], env)
        return 0
    except (RuntimeError, OSError, subprocess.CalledProcessError) as exc:
        message = (
            str(exc)
            if not isinstance(exc, subprocess.CalledProcessError)
            else f"命令失败，退出码 {exc.returncode}。"
        )
        print(message, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("操作已中断；已启动的容器保持运行，可用 ./start.sh status 查看。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
