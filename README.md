# footprint

A local-only tool that helps one person find the online accounts they have
forgotten about and track their deletion.

footprint reads your mail exports and password-manager exports **on your own
computer**, works out which services you signed up for, and ranks them so you
know where to start. Nothing about you leaves the machine unless you explicitly
turn on one of the optional network features listed under
[Privacy model](#privacy-model).

> **Status:** Module 1 (account discovery) is implemented. Module 2 (action
> tracker and web UI, including importing [delistd](https://github.com/drumandbytes/delistd)
> broker status) and Module 3 (human-approved deletion-request drafts) are next.

## What it does (Module 1)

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
footprint scan ~/Downloads/takeout-2026.zip ~/Mail/proton-export/ --passwords ~/Downloads/proton_pass.csv --me old.address@gmail.com --me new.address@proton.me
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

Later modules need your name, postal addresses, date of birth and US state (to draft deletion
requests). These live only in `profile.enc`, encrypted with AES-256-GCM under a key derived
from your passphrase with scrypt (N=2^17, r=8, p=1).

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
| `footprint.db` | Services (domain, name, dates, counts, which of your addresses, usernames from the password export), up to 25 subject lines + dates per service, truncated SHA-256 hashes of Message-IDs, breach names from HIBP | No. Protected by file permissions; use FileVault / BitLocker / LUKS |
| `profile.enc` | Name, addresses, DOB, phones, emails, state | Yes, passphrase |
| `jdm_sites.json` | Public JustDeleteMe data (only after `update-jdm`) | Not needed |

**Never stored:** message bodies, attachments, passwords, notes or TOTP secrets from
password exports, raw Message-IDs, unsubscribe links (they often contain tracking tokens).

**Network:** footprint makes no network calls except these three, and each runs only when you ask:

1. `footprint update-jdm` downloads `sites.json` from `raw.githubusercontent.com`.
2. `--hibp` / `footprint hibp` sends your email addresses to `haveibeenpwned.com`.
3. (Module 3, upcoming) SMTP through your local Proton Mail Bridge, only for a batch of drafts you approve, with a daily cap.

There is no telemetry, no update check and no analytics. The domain parser uses its bundled
suffix list and never fetches one. The test suite blocks all sockets to make sure of this.

**Logs:** footprint writes no log files. Console output shows counts, service names and
domains; `show` prints evidence subject lines because you asked for them.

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
