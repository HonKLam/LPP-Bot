# LPP Bot

Players earn **LPP** (Lams Paypack Points) when others upvote their builds and events in Discord,
and spend them on extra FTB Chunks claims and force-loaded chunks.

## Commands

| Command                | Who      | What it does                                                                                                                                          |
| ---------------------- | -------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| `/submit title image`  | everyone | Only in the submissions channel. A pop-up asks for an optional description, then the post appears with a ⬆️. Every ⬆️ from someone else = **+1 LPP**. |
| `/link mc_name`        | everyone | Links your Minecraft account. Needed before buying.                                                                                                   |
| `/points [member]`     | everyone | Shows a balance (only you see the answer).                                                                                                            |
| `/buy item [amount]`   | everyone | Claim chunk = 1 LPP, force-load chunk = 5 LPP. You must be online in Minecraft.                                                                       |
| `/bonus member amount` | admins   | Gives LPP (negative amounts take LPP away).                                                                                                           |

Balances also show in the Minecraft tab list. Purchases, bonuses and links are posted in the log channel.

---

## Step 1: Prepare the Minecraft server

1. Stop the server and add this to `server.properties`:

   ```
   enable-rcon=true
   rcon.port=25575
   rcon.password=<long random password>
   ```

   **Never open port 25575 in the firewall.** The bot talks to the server locally.

2. Start the server and run these once in the console (without `/`):

   ```
   scoreboard objectives add lpp dummy "LPP"
   scoreboard objectives setdisplay list lpp
   ```

3. Set low free limits so LPP matters, in `config/ftbchunks-world.snbt`
   (or `world/serverconfig/ftbchunks-world.snbt` for the final world):
   ```
   max_claimed_chunks: 25
   max_force_loaded_chunks: 0
   party_limit_mode: "sum"
   ```

## Step 2: Create the Discord bot

1. Go to https://discord.com/developers/applications → **New Application** → give it a name.
2. **Bot** → **Reset Token** → copy the token (you need it in step 4).
3. **OAuth2 → URL Generator**:
   - Scopes: `bot`, `applications.commands`
   - Bot permissions: **View Channels, Send Messages, Attach Files, Add Reactions**
4. Open the generated URL and add the bot to your Discord server.

## Step 3: Set up the Discord channels

1. Create two text channels, e.g. `#lpp-submissions` and `#lpp-log`.
2. Permissions for **both** channels (channel settings → Permissions):

   |           | View Channel | Send Messages | Add Reactions | Read Message History |
   | --------- | ------------ | ------------- | ------------- | -------------------- |
   | the bot   | ✅           | ✅            | ✅            | ✅                   |
   | @everyone | ✅           | ❌            | ✅            | ✅                   |

   In the submissions channel the bot also needs **Attach Files**.
   Players can still use `/submit` there; slash commands don't need "Send Messages".

3. Optional, keeps things tidy: Server Settings → **Integrations** → your bot →
   allow `/submit` only in `#lpp-submissions`, and block `/points`, `/buy`, `/link`, `/bonus` there.
   `/bonus` is already limited to people with **Manage Server**; you can change that here too.
4. Turn on Developer Mode (User Settings → Advanced), then copy these IDs (right-click → **Copy ID**):
   - your server icon → **GUILD_ID**
   - `#lpp-submissions` → **SUBMIT_CHANNEL_ID**
   - `#lpp-log` → **LOG_CHANNEL_ID**

## Step 4: Fill in the settings

```bash
cp .env.example .env
nano .env          # paste token, the three IDs and the RCON password
chmod 600 .env     # only you can read it
```

Keep `.env` private. Never share it or put it in the modpack.

## Step 5: Test on your own computer (optional)

With the Minecraft server running on the same computer (fish shell):

```fish
cd lpp-bot
python3 -m venv venv
source venv/bin/activate.fish
pip install -r requirements.txt
for line in (grep -v '^#' .env | grep '=')
    set -x (string split -m1 = $line)
end
python bot.py
```

It should print `Logged in as ...`. Quick test:

1. `/link <your name>` → `/bonus @you 10` → tab list in Minecraft shows 10.
2. While in Minecraft: `/buy claim 3` → claim limit goes up by 3.
3. `/submit` something and let a friend click ⬆️ → +1 for you.

Delete `lpp.db` afterwards if the real server should start with 0 points for everyone.

## Step 6: Run it on the VPS

The bot runs on the same VPS as the Minecraft server, as the `mc` user.

1. Copy the project from your computer (without test data or your local `.env`):
   ```bash
   rsync -av --exclude lpp.db --exclude .env --exclude venv lpp-bot/ mc@<VPS-IP>:~/lpp-bot/
   ```
2. On the VPS as **root**, install Python's venv tool once:
   ```bash
   apt install -y python3-venv
   ```
3. As **mc**, install the bot and create `.env` (step 4):
   ```bash
   cd ~/lpp-bot
   python3 -m venv venv
   venv/bin/pip install -r requirements.txt
   cp .env.example .env && nano .env && chmod 600 .env
   ```
4. As **root**, create `/etc/systemd/system/lpp-bot.service`:
   ```
   [Unit]
   Description=LPP bot
   After=network-online.target

   [Service]
   User=mc
   WorkingDirectory=/home/mc/lpp-bot
   EnvironmentFile=/home/mc/lpp-bot/.env
   ExecStart=/home/mc/lpp-bot/venv/bin/python bot.py
   Restart=always

   [Install]
   WantedBy=multi-user.target
   ```
5. Start it, and make it start after every reboot:
   ```bash
   systemctl enable --now lpp-bot
   journalctl -u lpp-bot -f      # live log; Ctrl+C to leave
   ```

**Updating the bot later:** copy the new `bot.py` to `~/lpp-bot/`, then `systemctl restart lpp-bot` (as root).

---

## Troubleshooting

| Problem                              | Fix                                                                                                        |
| ------------------------------------ | ---------------------------------------------------------------------------------------------------------- |
| Commands don't show up               | Check `GUILD_ID`, that the bot was invited with `applications.commands`, then reload Discord (Cmd/Ctrl+R). |
| "Server is offline"                  | Minecraft server running? RCON enabled? `RCON_PASSWORD` the same as `rcon.password`?                       |
| "You have to be online in Minecraft" | Join the server, then `/buy` again. Nothing was spent.                                                     |
| Nothing appears in `#lpp-log`        | Give the bot View Channel + Send Messages there. Purchases still work without the log.                     |
| "Something went wrong"               | Look at the bot's log (`journalctl -u lpp-bot -f` on the VPS).                                             |

## Good to know

- Points are stored in `lpp.db`. Back it up together with the world.
- `/buy` takes the points first and **refunds them automatically** if anything fails. Double-clicking can't spend twice.
- Only ⬆️ counts. Other emojis, self-votes and the bot's own ⬆️ are ignored. Upvotes are not posted anywhere.
- Known limits (fix with `/bonus` if needed):
  - Upvotes given or removed while the bot is offline aren't counted.
  - Deleting a submission doesn't take back points it already earned.
  - If people remove their upvotes after the points were spent, a balance can go negative.
