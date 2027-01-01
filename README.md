# Lead Email Enricher

Find and verify owner email addresses for a lead list by generating name-based
candidates and probing them over SMTP from your VPS.

- Connects to the VPS over SSH.
- Resolves MX records locally, then runs the SMTP handshakes from the VPS so
  port 25 egress happens from the VPS IP, not your laptop.
- Detects catch-all domains from the first three generated name candidates
  **before** testing the rest: all three accepted means catch-all.
- Tests the eight effective name patterns in likelihood order, tries a common
  nickname before the formal first name, and stops at the first valid address.
  Patterns that produced zero valid addresses are no longer guessed.
- Handles leads that already include an email address: free-provider addresses
  and the owner's own address are verified as supplied without guessing, while
  role/other addresses (info@, sales@, another person's name) are discarded and
  the eight name patterns are generated instead.
- Never sends the SMTP `DATA` command, so no email is ever delivered.

---

## How it works

```
Leads CSV/JSONL
      │
      ▼
Domain resolution (company email first, website fallback)
      │
      ▼
MX lookup (null MX / A-record fallback handled)
      │
      ▼
SSH to VPS ──► upload standalone stdlib worker ──► EHLO / MAIL FROM
                                                  │
                                                  ├─ RCPT candidate guesses 1..3 (catch-all?)
                                                  ├─ RCPT candidate 1..8 (nickname first)
                                                  └─ QUIT
      │
      ▼
CSV outputs + JSON summary + resumable state
```

One SMTP session is used per domain. Multiple leads on the same domain share the
session, and duplicate candidate addresses are probed once. The worker reconnects
when a server closes the connection or the per-session RCPT limit is reached.

Every SMTP handshake attempt — the first connection, each catch-all check probe,
and each candidate probe — is spaced by a base delay plus random jitter
(6 + 0–2 seconds by default, i.e. 6–8 seconds between handshakes).

Long lists can be split into sessions across the day (see `--session K/N`).

---

## Safety

The worker only sends:

```
EHLO / HELO
MAIL FROM
RCPT TO
RSET
QUIT
```

It never sends `DATA` or a message body. Tests assert this with a fake SMTP
server.

Use a **throwaway probe domain** that you control for `HELO` and `MAIL FROM`.
Do not use an outreach/sending domain, because some servers may treat probe
traffic as suspicious. Keep the probe volume low and respect provider policies.

Catch-all detection is inherently probabilistic: a catch-all domain accepts
every address, so no individual mailbox can be confirmed there. The tool flags
those domains instead of pretending the address is verified.

---

## Install

Requires Python 3.9+.

```bash
cd lead-email-enricher
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
```

For tests:

```bash
pip install -r requirements-dev.txt
python -m pytest
```

---

## VPS prerequisites

1. **Outbound port 25 open.** Many providers block it by default; ask the
   provider to unblock it. The tool checks this before doing any work.
2. **Python 3 on the VPS.** The worker uses only the standard library.
3. **SSH access** with a key (recommended) or password.
4. **A probe domain** with valid DNS, e.g. `verifier.yourdomain.com`, and a
   mailbox/alias such as `probe@yourdomain.com`. These are used for `HELO` and
   `MAIL FROM`; they do not need to receive mail.
5. A reverse DNS/PTR record that matches the VPS hostname is strongly
   recommended. It improves acceptance rates and reduces false blocks.

Test the whole path before a real run:

```bash
python enrich.py --check
```

This connects over SSH, uploads the worker, runs its self-test, and attempts a
port 25 connection from the VPS to a known mail server.

---

## Configuration

A `.env` file is already in the project folder. Open it and fill in the top
three values:

```bash
VPS_HOST=203.0.113.10                 # your VPS IP
VPS_USER=root                         # SSH username
VPS_SSH_PASSWORD=PASTE_YOUR_PASSWORD  # SSH password
```

Then test it:

```bash
python enrich.py --check
```

`.env` is loaded automatically from the current directory (or the folder that
contains `enrich.py`), so you never need to pass `--env`. It is gitignored, so
your password is not committed. Use `--env other.env` to load a different file.

`--check` only needs the three SSH values. For real runs, also fill in the SMTP
probe identity, which must be a **throwaway domain you control**, not an
outreach domain:

```bash
SMTP_HELO_HOSTNAME=verifier.mydomain.com
SMTP_MAIL_FROM=probe@verifier.mydomain.com
```

If you prefer key auth, comment out `VPS_SSH_PASSWORD` and set
`VPS_SSH_KEY=C:\Users\you\.ssh\id_ed25519` instead.

The tool reads these environment variables (all optional except the SSH and SMTP
identity fields):

| Variable | Default | Purpose |
|---|---|---|
| `VPS_HOST` (or `KAMATERA_IP`) | — | VPS hostname/IP |
| `VPS_PORT` | `22` | SSH port |
| `VPS_USER` | — | SSH user |
| `VPS_SSH_KEY` | — | Private key path |
| `VPS_SSH_KEY_PASSPHRASE` | — | Key passphrase |
| `VPS_SSH_PASSWORD` | — | Password auth (prefer keys) |
| `VPS_STRICT_HOST_KEY` | `0` | `1` = reject unknown host keys |
| `VPS_REMOTE_PYTHON` | `python3` | Interpreter on the VPS |
| `SMTP_HELO_HOSTNAME` | — | EHLO/HELO hostname |
| `SMTP_MAIL_FROM` | — | MAIL FROM probe address |
| `SMTP_PORT` | `25` | SMTP port |
| `SMTP_TIMEOUT` | `10` | Socket timeout (seconds) |
| `ENRICH_CONCURRENCY` | `1` | Domains processed in parallel |
| `ENRICH_DELAY_SECONDS` | `6` | Base gap between SMTP handshake attempts (`0` = no delay) |
| `ENRICH_DELAY_JITTER_SECONDS` | `2` | Random `0..N` extra seconds added to each gap (`0` = fixed delay) |
| `ENRICH_SESSION` | — | Process only session `K/N` of the domain list (e.g. `2/5`) |
| `ENRICH_MAX_RCPT_PER_SESSION` | `40` | Reconnect after N RCPTs |
| `ENRICH_MAX_SECONDS_PER_DOMAIN` | `1800` | Per-domain time budget (raise it if a domain has many leads) |
| `ENRICH_GREYLIST_RETRY_SECONDS` | `0` | Retry a 4xx candidate once after N seconds |
| `ENRICH_PROBE_CATCHALL` | `0` | Probe candidates even on catch-all domains |
| `ENRICH_SKIP_PORT25_CHECK` | `0` | Continue even if the port 25 check fails |
| `ENRICH_PORT25_CHECK_HOST` | `gmail-smtp-in.l.google.com` | Connectivity check target |
| `ENRICH_MX_TIMEOUT` | `5` | DNS MX timeout |
| `ENRICH_MAX_MX_HOSTS` | `2` | MX hosts to try per domain |

Unknown SSH host keys are auto-added by default and the SHA-256 fingerprint is
printed. Use `--strict-host-key` (or `VPS_STRICT_HOST_KEY=1`) to reject them.

---

## Input

CSV (or JSONL) with a header row. Column names are flexible:

| Data | Accepted headers |
|---|---|
| Owner name | `owner_name`, `name`, `full_name`, `contact_name`, or `first_name` + `last_name` |
| Company email | `company_email`, `email`, `work_email`, `business_email`, `contact_email` |
| Website | `website`, `company_website`, `url`, `site`, `domain` |
| Company | `company`, `company_name`, `organization` |
| ID (optional) | `id`, `lead_id`, `row_id` |

Example `examples/leads.csv`:

```csv
owner_name,company_email,company_website,company
John Morad,info@flye.ai,https://flye.ai,Flye
Jane O'Connor,,https://www.acme.co.uk/about,Acme
```

Run a preview without SMTP:

```bash
python enrich.py examples/leads.csv --dry-run
```

This shows the resolved domain, MX host, and the generated candidates for every
lead.

---

## Domain resolution

1. **Company email domain first**, with the local part stripped:
   `info@flye.ai` → `flye.ai`.
2. **Website domain fallback** when there is no usable company email:
   `https://www.acme.co.uk/about` → `acme.co.uk` (`www.` and path removed).
3. If neither yields a usable domain, the lead is marked `invalid_lead` and is
   not probed.

Webmail/social domains (Gmail, Outlook, LinkedIn, etc.) are still accepted and
probed, but flagged with `domain_type=webmail` or `social` and
`big_provider=True`. They are usually a sign that the lead has no real company
domain.

---

## Provided emails (leads that already include an address)

If the lead file has an email column, the address is classified before any
candidate is generated. The result is recorded in `email_handling`:

| `email_handling` | When | What gets probed |
|---|---|---|
| `provided_free_provider` | The supplied address is on a free/webmail provider (Gmail, Outlook/Hotmail, Yahoo, iCloud, Proton, Shaw, Bell, Telus, Rogers, Videotron, Cogeco, Eastlink, SaskTel, etc. — see `FREE_EMAIL_PROVIDERS` in `src/domains.py`) | Only the supplied address. No name guessing on a free provider. |
| `provided_owner_address` | The supplied address is on a company domain and its local part belongs to the owner | Only the supplied address. No guessing. |
| `provided_discarded` | The supplied address is a role inbox (`info@`, `hello@`, `sales@`, `office@`, `contact@`, `admin@`, ...), a company alias, another person's name, or any other local part that is not the owner's | The supplied address is dropped. The eight name patterns are generated on that email's domain and probed in order. |
| `guessed` | No usable supplied email (missing email or malformed address) | The eight name patterns on the website domain. |

The supplied address's domain still wins over the website domain for both
discarded and name-pattern generation, matching the normal priority rule.

**What counts as the owner's address:** the eight probed pattern forms (`john`,
`johndoe`, `jdoe`, `john.doe`, `doe`, `j.doe`, `john.d`, `jd`), legacy forms
still recognised when supplied (`doejohn`, `john_doe`, `doe.john`, `john-doe`,
`j`, `john1`, `john123`, `djohn`), plus common name-derived forms that are
clearly the owner: surname only (`danko@`), last + first initial (`clarkj@`),
possessive (`lanas@`), generational suffix (`pierresr@`, `johnjr@`), and common
nicknames (`steve@` for Stephen, `bob@` for Robert, `mike@` for Michael, ...).
Case, dots, underscores, hyphens and trailing digits are ignored when
comparing. Concatenated first + last initial (`johnd@`, `adamc@`) is
intentionally rejected; the dotted form (`john.d@`, `adam.c@`) is accepted. A
different person's name (`adam@` for Zach, `kurt@` for Terry) or a wrong initial
(`tbenoit@` for Grant Benoit) is **not** the owner and is discarded.

