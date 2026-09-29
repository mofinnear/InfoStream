#!/bin/zsh
set -euo pipefail

DESKTOP_DIR="${0:A:h}"
ROOT_DIR="$DESKTOP_DIR/.."
BUILD_DIR="$DESKTOP_DIR/build"
APP_DIR="$BUILD_DIR/InfoStream.app"
MODULE_CACHE="${TMPDIR:-/tmp}/infostream-swift-module-cache"

mkdir -p "$BUILD_DIR" "$MODULE_CACHE"
rm -rf "$APP_DIR"
SERVER_DIR="$APP_DIR/Contents/Resources/server"
mkdir -p "$APP_DIR/Contents/MacOS" "$SERVER_DIR/data" "$SERVER_DIR/config"

swiftc \
  -swift-version 5 \
  -module-cache-path "$MODULE_CACHE" \
  -O \
  -framework Foundation \
  -framework AppKit \
  -framework WebKit \
  "$DESKTOP_DIR/native/main.swift" \
  -o "$APP_DIR/Contents/MacOS/InfoStream"

cp "$DESKTOP_DIR/packaging/Info.plist" "$APP_DIR/Contents/Info.plist"

# 把 Logo 作为程序资源嵌入，侧栏和程序资源使用同一份品牌图形。
ICON_SOURCE="$DESKTOP_DIR/assets/infostream-logo.png"
if [[ -f "$ICON_SOURCE" ]]; then
  cp "$ICON_SOURCE" "$APP_DIR/Contents/Resources/InfoStream.png"
fi

# 把服务端和网页一起放进 App，使程序可以在没有项目源码的 Mac 上启动。
cp "$ROOT_DIR/app.py" "$SERVER_DIR/app.py"
cp "$ROOT_DIR/import_candidate_pool.py" "$SERVER_DIR/import_candidate_pool.py"
cp "$ROOT_DIR/collect_rss_batch.py" "$SERVER_DIR/collect_rss_batch.py"
cp "$ROOT_DIR/content_rules.py" "$SERVER_DIR/content_rules.py"
cp -R "$ROOT_DIR/infostream" "$SERVER_DIR/infostream"
cp "$ROOT_DIR/config/default.json" "$SERVER_DIR/config/default.json"
cp -R "$ROOT_DIR/tools" "$SERVER_DIR/tools"
cp -R "$ROOT_DIR/static" "$SERVER_DIR/static"

# 清除文件提供器可能附加的元数据，并做本地 ad-hoc 签名，便于直接双击启动。
/usr/bin/xattr -cr "$APP_DIR" 2>/dev/null || true
/usr/bin/codesign --force --deep --sign - "$APP_DIR" >/dev/null 2>&1 || true

echo "已生成：$APP_DIR"
echo "启动方式：open \"$APP_DIR\""
