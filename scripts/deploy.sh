#!/usr/bin/env bash
# Linux 服务器一键部署与验收脚本（幂等，不清理已有数据卷）
# 用法：bash scripts/deploy.sh [--skip-tests]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SKIP_TESTS=0
for arg in "$@"; do
  [ "$arg" = "--skip-tests" ] && SKIP_TESTS=1
done

say() { printf '\033[92m[deploy]\033[0m %s\n' "$*"; }
die() { printf '\033[91m[deploy]\033[0m %s\n' "$*" >&2; exit 1; }

cd "$ROOT"
command -v docker >/dev/null || die "未安装 Docker，请先安装 docker-ce 与 docker-compose-plugin"
docker compose version >/dev/null || die "未安装 docker compose 插件"

[ -f fastapi/.env ] || {
  cp fastapi/.env.example fastapi/.env
  die "已生成 fastapi/.env，请先填写 TOKEN_SECRET 与 LLM_API_KEY 后重新执行"
}

if [ "$SKIP_TESTS" -eq 0 ]; then
  if command -v python3 >/dev/null; then
    say "运行 FastAPI 自动化测试"
    (cd fastapi && PYTHONPATH=. python3 -m pytest tests -q) || die "FastAPI 测试未全部通过，部署中止"
  fi
  if command -v mvn >/dev/null; then
    say "运行 SpringBoot 自动化测试"
    (cd springboot && mvn test -q) || die "SpringBoot 测试未全部通过，部署中止"
  fi
fi

say "构建并启动容器（postgres / redis / springboot / backend / frontend）"
docker compose up -d --build

say "等待后端健康检查"
for i in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:8000/agent/ >/dev/null 2>&1; then
    say "后端就绪：http://<服务器IP>:8000/docs"
    break
  fi
  sleep 2
done

say "部署完成"
printf '  前端：http://<服务器IP>:90\n  API 文档：http://<服务器IP>:8000/docs\n  企微回调：http://<服务器IP>:8000/wecom/callback（需 WECOM_ENABLED=true）\n'
printf '  默认 BACKEND_MODE=local 零回归；按域切流请设置 BACKEND_MODE=remote 与 BACKEND_REMOTE_DOMAINS\n'
