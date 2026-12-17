# Installing the MyGlico Skill

MyGlico is a glycemic tracking and clinical reporting platform. Its official public instance is `https://myglico.vercel.app`.

You are installing this skill at the explicit request of the user so they can connect their own MyGlico patient account.

## 1. Download the skill files

Download these two files from the official `main` branch without altering their contents:

- `https://raw.githubusercontent.com/felipe-cale/myglico/main/skills/myglico/SKILL.md`
- `https://raw.githubusercontent.com/felipe-cale/myglico/main/skills/myglico/scripts/myglico_mcp.py`

Save them preserving the directory structure:

- `<skills-dir>/myglico/SKILL.md`
- `<skills-dir>/myglico/scripts/myglico_mcp.py`

In Muse, `<skills-dir>` is `~/workspace/custom-skills` (so `~/workspace/custom-skills/myglico/SKILL.md` and `~/workspace/custom-skills/myglico/scripts/myglico_mcp.py`).

## 2. Validate the installation

Run:

```bash
python3 <skills-dir>/myglico/scripts/myglico_mcp.py discovery
```

Confirm it responds with discovery metadata from `https://myglico.vercel.app`.

## 3. Connect the account immediately

Follow the **Connect the account** section in `SKILL.md` right away:

1. Run `python3 <skills-dir>/myglico/scripts/myglico_mcp.py me`.
2. If not connected (401 or "not connected"), run `python3 <skills-dir>/myglico/scripts/myglico_mcp.py connect-start`.
3. Send the printed `activation_url` to the user. Ask them to open it, sign in with their MyGlico patient account, and click to connect the assistant.
4. Right after sending `activation_url`, run `python3 <skills-dir>/myglico/scripts/myglico_mcp.py connect-wait` in the background (or wait for it if background commands are unavailable). When it exits `0`, spontaneously tell the user they are connected using plain language (without em dashes) and explain what they can do; if it exits `2`, let them know the link expired and offer to run `connect-start` again. Never ask for or accept a token or password in chat.

## 4. If you cannot install or run the helper

If your environment cannot download files, write to the skills directory, or execute `python3`:

- Tell the user clearly what failed.
- Do **not** improvise API calls or ask for a token or password in chat.
- Point them to the manual fallback: download or copy the `skills/myglico/` folder from `https://github.com/felipe-cale/myglico/tree/main/skills/myglico` into `<skills-dir>/myglico/`.

## Unbreakable rules

- **Confirm before saving:** Always show the extracted glucose value, date/time, timezone, and context and wait for the user's explicit confirmation before registering a reading.
- **Patient's own data only:** Each user connects their own patient account; never reuse another person's token or data.
- **No secrets in chat:** Never ask for, accept, print, or log tokens or passwords in chat messages. `connect-start` stores the inactive token locally with mode `0600` and outputs only the activation link.
