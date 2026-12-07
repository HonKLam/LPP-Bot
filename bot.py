"""LPP bot: upvotes in a Discord channel -> points -> FTB Chunks claims/force-loads via RCON."""

import asyncio
import os
import re
import socket
import sqlite3
import struct
import traceback

import discord
from discord import app_commands

TOKEN = os.environ["DISCORD_TOKEN"]
SUBMIT_CHANNEL_ID = int(os.environ["SUBMIT_CHANNEL_ID"])
GUILD_ID = int(os.environ["GUILD_ID"])
LOG_CHANNEL_ID = int(os.environ["LOG_CHANNEL_ID"])
RCON_HOST = os.environ.get("RCON_HOST", "127.0.0.1")
RCON_PORT = int(os.environ.get("RCON_PORT", "25575"))
RCON_PASSWORD = os.environ["RCON_PASSWORD"]
DB_PATH = os.environ.get("DB_PATH", "lpp.db")

UPVOTE = "⬆️"
PRICES = {"claim": 1, "forceload": 5}
FTB_COMMANDS = {
    "claim": "ftbchunks admin extra_claim_chunks {name} add {amount}",
    "forceload": "ftbchunks admin extra_force_load_chunks {name} add {amount}",
}
MC_NAME = re.compile(r"^[A-Za-z0-9_]{3,16}$")

db = sqlite3.connect(DB_PATH)
db.execute(
    "CREATE TABLE IF NOT EXISTS players ("
    "discord_id INTEGER PRIMARY KEY, mc_name TEXT UNIQUE, points INTEGER NOT NULL DEFAULT 0)"
)
db.execute(
    "CREATE TABLE IF NOT EXISTS submissions (message_id INTEGER PRIMARY KEY, author_id INTEGER NOT NULL)"
)


# --- RCON (Minecraft's remote console protocol) ---


def _packet(req_id, kind, body):
    data = struct.pack("<ii", req_id, kind) + body.encode() + b"\x00\x00"
    return struct.pack("<i", len(data)) + data


def _recv_exact(sock, n):
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise ConnectionError("RCON connection closed")
        data += chunk
    return data


def _read(sock):
    length = struct.unpack("<i", _recv_exact(sock, 4))[0]
    data = _recv_exact(sock, length)
    req_id, _ = struct.unpack("<ii", data[:8])
    return req_id, data[8:-2].decode(errors="replace")


def rcon_sync(command):
    with socket.create_connection((RCON_HOST, RCON_PORT), timeout=5) as sock:
        sock.sendall(_packet(1, 3, RCON_PASSWORD))
        if _read(sock)[0] == -1:
            raise ConnectionRefusedError("RCON password rejected")
        sock.sendall(_packet(2, 2, command))
        return _read(sock)[1]


async def rcon(command):
    return await asyncio.to_thread(rcon_sync, command)


# --- Points ---


def get_player(discord_id):
    return db.execute(
        "SELECT mc_name, points FROM players WHERE discord_id = ?", (discord_id,)
    ).fetchone() or (None, 0)


async def add_points(discord_id, amount):
    db.execute(
        "INSERT INTO players (discord_id, points) VALUES (?, ?) "
        "ON CONFLICT(discord_id) DO UPDATE SET points = points + excluded.points",
        (discord_id, amount),
    )
    db.commit()
    await sync_scoreboard(discord_id)
    return get_player(discord_id)[1]


async def sync_scoreboard(discord_id):
    mc_name, points = get_player(discord_id)
    if mc_name:
        try:
            await rcon(f"scoreboard players set {mc_name} lpp {points}")
        except OSError:
            pass  # server offline; resync_loop catches up later


async def resync_loop():
    """Every 5 minutes, push all balances to the scoreboard (fixes changes made while the server was down)."""
    while True:
        await asyncio.sleep(300)
        try:
            for mc_name, points in db.execute(
                "SELECT mc_name, points FROM players WHERE mc_name IS NOT NULL"
            ).fetchall():
                await rcon(f"scoreboard players set {mc_name} lpp {points}")
        except OSError:
            pass  # server offline, try again next round


# --- Discord ---

client = discord.Client(intents=discord.Intents.default())
tree = app_commands.CommandTree(client)


async def log(text):
    try:
        channel = client.get_channel(LOG_CHANNEL_ID) or await client.fetch_channel(
            LOG_CHANNEL_ID
        )
        await channel.send(text, allowed_mentions=discord.AllowedMentions.none())
    except discord.DiscordException as e:
        print(f"Could not write to the log channel: {e!r}")


