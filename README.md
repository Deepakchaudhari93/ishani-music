# Ishani Music — Telegram Music Bot

Telegram music bot **@Ishanimusice_bot** — plays songs (audio + video) in group voice chats, with a rich player card, autoplay, BABY-style help panel, rotating help-button colours, and a VC-less mini-app room.

> **Private repo.** This repo contains the bot's real `.env` (bot token, API keys, MongoDB URI, Telegram string sessions) and `cookies.txt`. **Do NOT make this repo public.** If it ever leaks, rotate the bot token (BotFather `/revoke`), the API keys, and the string sessions immediately.

## What's inside

- `SHUKLAMUSIC/` — the bot code (Pyrogram + PyTgCalls). Includes all fixes: Ritesh-API-first song resolving (fast audio), autoplay with retry, rich player card, rotating help-panel colours, `/autoplay`, and the fast-play (no HEAD probe) patch.
- `.env` — real secrets (already filled in). Keep private.
- `cookies.txt` — YouTube cookies used by yt-dlp fallback.
- `config.py`, `start`, `requirements.txt`, `sample.env` — config + launcher.
- `strings/` — language files (English, Hindi, Arabic, Punjabi, Amharic, Russian, Tamil).

## VPS — first-time setup (Ubuntu)

```bash
# 1. System packages
sudo apt update && sudo apt install -y python3.10-venv python3-pip ffmpeg git tmux curl unzip

# 2. Node.js 22 (for the POT provider + yt-dlp JS runtime)
curl -fsSL https://deb.nodesource.com/setup_22.x | sudo -E bash -
sudo apt install -y nodejs
node -v   # v22.x

# 3. Cloudflare WARP (proxy on 127.0.0.1:40000, used by yt-dlp)
curl -fsSL https://pkg.cloudflareclient.com/pubkey.gpg | sudo gpg --yes --dearmor --output /usr/share/keyrings/cloudflare-warp-archive-keyring.gpg
echo "deb [arch=amd64 signed-by=/usr/share/keyrings/cloudflare-warp-archive-keyring.gpg] https://pkg.cloudflareclient.com/ $(lsb_release -cs) main" | sudo tee /etc/apt/sources.list.d/cloudflare-client.list
sudo apt update && sudo apt install -y cloudflare-warp
warp-cli register && warp-cli connect   # then set proxy mode if needed

# 4. Clone this repo to the VPS
git clone https://github.com/Deepakchaudhari93/ishani-music-bot.git ~/simmymusic
cd ~/simmymusic

# 5. Python virtual environment + dependencies
python3 -m venv venv
venv/bin/pip install -U pip
venv/bin/pip install -r requirements.txt
venv/bin/pip install -U yt-dlp

# 6. POT provider (bgutil, port 4416) — needed by yt-dlp
cd ~/simmymusic/pot-provider && npm install && cd ~/simmymusic
# (the `start` script launches it automatically)

# 7. Secrets — already in .env in this repo. If starting fresh, copy and fill:
# cp sample.env .env   # then edit BOT_TOKEN, API_ID, API_HASH, MONGO_DB_URI,
#                      # STRING_SESSION, MUSIC_API_KEY, LOGGER_ID, OWNER_ID
```

## VPS — run the bot

```bash
# Run in tmux session 'ishani' (NOT systemd). The `start` script launches
# the WARP proxy, the POT provider (port 4416), activates the venv and
# starts the bot.
tmux new-session -d -s ishani "cd ~/simmymusic && bash start"

# Check it started cleanly
tmux attach -t ishani        # Ctrl-B then D to detach
tail -n 30 ~/simmymusic/log.txt
ps aux | grep "[p]ython3 -m SHUKLAMUSIC"

# Restart after a code change
tmux kill-session -t ishani
tmux new-session -d -s ishani "cd ~/simmymusic && bash start"

# Stop
tmux kill-session -t ishani
```

## Update the bot from this repo

```bash
cd ~/simmymusic
git pull
tmux kill-session -t ishani
tmux new-session -d -s ishani "cd ~/simmymusic && bash start"
```

## Notes

- **Audio is fast** (Ritesh `/download` resolves in <1s). **Video (`/vplay`)** depends on the Ritesh video endpoint — if it returns 500, video won't play; audio still works.
- Autoplay is **in-memory**: it turns OFF on every bot restart — re-enable with `/autoplay on` while a song is playing.
- The VC-less mini-app room lives on a Cloudflare Worker (`ishani-music`), not in this repo. BotFather Web App URL and the bot menu button point to that Worker URL.
- Never commit a fresh `.env` to a public repo. This repo is private on purpose.
