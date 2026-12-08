#!/bin/sh
# 把 wmcl 装成可直接输入的命令：ln -s 到 ~/.local/bin
#   ./install.sh              装到 ~/.local/bin
#   WMCL_BIN_DIR=/usr/local/bin sudo -E ./install.sh
# 卸载：rm "$WMCL_BIN_DIR/wmcl"（默认 ~/.local/bin/wmcl）
set -e

ROOT=$(cd "$(dirname "$0")" && pwd)
BIN=${WMCL_BIN_DIR:-$HOME/.local/bin}

command -v python3 >/dev/null 2>&1 || { echo "需要 python3（3.10+）" >&2; exit 1; }
chmod +x "$ROOT/bin/wmcl"
mkdir -p "$BIN"
ln -sf "$ROOT/bin/wmcl" "$BIN/wmcl"

echo "已安装：$BIN/wmcl → $ROOT/bin/wmcl"
case ":$PATH:" in
    *":$BIN:"*) ;;
    *)
        echo
        echo "注意：$BIN 不在 PATH 里，加一行到 shell 配置（bash 用 ~/.bashrc，zsh 用 ~/.zshrc）："
        echo "  export PATH=\"$BIN:\$PATH\""
        ;;
esac
echo
"$BIN/wmcl" --version
