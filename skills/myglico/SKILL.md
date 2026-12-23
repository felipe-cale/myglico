---
name: myglico
description: Use when the user mentions MyGlico, myglico, glicemia, glucose readings, registrar leitura, foto ou áudio do glicosímetro, histórico/resumo de glicemia, or relatório PDF do MyGlico (período ou últimos 3 meses). Guides login and personal-token setup on the public MyGlico instance, registers confirmed readings, lists readings/summaries and downloads the clinical PDF report via the MyGlico MCP endpoint.
---

# MyGlico

- Treat "myglico" as the public MyGlico instance at https://myglico.vercel.app unless the user explicitly names another instance. Each user connects their own patient account and token; never reuse another person's token or data.
- Use the helper at `scripts/myglico_mcp.py` beside this skill, called by its full path, for every MyGlico operation. It speaks MCP to `POST /api/mcp` and downloads the PDF over REST with the same Bearer token.
- Never ask for, accept, print, log or store the token or password in chat, command arguments or environment files. If the user pastes a token in chat anyway, do not repeat, use, or save it; explain that tokens must never be shared in chat and start a fresh connection with `connect-start`. In Muse, the token can live in `custom.myglico` or in the local file `~/.local/share/myglico/token` (0600) managed by `connect-start`. Outside Muse it can also come from `MYGLICO_TOKEN`.
- Start every user-facing response related to MyGlico with `Glico:` alone on the first line, followed by a blank line, and start the message text on the third line. Never put `Glico:` and message text on the same line, and never repeat `Glico:` on subsequent lines. Apply this format across all MyGlico flows: connection and disconnection messages, confirmation before saving a reading, registration result, reading history and summaries, PDF report messages, subtle reminders, and MyGlico flow errors. Keep `Glico:` untranslated in all three supported languages (`pt-BR`, `en-US`, and `es`) because Glico is a proper name, while writing the rest of the message in the conversation language. Do not add the `Glico:` prefix to general conversation outside MyGlico, so it stays clear who is speaking.
- Never show the technical IANA timezone identifier (such as `America/Sao_Paulo`) in messages to the patient. Show only the date and time on the patient's local clock. Keep using the patient timezone internally for recording readings, computing date ranges, and scheduling reminders in local time. Mention a timezone to the patient only when there is a real risk of confusion (such as travel), and only in plain language (for example `horário de São Paulo`), never as a technical identifier.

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
  4. As soon as `connect-wait` exits `0`, notify the user spontaneously without waiting for them to say they connected. Adapt the message to the conversation language, in plain terms, with `Glico:` alone on the first line followed by a blank line, and without em dashes. Ensure the daily scheduled reminder check (or inform the user clearly if scheduling is unsupported) and seed `last_reading_seen_at` from `list` per **Subtle reminders**. Model message in pt-BR:

     ```text
     Glico:

     Detectei que você se conectou com sucesso. Agora você pode me mandar sua glicemia por texto, foto do glicosímetro ou áudio, que eu mostro o valor e só salvo depois do seu sim. Também posso consultar seu histórico, fazer um resumo e baixar seu relatório em PDF de um período ou dos últimos 3 meses. Se um dia quiser desconectar, é só me pedir aqui.
     ```

  5. If `connect-wait` exits `2` (timeout), let the user know (with `Glico:` alone on the first line followed by a blank line) that the activation link expired and offer to generate a new one with `connect-start`. If the user confirms manually before `connect-wait` finishes, you can also verify with `python3 <skill-dir>/scripts/myglico_mcp.py me`.
