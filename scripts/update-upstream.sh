#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

VERSION="${1:-}"
if [ -z "$VERSION" ]; then
    echo "用法：$0 <muse2api 标签，例如 v1.6.18>" >&2
    exit 1
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

echo "获取 Muse2API $VERSION ..."
git clone --depth 1 --branch "$VERSION" https://github.com/czg86389-hub/muse2api.git "$TMP/muse2api"

if [ ! -f "$TMP/muse2api/Dockerfile" ] || [ ! -f "$TMP/muse2api/version.json" ]; then
    echo "下载内容不像 Muse2API 发布包，已中止。" >&2
    exit 2
fi

rm -rf vendor/muse2api
mkdir -p vendor
cp -a "$TMP/muse2api" vendor/muse2api
rm -rf vendor/muse2api/.git

# Preserve the optional Python base-image mirror hook used by docker-compose.yml.
if ! grep -q '^ARG PYTHON_BASE=' vendor/muse2api/Dockerfile; then
    awk '
        BEGIN { patched = 0 }
        /^FROM / && !patched {
            print "ARG PYTHON_BASE=" $2
            print "FROM ${PYTHON_BASE}"
            patched = 1
            next
        }
        { print }
    ' vendor/muse2api/Dockerfile > vendor/muse2api/Dockerfile.tmp
    mv vendor/muse2api/Dockerfile.tmp vendor/muse2api/Dockerfile
fi
if ! grep -q '^ARG APT_MIRROR=' vendor/muse2api/Dockerfile; then
    awk '
        BEGIN { inserted = 0 }
        /^WORKDIR \/app/ && !inserted {
            print
            print ""
            print "ARG APT_MIRROR="
            print "RUN if [ -n \"$APT_MIRROR\" ]; then \\"
            print "        sed -i \"s|http://deb.debian.org|${APT_MIRROR}|g; s|http://security.debian.org|${APT_MIRROR}|g\" \\"
            print "            /etc/apt/sources.list.d/debian.sources; \\"
            print "    fi"
            inserted = 1
            next
        }
        { print }
    ' vendor/muse2api/Dockerfile > vendor/muse2api/Dockerfile.tmp
    mv vendor/muse2api/Dockerfile.tmp vendor/muse2api/Dockerfile
fi

# Keep the pinned build metadata visible in the Compose file.
sed "s|BUILD_SHA: v[^ ]*|BUILD_SHA: $VERSION|; s|image: muse2api:[^ ]*|image: muse2api:$VERSION|" \
    docker-compose.yml > docker-compose.yml.tmp
mv docker-compose.yml.tmp docker-compose.yml

echo "已替换 vendor/muse2api，并更新 docker-compose.yml 中的版本标记。"
echo "请先审阅上游 API/README 的变化，再运行测试后重建："
echo "  docker compose build --no-cache muse2api tg-bot"
echo "  docker compose up -d"
echo "Bot 的接口适配由本项目维护；升级上游不保证自动兼容。"
