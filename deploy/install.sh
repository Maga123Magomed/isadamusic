#!/usr/bin/env bash
# Установка Isada Music Bot на Linux-сервер (Ubuntu/Debian) одной командой:
#   curl -fsSL https://raw.githubusercontent.com/Maga123Magomed/isadamusic/main/deploy/install.sh | bash
# Бот работает 24/7 как служба systemd: стартует при загрузке сервера,
# перезапускается при сбоях и раз в сутки (с обновлением yt-dlp).
set -euo pipefail

REPO="https://github.com/Maga123Magomed/isadamusic.git"
DIR="/opt/isadamusic"
SERVICE="isadamusic"
RUN_USER="$(id -un)"

echo "🎀 Устанавливаю Isada Music Bot..."

sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
    python3 python3-venv python3-pip ffmpeg git curl unzip ca-certificates >/dev/null

# Deno — нужен yt-dlp для YouTube
if ! command -v deno >/dev/null 2>&1; then
    echo "📦 Ставлю Deno..."
    curl -fsSL https://deno.land/install.sh | sudo DENO_INSTALL=/usr/local sh -s -- -y >/dev/null
fi

# Код бота
if [ -d "$DIR/.git" ]; then
    sudo git -C "$DIR" pull -q
else
    sudo git clone -q "$REPO" "$DIR"
fi
sudo chown -R "$RUN_USER":"$RUN_USER" "$DIR"

# Зависимости в отдельном окружении
python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install -q -U pip
"$DIR/.venv/bin/pip" install -q -r "$DIR/requirements.txt"

# Токен
if [ ! -s "$DIR/.env" ]; then
    read -rp "🔑 Вставь токен бота от @BotFather: " TOKEN </dev/tty
    printf 'BOT_TOKEN=%s\n' "$TOKEN" > "$DIR/.env"
    chmod 600 "$DIR/.env"
fi

# Подкачка на маленьких бесплатных серверах (1 ГБ памяти)
if [ "$(free -m | awk '/Mem:/{print $2}')" -lt 1500 ] && ! swapon --show | grep -q .; then
    echo "💾 Добавляю swap 1 ГБ..."
    sudo fallocate -l 1G /swapfile && sudo chmod 600 /swapfile
    sudo mkswap /swapfile >/dev/null && sudo swapon /swapfile
    echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

# Служба systemd
sudo tee /etc/systemd/system/$SERVICE.service >/dev/null <<UNIT
[Unit]
Description=Isada Music Bot (Telegram)
After=network-online.target
Wants=network-online.target

[Service]
User=$RUN_USER
WorkingDirectory=$DIR
Environment=PATH=$DIR/.venv/bin:/usr/local/bin:/usr/bin:/bin
ExecStartPre=-$DIR/.venv/bin/pip install -q -U "yt-dlp[default]"
ExecStart=$DIR/.venv/bin/python $DIR/bot.py
Restart=always
RestartSec=5
RuntimeMaxSec=1d

[Install]
WantedBy=multi-user.target
UNIT

sudo systemctl daemon-reload
sudo systemctl enable --now $SERVICE
sleep 15
if systemctl is-active --quiet $SERVICE; then
    echo "✅ Готово! Бот работает 24/7."
    echo "   Лог:          journalctl -u $SERVICE -f"
    echo "   Перезапуск:   sudo systemctl restart $SERVICE"
    echo "   Обновить бота: cd $DIR && git pull && sudo systemctl restart $SERVICE"
else
    echo "❌ Бот не запустился, смотри лог: journalctl -u $SERVICE -n 50"
    exit 1
fi