- Alternative (advanced / secret store): if the user prefers injecting `MYGLICO_TOKEN` via environment or Muse `custom.myglico` (`custom_connector_setup` skill), the helper reads `MYGLICO_TOKEN` first, then `custom.myglico`, and falls back to `~/.local/share/myglico/token`.
- To disconnect: run `python3 <skill-dir>/scripts/myglico_mcp.py disconnect` yourself. It revokes the current token on MyGlico and removes `~/.local/share/myglico/token` and `~/.local/share/myglico/reminder.json`. Also remove or disable the scheduled reminder check (`myglico-lembrete-glicemia`) per **Subtle reminders**. Confirm to the user in plain language (with `Glico:` alone on the first line followed by a blank line, and without em dashes) that their account is disconnected. Handle disconnection yourself; never ask the user to open a web page to disconnect. If `external_credential_action_required` is true (`MYGLICO_TOKEN` or `custom.myglico`), revocation on MyGlico already ends access immediately; clean it up if your environment allows, or mention in one simple sentence that access is already ended and removing the old external credential is optional cleanup. If `disconnect` fails due to a network or server error, do not say they were disconnected; tell them (with `Glico:` alone on the first line followed by a blank line) that the local token was kept so you can try again shortly.

## Register a reading

- Accept the reading as text, a photo of the glucometer display, or an audio message. Extract the value in mg/dL, the date and time, and the context when stated, such as before breakfast or after lunch (`pre_breakfast`, `post_lunch`).
- Ask instead of guessing when the photo is ambiguous, the display shows HI or LO, the audio is unclear, or the value falls outside 10 to 600 mg/dL. HI and LO are real meter states, not numbers: never record an invented 600 or 10 for them. Follow the user's own care plan for what to do next, and only record a value the user explicitly states and confirms, noting the HI or LO display in the notes when they ask to record it.
- Watch the unit. A small decimal value such as 7.1 is probably mmol/L, not mg/dL. Ask which unit the meter shows, convert mmol/L to mg/dL by multiplying by 18 only after the user confirms the unit, and always show the final mg/dL value in the confirmation. Never invent a value, date or time the user did not provide; when no time is stated, propose the current time in the patient timezone from `me`.
- Before registering, list recent readings and warn the user when an identical value at the same time already exists, since the same reading sent as photo and audio carries different idempotency keys. Register anyway only after the user confirms it is a separate reading.
- Always confirm before saving. Show the extracted value, local date and time, and context (without the timezone name) in one short message with `Glico:` alone on the first line followed by a blank line, and wait for the user's explicit confirmation. For example:

  ```text
  Glico:

  Entendi 150 mg/dL no jantar. Posso registrar?
  ```

  The API rejects registrations without `user_confirmed=true`, and so does the helper.
- Generate one idempotency key per confirmed reading, for example a UUID, and reuse that exact key on every retry of the same reading. A retry with the same key and payload returns the existing record with `duplicate=true` instead of creating a second reading. Never reuse a key for a different reading.
- Register with `python3 <skill-dir>/scripts/myglico_mcp.py register --glucose <mg_dl> --measured-at <iso8601> --user-confirmed --idempotency-key <key> --source photo|audio|text|manual`, adding `--context` and `--notes` when the user provided them.
- Report back the saved value, time and context in a message with `Glico:` alone on the first line followed by a blank line, and say plainly when the result was a duplicate. After a confirmed save, check `reminder-state`: if `last_reading_seen_at` is `null`, seed with `--last-reading-seen-at <measured_at>` (without `--clear-snooze`); if `measured_at` is strictly newer than the current `last_reading_seen_at`, update with `--last-reading-seen-at <measured_at> --clear-snooze`; if it is a retroactive reading (`measured_at <= last_reading_seen_at`), do not update `last_reading_seen_at` or clear snooze. Also ensure the scheduled reminder check (`myglico-lembrete-glicemia`) is active (unless `preference` is `off`) per **Subtle reminders**. The helper already performs short automatic retries on transient network failures, truncated responses and HTTP 502/503/504 with the same payload. If `register` still fails with an uncertain error (network failure, timeout or truncated response after retries), check `list` for the matching value, exact timestamp and context before concluding whether it was saved, and if it is absent and you register again, reuse the exact same `idempotency_key`. Never assume a failed registration succeeded without verifying.

