#!/usr/bin/env bash
set -euo pipefail

if ! command -v uv >/dev/null; then
    echo 'Установите uv по инструкции https://docs.astral.sh/uv/getting-started/installation/ и повторите ./install.sh' >&2
    exit 1
fi

root=$(cd -- "$(dirname -- "$0")" && pwd -P)
home="${HOME%/}"
bin="$home/.local/bin"
skills="$home/.agents/skills"
claude_skills="$home/.claude/skills"
commands=(bsu-auth bsu-http bsu-dump bsu-public)

# Only the directories created in phase 3 may be missing on the alias route.
forward_alias() {
    local target parent part path='' missing=''
    local -a parts
    target=$(readlink "$claude_skills") || return 1
    if [[ $target != /* ]]; then
        parent=$(cd -P -- "$(dirname "$claude_skills")" && pwd -P) || return 1
        target="$parent/$target"
    fi
    IFS=/ read -r -a parts <<< "$target"
    for part in "${parts[@]}"; do
        [[ -n $part && $part != . ]] || continue
        if [[ -z $missing && -d "$path/$part" ]]; then
            path="$path/$part"
        else
            # A missing directory cannot be traversed, even to get back via '..'.
            missing="$missing/$part"
        fi
    done
    [[ ! -e $skills && (
        ( $missing == /.agents/skills && ${path:-/} -ef ${home:-/} ) ||
        ( $missing == /skills && ${path:-/} -ef "$home/.agents" )
    ) ]]
}

# 1. Validate all parents before creating even the first directory.
for p in "$home/.local" "$bin" "$home/.agents" "$skills" "$home/.claude" "$claude_skills"; do
    if [[ ! -d "$p" && ( -e "$p" || -L "$p" ) ]]; then
        if [[ $p == "$claude_skills" && -L $p ]] && forward_alias; then
            continue
        fi
        echo "Установка остановлена: вместо каталога $p найден файл или нерабочая ссылка." >&2
        exit 1
    fi
done

# 2. Refuse conflicts before uv sync, relinking or legacy cleanup.
check_destination() {
    local dest=$1 target
    if [[ -e "$dest" && ! -L "$dest" ]]; then
        echo "Установка остановлена: переместите существующий файл или каталог $dest." >&2
        if [[ $dest == */skills/bsu-cabinet ]]; then
            echo 'Для навыка из skills.sh выполните npx skills remove bsu-cabinet -g' >&2
        fi
        exit 1
    fi
    [[ -L $dest ]] || return 0
    target=$(readlink "$dest")
    if [[ $target == "$root/bsu-cabinet/.venv/bin/"* || $target == "$root/.agents/skills/bsu-cabinet" ]]; then
        return 0
    fi
    if [[ $target == */mo-bsu-cabinet/* || ( -n $uv_tool_dir && $target == "$uv_tool_dir/"* ) ]]; then
        echo "Ссылкой $dest управляет uv tool. Перед ./install.sh выполните uv tool uninstall mo-bsu-cabinet" >&2
        exit 1
    fi
}

check_destinations() {
    local cmd
    uv_tool_dir=$(uv tool dir 2>/dev/null || true)
    uv_tool_dir="${uv_tool_dir%/}"
    for cmd in "${commands[@]}"; do
        check_destination "$bin/$cmd"
    done
    # bsu-eval is an ownership signal, not a link we publish.
    if [[ -L "$bin/bsu-eval" ]]; then
        check_destination "$bin/bsu-eval"
    fi
    check_destination "$skills/bsu-cabinet"
    check_destination "$claude_skills/bsu-cabinet"
}

publish_link() {
    local target=$1 dest=$2 existing
    check_destination "$dest"
    if [[ -L "$dest" ]]; then
        existing=$(readlink "$dest")
        if [[ $existing == "$target" ]]; then
            return 0
        fi
        unlink "$dest"
    fi
    ln -sn "$target" "$dest"
}

check_destinations

# 3. Create the alias target first, then link both skills directly to the clone.
mkdir -p "$bin" "$skills"
if [[ ! -d "$claude_skills" ]]; then
    mkdir -p "$claude_skills"
fi
cd "$root/bsu-cabinet"
uv sync
check_destinations
for cmd in "${commands[@]}"; do
    publish_link "$PWD/.venv/bin/$cmd" "$bin/$cmd"
done
publish_link "$root/.agents/skills/bsu-cabinet" "$skills/bsu-cabinet"
publish_link "$root/.agents/skills/bsu-cabinet" "$claude_skills/bsu-cabinet"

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
