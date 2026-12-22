#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if ! command -v docker >/dev/null 2>&1; then
    echo "未找到 docker，请先安装 Docker Engine 与 Docker Compose 插件。" >&2
    exit 1
fi
if ! docker compose version >/dev/null 2>&1; then
    echo "未找到 docker compose，请先安装 Docker Compose v2 插件。" >&2
    exit 1
fi

if [ ! -f .env ]; then
    cp .env.example .env
    chmod 600 .env
    echo "已根据 .env.example 创建 .env。"
fi

mkdir -p cookie-inbox

read_env() {
    awk -F= -v key="$1" '$1 == key {sub(/^[^=]*=/, ""); print; exit}' .env
}

set_env() {
    local key="$1" value="$2" tmp
    tmp="$(mktemp .env.XXXXXX)"
    awk -v key="$key" -v value="$value" '
        BEGIN { FS=OFS="="; found=0 }
        $1 == key { print key "=" value; found=1; next }
        { print }
        END { if (!found) print key "=" value }
    ' .env > "$tmp"
    mv "$tmp" .env
    chmod 600 .env
}

token="$(read_env TELEGRAM_BOT_TOKEN)"
if [ -z "$token" ]; then
    if [ -t 0 ]; then
        printf '请输入 Telegram Bot Token（不会回显）：' >&2
        IFS= read -r -s token
        printf '\n' >&2
    else
        echo "TELEGRAM_BOT_TOKEN 为空；非交互模式下请先写入 .env。" >&2
        exit 2
    fi
    if [ -z "$token" ]; then
        echo "Bot Token 不能为空。" >&2
        exit 2
    fi
    set_env TELEGRAM_BOT_TOKEN "$token"
fi

api_key="$(read_env MUSE2API_KEY)"
if [ -z "$api_key" ]; then
    if command -v openssl >/dev/null 2>&1; then
        api_key="m2a_$(openssl rand -hex 24)"
    elif [ -r /dev/urandom ]; then
        api_key="m2a_$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')"
    else
        echo "无法生成随机 MUSE2API_KEY，请手动填写 .env 后重试。" >&2
        exit 3
    fi
    set_env MUSE2API_KEY "$api_key"
    echo "已生成 MUSE2API_KEY 并写入 .env（不会显示在终端）。"
fi

if [ -z "$(read_env ALLOWED_USER_IDS)" ]; then
    echo "提示：ALLOWED_USER_IDS 为空，任何人都可以私聊使用机器人。建议先发 /id 获取自己的数字 ID 后填入 .env。" >&2
fi
if [ -z "$(read_env COOKIE_ADMIN_USER_IDS)" ]; then
    echo "提示：未设置 COOKIE_ADMIN_USER_IDS；仅当私聊白名单只有一人时，该用户可以管理 Cookie。" >&2
fi
if [ "$(read_env ALLOW_GROUP_CHATS)" = "true" ] && [ -z "$(read_env ALLOW_GROUP_IDS)" ]; then
    echo "提示：群内沿用私聊白名单。要向指定群的全体成员开放，请在群中发 /id 并配置 ALLOW_GROUP_IDS。" >&2
fi

docker compose up -d --build

echo
echo "启动完成。管理面板：http://127.0.0.1:$(read_env MUSE2API_HOST_PORT | sed 's/^$/10625/')/admin"
echo "把导出的 Muse Cookie .txt/.json 放入 $ROOT/cookie-inbox/，Bot 会自动导入；也可以私聊发送给 Bot。"
echo "使用 /cookies 查看 Cookie 导入状态，使用 docker compose logs -f tg-bot 查看机器人日志。"
echo "如果 MUSE2API_BIND 设为 0.0.0.0 或配置了反向代理，请从对应地址访问管理面板。"
