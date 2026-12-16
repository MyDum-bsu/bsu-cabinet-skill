#!/usr/bin/env bash
set -euo pipefail

if ! command -v uv >/dev/null; then
    echo 'Установите uv по инструкции https://docs.astral.sh/uv/getting-started/installation/ и повторите ./install.sh' >&2
    exit 1
fi

root=$(cd -- "$(dirname -- "$0")" && pwd -P)
bin="$HOME/.local/bin"
skills="$HOME/.agents/skills"
claude_skills="$HOME/.claude/skills"
commands=(bsu-auth bsu-http bsu-dump bsu-public)

# Resolve a forward alias lexically: its destination does not exist yet.
forward_alias() {
    local target part path=''
    local -a parts
    target=$(readlink "$claude_skills") || return 1
    [[ $target == /* ]] || target="$HOME/.claude/$target"
    IFS=/ read -r -a parts <<< "$target"
    for part in "${parts[@]}"; do
        case "$part" in
            ''|.) ;;
            ..) path=${path%/*} ;;
            *) path="$path/$part" ;;
        esac
    done
    [[ $path == "$skills" && ! -e "$skills" ]]
}

# 1. Validate all parents before creating even the first directory.
for p in "$HOME/.local" "$bin" "$HOME/.agents" "$skills" "$HOME/.claude" "$claude_skills"; do
    if [[ ! -d "$p" && ( -e "$p" || -L "$p" ) ]]; then
        if [[ $p == "$claude_skills" && -L $p ]] && forward_alias; then
            continue
        fi
        echo "Установка остановлена: вместо каталога $p найден файл или нерабочая ссылка." >&2
        exit 1
    fi
done

# 2. Refuse conflicts before uv sync, relinking or legacy cleanup.
for dest in "$bin"/bsu-{auth,http,dump,public} "$skills/bsu-cabinet" "$claude_skills/bsu-cabinet"; do
    if [[ -e "$dest" && ! -L "$dest" ]]; then
        echo "Установка остановлена: переместите существующий файл или каталог $dest." >&2
        if [[ $dest == */skills/bsu-cabinet ]]; then
            echo 'Для навыка из skills.sh выполните npx skills remove bsu-cabinet -g' >&2
        fi
        exit 1
    fi
done
uv_tool_dir=$(uv tool dir 2>/dev/null || true)
for cmd in "${commands[@]}" bsu-eval; do
    cmd_path="$bin/$cmd"
    [[ -L $cmd_path ]] || continue
    target=$(readlink "$cmd_path")
    [[ $target != "$root/bsu-cabinet/.venv/bin/"* ]] || continue
    if [[ $target == */mo-bsu-cabinet/* || ( -n $uv_tool_dir && $target == "$uv_tool_dir/"* ) ]]; then
        echo "Ссылкой $cmd_path управляет uv tool. Перед ./install.sh выполните uv tool uninstall mo-bsu-cabinet" >&2
        exit 1
    fi
done

# 3. Create the alias target first, then link both skills directly to the clone.
mkdir -p "$bin" "$skills"
if [[ ! -d "$claude_skills" ]]; then
    mkdir -p "$claude_skills"
fi
cd "$root/bsu-cabinet"
uv sync
for cmd in "${commands[@]}"; do
    ln -sfn "$PWD/.venv/bin/$cmd" "$bin/$cmd"
done
ln -sfn "$root/.agents/skills/bsu-cabinet" "$skills/bsu-cabinet"
ln -sfn "$root/.agents/skills/bsu-cabinet" "$claude_skills/bsu-cabinet"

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