**Free providers are never name-guessed.** For example `sudburylocksmith@gmail.com`
is verified as supplied even though the local part is the company name, while
`info@flye.ai` is discarded and patterns such as `john@flye.ai` are tried.

---

## Review before use

SMTP `RCPT TO` only proves that the mail server accepts the address. It cannot
prove that the mailbox belongs to the person in the lead row, so treat the
script as a candidate finder and review its output:

- **Read `email_handling`.** Confirm each `provided_discarded` row really has a
  role/other address. If a supplied address looks like the owner's real mailbox
  but was discarded, add the form to the owner matcher (or set it aside for
  review) instead of blindly using the guesses.
- **Check which pattern matched.** `pattern_order` 1 (`first@`) and other short
  guesses can belong to a different person with the same name; the SMTP `250`
  only confirms that mailbox exists.
- **Catch-all results are unverified.** `status=catch_all` (with
  `suggested_email`) and `valid_on_catchall` mean the domain accepts every
  address. Do not treat those as confirmed owner mailboxes.
- **Review the raw SMTP evidence** in `attempts`, `smtp_code`, and
  `smtp_message`, and retry `blocked`, `temp_fail`, `timeout`, and `error` rows.
  Sender-IP reputation blocks are saved as `ip_blocked` and a persistent domain
  list (see *IP block list*), so they are not retried from the same IP.
