# Tournament + Giveaway Announcer Bot (python-telegram-bot v20+)

Production-ready Telegram bot for group admins to run **one active campaign per group** (tournament or giveaway):
- Post a single announcement (optionally with image + caption)
- Join button that tracks entrants in SQLite
- Auto re-post reminders every **45 minutes** (persistent across restarts)
- Admin DM panel (buttons-first) to manage entrants, close entries, and pick random winners

## File tree

```
tournament_giveaway_bot/
  bot/
    __init__.py
    config.py
    db.py
    keyboards.py
    main.py
    texts.py
    utils.py
  data/               # SQLite file lives here by default
  systemd/
    tournament_giveaway_bot.service
  .env.example
  requirements.txt
  README.md
```

## Setup (GitHub Codespaces)

1) Create a new repo, upload this project, open in Codespaces.

2) In Codespaces terminal:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -U pip
pip install -r requirements.txt

cp .env.example .env
# edit .env and set TELEGRAM_BOT_TOKEN to your bot token
mkdir -p data
```

3) Run the bot:

```bash
python -m bot.main
```

You should see logs. If it exits immediately, check your `.env` token.

## How to use

### 1) Add the bot to your group
- Add the bot to a group/supergroup.
- **Make it admin** if your group restricts posting.

The bot records the group automatically when it is added.

### 2) Start the admin panel (DM)
- DM the bot and send `/start`.
- Tap **Manage a group**
- Select your group (you must be admin)

### 3) Create/Update campaign (buttons-first)
In the group dashboard:
- Tap **Create/Update campaign**
- Follow prompts:
  - Type → Title → Description/Requirements → Date → Time → optional image → join label
- Preview
- Tap **Post to group now** and/or **Schedule reminders**

### 4) Entrants and winners
From the same dashboard:
- **View entrants** (paginated)
- **Clear entrants** (confirmation)
- **Pick random winner** (won’t pick the same user twice for the same campaign)
- **Entries toggle** (close/open)

## Systemd (Ubuntu VPS)

1) Copy project to:

```
/opt/tournament_giveaway_bot
```

2) Create venv + install:

```bash
cd /opt/tournament_giveaway_bot
python3 -m venv .venv
source .venv/bin/activate
pip install -U pip
pip install -r requirements.txt
cp .env.example .env
nano .env   # set TELEGRAM_BOT_TOKEN
mkdir -p data
```

3) Install the unit:

```bash
sudo cp systemd/tournament_giveaway_bot.service /etc/systemd/system/tournament_giveaway_bot.service
sudo systemctl daemon-reload
sudo systemctl enable --now tournament_giveaway_bot
sudo systemctl status tournament_giveaway_bot --no-pager
```

Logs:

```bash
journalctl -u tournament_giveaway_bot -f
```

## Test checklist

**DM flow**
- [ ] DM `/start` shows button menu
- [ ] Manage a group shows your group (after bot was added)
- [ ] Create campaign prompts show bold+underlined headings
- [ ] Image attach works (photo in DM, stored)
- [ ] Preview matches final post text

**Group post + join**
- [ ] Post to group now sends *one* message (photo+caption or text)
- [ ] Join button inserts entrant
- [ ] Double click join shows “already entered”
- [ ] Close entries blocks join with “Entries are closed.”

**Reminders**
- [ ] Enable reminders schedules re-post every 45 minutes
- [ ] Restart bot → reminders continue (based on SQLite state)

**Admin tools**
- [ ] View entrants paginates
- [ ] Pick winner posts in group + DM confirmation
- [ ] Same user is not picked twice for same campaign
- [ ] Clear entrants empties list

## Common issues & fixes

- **Bot privacy mode**: Privacy mode does *not* block callback buttons, but it can block reading normal messages.
  - This bot doesn’t need to read group chat messages; it relies on join-button callbacks and being added to the group.

- **Bot can’t post / reminders stop**:
  - Make the bot **admin** or allow it to send messages/photos.
  - In supergroups with restricted posting, admin is required.

- **Inline buttons not working**:
  - Ensure your bot is not blocked and your Telegram client is up to date.

- **DM notifications fail (“bot can’t message you”)**:
  - Admin must DM the bot and send `/start` first (Telegram rule: bots can’t initiate DMs).
