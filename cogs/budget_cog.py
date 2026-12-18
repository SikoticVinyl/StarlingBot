"""#budget channel: drop a bank CSV, get back Spending Log rows.

Flow in Discord:
  1. You upload statement.csv in the budget channel
  2. Starling scrubs it, dedupes, applies rules, asks Claude about leftovers
     (only if ANTHROPIC_API_KEY is set)
  3. Starling replies with a summary + the ready-to-paste rows as a CSV
  4. You hit "Logged ✓" once they're in the sheet, so they're never repeated

Next step: replace step 3's file with a direct write to the Spending Log tab.
"""

from __future__ import annotations

import asyncio
import csv
import io
import os

import discord
from discord.ext import commands

from modules.budget import pipeline

CHANNEL_ID = int(os.getenv("DISCORD_BUDGET_CHANNEL_ID", "0"))
PURPLE = 0x7B5CD6


class ConfirmView(discord.ui.View):
    def __init__(self, result: pipeline.PipelineResult):
        super().__init__(timeout=3600)
        self.result = result

    @discord.ui.button(label="Logged ✓", style=discord.ButtonStyle.success)
    async def logged(self, interaction: discord.Interaction, _button: discord.ui.Button):
        pipeline.commit_to_ledger(self.result)
        await interaction.response.edit_message(content="✦ Remembered. Those rows won't be logged twice.", view=None)

    @discord.ui.button(label="Not yet", style=discord.ButtonStyle.secondary)
    async def not_yet(self, interaction: discord.Interaction, _button: discord.ui.Button):
        await interaction.response.edit_message(content="No problem. Nothing was saved.", view=None)


class Budget(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or message.channel.id != CHANNEL_ID:
            return
        csvs = [a for a in message.attachments if a.filename.lower().endswith(".csv")]
        if not csvs:
            return

        who = message.author.display_name
        files = [(a.filename, (await a.read()).decode("utf-8-sig")) for a in csvs]

        # Delete the original upload right away: it has unscrubbed account details
        try:
            await message.delete()
        except discord.Forbidden:
            await message.channel.send("Heads up: I couldn't delete the raw upload. Give me Manage Messages.")

        for filename, text in files:
            try:
                # Run in a worker thread: the Claude call is blocking, and the bot
                # must keep answering Discord's heartbeat while it waits.
                result = await asyncio.to_thread(
                    pipeline.run, text, bool(os.getenv("ANTHROPIC_API_KEY"))
                )
            except ValueError as err:
                await message.channel.send(f"Couldn't read `{filename}`: {err}")
                continue

            embed = discord.Embed(
                title=f"✦ {filename}",
                description=f"{result.summary()}\n{result.scrub_report()}",
                color=PURPLE,
            )
            if result.unknown:
                embed.add_field(
                    name="Need you",
                    value="\n".join(f"`{t.date}` ${abs(t.amount):.2f} {t.note[:40]}" for t in result.unknown[:10]),
                    inline=False,
                )
            if result.claude_notes:
                embed.add_field(name="Claude sorted", value="\n".join(result.claude_notes[:10]), inline=False)

            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["Date", "Category", "Amount", "Who", "Note"])
            w.writerows(result.log_rows(who))
            file = discord.File(io.BytesIO(buf.getvalue().encode()), filename="spending_log_rows.csv")

            await message.channel.send(embed=embed, file=file, view=ConfirmView(result))


async def setup(bot: commands.Bot):
    await bot.add_cog(Budget(bot))
