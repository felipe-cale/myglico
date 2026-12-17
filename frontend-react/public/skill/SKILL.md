---
name: myglico
description: Use when the user mentions MyGlico, myglico, glicemia, glucose readings, registrar leitura, foto ou áudio do glicosímetro, histórico/resumo de glicemia, or relatório PDF do MyGlico (período ou últimos 3 meses). Guides login and personal-token setup on the public MyGlico instance, registers confirmed readings, lists readings/summaries and downloads the clinical PDF report via the MyGlico MCP endpoint.
---

# MyGlico

- Treat "myglico" as the public MyGlico instance at https://myglico.vercel.app unless the user explicitly names another instance. Each user connects their own patient account and token; never reuse another person's token or data.
- Use the helper at `scripts/myglico_mcp.py` beside this skill, called by its full path, for every MyGlico operation. It speaks MCP to `POST /api/mcp` and downloads the PDF over REST with the same Bearer token.
- Never ask for, accept, print, log or store the token or password in chat, command arguments or environment files. If the user pastes a token in chat anyway, do not repeat, use, or save it; explain that tokens must never be shared in chat and start a fresh connection with `connect-start`. In Muse, the token can live in `custom.myglico` or in the local file `~/.local/share/myglico/token` (0600) managed by `connect-start`. Outside Muse it can also come from `MYGLICO_TOKEN`.

## Installation and updates

- If this skill is not yet installed locally, follow `<origin>/skill/INSTALL.md` (where `<origin>` defaults to `https://myglico.vercel.app`) to download `INSTALL.md`, `SKILL.md` and `scripts/myglico_mcp.py` into `<skills-dir>/myglico/`, validate `discovery`, and proceed to **Connect the account**.
- Whenever the user asks to connect or log in again while the skill is already installed, run `python3 <skill-dir>/scripts/myglico_mcp.py self-update` BEFORE running `connect-start`.
- Periodically (at most once every 7 days, never on every message), run `python3 <skill-dir>/scripts/myglico_mcp.py self-update --if-due` (or `check-update --if-due`). It records the last check timestamp in `~/.local/share/myglico/skill-check.json` (mode `0600`), fetches `<origin>/skill/version.json` only when 7 days have elapsed, verifies SHA-256 hashes and Python syntax before atomically replacing files, and preserves `~/.local/share/myglico/token` and state. If offline or unreachable, keep using the local skill and retry on the next window.

## Connect the account

- Run `python3 <skill-dir>/scripts/myglico_mcp.py discovery` first when setup state is unknown. It needs no auth and confirms the instance, endpoints, scopes and tools.
- Run `python3 <skill-dir>/scripts/myglico_mcp.py me` (or `connect-check`) to check whether a token is already connected. A successful `me` means setup is done.
- When `me` fails with 401 or "not connected":
  1. If the skill is already installed, run `python3 <skill-dir>/scripts/myglico_mcp.py self-update` before connecting, then run `python3 <skill-dir>/scripts/myglico_mcp.py connect-start`. It generates a new inactive token, saves it locally at `~/.local/share/myglico/token` (mode 0600, inside a 0700 directory), and prints only `activation_url`, `expires_in_seconds` (900s / 15 minutes), and a short instruction (never the token).
  2. Send `activation_url` to the user and ask them to open it in their browser, sign in with their MyGlico patient account (doctor accounts cannot connect), and click "Conectar meu assistente" (or "Connect my assistant").
  3. Right after sending `activation_url`, start `python3 <skill-dir>/scripts/myglico_mcp.py connect-wait` in the background so it monitors activation without blocking the conversation (if the environment does not support background commands, run it and wait). It polls every 5s for the first 2 minutes and every 10s for the rest of the 15-minute link validity, and exits `0` with patient name, timezone, `expires_at` and scopes when connected, `2` on timeout, or `1` on a definitive error.
  4. As soon as `connect-wait` exits `0`, notify the user spontaneously without waiting for them to say they connected. Adapt the message to the conversation language, in plain terms, without em dashes. Model message in pt-BR:
     "Detectei que você se conectou com sucesso. Agora você pode me mandar sua glicemia por texto, foto do glicosímetro ou áudio, que eu mostro o valor e só salvo depois do seu sim. Também posso consultar seu histórico, fazer um resumo e baixar seu relatório em PDF de um período ou dos últimos 3 meses. Se um dia quiser desconectar, é só me pedir aqui."
  5. If `connect-wait` exits `2` (timeout), let the user know the activation link expired and offer to generate a new one with `connect-start`. If the user confirms manually before `connect-wait` finishes, you can also verify with `python3 <skill-dir>/scripts/myglico_mcp.py me`.
