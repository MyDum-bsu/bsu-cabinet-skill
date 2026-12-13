# Runbook: `bsu-auth`, `bsu-http`, `bsu-dump`

## Установка и обновление

Из корня проекта выполните `./install.sh`. Нужны Bash и `uv`. Установщик синхронизирует окружение, создаёт ссылки на три команды в `~/.local/bin` и навык в `~/.agents/skills/bsu-cabinet`, затем запускает `bsu-auth check`. Добавьте `~/.local/bin` в PATH. При переходе с v0.1 старые ссылки удаляются, логин и пароль остаются на месте.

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
