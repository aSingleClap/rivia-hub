# Jobs

The routine timer advances each approved goal by one step per tick. The existing
`RIVIA_ROUTINES=0` switch stops the timer. File routines keep their schedules and
switches. Both use local notes and the same waiting notes inbox.

Jordan can POST to `/phone/v1/settings/jobs` with the phone token.

```json
{"action":"add","name":"Tablet check","steps":[{"tool":"check_myself","args":{}}],"speak":true}
```

The response includes `id` and `status`. Send `{"action":"stop","id":1}` to stop a
goal. The actions `approve` and `decline` decide pending suggestions by ID. Approving
a paused goal resumes at its current step with the original deadline and spending.
An initial approval starts a suggestion's clock. Confirm cards for actions still
require a separate phone tap.

- A step names a tool and optional args, a skill, or a reasoning instruction such
  as `{"reason":"Compare the readings"}`. A skill expands to its available
  zero-argument reads. The plan is fixed at creation.
- Optional fields include `kind` (question or debug), `max_tries`, `limits`
  (time_s, tokens, model_calls, tool_calls, cost_usd), and `stop_when`. By default
  all steps must succeed. A custom check_passes or gap_at_most condition uses
  a trusted tool's structured `passed` list or numeric `gap`.
- Only explicit reasoning steps call Gemini. Jobs share 15% of the Layer 5
  Hydrogen requests per day, rounded down and reset at Pacific midnight. An
  unset daily limit gives jobs 30 requests per day. Layer 5 tracks tokens by
  minute. Each goal also counts its own input, output and thinking tokens.
- `RIVIA_LOCAL_MODEL` overrides the default Hermes GGUF. Local completion failures
  use a short extract of the results. The `speak` flag adds the note to the talk
  queue for the phone's existing speech gate.