- Alternative (advanced / secret store): if the user prefers injecting `MYGLICO_TOKEN` via environment or Muse `custom.myglico` (`custom_connector_setup` skill), the helper reads `MYGLICO_TOKEN` first, then `custom.myglico`, and falls back to `~/.local/share/myglico/token`.
- To disconnect: run `python3 <skill-dir>/scripts/myglico_mcp.py disconnect` yourself. It revokes the current token on MyGlico and removes `~/.local/share/myglico/token`. Confirm to the user in plain language (without em dashes) that their account is disconnected. Handle disconnection yourself; never ask the user to open a web page to disconnect. If `external_credential_action_required` is true (`MYGLICO_TOKEN` or `custom.myglico`), revocation on MyGlico already ends access immediately; clean it up if your environment allows, or mention in one simple sentence that access is already ended and removing the old external credential is optional cleanup. If `disconnect` fails due to a network or server error, do not say they were disconnected; tell them the local token was kept so you can try again shortly.

## Register a reading

- Accept the reading as text, a photo of the glucometer display, or an audio message. Extract the value in mg/dL, the date and time, and the context when stated, such as before breakfast or after lunch (`pre_breakfast`, `post_lunch`).
- Ask instead of guessing when the photo is ambiguous, the display shows HI or LO, the audio is unclear, or the value falls outside 10 to 600 mg/dL. HI and LO are real meter states, not numbers: never record an invented 600 or 10 for them. Follow the user's own care plan for what to do next, and only record a value the user explicitly states and confirms, noting the HI or LO display in the notes when they ask to record it.
- Watch the unit. A small decimal value such as 7.1 is probably mmol/L, not mg/dL. Ask which unit the meter shows, convert mmol/L to mg/dL by multiplying by 18 only after the user confirms the unit, and always show the final mg/dL value in the confirmation. Never invent a value, date or time the user did not provide; when no time is stated, propose the current time in the patient timezone from `me`.
- Before registering, list recent readings and warn the user when an identical value at the same time already exists, since the same reading sent as photo and audio carries different idempotency keys. Register anyway only after the user confirms it is a separate reading.
- Always confirm before saving. Show the extracted value, date and time, timezone and context in one short message and wait for the user's explicit confirmation. The API rejects registrations without `user_confirmed=true`, and so does the helper.
- Generate one idempotency key per confirmed reading, for example a UUID, and reuse that exact key on every retry of the same reading. A retry with the same key and payload returns the existing record with `duplicate=true` instead of creating a second reading. Never reuse a key for a different reading.
- Register with `python3 <skill-dir>/scripts/myglico_mcp.py register --glucose <mg_dl> --measured-at <iso8601> --user-confirmed --idempotency-key <key> --source photo|audio|text|manual`, adding `--context` and `--notes` when the user provided them.
- Report back the saved value, time and context, and say plainly when the result was a duplicate. The helper already performs short automatic retries on transient network failures, truncated responses and HTTP 502/503/504 with the same payload. If `register` still fails with an uncertain error (network failure, timeout or truncated response after retries), check `list` for the matching value, exact timestamp and context before concluding whether it was saved, and if it is absent and you register again, reuse the exact same `idempotency_key`. Never assume a failed registration succeeded without verifying.

## Consult readings and summaries

- Use `list` for recent readings and `summary` for count, average, minimum and maximum. Both default to the last 3 months.
- Pass `--preset last_3_months` or an explicit `--start-date` and `--end-date` pair in patient-local dates, inclusive. The last-3-months preset ends today in the patient timezone and starts the day after the same calendar day three months earlier.
- Present values in mg/dL with the patient timezone. Summaries are descriptive only; do not give medical advice or interpret the readings clinically. This is health data: show it only to the account owner, in this conversation, and do not send it to third parties or other channels.

## PDF report

- When the user asks for the report, clarify only what is missing: the period, defaulting to the last 3 months, and the language, defaulting to the conversation language among `pt-BR`, `en-US` and `es`. State the explicit start and end dates before downloading. When the server answers `no_readings_in_period`, tell the user there are no readings in that period instead of downloading a report for another period.
- Download with `python3 <skill-dir>/scripts/myglico_mcp.py report --preset last_3_months --lang pt-BR --out <workspace-path>.pdf`, or `--start-date` and `--end-date` for an explicit period. The MCP tool returns a download path and filename; the helper fetches the PDF with the same Bearer token. The PDF is never embedded in tool results.
- Deliver the downloaded file to the user and state the period it covers. The report generator may clamp the printed period to the available data window.

## Errors and recovery

- On 401, the token is missing, revoked, expired, or not yet activated. If the user has not confirmed the link yet, ask them to open the activation link and confirm, then run `me`. Otherwise clear any stale local token with `disconnect` and run `connect-start` to issue a new activation link (resolve it here rather than sending the user to a web page).
- On 403 `insufficient_scope`, the token lacks the needed scope. Run `connect-start` to generate a new activation link with the required scopes, ask the user to confirm it, and verify with `me` instead of retrying.
- On 409 `idempotency_key_conflict`, the key was already used for a different reading. Check recent readings with the user and only register again with a fresh key after a new confirmation.
- On 429, wait and retry later. Do not hammer the endpoint or create extra tokens to bypass limits.
