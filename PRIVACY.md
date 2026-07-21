# Privacy

Herdr Telegram Remote runs locally and talks directly to Telegram's Bot API and
the local Herdr CLI. It has no project-operated analytics or relay server.

## Data that crosses Telegram

- Commands, text, photos, and documents sent to the bot
- Agent briefings, progress updates, final replies, prompt notifications, pane
  lists, screen text, and requested screenshots
- Telegram forum topic names derived from Herdr pane IDs and labels

Telegram retains this data according to Telegram's own policies and the chat's
settings. Do not use this tool for material that must not enter Telegram.

## Local data

- `.env`: bot token, chat ID, allowlisted user IDs, and settings
- `state.json`: last Telegram update ID and selected pane ID
- `topics.json`: pane/topic mapping and labels
- `pending.json`: short-lived dangerous-command confirmations
- `outbound.jsonl` and `briefings.jsonl`: delivery timestamps and pane IDs, not
  message bodies
- `poll.log`: private rotating operational events; message previews are off by
  default and slash-command arguments are never recorded
- `photos/`: downloaded Telegram images and requested screenshots
- `inbox.jsonl`: full Telegram updates only when `STORE_INBOX=1`

Private runtime files are forced to mode `600`, and `photos/` to `700`.
Downloaded photos are cleaned on service startup when older than seven days.
Logs rotate at 5 MiB with three retained rotations.

## Privacy-first defaults

`STORE_INBOX=0` avoids retaining raw updates. `LOG_MESSAGE_PREVIEW=0` records
only update types rather than sender names or message text. Both retention paths
run only after the configured chat and allowed-user checks pass. Enable either
only when debugging and remove the resulting files afterward.

## Deletion

`./install.sh --uninstall` removes the background service and the managed agent
rule blocks, but intentionally keeps `.env`, logs, photos, and Herdr integrations.
Inspect the clone directory, then remove it manually when those records are no
longer needed.
