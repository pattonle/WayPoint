# WayPoint Discord Bot

<div align="center">

**A comprehensive Discord bot for Apex Legends players**

*Real-time stats tracking • Server status monitoring • RP session management*

</div>

---

## 📖 Table of Contents

- [Overview](#overview)
- [Key Features](#key-features)
- [Technical Architecture](#technical-architecture)
- [Commands Reference](#commands-reference)
- [Database Schema](#database-schema)
- [API Integration](#api-integration)
- [Setup & Configuration](#setup--configuration)
- [Deployment Options](#deployment-options)
- [Periodic Tasks](#periodic-tasks)
- [Error Handling & Logging](#error-handling--logging)
- [Future Roadmap](#future-roadmap)
- [Contributing](#contributing)

---

## 🎯 Overview

WayPoint is a feature-rich Discord bot built specifically for Apex Legends players and communities. It provides real-time access to player statistics, server status monitoring across multiple regions and platforms, and automated RP tracking for ranked sessions. The bot leverages the Mozambique Here API to fetch live game data and presents it through beautifully formatted Discord embeds that update automatically.

Built with Python 3.11+ and Discord.py, WayPoint uses an SQLite database to store user preferences and server configurations, enabling persistent tracking across sessions and automatic updates for registered channels.

---

## ✨ Key Features

### 🏆 Player Statistics Tracking
- **Comprehensive Stats Display**: View detailed ranked statistics including current rank, division, and RP
- **Dynamic Rank Colors**: Embeds automatically color-code based on rank tier (Predator gold, Master purple, Diamond blue, etc.)
- **Predator Cap Tracking**: Real-time display of RP required to reach Predator rank for each platform
- **Live Player Summary**: `/stats` posts one public summary per player with their rank badge and a split chart that marks each rank tier. It updates when their RP changes
- **Platform Support**: Full support for PC, Xbox (X1), and PlayStation (PS4) platforms

### 🗺️ Live Map & Mode Information
- **Current & Next Maps**: Displays active ranked map with time remaining and upcoming rotation
- **LTM Tracking**: Shows current Limited Time Mode, duration, and next scheduled event
- **Rotation Timing**: Precise countdown timers for map and mode rotations

### 🌐 Server Status Monitoring
- **Multi-Region Coverage**: Monitors matchmaking servers across US-East, US-West, US-Central, EU-East, EU-West, EU-Central, Asia, and South America
- **Crossplay Server Status**: Dedicated tracking for crossplay-enabled servers
- **Console Platform Tracking**: Individual status monitoring for Xbox, PlayStation, and Switch platforms
- **Visual Status Indicators**: Color-coded emojis (🟢 UP, 🟡 SLOW, 🔴 DOWN) for quick status assessment
- **Auto-Refresh**: Server status embeds update every 5 minutes automatically

### ⏱️ RP Session Tracking
- **Session Timer**: Track RP gains/losses over custom time periods
- **Detailed Session Reports**: See total RP gained or lost with precise session duration
- **Time Formatting**: Human-readable session duration (days, hours, minutes, seconds)
- **Historical Tracking**: Database stores RP snapshots for comparison

### 🔧 Server Configuration
- **Persistent Settings**: Server-specific configurations stored in SQLite database
- **Automatic Registration**: Bot auto-registers when joining new Discord servers
- **Channel Management**: Dedicated channels for server status and player stats
- **Admin Controls**: Role-based permissions for sensitive commands

---

## 🏗️ Technical Architecture

### Technology Stack
- **Language**: Python 3.11+
- **Discord API**: discord.py 2.x with app_commands (slash commands)
- **Database**: SQLite with aiosqlite for async operations
- **HTTP Client**: aiohttp with a reusable session and a request timeout
- **Progress Charts**: Pillow-generated PNG attachments, rendered locally without a hosted dashboard
- **Environment Management**: python-dotenv for configuration
- **Logging**: Python's native logging module with file output

### Core Components

#### 1. **Database Layer** (`server.db`)
- **Servers Table**: Stores Discord server configurations and channel IDs
- **Users Table**: Manages user registrations, platform preferences, and RP tracking
- **Async Operations**: All database operations use aiosqlite for non-blocking I/O

#### 2. **API Integration**
- **Mozambique Here API**: Primary data source for Apex Legends information
- **Endpoints Used**:
  - `/predator`: Predator rank thresholds by platform
  - `/maprotation`: Current and upcoming map rotations
  - `/servers`: Real-time server status across all regions
  - `/bridge`: Player statistics and profile data
- **Jumpmaster season API**: Current season and ranked split dates for `/progress`
- **Rate Limiting**: Careful management of API calls with periodic caching

#### 3. **Periodic Task System**
- **Stats Updater**: Runs every 1 minute and redraws a live summary only when that player's rank or RP has changed
- **Server Status Updater**: Runs every 5 minutes to update server status messages
- **Season Monitor**: Runs every 30 minutes to refresh season dates and redraw live summaries when a split changes
- **Background Execution**: Uses asyncio task loops for non-blocking updates

#### 4. **Embed Generation**
- **Player Summary Embeds**: Rank color and badge, RP to the next rank, split progress, and an RP chart with rank-tier bands and badges
- **Server Status Embeds**: Organized display of server health across regions and platforms
- **Timestamp Management**: All embeds include Eastern Time (ET) timestamps

---

## 📋 Commands Reference

### Player Commands

#### `/register`
Registers your Apex Legends account with the bot.
- **Parameters**:
  - `gamertag` (string): Your Origin ID (PC), Xbox gamertag, or PSN ID
  - `platform` (string): Your platform (`PC`, `X1`, or `PS4`)
- **Example**: `/register JohnDoe123 PC`
- **Database Action**: Stores Discord ID, Apex UID, and platform preference

#### `/stats [player]`
Posts your live player summary in the current channel.
- **Requirements**: Must be registered first
- **Behavior**: Each player has one live summary. Running `/stats` again moves it to the current channel. `/stats player:@friend` shows that friend's summary privately to you.
- **Updates**: Checked every minute and redrawn only when your rank or RP changes. The chart also redraws after each tracked session and when a new split starts.
- **Data Shown**: Rank badge, rank and division, RP, RP to the next rank (or to Predator), and, if **Share history** is on, this split's start → current RP, peak, sessions and time played, average RP/hour, and a chart with rank-tier bands and badges
- **Privacy**: With **Share history** off, the summary shows only your current rank. Turning the setting off or on redraws the summary right away.
- **Upgrading**: Messages from the old auto-updating `/stats` are taken over as your live summary automatically.

#### `/track`
Toggles manual RP tracking for an RP session.
- **Requirements**: Must be registered first
- **Action**: Records current RP and timestamp
- **Use Case**: Start before a ranked session to track gains/losses
- **Buttons**: The private "Tracking started" message has **Start / Stop**, **Discard**, and **Refresh** buttons, so you can end the session without retyping `/track`. These buttons keep working after the bot restarts.

#### `/session status` and `/session cancel`
Check active manual or Steam tracking, or cancel it without recording a completed RP session.

### Admin Commands

#### `/pi-temp` and `/pi-monitor enabled:<bool>`
Both commands require the `Admin` role and reply privately. `/pi-temp` shows the host's current CPU temperature and whether background alerts are on. It still works with alerts off; if the host has no readable Linux thermal sensor, it reports that instead.

`/pi-monitor` turns both alerts and the daily report on or off for the **whole bot**, not just the current server. It defaults to on and is saved in this installation's SQLite database. **If several bots run on one Pi, use `/pi-monitor enabled:False` on all but one** to avoid duplicate DMs.

When enabled, WayPoint reads the sensor every five minutes and DMs the configured `OWNER_DISCORD_ID`. If unset, it uses Discord's server owner IDs, skipping missing owners and duplicates.

- **60°C:** soft-throttle notice (Pi 3B+); **70°C:** warning; **80°C:** critical alert.
- Higher levels alert immediately. Other threshold alerts wait at least 30 minutes. After a critical alert, a reading below **75°C** sends a cooling-down notice and restarts the cooldown. Below **55°C**, the alert level resets.
- The first readable check at or after **08:30 in the Pi's local time** sends the daily health report. Toggling off and back on does not repeat that day's report. Alert history and the last report date are in memory, so they reset when the bot restarts.

#### `/apex_status`
Sets up automatic server status updates in a channel.
- **Permissions**: Requires "Admin" role
- **Action**: Posts a server status embed that auto-updates every 5 minutes
- **Behavior**: Edits existing message or creates new one if not found

`/register_server_id` was removed because server registration is handled automatically when the bot joins a server.

#### `/season [start_date] [label]`
`/progress` detects the current season and ranked split automatically from the community [Jumpmaster season API](https://api.jumpmaster.xyz/seasons/Current) (for example **Season 31: Cipher · Split 2**), so most servers never need this command. Use it only if the detected dates are wrong or unavailable: give an ISO date (for example `2026-03-15`) and an optional label. A manual date stays in effect until the next split or season starts, and then automatic dates take over again. Run `/season` without a date to go back to automatic dates immediately. If neither is available, `/progress` shows the last 90 days.

#### `/doctor`
Runs private database-integrity, Apex-data-freshness, season-date, background-task, channel-permission, and local-backup checks. Requires the `Admin` role. Each check is marked ✅ or ⚠️, and the panel has **Re-run checks**, **Back up now**, and **Verify latest backup** buttons that update the results in place.

#### `/backup_database` and `/backup_check`
Creates a consistent SQLite copy in a local `backups/` directory, then tests the newest copy by restoring it in memory and checking its integrity and required tables. Backups are never sent to Discord. Protect or copy this host directory using your own backup strategy.

To restore after a failure, stop WayPoint first, keep a copy of the damaged database, copy the chosen `backups/waypoint-*.sqlite3` file over `server.db`, then restart the bot and run `/doctor`. Restore to the configured database path if your installation uses a different path. Do not overwrite a database while WayPoint is running.

### RP Quality of Life

- **`/progress [player]`**: privately graphs observed session-boundary RP for the current ranked split, with its end date. Split dates are detected automatically (see `/season`); when they are unavailable it uses the last 90 days. A single observation is shown as a summary instead of a misleading line. Gaps are not interpolated, and overlapping session gains are not added together. Buttons switch the chart between the split (or last 90 days), 30 days, and 7 days.
- **Live summary**: `/stats`, or **📌 Post live summary here** on your own `/progress`, posts your public player summary (rank badge, RP, split progress, and chart) in the current channel. The bot edits that message instead of posting new ones. Each player has one live summary, and posting again moves it. Its **🗑️ Remove** button works only for that player. Turning off **Share history** hides the RP history and chart, and running `/unregister` deletes the summary. Live summaries can't be posted in threads. The bot needs Send Messages, Embed Links, and Attach Files in that channel. If it loses access or those permissions, it removes or stops tracking that summary; run `/stats` again to post a new one.
- **`/recap`**: privately summarizes your observed RP change and recorded sessions from the last seven days. **Graph this week** turns the recap into a 7-day chart.
- **`/goal set`**, **`/goal status`**, **`/goal clear`**: set one personal rank goal at a time and see the live RP remaining, required RP/day, and your observed RP/day since setting it. The deadline defaults to the current split end when available; otherwise provide a `YYYY-MM-DD` deadline. Goals are stored locally and removed when you unregister.
- **`/export_history`**: privately downloads your own completed tracked RP sessions as a chronological CSV. It includes start/end timestamps, starting/ending RP, RP change, and tracking source; it does not export other players' history.
- **`/session status`** and **`/session cancel`**: check manual/Steam tracking or cancel active timers without recording a completed session. Cancelling an active Steam session pauses tracking until Apex closes. The status panel has **Start / Stop**, **Discard** (asks for confirmation), and **Refresh** buttons.
- **`/preferences`**: privately shows one toggle button per setting; tap a button to turn it on or off. The command options still work for setting values directly. It lets you view or update public session-feed posts, completed-session DMs, leaderboard visibility, history sharing, and map reminders. Existing behavior is preserved by default. Opting out of leaderboard visibility also excludes you from the public leaderboard.
- **`/mapreminder set map_name`**, **`/mapreminder status`**, **`/mapreminder cancel`**: save one reminder for a currently listed ranked map in the channel where it was set. It is delivered once, with a mention limited to the requesting player, when that map becomes active. Reminders are stored locally and retried if the channel is temporarily inaccessible. In a server, `/maps` also shows a **🔔 Remind me** button for the next ranked map, and reminder panels include a **Cancel reminder** button.
- **Shortcut buttons**: `/profile` opens Progress, Session, and Preferences panels; `/history` links to the matching progress chart; finished `/track` sessions link to Progress and Session.
- **`/unregister`** asks for confirmation before deleting your registration.
- Button panels are private to the member who opened them and disable themselves after about 10 minutes (the `/maps` reminder button lasts about 14 minutes).

---

## 🗄️ Database Schema

### `servers` Table
```sql
discord_server_id INTEGER PRIMARY KEY    -- Unique Discord server/guild ID
apex_server_channel_id INTEGER           -- Channel for server status updates
apex_server_message_id INTEGER           -- Message ID of server status embed
```

### `users` Table
```sql
discord_id INTEGER PRIMARY KEY           -- Unique Discord user ID
discord_server_id INTEGER                -- Associated Discord server
apex_uid TEXT                            -- Apex Legends unique identifier
platform TEXT                            -- Player platform (PC/X1/PS4)
current_RP INTEGER                       -- RP at session start
time_registered TIMESTAMP                -- Session start timestamp
stats_message_id INTEGER                 -- Legacy /stats message (moved into live summaries on startup)
stats_channel_id INTEGER                 -- Legacy /stats channel
steam_paused INTEGER                     -- Do not restart Steam tracking until Apex closes
```

**Migration Support**: Database automatically adds missing columns on startup for backward compatibility.

Additional local tables store player preferences, optional per-server `/season` overrides, live summary message locations (with the last rank shown), and pending map reminders. RP session data remains on the host. Backups are written locally with restrictive file permissions and are ignored by Git.

---

## 🔌 API Integration

### Mozambique Here API
**Base URL**: `https://api.mozambiquehe.re`

#### Endpoints Used

1. **Predator Thresholds** (`/predator`)
   - Returns minimum RP for Predator rank by platform
   - Cached in `predcap_data` global variable

2. **Map Rotation** (`/maprotation`)
   - Current and next maps for ranked mode
   - LTM schedule and timing information
   - Stored in `map_data` and `ltm_data`

3. **Server Status** (`/servers`)
   - Real-time status for matchmaking servers
   - Crossplay server status
   - Console platform-specific status
   - Stored in `matchmaking_server_data`, `crossplay_server_data`, `console_server_data`

4. **Player Stats** (`/bridge`)
   - Comprehensive player statistics
   - Rank, RP, and profile information
   - Called dynamically per-user as needed

5. **Rank badges** (`/assets/ranks/*.png`)
   - Public tier badge images drawn on progress charts
   - Downloaded once and kept in memory. If a download fails, it is retried after 30 minutes, and the tier name is drawn instead until then

**Authentication**: The data endpoints require the API key in the `auth` parameter. Badge images are public and are requested without it.

### Jumpmaster Season API
**URL**: `https://api.jumpmaster.xyz/seasons/Current`

A free community API that returns the current season's name and its start, split, and end times. No key is needed, and only this public URL is requested. WayPoint checks it every 30 minutes and keeps the last good result if a request fails. These dates are community-maintained, so admins can override them with `/season`.

---

## ⚙️ Setup & Configuration

### Prerequisites
- Python 3.11 or higher
- Discord Bot Token ([Discord Developer Portal](https://discord.com/developers/applications))
- Mozambique Here API Key ([Apex Legends API](https://apexlegendsapi.com/))

### Installation Steps

1. **Clone the Repository**
   ```bash
   git clone <your-repository-url>
   cd WayPoint
   ```

2. **Install Dependencies**
   ```bash
   pip install -r requirements.txt
   ```

3. **Configure Environment Variables**
   
   Create a `.env` file in the project root:
   ```env
   DISCORD_TOKEN=your_discord_bot_token_here
   APEX_API_KEY=your_apex_api_key_here
   ```

4. **Run the Bot**
   ```bash
   python main.py
   ```

5. **Verify Startup**
   - Check console for "✅ {Bot Name} is online and connected to Discord!"
   - Confirm API data loaded successfully
   - Verify command sync completed

---

## 🚀 Deployment Options

WayPoint can be hosted using several methods:

### Cloud Hosting Services
- **Render** (Web Service or Background Worker)
- **Railway** (Standard deployment)
- **Heroku** (Free tier alternatives)
- **DigitalOcean** (App Platform)
- **AWS** (EC2 or Lambda)
- **Azure** (App Service)
- **Google Cloud Platform** (Compute Engine)

### Local/Self-Hosted
- **Raspberry Pi** (24/7 home server)
- **Personal Computer** (with auto-start scripts)
- **NAS** (Docker container)
- **VPS** (Virtual Private Server)

**Note**: If deploying as a web service (not background worker), some platforms may require a web server to expose a port. WayPoint is designed as a Discord bot and doesn't include HTTP endpoints by default.

---

## ⚡ Periodic Tasks

### Stats Update Loop
```python
@tasks.loop(minutes=1)
async def update_stats_periodically():
    await api.fetch_all_data()
    await progress.adopt_legacy_stats_panels(bot, db)
    await progress.refresh_changed_progress_panels(bot, db, api, check_rank=True)
```
- Checks each live summary's current rank and redraws only those whose rank or RP changed (or whose split or sharing choice changed)
- Takes over messages from the old `/stats` as live summaries
- Skips a summary that fails and continues with the rest. A deleted message stops being tracked

### Server Status Update Loop
```python
async def update_server_stats_periodically():
    while True:
        await update_server_message()
        await asyncio.sleep(60 * 5)  # Every 5 minutes
```
- Refreshes all server status embeds across registered Discord servers
- Pulls latest server health data from API
- Error handling for deleted messages/inaccessible channels

Both tasks start automatically when the bot comes online.

The map reminder monitor also checks the cached ranked rotation once per minute. A pending reminder is removed only after its notification is delivered (or the player disables reminders). Weekly recaps are on demand and do not send scheduled DMs.

The season monitor refreshes season dates every 30 minutes and redraws live summaries whose split has changed. Live summaries are also redrawn right after each tracked session ends.

Gateway reconnects do not re-register slash commands or start duplicate loops. On shutdown the bot waits for its jobs to stop before closing the HTTP session. A Steam lookup failure or an unavailable final RP reading leaves an active automatic session open for the next poll.

---

## 🔍 Error Handling & Logging

### Logging Configuration
- **File**: `discord.log` in project root
- **Level**: DEBUG for comprehensive output
- **Handler**: FileHandler with UTF-8 encoding
- **Format**: Timestamp, log level, and message

### Error Handling Patterns
- **API Failures**: Try-except blocks with user-friendly error messages
- **Missing Messages**: Graceful handling when embeds are deleted
- **Permission Issues**: Detection and reporting of insufficient bot permissions
- **Database Errors**: Transaction safety with commit/rollback
- **Interaction Timeouts**: Deferred responses to prevent "Unknown Interaction" errors

---

## 🛣️ Future Roadmap

### Priority 1 (High Impact)
- ✅ Implement comprehensive error handling for API requests
- 🔄 Add Steam API integration for automatic RP tracking on PC
- 🔄 Fix database schema to support same user across multiple servers

### Priority 2 (Quality of Life)
- 📋 `/unregister` command to remove user from database
- 📊 `/view_profile` command to see registered information
- 🏅 `/leaderboard` command to display top 3 players by RP in server
- ✏️ `/update_profile` command to change Apex UID or platform
- 📢 Notification system for RP milestones and rank changes

### Under Consideration
- Multi-language support
- Custom embed colors per server
- Integration with other game APIs
- Web dashboard for stats visualization

---

## 🤝 Contributing

Contributions are welcome! Whether it's bug fixes, new features, or documentation improvements, your help is appreciated.

### How to Contribute
1. Fork the repository
2. Create a feature branch (`git checkout -b feature/AmazingFeature`)
3. Commit your changes (`git commit -m 'Add some AmazingFeature'`)
4. Push to the branch (`git push origin feature/AmazingFeature`)
5. Open a Pull Request

### Running the CI checks locally

The [test workflow](.github/workflows/tests.yml) runs on pushes to `main` and on pull requests. From the repository root, with Python 3.12 in a virtual environment:

```bash
python -m pip install -r requirements.txt coverage
python -m compileall -q -f *.py commands tests
python -m coverage run -m unittest discover -s tests -v
python -m coverage report --fail-under=90
```

The 90% gate is **statement coverage across all bot modules**, including slash commands and periodic tasks, not the tests themselves. The suite uses temporary SQLite databases and mocks Discord, Apex, and Steam; no bot token or API keys are needed.

### Code Style
- Follow PEP 8 guidelines
- Use meaningful variable and function names
- Add comments for complex logic
- Update documentation for new features

---

## 📄 License

This project is licensed under the MIT License. See the `LICENSE` file for full details.

---

## 🙏 Acknowledgments

- **Mozambique Here API** for providing comprehensive Apex Legends data
- **Jumpmaster API** for community-maintained season and split dates
- **Discord.py** community for excellent documentation and support
- Apex Legends players for feature requests and testing

---

<div align="center">

**Built with ❤️ for the Apex Legends community**

*For questions or support, please open an issue on GitHub*

</div>