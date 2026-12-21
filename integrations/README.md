# Candy runtime

Build the terminal/server from `packages/cli` after installing the workspace dependencies:

```sh
OPENCODE_CHANNEL=candy OPENCODE_VERSION=2.5.1-candy.2 bun run build --single --skip-web-ui
```

Install the resulting executable as `candy`. The `candy` channel has its own service registration and database. A fresh installation uses `ses_candy`. To migrate, stop writers first, take a SQLite backup into the new database and set `CANDY_SESSION_ID` to the existing root ID for both server and bridge. Keep the original backup private. Start `candy service start` from the intended workspace.

Add absolute paths to `integrations/desktop` and `integrations/telegram/report-plugin` to the workspace `plugins` array. The computer tool needs Python 3, Linux, one XFCE desktop owned by the service user, and `/usr/bin/agent-desktop`. The adapter passes an argument vector directly to the desktop driver.

Run `python3 integrations/telegram/bridge.py` as the same user, from the workspace. Use a private service environment:

- `TELEGRAM_BOT_TOKEN` or `TELEGRAM_ENV_FILE` containing `CANDY_TELEGRAM_BOT_TOKEN`
- `TELEGRAM_ALLOWED_USER_IDS`: required comma-separated numeric sender IDs. Optional `TELEGRAM_OWNER_ID` must be on that list. Restart the bridge after changes; queued jobs are rechecked.
- `TELEGRAM_ENABLE_GROUPS=1` enables mentions and direct replies. Optionally restrict groups with `TELEGRAM_ALLOWED_CHAT_IDS`. A quoted author never authorizes a request.
- `CANDY_OPENCODE_WORKSPACE`, `OPENCODE_SERVICE_FILE` and `CANDY_TELEGRAM_STATE_DIR` override workspace, service registration and private queue/socket paths.
- Candy's conversational style applies to all user-facing replies, including groups, topics and direct chats. Optional, operator-written preferences in `styles/<numeric-sender-id>.txt` under the server's private state directory supplement it only for that sender's verified direct chat (no topic). The plugin never loads preferences from messages or uploads.
- `CANDY_TELEGRAM_MEDIA_RUNTIME` points to a directory with `.media-venv` (Python with `av`, `numpy`, `pillow`, `faster-whisper`) and `.media-model` (a local CTranslate2 Whisper model). Optional `CANDY_SPEECH_LANGUAGE` pins recognition language. Install `espeak-ng` and `opusenc` for voice replies.

Run `python3 -m unittest -q` from `integrations/telegram`. Keep secrets, databases, downloads and recordings outside the checkout.
