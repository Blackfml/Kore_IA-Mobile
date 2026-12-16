#!/data/data/com.termux/files/usr/bin/sh
set -eu

prefix="${PREFIX:-/data/data/com.termux/files/usr}"
rm -f "$prefix/bin/kore-mobile" "$HOME/.termux/boot/kore-mobile"
echo "Launcher e hook de boot removidos. Dados preservados em ~/.local/share/Kore e no diretório do OpenCode."
