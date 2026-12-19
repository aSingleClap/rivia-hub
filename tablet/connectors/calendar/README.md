# Calendar connector (`tablet/connectors/calendar/`)

Reads events from Jordan's Main, Rivia (configured in `<connector_dir>/calendars.json`), and US Holidays Google Calendars (`calendar.events.readonly`), finds free time across Main and Rivia, and adds, changes, or deletes events on Main or Rivia (`calendar.events.owned`) with `sendUpdates=none` and no attendees.
All Google calls go through `rivia_appkit.google_request`; acting tools require phone Confirm at mode 1 and return `needs_google_permission` before Confirm if the write scope is missing. `calendar_delete_event` contains `"delete"`, so `rivia_skills.HARD_WORDS` keeps it capped at mode 1 ("asks first") forever.
Day-log memory defaults to `"details"` (titles, times, locations, and calendar labels only; never event descriptions or notes).
Events from others (`creator.self` or `organizer.self` not true, or with attendees; US Holidays count as his own) are flagged `from_others` and set `untrusted: true` to start the 10-minute outside-text taint.
Reminders (`calendar_reminder_add`, `_list`, `_delete`) live on a separate "Rivia Reminders" calendar Jordan creates; its id goes in `calendars.json` as key `"reminders"`. Only the reminder tools touch it (never `all`, never the event tools); without it they fail with `not_set_up`. Google's own popup (minutes 0) tells him; a date with no time means 9:00 AM New York.
