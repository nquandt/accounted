# footprint

A local-only tool that helps one person find the online accounts they have
forgotten about and track their deletion.

footprint reads your mail exports and password-manager exports **on your own
computer**, works out which services you signed up for, and ranks them so you
know where to start. It then tracks every removal (accounts, data brokers via
[delistd](https://github.com/drumandbytes/delistd), Google "Results about you",
credit freezes) in one list, and drafts deletion-request emails that are sent
only after you approve each batch. Nothing about you leaves the machine unless you explicitly
turn on one of the optional network features listed under
[Privacy model](#privacy-model).

It has three parts:

1. **Discovery** (`footprint scan`): finds your accounts in mail and password exports.
2. **Tracker** (`footprint ui`, `footprint next`): one list of things to do, with statuses, notes and re-check dates.
3. **Requests** (`footprint draft`, `footprint send`): deletion-request emails, human-approved.

## What it does

### Discovery

- Streams MBOX files (Google Takeout, Thunderbird, Proton via Bridge), folders of
  `.eml` files (Proton Mail Export Tool) and `.zip` archives. It reads **headers only**;
  message bodies are skipped line by line and never stored. Multi-GB mailboxes are fine:
  a 534 MB test mailbox scanned in about 9 seconds using about 60 MB of RAM.
- Detects services from sender domains plus subject patterns: welcome/verify/confirm,
  password reset, sign-in/security alerts, receipts/orders/invoices, terms-of-service
  updates, account-closure confirmations, and bulk mail (`List-Unsubscribe`, `Precedence: bulk`).
- Groups everything by registrable domain (`mail.example.co.uk` → `example.co.uk`) using
  tldextract's bundled Public Suffix List, offline. Known sending domains are mapped to
  the service (`redditmail.com` → `reddit.com`).
- Ignores mail from people (Gmail/Outlook/Proton/... senders, colleagues with no
  account signals) and mail you sent yourself.
- Records for each service: name, domain, first and last seen, which of your addresses
  it used, up to 25 subject lines with dates as evidence, and whether it is in your
  password-manager export.
- Adds deletion links, difficulty and notes from [JustDeleteMe](https://github.com/jdm-contrib/jdm)
  (vendored copy, MIT licence; `footprint update-jdm` refreshes it).
- Optionally checks your addresses against [Have I Been Pwned](https://haveibeenpwned.com/API/v3).
- Ranks the results: **breached → payment (receipts seen) → dormant (no mail for 2+ years) → other → closed?**
  (the latest account mail was a deletion confirmation).

### Tracker

- One table of items of four kinds: **accounts** (added from scan results), **data brokers**
  (imported from delistd), **Google "Results about you" removals** (you add each result URL) and
  **manual tasks**. `footprint items --add-defaults` adds the usual US identity-protection
  tasks: credit freezes at Equifax, Experian, TransUnion, Innovis, ChexSystems and NCTUE, an IRS
  Identity Protection PIN, the prescreened-offers opt-out and DMAchoice.
- Statuses: **found → requested → awaiting confirmation → confirmed deleted / failed**, and
  **re-check** once an item's re-check date passes. Every change is logged in the item's history.
- Requests get a follow-up date (45 days, the usual legal deadline). Confirmed broker removals get a
  re-check date 90 days later, because brokers re-list people. Both are configurable.
- Anything that needs a login, a form, a CAPTCHA or an ID check is flagged **manual** with a direct link.
  footprint never tries to do those for you.
- "Next actions" puts first what is most useful now: due re-checks, waiting confirmation links, overdue
  follow-ups, then untouched items by priority.
- Per-item notes, filters, search and CSV export.

### Requests

- For accounts with no self-serve delete button (JustDeleteMe says hard, impossible or limited, or
  the service is not listed), footprint drafts a deletion-request email.
- The letter depends on the country and state in your profile:
  - **US states with a comprehensive privacy law**: a letter citing that law and its response deadline.
    These are CA (CCPA), VA, CO, CT, UT, TX, OR, MT, IA, DE, NH, NJ, NE, TN, MN, MD, IN, KY and RI.
  - **EU/EEA, UK and Switzerland**: a GDPR Article 17 letter.
  - **Everywhere else**: a generic letter.

  Every law-based letter also asks the company to delete the account anyway if the law does not cover it.
- The letter includes only your name and the email/username on that account; no address or date of birth.
- Save drafts as `.eml` files, open them in your mail app (or via a `mailto:` link) and send them yourself.
  Or send them through Proton Mail Bridge, but **only after you approve each batch**: you review every
  email in full, tick an approval box (or type `SEND` in the terminal), and a rolling 24-hour cap
  (default 10) applies.

The templates are starting points, not legal advice. Check `US_STATE_LAWS` in
`src/footprint/drafting.py` against current law before relying on it.

## Install

You need Python 3.11 or newer. It works on macOS, Windows and Linux.

```bash
git clone https://github.com/nquandt/accounted.git footprint
```

```bash
cd footprint
```

macOS / Linux:

```bash
python3 -m venv .venv && source .venv/bin/activate
```

Windows (PowerShell):

```powershell
py -3 -m venv .venv; .venv\Scripts\Activate.ps1
```

Then install the pinned, hash-checked dependencies followed by footprint itself:

```bash
pip install --require-hashes -r requirements.lock
```

```bash
pip install --no-deps -e .
```

For development, use `requirements-dev.lock` instead and run `pytest`.

## Quick start

Try it on the synthetic test mailbox first (all invented data):

```bash
footprint scan tests/fixtures/synthetic.mbox --passwords tests/fixtures/proton_pass_export.csv
```

Then point it at your own exports:

```bash
footprint scan ~/Downloads/takeout-2026.zip ~/Mail/proton-export/ --passwords ~/Downloads/proton_pass.csv --me old.address@example.com --me new.address@example.org
```

```bash
footprint results --limit 0
```

```bash
footprint show spotify
```

```bash
footprint results --csv accounts.csv
```

Scanning again is safe: messages already seen (by a hash of their Message-ID) are
skipped, so overlapping exports are not double counted.

### The web UI

```bash
footprint ui
```

This prints a link like `http://127.0.0.1:8765/?token=…` and opens it in your browser. Pages:
**Next actions**, **Tracker** (filter, change statuses inline, notes, add tasks, import delistd,
export CSV), **Discovered** (scan results), **Requests** (drafts, previews, `.eml`, approve and send)
and **Settings**.

The UI is bound to `127.0.0.1` and that is not configurable. Each launch makes a new random token;
without it, other users on the machine and other websites in your browser get `403`. The Host header
must be `127.0.0.1` or `localhost`, which blocks DNS rebinding. Every POST needs a CSRF token and a
same-origin `Origin`, and a strict Content-Security-Policy blocks all third-party content (HTMX is
served locally). To use it from another computer on your home network, use an SSH tunnel rather than
exposing it:

```bash
ssh -L 8765:127.0.0.1:8765 you@home-server
```

Rendering or sending drafts needs your name and SMTP login, so the UI asks for your profile
passphrase ("Unlock"). It keeps the passphrase in memory only, until you lock the profile or stop the server.

### Commands

| Command | What it does |
|---|---|
| `footprint scan PATH... [--passwords CSV]...` | Scan MBOX files, `.eml` folders or `.zip` archives, plus password CSVs. `--me ADDR` (repeatable) or `--use-profile` sets your addresses; otherwise they are guessed from `Delivered-To`. `--all` includes newsletter-only senders. `--hibp` also checks HIBP. |
| `footprint results` | Ranked list. `--limit 0` for everything, `--priority breached --priority payment` to filter, `--csv FILE` / `--json FILE` to export. |
| `footprint show NAME_OR_DOMAIN` | Everything known about one service, including the evidence subject lines. |
| `footprint hibp --me ADDR...` | Check addresses with Have I Been Pwned (needs `HIBP_API_KEY`). |
| `footprint update-jdm` | Download the latest JustDeleteMe `sites.json`. |
| `footprint profile init / edit / show` | Your encrypted personal profile (see below). |
| `footprint wipe --yes` | Delete the scan database. |
| `footprint ui [--port N]` | The local web UI. |
| `footprint next` | The next 10 actions. |
| `footprint items [--kind K] [--status S] [--open] [-q TEXT] [--csv FILE]` | List or export tracker items. `--sync` adds accounts from scan results (`scan` does this too), `--add-defaults` adds the credit-freeze/identity tasks, `--add-google URL`, `--add-task TITLE`. |
| `footprint status ID STATUS [--note N] [--recheck-on DATE]` | Change an item's status. |
| `footprint import-delistd FILE.json` | Import data-broker status from `delistd export --format json`. |
| `footprint draft [--eligible \| --domain D \| --item ID] [--to ADDR] [--open]` | Draft deletion requests and write `.eml` files. Never sends. With no options it lists the accounts that need one. |
| `footprint drafts [--set-to ID=ADDR]` | List drafts; set a draft's recipient. |
| `footprint send [IDS...] [--dry-run]` | Show the drafts in full, then send them through SMTP only if you type `SEND`. |
| `footprint settings [--set KEY=VALUE]` | Daily send cap, SMTP host/port/security, re-check and follow-up days. |

Global option: `--db FILE` uses a different database.

## Getting your data out

### Gmail (Google Takeout)

1. Go to <https://takeout.google.com>, click **Deselect all**, then tick **Mail**.
2. Under "All Mail data included" you can keep everything; spam and trash are useful too,
   since old services often end up there.
3. Export as `.zip`. You will get `Takeout/Mail/All mail Including Spam and Trash.mbox`.
4. Give footprint the `.zip` directly, or the extracted `.mbox`.

Repeat for every old Google account you still control.

### Proton Mail

Either of these works:

- **Proton Mail Export Tool** (Proton's current export app, on Proton's website): exports one
  `.eml` file per message plus `.metadata.json` files. Point footprint at the export folder.
- **Proton Mail Bridge + Thunderbird**: add the Bridge IMAP account to Thunderbird and let it
  download your folders. Then export MBOX with the ImportExportTools NG add-on, or point
  footprint at Thunderbird's profile `Mail/` / `ImapMail/` folder, which holds MBOX files for folders kept offline.

### Thunderbird / other mail apps

Thunderbird keeps each folder as an MBOX file without an extension (for example `Inbox`).
Point footprint at the folder; it picks up files that start like an MBOX and skips the rest.
Most other mail apps can export MBOX.

### Password managers and browsers

footprint reads the site URL and login name from a CSV export, and nothing else. Columns are
detected automatically for Proton Pass, Bitwarden, 1Password, KeePassXC, Chrome/Edge/Brave,
Firefox and Safari.

- **Proton Pass:** Settings → Export → CSV.
- **Chrome / Edge / Brave:** Settings → Passwords → Export passwords.
- **Firefox:** about:logins → ⋯ → Export logins.

**These files contain your passwords in plain text.** footprint drops the password column the
moment each row is read and never stores it, but the file on disk is still there: delete it
(and empty the bin) as soon as the scan finishes.

## Data brokers with delistd

footprint does not contact data brokers or scrape people-search sites. Use
[delistd](https://github.com/drumandbytes/delistd) for that, then bring its status into the tracker:

```bash
delistd export --format json -o delistd.json
```

```bash
footprint import-delistd delistd.json
```

You can also upload the file in the UI (Tracker → Import delistd). Re-import whenever you like:
items are updated in place. delistd's stages map onto footprint's:

| delistd stage | footprint status |
|---|---|
| `email_sent`, `awaiting_response`, `form_filled`, `captcha_solved` | requested |
| `awaiting_confirmation` | awaiting confirmation (link to the confirmation URL) |
| `form_required`, `awaiting_captcha` | awaiting confirmation, flagged manual (link to the form) |
| `confirmed`, `no_data_held` | confirmed deleted, re-check 90 days after the broker's answer |
| `failed`, `rejected` | failed |

The export also contains your personal details, the letters delistd sent and the brokers' replies.
footprint reads none of those fields: only broker ids, names, websites, stages, dates and links.
delistd re-sends its own requests every 25 days; footprint's 90-day re-check is a reminder for
you to verify that the listing is really gone.

## Sending through Proton Mail Bridge

1. Run Proton Mail Bridge and open your account's **Mailbox details** (or **Mailbox configuration**).
   Note the SMTP host (normally `127.0.0.1`), port (normally `1025`), security (STARTTLS), username and the
   Bridge password. The Bridge password is not your Proton password.
2. Put the username, Bridge password and the From address in your encrypted profile:

   ```bash
   footprint profile edit
   ```

3. If Bridge's port or security differ from the defaults:

   ```bash
   footprint settings --set smtp_port=1025
   ```

Bridge uses a self-signed certificate. On `127.0.0.1` footprint accepts it, since the connection never
leaves your computer. To verify it anyway, export the certificate from Bridge and run
`footprint settings --set smtp_cafile=/path/to/cert.pem`. Any other host is always verified normally.

Other SMTP providers work too: set `smtp_host`, `smtp_port` and `smtp_security` (`starttls` or `ssl`)
and use an app password.

## Have I Been Pwned (optional)

HIBP's account search needs a paid API key from <https://haveibeenpwned.com/API/Key>.

macOS / Linux:

```bash
export HIBP_API_KEY=your-key
```

Windows (PowerShell):

```powershell
$env:HIBP_API_KEY = "your-key"
```

Then add `--hibp` to `footprint scan`, or run `footprint hibp --me you@example.com`.
This sends each of your email addresses, and nothing else, to HIBP. Requests are spaced out
to respect the rate limit. Services found only in a breach are added to the list too.

## Encrypted profile

Your name, postal addresses, date of birth, country and US state (to pick the request letter), and
your SMTP login live only in `profile.enc`. It is encrypted with AES-256-GCM under a key derived from
your passphrase with scrypt (N=2^17, r=8, p=1). Postal addresses and date of birth are optional and
are not put in the request letters.

```bash
footprint profile init
```

The plaintext exists only in memory while a command runs. The passphrase is asked for each time,
or read from `FOOTPRINT_PASSPHRASE` if set (handy for scripts, but it then sits in your
shell environment). There is no recovery if you forget it; run `footprint profile init --force`
to start over. `footprint scan --use-profile` takes your email addresses from the profile.

## Privacy model

**What footprint reads:** the files you pass it. From mail it reads headers only: From, To,
Cc, Delivered-To, Subject, Date, Message-ID, List-Unsubscribe, List-Id, Precedence and
Auto-Submitted. From password CSVs it reads the URL, username and creation time.

**What it stores**, all in one directory that only your user can read (`~/Library/Application Support/footprint`
on macOS, `%LOCALAPPDATA%\footprint` on Windows, `~/.local/share/footprint` on Linux; override
with `FOOTPRINT_HOME`):

| File | Contents | Encrypted? |
|---|---|---|
| `footprint.db` | Services (domain, name, dates, counts, which of your addresses, usernames from the password export), up to 25 subject lines + dates per service, truncated SHA-256 hashes of Message-IDs, breach names from HIBP; tracker items, your notes and status history; drafts as *template + recipient + account email/username* (no letter text) | No. Protected by file permissions; use FileVault / BitLocker / LUKS |
| `profile.enc` | Name, addresses, DOB, phones, emails, country/state, SMTP login | Yes, passphrase |
| `drafts/*.eml` | Draft emails you asked to save. **They contain your name**: delete them when done | No |
| `jdm_sites.json` | Public JustDeleteMe data (only after `update-jdm`) | Not needed |

**Never stored:** message bodies, attachments, passwords, notes or TOTP secrets from
password exports, raw Message-IDs, unsubscribe links (they often contain tracking tokens),
the personal details, letters and replies inside a delistd export, the text of request letters.

**Network:** footprint makes no network calls except these three, and each runs only when you ask:

1. `footprint update-jdm` downloads `sites.json` from `raw.githubusercontent.com`.
2. `--hibp` / `footprint hibp` sends your email addresses to `haveibeenpwned.com`.
3. SMTP to your configured server (normally Proton Mail Bridge on `127.0.0.1`), only for a batch of
   drafts you have just reviewed and approved, within the daily cap.

The web UI listens on `127.0.0.1` only and loads nothing from the internet. Links you click
("open ↗") open in your browser as usual.

There is no telemetry, no update check and no analytics, and no dependency that does them. The domain parser uses its bundled
suffix list and never fetches one. The test suite blocks all sockets to make sure of this.

**Logs:** footprint writes no log files and the web server's access log is off. Console output
shows counts, service names and domains; `show` prints evidence subject lines because you asked for them.

**What footprint will not do:** solve CAPTCHAs, get around bot detection, log in to sites for
you, or scrape people-search sites. Anything that needs a login, a CAPTCHA or an ID check
becomes a manual task with a direct link. Data-broker opt-outs are left to
[delistd](https://github.com/drumandbytes/delistd).

## Accuracy notes

- Detection is heuristic and mostly English, with some German, Spanish, French and Italian
  patterns. Add your own in `footprint/detect.py` (`EXTRA_PATTERNS`).
- Some services send from a domain unrelated to their site. Known cases are mapped in
  `footprint/domains.py` (`SENDER_ALIASES`); unmapped ones show up under the sending domain.
- "Dormant" means *no mail*. A service you still use but that never emails you also looks dormant.
- "closed?" means the latest account-related mail looked like a deletion or closure confirmation.
  Check before you trust it.

## Development

```bash
pip install --require-hashes -r requirements-dev.lock && pip install --no-deps -e .
```

```bash
pytest
```

The test mailbox in `tests/fixtures/` is generated by `tests/fixtures/make_fixture.py`. Everything
in it is invented; the person uses the reserved `example.com` / `example.org` domains. To change
it, edit the generator, re-run it and commit both. A test checks they match.

To update pinned dependencies, edit `pyproject.toml`, then:

```bash
pip-compile --generate-hashes --strip-extras -o requirements.lock pyproject.toml
```

```bash
pip-compile --generate-hashes --strip-extras --extra dev -o requirements-dev.lock pyproject.toml
```

## Licence

MIT. The vendored JustDeleteMe data (`src/footprint/data/jdm_sites.json`) is © the JDM Contrib Team,
MIT licence, see `src/footprint/data/JDM-LICENSE`.
