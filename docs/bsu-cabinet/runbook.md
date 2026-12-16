# Работа с `bsu-auth`, `bsu-http`, `bsu-dump` и `bsu-public`

## Установка и обновление

Нужны Git и [uv](https://docs.astral.sh/uv/getting-started/installation/).

**Без клона (Linux / macOS / Windows).** Для любого агента выполните `npx skills add MyDum-bsu/bsu-cabinet-skill -g`. Альтернатива для Claude Code без Node.js: `/plugin marketplace add MyDum-bsu/bsu-cabinet-skill`, затем `/plugin install bsu-cabinet@bsu-cabinet-skill`. Не запускайте `./install.sh` из кэша плагина. Установите CLI отдельно:

```bash
uv tool install "git+https://github.com/MyDum-bsu/bsu-cabinet-skill.git#subdirectory=bsu-cabinet"
uv tool update-shell
```

Откройте новый терминал или обновите `PATH` в текущем:

- Linux / macOS / WSL2: `export PATH="$(uv tool dir --bin):$PATH"`
- Windows PowerShell: `$env:Path = "$(uv tool dir --bin);$env:Path"`

Проверьте `bsu-public sources --markdown` и `bsu-auth --help`. Обновление CLI: `uv tool upgrade mo-bsu-cabinet`.

**Из клона (Linux / macOS / WSL2).** В Bash выполните `export PATH="$HOME/.local/bin:$PATH"`, затем `./install.sh` из корня клона. Для обновления — `git pull --ff-only && ./install.sh`. Установщик синхронизирует окружение, создаёт ссылки на четыре команды в `~/.local/bin` и на навык в `~/.agents/skills/bsu-cabinet` и `~/.claude/skills/bsu-cabinet`, затем запускает `bsu-auth check`. При переходе с v0.1 старые ссылки удаляются, логин и пароль остаются на месте.

**Смена способа установки.** Установщик проверяет конфликты до синхронизации и не заменяет обычные файлы, каталоги и ссылки `uv tool`.

- CLI: перед `./install.sh` удалите установку `uv tool` командой `uv tool uninstall mo-bsu-cabinet`. Для обратного перехода удалите только проверенные ссылки на клон `~/.local/bin/bsu-{auth,http,dump,public}`, затем выполните `uv tool install` выше.
- Навык: для перехода с `npx skills add -g` на клон выполните `npx skills remove bsu-cabinet -g`. Собственные копии навыка заранее переместите из каталогов назначения.

## Публичные данные без входа

Откройте [справочник источников](public-sources.md) или выполните `bsu-public sources --markdown`. Для обработки без сети используйте `bsu-public sources` (JSON). Расписание и программы можно проверить до входа по SMS.

```bash
bsu-public schedule-index
bsu-public schedule-find --year 2026-2027 --course 2 --semester 3 --teacher "$TEACHER"
bsu-public elib-search --community fpmi --type syllabus --query "Методы трансляций"
bsu-public elib-item 123456789/328835 --extract-pdf --max-pdf-pages 3 --max-pdf-chars 4000
```

Задайте `TEACHER` локально по книге. Для дат добавьте границы из графика ФПМИ по [руководству для КАР](lesson-card-guide.md). Для [индивидуального плана](individual-plan-guide.md) сверьте программу с ШТ через `bsu-dump xlsx "$FILE"`.

Проверяйте `status` и `issues` в JSON. При `blocked` (код 2) устраните причину блокировки, при `partial` (код 3) проверьте, каких данных не хватает. Для обновления кэша `~/.bsu-cabinet/cache/public/` добавьте `--no-cache` к сетевой команде. Если путь к кэшу попадает в Git, в том числе через символьную ссылку, дисковый кэш отключается.

## Первый вход

Запустите `bsu-auth setup`. Введите данные кабинета на локальной странице и подтвердите вход четырьмя цифрами из SMS. Дождитесь сообщения «Сессия активна!». Сервер слушает только `127.0.0.1` и закрывается после входа или пяти минут бездействия.

- `bsu-auth setup --no-browser --port 0` выводит адрес со свободным портом без запуска браузера. Открывайте его на том же компьютере.
- Если системное хранилище недоступно, разблокируйте его и повторите настройку.
- Для повторного входа с сохранёнными данными достаточно `bsu-auth login`.

## Работа через терминал

```bash
read -r -p "Логин БГУ: " LOGIN_BSU
bsu-auth creds "$LOGIN_BSU"                  # пароль вводится скрыто
bsu-auth check                              # проверить сохранённую cookie-сессию (~100 мс)
bsu-auth login --sms manual                 # прямой HTTP-вход + ручной 4-значный SMS
# bsu-auth login --sms adb --adb-serial "$SERIAL"  # авто-SMS только с явно выбранного телефона

umask 077
mkdir -p ~/.bsu-cabinet/live
bsu-http get /Teacher/PersonalPlan --out ~/.bsu-cabinet/live/plan.html
bsu-dump html ~/.bsu-cabinet/live/plan.html > ~/.bsu-cabinet/live/plan.json

# Запись заблокирована без --apply; с --apply автоматически перечитывает GET и пишет ~/.bsu-cabinet/audit.jsonl
bsu-http post Teacher/PersonalPlanSaveTable --data-file ~/.bsu-cabinet/payload.json --apply
```

## Безопасность

- Все локальные данные (`cookies.json`, `login`, `audit.jsonl`, `live/`) хранятся строго в `~/.bsu-cabinet/` (`chmod 600`/`700`), вне Git.
- Локальный системный прокси игнорируется по умолчанию (для включения прокси задай `BSU_USE_PROXY=1`).