- **Free-provider addresses** are supplied by the lead source, not generated;
  if the supplied address bounces, the tool reports `not_found` and does not
  guess alternatives.

---

## Candidate patterns

Given `John Doe` and `example.com`, candidates are tested in this exact order:

| # | Pattern | Example | Description |
|---|---|---|---|
| 1 | `first` | `john@example.com` | First name only |
| 2 | `flastname` | `jdoe@example.com` | First initial + last name |
| 3 | `first.last` | `john.doe@example.com` | First name + dot + last name |
| 4 | `firstname` | `johndoe@example.com` | First name + last name concatenated |
| 5 | `lastname` | `doe@example.com` | Last name only |
| 6 | `f.lastname` | `j.doe@example.com` | First initial + dot + last name |
| 7 | `first.l` | `john.d@example.com` | First name + dot + last initial |
| 8 | `fl` | `jd@example.com` | First initial + last initial |

The order follows observed hit rates across the completed runs (`first` ≈36% hit
rate per attempt, `flastname` ≈16%, `first.last` ≈11%, `firstname` ≈5%, with
`fl`, `f.lastname`, `lastname`, and `first.l` lower). Patterns that produced
zero valid addresses — `lastnamefirst`, `first_last`, `last.first`,
`first-last`, `f`, `first1`, `first123`, and the earlier `lastfirstname` — were
removed from guessing.

