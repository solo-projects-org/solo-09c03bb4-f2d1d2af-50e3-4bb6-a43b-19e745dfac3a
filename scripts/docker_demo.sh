#!/usr/bin/env bash
# 用 Docker Compose 启动网页,并自动运行试算工作台演示:
#   调完三组参数后只留一张草稿;所选室换报后保存被拒(本次不建单)。
#
# 用法:
#   bash scripts/docker_demo.sh            # 构建并后台启动 compose,跑完演示后保留容器
#   KEEP_STACK=0 bash scripts/docker_demo.sh # 跑完演示后 docker compose down
#
# 需要本机有 Docker 守护进程与 Compose v2。
set -euo pipefail
cd "$(dirname "$0")/.."

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"

echo "==> docker compose build & up"
docker compose up --build -d

echo "==> 等待网页服务就绪: $BASE_URL"
for i in $(seq 1 60); do
  if curl -fsS "$BASE_URL/api/labs" >/dev/null 2>&1; then
    echo "    ready after ${i} tries"
    break
  fi
  sleep 1
  if [ "$i" -eq 60 ]; then
    echo "服务未就绪,查看日志: docker compose logs metrology" >&2
    exit 1
  fi
done

echo "==> 运行端到端演示(对接已启动的 Compose 服务)"
BASE_URL="$BASE_URL" python3 tests/demo_trial_flow.py

echo
echo "演示完成。浏览器打开 $BASE_URL 可手工复现:"
echo "  ① 载入网页样例 -> ② 勾选 L1-L4 -> 取齐所选室摘要 ->"
echo "  连续修改四组参数观察结果与保存按钮闸门 -> 保存为草稿(只建一张单);"
echo "  另一个终端对 L1 换报后,页面再保存会收到 409 并提示重取。"
echo "查看数据卷: docker compose exec metrology ls -l /data"

if [ "${KEEP_STACK:-1}" = "0" ]; then
  echo "==> KEEP_STACK=0,停止并移除栈"
  docker compose down
fi