## Consult readings and summaries

- Use `list` for recent readings and `summary` for count, average, minimum and maximum. Both default to the last 3 months.
- Pass `--preset last_3_months` or an explicit `--start-date` and `--end-date` pair in patient-local dates, inclusive. The last-3-months preset ends today in the patient timezone and starts the day after the same calendar day three months earlier.
- Present values in mg/dL with local date and time (without the timezone name) in a message with `Glico:` alone on the first line followed by a blank line (never repeat `Glico:` on subsequent lines). Summaries are descriptive only; do not give medical advice or interpret the readings clinically. This is health data: show it only to the account owner, in this conversation, and do not send it to third parties or other channels.
- Whenever `list`, `summary`, or `report` reveals the latest reading on the server, seed `reminder-state --last-reading-seen-at <measured_at>` if `last_reading_seen_at` is `null` (without `--clear-snooze`), or update with `--last-reading-seen-at <measured_at> --clear-snooze` only when `measured_at` is strictly newer than the previous `last_reading_seen_at` (never regress on older or retroactive readings), and ensure the scheduled reminder check (`myglico-lembrete-glicemia`) is active (unless `preference` is `off`) per **Subtle reminders**.

## PDF report

- When the user asks for the report, clarify only what is missing (with `Glico:` alone on the first line followed by a blank line): the period, defaulting to the last 3 months, and the language, defaulting to the conversation language among `pt-BR`, `en-US` and `es`. State the explicit start and end dates before downloading. When the server answers `no_readings_in_period`, tell the user (with `Glico:` alone on the first line followed by a blank line) there are no readings in that period instead of downloading a report for another period.
- Download with `python3 <skill-dir>/scripts/myglico_mcp.py report --preset last_3_months --lang pt-BR --out <workspace-path>.pdf`, or `--start-date` and `--end-date` for an explicit period. The MCP tool returns a download path and filename; the helper fetches the PDF with the same Bearer token. The PDF is never embedded in tool results.
- Deliver the downloaded file to the user in a message with `Glico:` alone on the first line followed by a blank line, and state the period it covers. For example:

  ```text
  Glico:

  Seu relatório dos últimos 3 meses está pronto. Quer que eu te envie o PDF?
  ```

  The report generator may clamp the printed period to the available data window.

## Subtle reminders

This is a local habit of the assistant, not a server feature. There is no reminder preference, timer or eligibility rule on the MyGlico backend, and no web control for it. Keep only a small local state with the helper, in `~/.local/share/myglico/reminder.json` (mode `0600`): `preference` (`unset`, `on` or `off`), `snoozed_until`, `last_notified_at`, `last_reading_seen_at`, and `last_checked_at`. Read or update it with `python3 <skill-dir>/scripts/myglico_mcp.py reminder-state`, using `--preference on|off`, `--snooze-days <N>` for a timer the person chose, `--clear-snooze`, `--clear-notified` (only on explicit re-activation), `--notified-now` right after sending a reminder, `--last-reading-seen-at <iso8601>` when you see a newer reading, and `--checked-now` whenever a reminder check succeeds.