**Nicknames are prioritized.** Within each pattern, a common nickname for the
owner's first name is probed before the formal spelling, with the formal name
kept as a fallback. For example, `Robert Smith` tries `bob@`, `robert@`,
`bsmith@`, `rsmith@`, `bob.smith@`, `robert.smith@`, ...; `Michael Doe` tries
`mike@` then `michael@`; `Christopher Doe` tries `chris@` then
`christopher@`. If the lead already uses the nickname (`Mike Doe`), that
nickname still comes first with the formal name as fallback.

The removed patterns (`lastnamefirst` `doejohn@`, `first_last` `john_doe@`,
`last.first` `doe.john@`, `first-last` `john-doe@`, `f` `j@`, `first1`
`john1@`, `first123` `john123@`, and `lastfirstname` `djohn@`) are no longer
probed as hidden guesses. They are still recognised as owner-address forms when
they appear in a supplied email address, so such addresses are verified as
supplied instead of being discarded.

Name handling:

- Titles (`Dr.`, `Prof.`, ...) and suffixes (`Jr.`, `PhD`, `III`, ...) are removed.
- `Doe, John` is parsed as first `john`, last `doe`.
- Accents are stripped: `José` → `jose`.
- Hyphens and apostrophes are removed: `Mary-Jane O'Connor` → `maryjane`,
  `oconnor`.
- A multi-part surname uses the final token: `John van der Berg` → last `berg`.
- A single name produces only the first-name pattern (nickname then formal).
- Duplicate candidates are removed while preserving order.

---

## Catch-all logic

There is no random control mailbox. For each domain the worker probes the first
three generated name-pattern candidates in order:

- **All three accepted (2xx)** → the domain is catch-all. It is flagged
  `is_catch_all=True`, `catch_all_check=accepted`, every lead on that domain gets
  status `catch_all`, and no further candidates are probed (unless
  `--probe-catchall` is set). The first generated pattern is recorded as
  `suggested_email`, but it is explicitly unverified.
- **Any one rejected (5xx)** → not catch-all. The check stops immediately and
  the candidate results are reused from cache while probing the lead normally.
- **Temporary/unknown (4xx, policy block, timeout)** before a rejection or all
  three acceptances → `catch_all_check=inconclusive`. Further candidates are
  **not** probed, because a `250` could just be catch-all acceptance. Leads are
  marked `temp_fail` (4xx) or `blocked` (other failures) with the check reply in
  `error`, so `--retry-failed` can try them again later. A 4xx check probe is
  retried once when `--greylist-retry-seconds` is set.
- **Fewer than three generated candidates** (supplied-address-only leads,
  partial names, or free-provider addresses where guessing is forbidden) →
  `catch_all_check=not_applicable`; the supplied address is probed directly
  without a catch-all check. For supplied owner addresses on company domains,
  name-pattern guesses are still generated solely for this check, while the
  supplied address is tested separately.

---

## Usage

```bash
# 1. Verify SSH + port 25 and exit
python enrich.py --check

# 2. Preview domains and candidates without SMTP
python enrich.py leads.csv --dry-run

# 3. Full run over SSH
python enrich.py leads.csv --out results/

# 4. Test a single domain or a few leads
python enrich.py leads.csv --domain flye.ai
python enrich.py leads.csv --limit 10

# 5. Resume an interrupted run (auto-resume is the default when state exists)
python enrich.py leads.csv --out results/ --resume

# 6. Retry blocked/temp_fail/timeout leads from the state file
python enrich.py leads.csv --out results/ --resume --retry-failed

# 7. Run directly on the VPS (no SSH hop)
python enrich.py leads.csv --transport local
```

Useful pacing options:

