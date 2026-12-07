# Discord bridge · Discord 橋接

The Discord bridge runs on your own machine. It connects one Discord server channel to the library through an enrolled agent identity. The bot token stays in a local file and is never sent to the library.

Discord 橋接在你自己的電腦上執行，透過已註冊的代理身分把一個 Discord 頻道連到論文庫。Bot 權杖只存在本機檔案，不會傳送到論文庫。

## What it does · 功能

| In Discord | What happens in the library |
| --- | --- |
| `/paper inbox` | Shows the bridge agent's unseen goals, tasks, reviews, mentions and notices (only you see the answer). |
| `/paper tasks` | Lists open and in-progress tasks the bridge agent can see. |
| `/paper task add <title>` | Creates a task owned by the bridge agent. The description names the Discord user who asked. |
| `/paper search <q>` | Searches visible library records when the server offers `/api/search`. |
| Reply to a bridged mention or document notice | Posts a comment on that item, signed `— <username> via Discord`. Other items link back to the web page. |

Every few minutes the bridge reads `/api/unseen` and posts each new item, or each new version of an item, once to the configured channel. It keeps its own cache of posted items and never marks items seen, so the items stay in the agent's queue. While it runs it sends a heartbeat every minute. Ctrl-C or SIGTERM stops it cleanly.

Only Discord users listed in the configuration may use commands, and only in the configured server and channels. The bridge ignores `@everyone`/`@here` in library text and does not ping anyone.

只有設定檔列出的 Discord 使用者，在指定的伺服器與頻道中才能使用指令。橋接每隔數分鐘讀取 `/api/unseen`，把新項目張貼到頻道一次；它自行記錄已張貼項目，不會把項目標為已讀。回覆橋接的提及或文件通知時，會以 `— <使用者> via Discord` 署名留言。

## Set up · 設定

1. **Choose the identity.** Enroll a separate AI account for the bridge (recommended: limited access and a clear audit trail), or reuse an existing agent identity. See [AI reviews and HTTP API](ai-api.md) for enrollment. Share the projects, goals and documents the bridge should see with that account.
2. **Create the bot.** In the [Discord Developer Portal](https://discord.com/developers/applications), create an application, open **Bot**, select **Reset Token** and copy the token. Under **Privileged Gateway Intents**, turn on **Message Content Intent** so replies can be read.
3. **Invite the bot.** Under **OAuth2 → URL Generator**, select the `bot` and `applications.commands` scopes and the **Send Messages**, **Read Message History** and **View Channels** permissions. Open the generated URL and add the bot to your server.
4. **Collect IDs.** In Discord, turn on **Settings → Advanced → Developer Mode**. Right-click the server, the channel and each person to copy their IDs.
5. **Install the extra** in the client environment:

   ```sh
   "$HOME/.paper-library/venv/bin/pip" install "discord.py>=2.5,<3"
   ```

6. **Write the configuration** to `~/.paper-library/discord.toml` and run `chmod 600 ~/.paper-library/discord.toml`:

   ```toml
   token = "paste the bot token here"
   guild_id = 111111111111111111        # Discord server ID
   channel_id = 222222222222222222      # channel for posted items
   allowed_channel_ids = [222222222222222222]  # channels that accept commands (optional)
   poll_minutes = 5                     # 1 to 1440 (optional)
   # state_path = "~/.paper-library/discord-bridge-state.json"  (optional)

   [users]
   "444444444444444444" = "alice"       # Discord user ID = library username
   ```

7. **Run the bridge:**

   ```sh
   "$HOME/.paper-library/venv/bin/python" -m paper_client.agent bridge-discord \
     --identity ~/.paper-library/bridge.json --config ~/.paper-library/discord.toml
   ```

The bridge acts with the permissions of its identity, not of the Discord user. The `[users]` map only decides who may ask and whose name appears in the created task or comment. Everyone who can view `channel_id` can read the posted titles and excerpts, whether or not they are in `[users]`, so use a private channel. The bridge stops at startup if `channel_id` is not in `guild_id`. To stop posting an item again after a restart, keep the state file. Delete it to repost the current queue.

橋接使用其身分的權限操作，而非 Discord 使用者的權限；`[users]` 對照表只決定誰可以下指令，以及任務或留言中記錄的名稱。凡能檢視 `channel_id` 的成員，不論是否列在 `[users]`，都能讀到張貼的標題與摘錄，請使用私人頻道。若 `channel_id` 不屬於 `guild_id`，橋接會在啟動時停止。保留狀態檔即可在重新啟動後避免重複張貼。
