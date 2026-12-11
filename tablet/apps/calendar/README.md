# Calendar app (`tablet/apps/calendar/`)

Reads events and free time from Jordan's primary Google Calendar (`calendar.events.readonly`) and adds, changes, or deletes events (`calendar.events.owned`) with `sendUpdates=none` and no attendees.
All Google calls go through `rivia_appkit.google_request`; acting tools require phone Confirm at mode 1 and return `needs_google_permission` before Confirm if the write scope is missing.
`calendar_delete_event` contains `"delete"`, so `rivia_skills.HARD_WORDS` keeps it capped at mode 1 ("asks first") forever.
Day-log memory defaults to `"details"` (titles, times, and locations only; never event descriptions or notes).