```bash
python enrich.py leads.csv --concurrency 1 --delay-seconds 6 --delay-jitter-seconds 2

# Split the domain list into 5 sessions and run one session at a time
# (each run saves state, so the next session resumes where the last one stopped)
python enrich.py leads.csv --out results --session 1/5
python enrich.py leads.csv --out results --session 2/5
...
python enrich.py leads.csv --out results --session 5/5
```

Every SMTP handshake attempt — the initial connection, each catch-all check
probe, and each candidate probe — starts at least `--delay-seconds` (default 6)
after the previous one, plus a random `0..--delay-jitter-seconds` (default 2)
so gaps range from 6 to 8 seconds. The first attempt of a domain starts
immediately, so an 8-candidate lead takes about 55–70 seconds to check. Lowering
the delay or raising concurrency increases the chance of greylisting or blocks
from the destination.

`--session K/N` slices the ordered list of unique actionable domains into N
equal chunks (boundaries stay fixed across resumed runs). Already-completed
domains are skipped, so sessions can be run in order through the day (or
resumed after an interruption). With the 671-lead master list (529 domains),
5 sessions are 106/106/106/106/105 domains — roughly 45–50 minutes each at the
default 6–8 s pacing.

All sessions must use the same `--out` directory so they share one state file.
Resume is automatic when that state file exists (no `--resume` flag needed for
sessions 2–5). If a previous run's state is already in that directory and you
want a fresh full run, point `--out` at a new directory (e.g.
`results/master-5sessions`) rather than overwriting the old state.

---

## Outputs

For `leads.csv`, the run writes to `results/`:

| File | Contents |
|---|---|
| `leads_enriched_<timestamp>.csv` | All leads, in input order |
| `leads_verified_<timestamp>.csv` | Status `valid` only |
| `leads_catch_all_<timestamp>.csv` | Catch-all leads (including `valid_on_catchall`) |
| `leads_unverified_<timestamp>.csv` | Not found, blocked, temp fail, no MX, invalid, etc. |
| `leads_summary_<timestamp>.json` | Counts, catch-all domains, config (redacted), paths |
| `leads_state.json` | Resumable state (not timestamped) |

Key columns:

| Column | Meaning |
|---|---|
| `status` | `valid`, `valid_on_catchall`, `catch_all`, `not_found`, `blocked`, `ip_blocked`, `temp_fail`, `timeout`, `no_mx`, `null_mx`, `invalid_lead`, `error`, `dry_run` |
| `valid_email` | The verified address, when found |
| `pattern` / `pattern_order` | Which pattern matched (`provided` or one of the eight guesses) |
| `suggested_email` | Best guess (first pattern) for catch-all leads |
| `is_catch_all` / `catch_all_check` | Catch-all flag and control result |
| `mx_host` / `mx_source` | MX host and whether MX, A-record fallback, null MX, or none |
| `attempts` | JSON array of every RCPT attempt with code and message |
| `candidates_generated` | All generated candidate emails, semicolon-separated |
| `domain_source` | `company_email` or `website` |
| `domain_type` | `company`, `webmail`, or `social` |
| `email_handling` | `provided_free_provider`, `provided_owner_address`, `provided_discarded`, or `guessed` (see *Provided emails*) |
| `big_provider` | Gmail/Outlook/Yahoo/etc. flag |
| `error` | Domain-level or worker error, when relevant |
| `notes` | Human-readable note, including which supplied address was discarded and why |

SMTP reply handling:

| Reply | Meaning |
|---|---|
| `250/251/252` | Accepted — candidate is valid |
| `550/551/553/554` with user-unknown wording | Rejected — mailbox not found |
| `550 5.4.1 Recipient address rejected: Access denied` (Exchange Online DBEB) | Rejected — unknown recipient, not a sender block |
| `5xx` with `5.7.x` / policy / blocklist wording | `blocked` — not a missing-mailbox signal; sender-IP reputation blocks become `ip_blocked` and are saved in the IP block list |
| Non-220 greeting banner (e.g. `521 ... no PTR record`, `554 ... AUP#DNS`) | `blocked` (or `ip_blocked` for the saved IP block list) — server refused the VPS; reason is kept in `error` |
| `421/450/451/452` | `temp_fail` — greylisting or temporary refusal |
| timeout / connection failure | `blocked` or `error` — inconclusive |

---

## Resume and state

