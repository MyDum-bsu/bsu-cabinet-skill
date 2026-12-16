#!/usr/bin/env bash
set -euo pipefail

if ! command -v uv >/dev/null; then
    echo 'Установите uv по инструкции https://docs.astral.sh/uv/getting-started/installation/ и повторите ./install.sh' >&2
    exit 1
fi

root=$(cd -- "$(dirname -- "$0")" && pwd -P)
bin="$HOME/.local/bin"
skills="$HOME/.agents/skills"
commands=(bsu-auth bsu-http bsu-dump bsu-public)
mkdir -p "$bin" "$skills"

for dest in "$bin"/bsu-{auth,http,dump,public} "$skills/bsu-cabinet"; do
    if [[ -e "$dest" && ! -L "$dest" ]]; then
        echo "Установка остановлена. На месте ссылки уже есть файл или каталог $dest" >&2
        exit 1
    fi
done

cd "$root/bsu-cabinet"
uv sync
for cmd in "${commands[@]}"; do
    ln -sfn "$PWD/.venv/bin/$cmd" "$bin/$cmd"
done
ln -sfn "$root/.agents/skills/bsu-cabinet" "$skills/bsu-cabinet"

# v0.1 cleanup. Leave regular files, directories and link targets untouched.
for old in "$bin"/bsu-{browser,cabinet} "$skills"/bsu-cabinet-{login,individual-plan,lesson-card}; do
    if [[ -L "$old" ]]; then
        unlink "$old"
    fi
done

if [[ ":$PATH:" != *":$bin:"* ]]; then
    echo 'Добавьте команды в PATH в текущем терминале и в профиле оболочки'
    echo 'export PATH="$HOME/.local/bin:$PATH"'
fi
if "$bin/bsu-auth" check >/dev/null; then
    echo 'Готово. Сессия активна!'
else
    echo 'Для входа выполните'
    echo 'bsu-auth setup'
fi
