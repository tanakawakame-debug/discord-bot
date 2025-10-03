# bot.py
import os
import asyncio
import logging
from datetime import datetime, timedelta, timezone

# zoneinfo（tzdataがあれば Asia/Tokyo が使える）
try:
    from zoneinfo import ZoneInfo
except Exception:
    ZoneInfo = None

from dotenv import load_dotenv  # ローカルで .env を使う場合だけ必要
import discord
from discord.ext import tasks, commands

# ---- 設定 ----
load_dotenv()  # ローカルテスト時 .env を読み込み
TOKEN = os.getenv("DISCORD_TOKEN")
CHANNEL_NAME = "暇"  # 対象チャンネル名

# JST を設定（zoneinfo が使えなければ UTC+9 の tz を使う）
if ZoneInfo is not None:
    try:
        JST = ZoneInfo("Asia/Tokyo")
    except Exception:
        JST = timezone(timedelta(hours=9))
else:
    JST = timezone(timedelta(hours=9))

# ---- Intents と Bot 初期化 ----
intents = discord.Intents.default()
intents.messages = True
intents.reactions = True
intents.message_content = True

bot = commands.Bot(command_prefix="!", intents=intents)

# ロギング
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("ourude-bot")

# 状態保持（メモリ）
notified_messages = set()          # 元メッセージID（おるで送信済みか）
ourude_message_ids = set()         # (guild_id, channel_id, message_id) — Botが送ったおるでを記録

# ---- 起動時 ----
@bot.event
async def on_ready():
    logger.info(f"Logged in as {bot.user} (id={bot.user.id})")
    if not midnight_task.is_running():
        midnight_task.start()

# ---- リアクション追加（キャッシュ外にも対応） ----
@bot.event
async def on_raw_reaction_add(payload):
    # 自分のリアクションは無視
    if payload.user_id == bot.user.id:
        return

    # チャンネル取得（キャッシュに無ければ fetch）
    channel = bot.get_channel(payload.channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(payload.channel_id)
        except Exception:
            return

    if not isinstance(channel, discord.TextChannel):
        return
    if channel.name != CHANNEL_NAME:
        return

    try:
        message = await channel.fetch_message(payload.message_id)
    except Exception:
        return

    # このメッセージに対する合計リアクション数（別絵文字も合算）
    total_reacts = sum(r.count for r in message.reactions)
    if total_reacts >= 2 and message.id not in notified_messages:
        try:
            sent = await channel.send("おるで")
            notified_messages.add(message.id)
            ourude_message_ids.add((sent.guild.id, sent.channel.id, sent.id))
        except discord.Forbidden:
            logger.warning("Send permission missing on %s", channel)
        except Exception:
            logger.exception("Failed to send おるで")

# ---- リアクション削除（2未満になったら再通知可能にする） ----
@bot.event
async def on_raw_reaction_remove(payload):
    channel = bot.get_channel(payload.channel_id)
    if channel is None:
        try:
            channel = await bot.fetch_channel(payload.channel_id)
        except Exception:
            return
    if not isinstance(channel, discord.TextChannel):
        return
    if channel.name != CHANNEL_NAME:
        return
    try:
        message = await channel.fetch_message(payload.message_id)
    except Exception:
        return
    total_reacts = sum(r.count for r in message.reactions)
    if total_reacts < 2:
        notified_messages.discard(message.id)

# ---- 毎日 JST の 00:00 に実行するタスク ----
@tasks.loop(minutes=1)
async def midnight_task():
    now = datetime.now(JST)
    # JST 0:00 のときだけ実行
    if not (now.hour == 0 and now.minute == 0):
        return

    logger.info("Starting midnight cleanup (JST 00:00)")
    for guild in bot.guilds:
        for channel in guild.text_channels:
            if channel.name != CHANNEL_NAME:
                continue
            try:
                # 1) リアクション全削除（過去 N 件）
                async for message in channel.history(limit=1000):
                    if message.reactions:
                        try:
                            await message.clear_reactions()
                            await asyncio.sleep(0.05)  # レート対策
                        except discord.Forbidden:
                            logger.warning("Missing Manage Messages for %s", channel)
                            break
                        except Exception:
                            logger.exception("Failed to clear reactions on %s", message.id)

                # 2) 記録してある「おるで」メッセージを削除
                to_remove = set()
                for (g_id, c_id, m_id) in list(ourude_message_ids):
                    if g_id != guild.id or c_id != channel.id:
                        continue
                    try:
                        msg = await channel.fetch_message(m_id)
                        if msg.author.id == bot.user.id and msg.content.strip() == "おるで":
                            await msg.delete()
                            await asyncio.sleep(0.05)
                        to_remove.add((g_id, c_id, m_id))
                    except discord.NotFound:
                        to_remove.add((g_id, c_id, m_id))
                    except Exception:
                        logger.exception("Failed to delete recorded おるで %s", m_id)
                for item in to_remove:
                    ourude_message_ids.discard(item)

                # 3) フォールバック：直近1000件から Bot の "おるで" を見つけて削除
                async for message in channel.history(limit=1000):
                    if message.author.id == bot.user.id and message.content.strip() == "おるで":
                        try:
                            await message.delete()
                            await asyncio.sleep(0.05)
                        except Exception:
                            logger.exception("Failed to delete fallback おるで %s", message.id)

            except Exception:
                logger.exception("Failed processing channel %s", channel)

    notified_messages.clear()
    ourude_message_ids.clear()
    logger.info("Midnight cleanup done")

# ---- 管理者用（テスト）: 即時クリアするコマンド ----
@bot.command()
@commands.has_permissions(manage_guild=True)
async def clearnow(ctx):
    await ctx.send("Clearing now (manual trigger)")
    for channel in ctx.guild.text_channels:
        if channel.name != CHANNEL_NAME:
            continue
        async for message in channel.history(limit=1000):
            try:
                await message.clear_reactions()
            except:
                pass
        async for message in channel.history(limit=1000):
            if message.author.id == bot.user.id and message.content.strip() == "おるで":
                try:
                    await message.delete()
                except:
                    pass
    await ctx.send("Done")

# ---- 実行 ----
if __name__ == "__main__":
    if not TOKEN:
        raise RuntimeError("DISCORD_TOKEN is not set in environment (.env or env var)")
    bot.run(TOKEN)
