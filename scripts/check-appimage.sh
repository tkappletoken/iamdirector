#!/usr/bin/env bash
# Runs the packaged AppImage's runtime on a clean Ubuntu 24.04 (only what that image ships) and checks the contents.
# The legacy arm64 runtime links to "libz.so" (a name only zlib1g-dev provides), so it cannot start there.
# Usage: check-appimage.sh <file.AppImage>   (CI on Linux; needs docker)
set -euo pipefail
app="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
chmod +x "${app}"
readelf -d "${app}" 2>/dev/null | grep NEEDED || echo "執行段不需要任何系統函式庫"
docker run --rm --network none -v "${app}:/app.AppImage:ro" ubuntu:24.04 bash -c '
  set -e
  cd /tmp
  /app.AppImage --appimage-extract >/dev/null
  test -x squashfs-root/iamdirector || { echo "AppImage 裡沒有 iamdirector 主程式"; exit 1; }
  grep -h "^Exec=" squashfs-root/*.desktop
  # Without user namespaces the launcher itself has to fall back to --no-sandbox
  grep -q "unshare -Ur true" squashfs-root/AppRun
' || { echo "::error::AppImage 在乾淨的 Ubuntu 24.04 上跑不起來或內容不對"; exit 1; }
echo "AppImage 正常：$(basename "${app}")"