async def handle_vote(payload, delta):
    if str(payload.emoji) != UPVOTE or payload.user_id == client.user.id:
        return
    row = db.execute(
        "SELECT author_id FROM submissions WHERE message_id = ?", (payload.message_id,)
    ).fetchone()
    if row is None or row[0] == payload.user_id:
        return  # not a /submit post, or a self-vote
    await add_points(row[0], delta)


@client.event
async def on_raw_reaction_add(payload):
    await handle_vote(payload, 1)


@client.event
async def on_raw_reaction_remove(payload):
    await handle_vote(payload, -1)


class SubmitDescription(discord.ui.Modal, title="Describe your submission"):
    """Pop-up with a multi-line text box, so descriptions can have paragraphs."""

    description = discord.ui.TextInput(
        label="Description (optional)",
        style=discord.TextStyle.paragraph,
        placeholder="Describe your submission",
        required=False,
        max_length=1500,
    )

    def __init__(self, submission_title, image):
        super().__init__(timeout=900)
        self.submission_title = submission_title
        self.image = image

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        text = f"## {self.submission_title}\n-# by {interaction.user.mention}"
        if self.description.value.strip():
            text += f"\n{self.description.value.strip()}"
        channel = client.get_channel(SUBMIT_CHANNEL_ID) or await client.fetch_channel(
            SUBMIT_CHANNEL_ID
        )
        message = await channel.send(
            text,
            file=await self.image.to_file(),
            allowed_mentions=discord.AllowedMentions.none(),
        )
        db.execute(
            "INSERT INTO submissions (message_id, author_id) VALUES (?, ?)",
            (message.id, interaction.user.id),
        )
        db.commit()
        await message.add_reaction(UPVOTE)
        await interaction.followup.send(f"Posted! {message.jump_url}")

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        await on_command_error(interaction, error)


@tree.command(description="Post a build or event, others upvote it for LPP")
@app_commands.describe(title="Name of your build or event", image="Screenshot or video")
async def submit(
    interaction: discord.Interaction,
    title: app_commands.Range[str, 1, 100],
    image: discord.Attachment,
):
    if not (image.content_type or "").startswith(("image/", "video/")):
        return await interaction.response.send_message(
            "Please attach an image or video.", ephemeral=True
        )
    if image.size > 25 * 1024 * 1024:
        return await interaction.response.send_message(
            "That file is too big (max 25 MB).", ephemeral=True
        )
    await interaction.response.send_modal(SubmitDescription(title, image))


@tree.command(description="Link your Minecraft account (needed to buy)")
@app_commands.describe(mc_name="Your exact Minecraft username")
async def link(interaction: discord.Interaction, mc_name: str):
    if not MC_NAME.match(mc_name):
        return await interaction.response.send_message(
            "That's not a valid Minecraft name.", ephemeral=True
        )
    taken = db.execute(
        "SELECT 1 FROM players WHERE mc_name = ? COLLATE NOCASE AND discord_id != ?",
        (mc_name, interaction.user.id),
    ).fetchone()
    if taken:
        return await interaction.response.send_message(
            f"{mc_name} is already linked to someone else.", ephemeral=True
        )
    await interaction.response.defer(ephemeral=True)
    try:
        whitelist_reply = await rcon(f"whitelist add {mc_name}")
    except OSError:
        whitelist_reply = (
            None  # server offline: link anyway, an admin can whitelist later
        )
    if whitelist_reply and "does not exist" in whitelist_reply:
        return await interaction.followup.send(
            f"There's no Minecraft account called **{mc_name}**. Check the spelling."
        )
    old_name = get_player(interaction.user.id)[0]
    db.execute(
        "INSERT INTO players (discord_id, mc_name) VALUES (?, ?) "
        "ON CONFLICT(discord_id) DO UPDATE SET mc_name = excluded.mc_name",
        (interaction.user.id, mc_name),
    )
    db.commit()
    if old_name and old_name.lower() != mc_name.lower():
        try:
            await rcon(f"whitelist remove {old_name}")
            await rcon(f"scoreboard players reset {old_name} lpp")
        except OSError:
            pass
    await sync_scoreboard(interaction.user.id)
    if whitelist_reply is None:
        await interaction.followup.send(
            f"Linked to **{mc_name}**. The server is offline, so ask an admin to add you to the whitelist."
        )
        await log(
            f"🔗 {interaction.user.mention} linked {mc_name} (not whitelisted: server offline)"
        )
    else:
        await interaction.followup.send(
            f"Linked to **{mc_name}** and added to the whitelist."
        )
        await log(f"🔗 {interaction.user.mention} linked {mc_name}")


