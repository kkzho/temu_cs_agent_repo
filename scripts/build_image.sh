#!/usr/bin/env bash
# 从一个 Git 提交构建镜像。用法：
#   scripts/build_image.sh                    当前提交，版本号取自 app/version.py
#   scripts/build_image.sh v1.0.1 1.0.1       旧版本，给回滚演练用
#
# 为什么不直接 docker build .：那样会把没提交的改动也打进去，事后说不清镜像里是什么。
# 这里把提交内容直接传给 docker，不经过工作目录，也不产生临时文件。
# 1.0.x 没有 Dockerfile 和依赖锁文件，构建时借用当前目录里的，代码仍然是旧提交的。
set -euo pipefail
cd "$(dirname "$0")/.."

ref=${1:-HEAD}
version=${2:-$(git show "$ref:app/version.py" | sed -n 's/^__version__ = "\(.*\)"/\1/p')}
sha=$(git rev-parse --short=12 "$ref^{commit}")

borrow=()
for f in Dockerfile .dockerignore requirements.lock; do
  git cat-file -e "$ref:$f" 2>/dev/null || borrow+=("--add-file=$f")
done

# DOCKER_BUILD_ARGS：公司网络需要代理时，从外面传额外参数
git archive --format=tar ${borrow[@]+"${borrow[@]}"} "$ref" |
  docker build --build-arg "GIT_SHA=$sha" --build-arg "VERSION=$version" ${DOCKER_BUILD_ARGS:-} \
    -t "temu-cs-agent:$version" -
echo "已构建 temu-cs-agent:$version（提交 $sha）"
