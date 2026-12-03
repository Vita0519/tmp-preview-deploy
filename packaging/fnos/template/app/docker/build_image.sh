#!/bin/bash
# 在 NAS 上构建 tmp-preview 镜像（应用中心不会替你构建）
# 用法：bash build_image.sh [源码目录，默认脚本同级的 src]
set -e

HERE=$(cd "$(dirname "$0")" && pwd)
SRC="${1:-$HERE/src}"

# 镜像名从同目录 compose 里取，别在这里再抄一份版本号 —— 抄过，然后就漂了。
# compose 里写的是 ${IMAGE_TAG:-x.y.z}，这里把变量语法剥掉还原成具体镜像名。
IMAGE=$(sed -n 's/^[[:space:]]*image:[[:space:]]*//p' "$HERE/docker-compose.yaml" 2>/dev/null | head -1 | tr -d '\r')
IMAGE=${IMAGE//\$\{IMAGE_TAG:-/}
IMAGE=${IMAGE%\}}
if [ -z "$IMAGE" ]; then
    IMAGE="crpi-27a0zrsrqt4nsutn.cn-shanghai.personal.cr.aliyuncs.com/vita0519/tmp_preview:local"
fi

if [ ! -f "$SRC/Dockerfile" ]; then
    echo "找不到 Dockerfile：$SRC/Dockerfile" >&2
    exit 1
fi

echo "构建 $IMAGE（源码：$SRC）"
docker build -t "$IMAGE" "$SRC"
echo "完成：docker image ls | grep tmp-preview"
