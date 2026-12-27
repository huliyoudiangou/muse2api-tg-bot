#!/usr/bin/env bash
# Safely integrate an official Muse2API release tag while preserving local patches.
# Uses a 3-way merge per file: pristine old tag (base) -> local vendor -> new tag.
# Depends only on bash, curl, tar and git (no Python interpreter needed).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

VERSION="${1:-}"
if [ -z "$VERSION" ]; then
    echo "用法：$0 <muse2api 正式版标签，例如 v1.6.21>" >&2
    exit 1
fi
case "$VERSION" in
    v*) ;;
    *) echo "标签应以 v 开头（例如 v1.6.21）。" >&2; exit 1 ;;
esac

BASE_VER="$(sed -n 's/.*"version":[[:space:]]*"\([^"]*\)".*/\1/p' vendor/muse2api/version.json | head -n1)"
if [ -z "$BASE_VER" ]; then
    echo "无法从 vendor/muse2api/version.json 读取当前内置版本。" >&2
    exit 1
fi
BASE_TAG="v${BASE_VER#v}"
echo "准备从 $BASE_TAG 升级至 $VERSION（三方合并，保留本地补丁）..."

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

fetch_tag() {
    local tag="$1" out="$2"
    if [ -n "${UPSTREAM_CACHE_DIR:-}" ] && [ -f "$UPSTREAM_CACHE_DIR/$tag.tar.gz" ]; then
        cp "$UPSTREAM_CACHE_DIR/$tag.tar.gz" "$out"
        return 0
    fi
    curl -fL --retry 3 --connect-timeout 15 "https://codeload.github.com/czg86389-hub/muse2api/tar.gz/refs/tags/$tag" -o "$out"
}

fetch_tag "$BASE_TAG" "$TMP/base.tar.gz"
fetch_tag "$VERSION" "$TMP/target.tar.gz"
mkdir -p "$TMP/base" "$TMP/target"
tar -xzf "$TMP/base.tar.gz" -C "$TMP/base" --strip-components=1
tar -xzf "$TMP/target.tar.gz" -C "$TMP/target" --strip-components=1
BASE_DIR="$TMP/base"
TARGET_DIR="$TMP/target"
MERGED_DIR="$TMP/merged"

if [ ! -f "$TARGET_DIR/Dockerfile" ] || [ ! -f "$TARGET_DIR/version.json" ]; then
    echo "下载内容不像 Muse2API 发布包，已中止。" >&2
    exit 2
fi

# Work on a staging copy; never touch vendor/muse2api until every merge succeeds.
cp -a vendor/muse2api "$MERGED_DIR"
# Normalise CRLF (Windows checkout or tar archive) to LF so line endings never cause false conflicts.
find "$BASE_DIR" "$MERGED_DIR" "$TARGET_DIR" -type f -exec sed -i 's/\r$//' {} +

{
    (cd "$BASE_DIR" && find . -type f)
    (cd "$MERGED_DIR" && find . -type f)
    (cd "$TARGET_DIR" && find . -type f)
} | sort -u > "$TMP/all_files.txt"

CONFLICTS=0
while IFS= read -r line; do
    rel="${line#./}"
    bp="$BASE_DIR/$rel"
    lp="$MERGED_DIR/$rel"
    tp="$TARGET_DIR/$rel"

    has_b=0; [ -f "$bp" ] && has_b=1
    has_l=0; [ -f "$lp" ] && has_l=1
    has_t=0; [ -f "$tp" ] && has_t=1

    same_lb=0
    if [ "$has_b" = 1 ] && [ "$has_l" = 1 ] && cmp -s "$bp" "$lp"; then same_lb=1; fi
    same_tb=0
    if [ "$has_t" = 1 ] && [ "$has_b" = 1 ] && cmp -s "$tp" "$bp"; then same_tb=1; fi

    if [ "$same_lb" = 1 ]; then
        # Untouched by us (or local-only file absent from base): match upstream target.
        if [ "$has_t" = 1 ]; then
            mkdir -p "$(dirname "$lp")"
            cp "$tp" "$lp"
        elif [ "$has_b" = 1 ]; then
            rm -f "$lp"
        fi
    elif [ "$same_tb" = 1 ]; then
        # Changed only locally (including Dockerfile CMD and local tests): keep ours.
        continue
    else
        # Changed on both sides: 3-way merge into temp files.
        mkdir -p "$(dirname "$lp")"
        tmp_l="$TMP/l.tmp"; tmp_b="$TMP/b.tmp"; tmp_t="$TMP/t.tmp"
        if [ "$has_l" = 1 ]; then cp "$lp" "$tmp_l"; else : > "$tmp_l"; fi
        if [ "$has_b" = 1 ]; then cp "$bp" "$tmp_b"; else : > "$tmp_b"; fi
        if [ "$has_t" = 1 ]; then cp "$tp" "$tmp_t"; else : > "$tmp_t"; fi
        if git merge-file -L local -L base -L upstream -p "$tmp_l" "$tmp_b" "$tmp_t" > "$TMP/out.tmp" \
            && ! grep -q '^<<<<<<<' "$TMP/out.tmp"; then
            cp "$TMP/out.tmp" "$lp"
        else
            echo "合并冲突：$rel" >&2
            CONFLICTS=1
        fi
    fi
done < "$TMP/all_files.txt"

if [ "$CONFLICTS" != 0 ]; then
    echo "存在合并冲突，已中止且未修改 vendor/muse2api。请手工处理后再运行。" >&2
    exit 3
fi

# Commit staging changes only after all merges succeeded.
rm -rf vendor/muse2api
cp -a "$MERGED_DIR" vendor/muse2api

sed "s|BUILD_SHA: v[^ ]*|BUILD_SHA: $VERSION|; s|image: muse2api:[^ ]*|image: muse2api:${VERSION#v}|" \
    docker-compose.yml > docker-compose.yml.tmp
mv docker-compose.yml.tmp docker-compose.yml

echo "已完成三方合并：vendor/muse2api -> $VERSION，并更新了 docker-compose.yml 版本标记。"
echo "请务必先跑测试确认本地补丁行为未被上游新逻辑破坏："
echo "  pytest -q"
echo "  python vendor/muse2api/tests/test_video_late_attachment.py"
echo "  python vendor/muse2api/tests/test_chat_turn_stream.py"
echo "确认无误后再重建：docker compose up -d --build"