@tree.command(description="Check your LPP balance")
@app_commands.describe(member="Whose balance to show (default: you)")
async def points(
    interaction: discord.Interaction, member: discord.Member | None = None
):
    member = member or interaction.user
    await interaction.response.send_message(
        f"{member.display_name}: {get_player(member.id)[1]} LPP", ephemeral=True
    )


@tree.command(description="Show the LPP leaderboard")
async def leaderboard(interaction: discord.Interaction):
    top = db.execute(
        "SELECT discord_id, points FROM players ORDER BY points DESC LIMIT 10"
    ).fetchall()
    if not top:
        return await interaction.response.send_message("No LPP yet.", ephemeral=True)
    lines = ["**🏆 LPP leaderboard**"] + [
        f"{i}. <@{uid}> – {pts} LPP" for i, (uid, pts) in enumerate(top, 1)
    ]
    my_points = get_player(interaction.user.id)[1]
    if interaction.user.id not in [uid for uid, _ in top]:
        rank = (
            db.execute(
                "SELECT COUNT(*) FROM players WHERE points > ?", (my_points,)
            ).fetchone()[0]
            + 1
        )
        lines.append(f"\nYou: #{rank} with {my_points} LPP")
    await interaction.response.send_message("\n".join(lines), ephemeral=True)


@tree.command(description="Admin: give or take LPP")
@app_commands.describe(
    member="Who gets the points", amount="Points to give (negative to take away)"
)
@app_commands.default_permissions(manage_guild=True)
async def bonus(interaction: discord.Interaction, member: discord.Member, amount: int):
    total = await add_points(member.id, amount)
    await interaction.response.send_message(
        f"Done: {member.display_name} now has {total} LPP", ephemeral=True
    )
    await log(f"🎁 {member.mention} {amount:+} LPP (bonus)")


@tree.command(description="Buy claim chunks (1 LPP) or force-load chunks (5 LPP)")
@app_commands.describe(item="What to buy", amount="How many (default: 1)")
@app_commands.choices(
    item=[
        app_commands.Choice(name="claim chunk (1 LPP)", value="claim"),
        app_commands.Choice(name="force-load chunk (5 LPP)", value="forceload"),
    ]
)
async def buy(
    interaction: discord.Interaction,
    item: app_commands.Choice[str],
    amount: app_commands.Range[int, 1, 100] = 1,
):
    user_id = interaction.user.id
    mc_name, balance = get_player(user_id)
    cost = PRICES[item.value] * amount
    if not mc_name:
        return await interaction.response.send_message(
            "Link your Minecraft name first with /link.", ephemeral=True
        )
    # Take the points first, in one step, so a double-click can't spend them twice
    reserved = db.execute(
        "UPDATE players SET points = points - ? WHERE discord_id = ? AND points >= ?",
        (cost, user_id, cost),
    ).rowcount
    db.commit()
    if not reserved:
        return await interaction.response.send_message(
            f"That costs {cost} LPP, you have {balance}.", ephemeral=True
        )
    await interaction.response.defer(ephemeral=True)
    try:
        if "passed" not in await rcon(f"execute if entity {mc_name}"):
            error = "You have to be online in Minecraft to buy."
        else:
            output = await rcon(
                FTB_COMMANDS[item.value].format(name=mc_name, amount=amount)
            )
            failed = any(
                marker in output
                for marker in (
                    "<--[HERE]",
                    "Unknown or incomplete",
                    "No player was found",
                )
            )
            error = (
                "The server rejected the purchase, please tell an admin."
                if failed
                else None
            )
    except OSError:
        error = "Server is offline."
    if error:
        await add_points(user_id, cost)  # refund
        return await interaction.followup.send(f"{error} Nothing was spent.")
    await sync_scoreboard(user_id)
    total = get_player(user_id)[1]
    what = f"{amount} {item.name.split(' (')[0]}{'s' if amount > 1 else ''}"
    await interaction.followup.send(f"✅ +{what} · {total} LPP left")
    await log(f"🛒 {interaction.user.mention} bought {what} ({cost} LPP)")


@tree.error
async def on_command_error(
    interaction: discord.Interaction, error: app_commands.AppCommandError
):
    traceback.print_exception(error)
    message = "Something went wrong. Please tell an admin."
    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except discord.DiscordException:
        pass


async def setup_hook():
    # Runs once at startup: register commands directly on our Discord server so they show up instantly
    guild = discord.Object(id=GUILD_ID)
    tree.copy_global_to(guild=guild)
    await tree.sync(guild=guild)
    tree.clear_commands(guild=None)
    await tree.sync()  # remove global copies so commands don't show up twice
    asyncio.create_task(resync_loop())


client.setup_hook = setup_hook


@client.event
async def on_ready():
    print(f"Logged in as {client.user}")


if __name__ == "__main__":
    client.run(TOKEN)
