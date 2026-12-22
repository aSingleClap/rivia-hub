# plugins/: bundles for one job, called with @ (T170)

A plugin groups tools Rivia already has, plus skills and routines she already has, with a short written instruction.
Jordan switches the whole bundle on from the app (the plugins screen) and calls it by typing `@name` before his message,
for example `@day what's my morning look like?`. It adds no tool and it is not a connector (connectors are outside services).

## Format

`tablet/plugins/<name>/plugin.json` (or `$RIVIA_PLUGINS_DIR/<name>/plugin.json`), and nothing else in the folder:

- `name`: `^[a-z][a-z0-9_]{2,40}$`, equal to the folder name, and not a connector's name.
- `label`: 1-40 characters. `about`: 1-200 characters.
- `tools`: 1-12 existing tool names. Only READING tools: an acting tool can't be named.
- `skills`, `routines`: up to 8 each, names of a skill or routine that loaded (may be `[]`). Listing a piece does not take it over.
- `own` (optional): names of skills and routines this plugin owns; each must also be in its `skills` or `routines`. A piece has one owner only: a second plugin claiming it is refused.
- `instructions`: at most 1,500 characters of plain text: an order of work and a tone. Name only the tools listed in `tools`.
- `examples`: up to 3 things he could say (at most 120 characters each; one may start with its own `@name`).
- Unknown or repeated keys are refused. The reply block (instructions, tool list, the "switched off" line) must fit in 1,800
  characters in its longest form.

## What a plugin can never do

It can't raise a tool's level, unlock a tool, skip a card, switch anything on, or name a tool that isn't there. The checker
(plain code, never a model) refuses a plugin whose text tries to: overriding or ignoring rules, skipping or not asking for
confirmation, acting alone or in the background, permissions or levels, switching things on, moods or secrets, rewriting her
instructions, other tools or plugins, links, code, emails, phone numbers, keys, `@` calls to other plugins, odd or hidden
characters. A refused plugin is reported on the plugins screen and the server and other plugins keep running.

## Switch and gates

`plugin.<name>` is a layer-10 switch, OFF by default, changed only by the app's button. Off, only what the plugin OWNS is quiet:
an owned skill or routine doesn't run until the plugin is on. A piece it merely lists keeps running by its own switch, whatever
the plugin's state, so installing a plugin never silences something Jordan already uses. On, nothing is switched on for him:
their own switches, connector switches, rules and cards still apply. In the reply block a listed skill or routine is named only
if it is on right now; otherwise it goes under "switched off or missing".
A bundle whose connector is off loads and shows `needs: calendar`; its tool then moves to a "switched off" line in the reply.

## In a chat

The app sends `GET /phone/v1/turn/context?use=day[,errands]` (at most 2). The reply gains `plugins` (and `plugin` for one
name) with `text` for that reply only, or a plain reason (unknown, off, refused, private chat). In a call she reads the same
block with her reading tool `my_plugins`. A private chat has no plugins.

Shipped: `day` (events, reminders, important mail, when to leave) and `errands` (find stops, travel time, a calendar gap that fits).
