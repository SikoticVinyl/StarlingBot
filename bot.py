"""✦ Starling — a personal assistant that learns.

The station: logs in, loads every cog in cogs/, and that's it.
Each feature lives in modules/<name> (plain logic, testable without Discord)
and gets a thin Discord layer in cogs/<name>_cog.py.

    python bot.py
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import discord
from discord.ext import commands
from dotenv import load_dotenv

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s ✦ %(name)s: %(message)s")
log = logging.getLogger("starling")

intents = discord.Intents.default()
intents.message_content = True  # needed to read attachments/messages in your channels

bot = commands.Bot(command_prefix="!", intents=intents)


@bot.event
async def on_ready():
    log.info("Starling is awake as %s ✦", bot.user)


async def main():
    async with bot:
        for cog in sorted(Path("cogs").glob("*_cog.py")):
            await bot.load_extension(f"cogs.{cog.stem}")
            log.info("loaded %s", cog.stem)
        await bot.start(os.environ["DISCORD_BOT_TOKEN"])


if __name__ == "__main__":
    asyncio.run(main())
