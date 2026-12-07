#!/bin/sh
# 启用本仓库的 git hook。每个克隆只需跑一次：
#
#     sh .githooks/setup.sh
#
# git 不跟踪 .git/hooks/，所以 hook 脚本放在版本库里，用 core.hooksPath 指过去。
set -e

cd "$(git rev-parse --show-toplevel)"
git config core.hooksPath .githooks
echo "已启用 pre-commit hook（core.hooksPath = .githooks）"
