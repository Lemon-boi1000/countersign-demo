# Countersign

**A second signature for risky code changes, starting with code that moves money.**

Countersign runs on every pull request. It replays last week's real requests through the old code and the new code, checks the results against money rules, and stops the change if anything comes out wrong. To go ahead, the developer fixes it, or a named person (here, the payments lead) signs for that exact commit. It works like a bank's maker–checker rule: one person makes a change, a second person checks it.

> **Status:** an early, working version. It runs as a GitHub Action and is shown here on two sample APIs with made-up data. No real company has run it yet. See [Limits](#limits) and [What's next](#whats-next).

- [Website and interactive demo](https://bhanujangid067.github.io/countersign-demo/)
- [Three-minute video](https://youtu.be/G3fcU_5YhG4)
- [Talk to us](https://bhanujangid067.github.io/countersign-demo/contact.html)

---

## What it catches

**A mistake.** A developer changes the refund API so `amount` means rupees instead of paise (₹1 = 100 paise), and updates the mobile app to match. All 4 unit tests pass. Countersign finds:

- **Who will break:** 2 of the 8 apps that call the API still send paise, the merchant dashboard and the partner shopping app.
- **Whether the money is right:** replaying last week's 4,180 refunds, 890 come out wrong. A customer who paid ₹900.00 would get ₹90,000.00 back, ₹94.1 crore too much across the week.

The check fails and the pull request comment shows the exact refunds. The developer adds an explicit unit, every refund matches, and the change merges.

**A decision.** Finance asks for manual review of refunds above ₹1,00,000. The change works as intended, but 7 refunds from last week (₹10 lakh in all) would now wait for a person. Countersign can't tell a mistake from a decision, so it stops this too and shows the money. The payments lead signs for that commit, and their reason goes into the comment and the audit record.

| Branch | Change | Unit tests | Who breaks | Money | Result |
|---|---|---|---|---|---|
| `bad-change` | `amount` read as rupees | 4 pass | 2 apps | 890 of 4,180 wrong | Stopped |
| `fix` | explicit `unit`, paise by default | 6 pass | none | all 4,180 right | All clear |
| `review-limit` | manual review above ₹1,00,000 | 5 pass | 1 app | 7 turned away | Stopped, then signed |

---

## How it works

Countersign runs three checks inside your own CI.

1. **Who will break?** ([`check_callers.py`](countersign/check_callers.py)) It compares the API spec before and after. A format check ([oasdiff](https://github.com/oasdiff/oasdiff)) sees nothing wrong, because a number is still a number, so Countersign also compares what each field means: its unit, limits and description. Then it works out what each app really sends, from client code in the repo or from requests recorded in the gateway log.
2. **Is the money right?** ([`check_money.py`](countersign/check_money.py)) It sends last week's masked requests through both versions of the code and checks each result against rules such as `refund_out <= paid`. A payment that went out before and would now be turned away also counts. It totals the difference, overall and per app.
3. **Who signs off?** ([`report.py`](countersign/report.py), [`github.py`](countersign/github.py)) If anything is risky, the change is stopped until the named approver approves that exact commit. A new commit needs a new approval. Countersign posts one comment, adds a label, requests the review and saves an audit record.

Rules can come from a pack. The first pack covers Indian payments, each rule with its NPCI or RBI source. Rules you don't want public can live in a private folder, listed under `rule_dirs` in `countersign.yaml`.

### Why a pull request can't switch it off

- Countersign's code, rules, packs and replay data come from the **base branch**, never from the pull request being checked.
- The pull request's code runs in **its own process** ([`sandbox.py`](countersign/sandbox.py)) with a clean environment, no tokens and a time limit. It only prints amounts back as data. [`tests/test_isolation.py`](tests/test_isolation.py) tries to rewrite the rules check and fake the old results, and fails.
- It **fails closed:** missing, malformed or late results, or Countersign's own files changing mid-run, stop the change.
- **Countersign's own files have an owner.** [`.github/CODEOWNERS`](.github/CODEOWNERS) makes the payments lead the code owner of the workflows, Countersign's code, its config and the rule packs, so GitHub asks them to review any pull request that changes the checker. Turn on "Require review from Code Owners" in your branch rules to make their approval required.

Not covered yet: the separate process runs as the same user on the same machine. Running each branch in a locked-down container is the next step.

### The audit trail

After each run, [`audit-trail.yml`](.github/workflows/audit-trail.yml) adds the record to a ledger on the `audit-trail` branch. Each record holds the fingerprint of the one before it, so changing, removing or reordering an old record breaks the chain:

```bash
python -m countersign.audit verify --ledger ledger.jsonl
```

The ledger's fingerprint is also published as a signed GitHub attestation, so the team can't quietly rebuild the chain:

```bash
gh attestation verify ledger.jsonl --repo <owner>/<repo>
```

After each merge to `main`, it also saves a money fingerprint of the release and warns if money out drifted by more than 0.5% since the last one.

---

## Try it on your laptop

One-time setup (needs internet):

```bash
python3.11 -m venv .venv
.venv/bin/pip install -r requirements.txt
brew install oasdiff        # optional
```

Then, offline:

```bash
scripts/demo_local.sh
```

It runs the normal tests and Countersign's checks on each branch, exactly as the GitHub check does: stopped, fixed, then the second change signed. It also writes a dashboard to `out/local/dashboard.html`.

The website is in `site/`. Open `site/index.html` in a browser; the demo is `site/demo.html`. Every number on it comes from a real run of the checks (`scripts/demo_local.sh` writes `site/data.js`).

Countersign's own tests:

```bash
.venv/bin/python -m pytest tests
```

---

## Use it on your own repo

Countersign is a GitHub Action. It runs in your CI, so your code and data stay with you.

**You need:**

- **A handler:** the Python function that decides how much money moves. It takes the request as a dict and returns a dict with the amount. Countersign calls it thousands of times, so it must not send anything for real.
- **Replay data:** a CSV with a masked copy of recent payments: an id, the app that sent it, what was asked for, and the amount your rules compare with.
- **A gateway log:** one line of JSON per app that calls the API, with a few recorded requests. See [`data/gateway_log.jsonl`](data/gateway_log.jsonl).
- **Money rules:** one comparison each, such as `out <= reference`. See [`countersign/rules.yaml`](countersign/rules.yaml).

**Steps:**

1. Add `countersign.yaml` to your repo's root. Start from [this repo's](countersign.yaml) or the [payouts example's](examples/payouts/before/countersign.yaml), and change the paths, the approver and the field names.
2. Add `.github/workflows/countersign.yml`:

   ```yaml
   name: Countersign
   on: pull_request
   permissions:
     contents: read
     pull-requests: write   # comment, request a reviewer
     issues: write          # labels
   jobs:
     countersign:
       name: Countersign
       runs-on: ubuntu-latest
       steps:
         - uses: bhanujangid067/countersign-demo@main
   ```

3. Copy [`countersign-review.yml`](.github/workflows/countersign-review.yml), so an approval re-runs the check.
4. Make **Countersign** a required status check on your main branch, and dismiss stale approvals when new commits are pushed.
5. If a job runs your normal tests, pass its result on, so audit records say whether your tests passed. Without it they say "not run":

   ```yaml
       countersign:
         needs: tests
         # ...as above, then:
         steps:
           - uses: bhanujangid067/countersign-demo@main
             with:
               tests: ${{ needs.tests.result }}
   ```

GitHub-hosted runners are GitHub's machines. If your payment data can't go there, use self-hosted runners.

[`examples/payouts/`](examples/payouts/README.md) shows the same code on a payout API, where it catches a fee bug that changes no API field at all.

---

## Limits

- No real company has run it yet. Everything here is sample data.
- Python handlers only, called directly as a function, with no side effects.
- One endpoint per repo, one amount per request.
- Two units, a minor and a major one (paise and rupees, cents and dollars). Money is shown in rupees.
- Each rule is one comparison, with no "and", "or" or arithmetic.
- The action has only run on this repo's pull requests so far.

## What's next

1. Run it with one payments team on a masked copy of their own data.
2. Call the service over HTTP in a sandbox, so the handler can be in any language.
3. More than one endpoint, and currencies other than rupees.
4. APIs that don't move money. The method works for any API; money comes first because that's where one wrong change costs the most.

---

## What's in this repo

| Folder | What it is |
|---|---|
| `countersign/` | The product: the three checks, the comment, the audit log and the rule packs |
| `action.yml` | Countersign as a GitHub Action |
| `countersign.yaml` | What Countersign protects in this repo |
| `service/` | The sample refund API, its spec and its own tests |
| `clients/` | The mobile app's refund call, the one caller whose code lives here |
| `data/` | Made-up sample data: gateway traffic and a week of masked refunds |
| `examples/payouts/` | A second sample API |
| `site/` | The website and the interactive demo |
| `tests/` | Tests of Countersign itself |
| `video/`, `brand/` | The source of the demo video and the logo |
| `docs/` | [Running the live demo](docs/running-the-demo.md) on GitHub, and remaking the video |
| `.github/workflows/` | The checks on every pull request, and the audit trail |

## Sample data

Everything in `data/` is made up: no real customers, orders, payments or companies. [`scripts/make_sample_data.py`](scripts/make_sample_data.py) creates the refunds with a fixed seed, so the numbers are the same every time.