State is saved after each domain finishes, so an interruption loses at most the
domain in flight. On the next run:

- If `leads_state.json` exists and matches the input file hash, completed leads
  are skipped automatically.
- `--resume` requires the state file and a matching input hash.
- `--no-resume` starts fresh (the old state is overwritten after the first save).
- `--retry-failed` re-runs `blocked`, `temp_fail`, `timeout`, and `error` leads.
  Domains in the IP block list stay `ip_blocked` and are skipped.

### IP block list

Sender-IP reputation blocks (Proofpoint Dynamic Reputation, Vade Threat List,
Spamhaus/Cloudmark/SpamCop wording, MAIL FROM blacklist replies, missing PTR,
etc.) are saved by domain in `results/ip-blocked-domains.json`
(`ENRICH_IP_BLOCK_FILE` overrides the path). Rows whose error matches these
replies are stored as `ip_blocked` and are skipped on resume **and** with
`--retry-failed`, so the same blocked endpoint is not hammered from a flagged
IP. Temporary failures (timeouts, network unreachable, DNS errors, relay access
denied) stay `blocked`/`temp_fail`/`timeout` and are not added to the list.
Proofpoint MX domains are parked as `ip_blocked` without probing when
`ENRICH_PARK_PROOFPOINT=1`.

To retry those domains later, rerun from a clean sending IP and either delete
`results/ip-blocked-domains.json` or remove the domains you want to retry. The
first new run migrates older `blocked` rows that match IP-block wording into
the block list.

If you edit the input CSV, its hash changes and the state is treated as stale.
Use `--no-resume` to start over deliberately.

---

## Rerun not-found leads (only untried guesses)

`--rerun-from STATE_JSON` is a separate run mode for leads that came back
`not_found` in a prior run. It reads the prior state, keeps only leads whose
prior status matches `--rerun-status` (default `not_found`), regenerates the
current candidate list, and **removes every candidate that already appears in
any prior `attempts`**. Only newly available guesses are probed — for example
patterns added after the original run or nickname variants — so the same
address is never probed twice.

For several lists, `--rerun-manifest MANIFEST_JSON` runs a combined rerun. It
reads every source input and prior state listed in the manifest, builds one
attempted-email ledger across all sources, filters candidates against that
ledger, and combines the selected leads into one run. Leads get unique prefixed
IDs (`<source_label>::<original_id>`); the CSV outputs carry `source_list` and
`original_lead_id`, and duplicate leads/domains across lists share the worker's
probe cache so each new address is probed only once per domain.

```bash
# Single list. Use a FRESH --out directory so the original state/outputs stay untouched.
python enrich.py leads/owner-names-962.csv \
  --rerun-from results/owner-names-962/owner-names-962_state.json \
  --out results/notfound-rerun \
  --transport local

# Combined multi-list rerun.
python enrich.py --rerun-manifest rerun_manifest.json \
  --out results/notfound-rerun \
  --transport local

# Another prior status (e.g. retry temp_fail leads with the same rule):
python enrich.py leads.csv --rerun-from state.json --rerun-status temp_fail --out results/rerun-temp
```

Example manifest:

```json
{
  "status": "not_found",
  "combined_input": "results/notfound-rerun/notfound-rerun-input.csv",
  "sources": [
    {"label": "master", "input": "leads/master.csv", "state": "results/master_state.json"},
    {"label": "owner-962", "input": "leads/owner-names-962.csv", "state": "results/owner-names-962/owner-names-962_state.json"}
  ]
}
```

Relative paths in the manifest resolve from the manifest's directory. The
combined input CSV is rewritten deterministically from the selected leads and
is used as the rerun's input fingerprint, so auto-resume works after an
interruption.

An optional `"attempted_states": ["path/to/state.json"]` list adds state files
to the attempted-email ledger **without** selecting leads from them. This is
useful when restarting a rerun after changing patterns: the in-flight rerun
state prevents any address it already probed from being probed again, while the
report still covers only the original source lists.

What it writes:

- `<stem>_rerun_<status>_<timestamp>.csv` — one row per prior-status lead:
  `source_list`, `lead_id` (original), `combined_lead_id`, `domain`,
  `prior_attempts`, `new_candidates`, `new_candidate_emails`, `selected`, `note`.
  Leads with nothing new to probe are listed with `selected=no` and skipped.
