"""
WayPoint Discord Bot - Main Entry Point
A modular Discord bot for tracking Apex Legends statistics and server status.
"""
import discord
from discord.ext import commands
import logging
from contextlib import closing

from config import DISCORD_TOKEN
from database import Database
from api import API
from commands import setup_all_commands
from tasks import setup_tasks, stop_tasks


# Configure bot intents
intents = discord.Intents.default()
intents.message_content = True
intents.members = True

# Initialize database and API instances
db = Database()
api = API()


class WayPointBot(commands.Bot):
    async def setup_hook(self):
        """Initialize once at login, not on every gateway reconnect."""
        await db.init()
        await api.fetch_all_data()
        await setup_all_commands(self, db, api)
        await self.tree.sync()
        print("✅ Commands synced with Discord")
        setup_tasks(self, db, api)

    async def close(self):
        await stop_tasks()
        await api.close()
        await super().close()


# Initialize bot
bot = WayPointBot(command_prefix='!', intents=intents)


@bot.event
async def on_ready():
    print(f'✅ {bot.user.name} is online and connected to Discord!')


@bot.event
async def on_guild_join(guild):
    """Automatically save new server config when bot joins a server."""
    await db.save_server_config(discord_server_id=guild.id)
    print(f"✅ Joined new server: {guild.name} ({guild.id}) and added to database.")


# Run the bot
if __name__ == "__main__":
    with closing(logging.FileHandler('discord.log', encoding='utf-8')) as handler:
        bot.run(DISCORD_TOKEN, log_handler=handler, log_level=logging.DEBUG)


# THINGS TO CONSIDER FOR FUTURE UPDATES

# Priority 1
# 
# - implement error handling for api requests
# - add steam api usage for automatic rp tracking on pc platform (if rp==0 ignore )
# - fix db so that stats uses discord server uid and users uid to allow same user in different servers
# - implement leaderboard command to view top 3 players in server by rp 

# Priority 2
# - implement nuke command to clear db for admin users
# - implement unregister command to delete user from db
# - implement command to view current registered info
# - implement command to view current tracked rp and time registered
# - implement command to change apex uid or platform
# - implement command to track certain players rp gains (message they're gains/losses)
# - implement command to view current map rotation and server status without player stats