- **Mandatory daily scheduled check**: as soon as the account connects successfully, you MUST create and ensure a recurring daily scheduled check (using the agent environment's cron or scheduler tool, if supported), running once a day during daytime in the patient timezone (around 10:00 local time, flexible), with the exact name `myglico-lembrete-glicemia`. Always inspect existing scheduled jobs before creating one so it is never duplicated, and repair/recreate it if missing whenever the skill is used with a connected account (connection, registration or consultation) while `preference` is not `off`.
- **Self-contained scheduled job instructions**: the scheduled job must be able to run on its own by:
  1. Reading `reminder-state` (and `me` if the patient timezone is not yet known). If `preference` is `off`, do nothing. If `last_checked_at` falls on today's local calendar date in the patient timezone, skip the check and send nothing so the scheduled job never duplicates a check already done today by the conversation fallback.
  2. Calling `list` (default: last 3 months) via `python3 <skill-dir>/scripts/myglico_mcp.py` to fetch the latest server reading (the person may have registered on the web, and that counts the same as a reading sent here; never decide from conversation memory alone). If `list` (last 3 months) returns empty, call `list --start-date <12_months_ago> --end-date <today>` (explicit 12-month window in the patient timezone) to find the latest reading. If `me` or `list` fails (network error, timeout, 401, etc.), stop without recording `--checked-now` so the next scheduled check or conversation retries.
  3. Only after `list` succeeds, recording `--checked-now`. If there are no readings even in the last 12 months, send nothing and do not seed `last_reading_seen_at` (the cycle only starts once a reading exists on the server). If a latest reading exists and `last_reading_seen_at` is `null`, seed with `--last-reading-seen-at <measured_at>` without `--clear-snooze`. Only if `last_reading_seen_at` is non-null AND the latest server reading's `measured_at` is strictly newer than the previous `last_reading_seen_at`, update `--last-reading-seen-at <measured_at>` and `--clear-snooze` (a newer reading resets the cycle; a retroactive reading never regresses `last_reading_seen_at` or clears snooze).
  4. Applying the deterministic eligibility rules below: if eligible, sending at most one subtle message (following the model messages below, filled with the value, local date, and local time of the most recent reading returned by `list`, without a technical timezone name) with `Glico:` alone on the first line followed by a blank line, and recording `--notified-now`; if not eligible, sending nothing.
- **Disconnect, opt-out, re-enable and snooze**: on `disconnect` or when `preference` is set to `off`, remove or disable the scheduled job (`myglico-lembrete-glicemia`). Only when the person explicitly asks to be reminded again ("quero lembretes de novo"), run `--preference on --clear-snooze --clear-notified` and recreate the scheduled job `myglico-lembrete-glicemia`. When the person chooses a snooze (`--snooze-days <N>`), keep the scheduled job active; it simply sends nothing until `snoozed_until` expires.
- **Fallback when scheduling is unsupported**: if the agent environment has no cron or scheduler support, tell the user clearly at connection time (with `Glico:` alone on the first line followed by a blank line, without promising automatic reminders). As a fallback, run the reminder check at the start of every conversation during daytime (09:00 to 20:00 in the patient timezone) whenever `last_checked_at` is `null` or its local calendar date in the patient timezone is earlier than today (never repeat on the same local day, and never record `--checked-now` if `list` fails).
- **Seeding state**: on connection, on every confirmed registration, and on any consultation (`list`, `summary` or `report`) that reveals the latest reading, seed `reminder-state --last-reading-seen-at <measured_at>` without `--clear-snooze` when `last_reading_seen_at` is `null`, and pass `--last-reading-seen-at <measured_at> --clear-snooze` only when `last_reading_seen_at` was non-null and `measured_at` is strictly newer than the previous `last_reading_seen_at`. Retroactive readings never regress `last_reading_seen_at` or clear snooze. If no reading exists in the last 12 months, do not seed anything. An empty state (`last_reading_seen_at` is `null`) never blocks or restarts the clock: eligibility is always computed from the most recent `measured_at` on the server.
- **Deterministic eligibility**: send a single brief, gentle message only when ALL of these conditions hold:
  (a) more than 3 days have passed since the most recent reading's `measured_at` on the server,
  (b) `preference` is not `off`,
  (c) no `snoozed_until` is currently active: convert `snoozed_until` to its local calendar date in the patient timezone; the snooze expires on that local date, so the person is eligible again once `today_local_date >= snoozed_until_local_date` (during daytime 09:00 to 20:00),
  (d) no reminder has already been sent after that latest reading (`last_notified_at` is `null` or earlier than the latest server reading's `measured_at`; silence ends the episode, and ignoring is a valid answer).
  Only send during daytime in the patient timezone (09:00 to 20:00 local time); outside that window, wait for the next daytime check. When `preference` is `unset`, this first message is also the gentle invitation.
- **Model messages (`Glico:` alone on the first line, untranslated, followed by a blank line; no em dashes, guilt or clinical interpretation)**: fill `<valor>` / `<value>`, `<data>` / `<date>` / `<fecha>`, and `<hora>` / `<time>` from the most recent reading returned by `list` on the server, formatted in the patient's local date and time (e.g., `17/12` and `19:37` in pt-BR) without any technical timezone name.
  - `pt-BR`:

    ```text
    Glico:

    Oi! Vi aqui que sua última leitura foi de <valor> mg/dL em <data> às <hora>. Passando só para lembrar que, se quiser anotar alguma glicemia por aqui hoje, estou por perto. Se preferir, posso te lembrar em 1 dia, em 3 dias, ou num prazo que você escolher. E se não quiser mais esses lembretes, é só me dizer.
    ```

  - `en-US`:

    ```text
    Glico:

    Hi! I saw here that your last reading was <value> mg/dL on <date> at <time>. Just checking in to remind you that if you want to log a blood glucose reading here today, I am around. If you prefer, I can remind you in 1 day, in 3 days, or on any schedule you choose. And if you do not want these reminders anymore, just let me know.
    ```

  - `es`:

    ```text
    Glico:

    Hola! Vi aquí que tu última lectura fue de <valor> mg/dL el <fecha> a las <hora>. Paso solo para recordarte que, si quieres anotar alguna glucemia por aquí hoy, estoy por aquí. Si prefieres, puedo recordártelo en 1 día, en 3 días o en el plazo que elijas. Y si ya no quieres estos recordatorios, solo dímelo.
    ```

- **Recording and interpreting replies**: right after sending, record `--notified-now` (and `--checked-now` if not already recorded in this check). Silence after a reminder (whether `preference` is `unset` or `on`) only ends the current episode via `last_notified_at`: keep `preference` as `unset` (do NOT set `--preference off`) and keep the scheduled job `myglico-lembrete-glicemia` active for the next cycle after a new reading. A new reading follows the normal confirmation flow. "Lembra em 1 dia", "em 3 dias", "semana que vem" or any custom timeframe the person names becomes `--preference on --snooze-days <N>` (which also clears `last_notified_at` so the reminder can fire again once the snooze expires, and sets `preference` to `on` if it was `unset`), confirmed in one short sentence with `Glico:` alone on the first line followed by a blank line. Only an explicit refusal ("não precisa mais", "não me lembra mais", "uso sensor", a clear "no") or any sign of discomfort becomes `--preference off` plus removing the scheduled job (`myglico-lembrete-glicemia`), with no insistence and no follow-up questions. Only remind again after that if the person explicitly asks ("quero lembretes de novo"), which becomes `--preference on --clear-snooze --clear-notified` and recreates the scheduled job `myglico-lembrete-glicemia`.
- **Tone**: never say the person forgot, never count the days at them, never interpret readings clinically, and never turn the reminder into a charge or a health warning. It is only an invitation to register when they want.

## Errors and recovery

All error explanations and recovery prompts in the MyGlico flow must put `Glico:` alone on the first line, followed by a blank line, before the message text.

- On 401, the token is missing, revoked, expired, or not yet activated. If the user has not confirmed the link yet, ask them to open the activation link and confirm, then run `me`. Otherwise clear any stale local token with `disconnect` and run `connect-start` to issue a new activation link (resolve it here rather than sending the user to a web page).
- On 403 `insufficient_scope`, the token lacks the needed scope. Run `connect-start` to generate a new activation link with the required scopes, ask the user to confirm it, and verify with `me` instead of retrying.
- On 409 `idempotency_key_conflict`, the key was already used for a different reading. Check recent readings with the user and only register again with a fresh key after a new confirmation.
- On 429, wait and retry later. Do not hammer the endpoint or create extra tokens to bypass limits.