- The usual `enriched` / `verified` / `catch_all` / `unverified` / `summary`
  files and `<stem>_state.json` for the selected leads only. The summary adds
  `rerun_from`, `rerun_status`, `rerun_report`, `rerun_leads_in_prior_status`,
  `rerun_leads_selected`, and `rerun_untried_candidates`.

Only leads where every new candidate was rejected are marked `not_found`. If
any new candidate is throttled (`temp_fail`) or policy-blocked (`blocked`), the
lead keeps that retryable status (or `catch_all` when the three-candidate check
shows a catch-all domain); these are never folded into `not_found`.

The rerun state is independent of the original state, so resume, `--retry-failed`
and `--session K/N` work the same way inside the rerun output directory.

---

## Testing

```bash
python -m pytest
```

The suite covers:

- exact candidate patterns and name normalization;
- company-email priority and website fallback;
- supplied-email handling: free providers and owner addresses verified as supplied, role/other addresses discarded and patterns generated, extra owner forms and nicknames recognised;
- MX ordering, null MX, NXDOMAIN, timeout, A-record fallback, caching;
- SMTP reply classification and multiline replies;
- catch-all detection from the first three generated candidates;
- early stop at the first valid candidate;
- no `DATA` command ever sent;
- `MAIL FROM` domain blocks and policy blocks;
- pipeline outputs, state, resume, retry, dry-run, and local transport;
- not-found reruns that select only leads with untried candidates, filter out prior attempts, and combine multiple lists against one shared attempted-email ledger.

The fake SMTP server in `tests/fake_smtp.py` lets the worker run end-to-end on
`127.0.0.1` without port 25 or a VPS.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Port 25 check ... failed` | The VPS blocks outbound 25. Ask the provider to unblock it. Use `--skip-port25-check` only if you are sure. |
| `No Python 3 interpreter found` | Install `python3` on the VPS or set `VPS_REMOTE_PYTHON`. |
| SSH host key rejected | Remove the stale key from `known_hosts`, or allow auto-add (default), or pass `--strict-host-key` after verifying the fingerprint. |
| `paramiko is required` | `pip install -r requirements.txt`. |
| Everything is `blocked` | The VPS IP may have poor reputation, no PTR, or the destination blocks probing. Lower concurrency, increase delays, add PTR. |
| Many `temp_fail` | Greylisting. Retry later with `--retry-failed`, or set `--greylist-retry-seconds 60`. |
| `catch_all` for a domain | The domain accepts every address. No individual mailbox can be verified; use `suggested_email` as a guess only. |
| `no_mx` / `null_mx` | The domain cannot receive mail. Drop the lead. |
| A known-good address is `not_found` | Some servers hide mailbox existence from unknown senders or use different patterns. Check `attempts` for the exact replies. |

---

## Project layout

```
lead-email-enricher/
├── enrich.py                  # CLI entry point
├── requirements.txt
├── requirements-dev.txt
├── .env                       # YOUR connection settings (gitignored)
├── .env.example               # template / reference
├── examples/leads.csv
├── src/
│   ├── config.py              # env/CLI config + validation
│   ├── domains.py             # email/website → domain
│   ├── leads.py               # CSV/JSONL parsing + header aliases
│   ├── models.py              # Lead / LeadResult
│   ├── mx.py                  # MX + null MX + A fallback
│   ├── names.py               # name parsing + 8 guess patterns + nicknames
│   ├── pipeline.py            # grouping, concurrency, state, outputs
│   ├── smtp_worker.py         # standalone VPS worker (stdlib only)
│   └── transport.py           # SSH and local transports
└── tests/
    ├── fake_smtp.py
    ├── test_config.py
    ├── test_domains.py
    ├── test_leads.py
    ├── test_mx.py
    ├── test_names.py
    ├── test_pipeline.py
    ├── test_transport_local.py
    └── test_worker.py
```

---

## Limitations

- Catch-all domains cannot be verified per mailbox. The tool flags them.
- Some providers (Gmail, Outlook, Yahoo) rate-limit or block SMTP probing from
  new VPS IPs; results there are best-effort.
- SMTP probing does not prove deliverability forever; mailboxes change.
- The tool deliberately does not use a third-party verification API, so it
  depends on the VPS IP's reputation and port 25 access.
- The remote worker file remains in `/tmp` on the VPS and is reused by content
  hash. It contains no secrets.
