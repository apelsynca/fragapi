# Balance recovery (GRAM → owed USDT)

Use **`recovery`**, never `run` or `finalize`, for an unfunded cutover. The latter
commands are the original funded conversion path. Do not start another migration
or a wallet swap while preparing recovery. No provider, wallet, or blockchain
operation is needed for `recovery`.

## Before touching production

1. Contain the incident, rotate compromised credentials and isolate the wallet.
   Stop writers (API, bot, workers, scheduled jobs and deposit processing), drain or
   reconcile pending purchases and deposits, and preserve incoming webhook events
   for reconciliation. Keep traffic off until the client, payment paths, and wallet
   reserves have been checked. The migration marker unblocks new USDT purchases
   and deposits; it does not switch on a maintenance mode or prove solvency.
2. Take a restorable backup. Reconcile **each** user against trusted pre-incident
   records plus verified subsequent activity. Do not treat a fresh export of a
   potentially compromised database as independent evidence. For the **CLI alternative only**, prepare
   a restricted CSV outside the repository with every user, including zero balances:

   ```csv
   user_id,balance_ton
   123,0.250000001
   456,0
   ```

   Use decimal strings with original precision, not rounded UI values. There is
   no automatic correction or override. Investigate discrepancies before retrying.
3. Approve and document the fixed USDT-per-GRAM rate, source, timestamp, and terms.
   Each positive balance rounds **up** to the next whole micro-USDT if necessary,
   never down. The original GRAM amount and rate stay available for audit.
4. Rehearse on an isolated copy first. From `server/`, check your target database
   and apply the reviewed Alembic migrations (`uv run alembic upgrade head`).
   The schema changes `balance` and the rate from floats to decimal via round-trip
   text, adds `owed_balance` defaulting to zero, and installs the ledger tables and
   append-only triggers. It does **not** move funds. Allow for a users-table rewrite.

## Dokploy: no remote shell required

Follow the incident containment, backup, reconciliation and staging requirements
above. With this revision the app runs the schema upgrade **before** the recovery
step, so no manual Alembic command is necessary. Use the repository's Compose
commands or the default server Dockerfile command. A custom start command must
run `uv run task pre_deploy` before the API; starting Uvicorn alone is not enough.
Do not run blue/green with old writers. Stop old app, workers and scheduler first;
never remove the database or its volumes. Make sure the new app, worker and
scheduler receive the **same runtime environment** (Compose uses `.env`).

**Upgrade warning:** A configured `FRAG_RECOVERY_RATE` now executes the conversion
on startup. It is not a preview. If you have a rate left over from an earlier
preview, remove it before deploying this revision unless you intend to convert.
Dokploy uses the current database without comparing it to a CSV or an approved
total. Verify the backup, balances and rate independently **before** deploying.

1. **Apply once.** In Dokploy → Environment set `FRAG_RECOVERY_RATE=1.25`
   (example only; use the approved positive USDT per GRAM, up to 10 decimals).
   Redeploy all services. After the schema upgrade the app locks the ledger,
   snapshots original balances, sets spendable balances to zero, converts each
   balance to owed USDT, and reconciles the results in one transaction. No
   price lookup or on-chain swap is made.
2. **Check app logs.** Verify `RECOVERY COMMITTED`, user counts, original GRAM
   total, rate and outstanding USDT. Repeated starts with the same rate report
   `RECOVERY ALREADY COMMITTED` and do not reset later deposits or restorations.
   A different rate or a previous funded conversion blocks startup. If the result
   is unexpected, keep writers stopped and investigate; don't reset the marker.
3. **Resume deliberately.** While the variable is present, `/healthz` reports
   `maintenance`, other HTTP endpoints (including webhooks) return 503, and
   Compose consumers pause. Reconcile missed events and check payment readiness
   and reserves. **Delete `FRAG_RECOVERY_RATE`** (do not set it to blank) and
   redeploy all services. Verify normal health before reopening traffic.

## CLI alternative: preview and apply

Set `RATE` and `CSV` to the approved rate and absolute path. Preview is read-only:

```sh
uv run python -m scripts.migrate_balances_to_usdt recovery \
  --rate "$RATE" --verified-balances "$CSV"
```

Without a CSV, preview is explicitly unverified. Confirm the user counts, GRAM
sum, rate and USDT liability independently. Set `EXPECTED_OWED` to the exact
six-decimal outstanding figure only after approval. The following **writes** the
cutover, without a second prompt:

```sh
uv run python -m scripts.migrate_balances_to_usdt recovery \
  --rate "$RATE" --verified-balances "$CSV" \
  --expected-owed "$EXPECTED_OWED" --apply
```

The command rechecks all balances and the total under locks, saves the rate and
per-user snapshots, sets spendable balances to zero and outstanding balances to
the computed USDT amounts, and verifies the result before committing. Both
conversion paths refuse a second migration. A failure before commit rolls back;
if connection status is uncertain, check the ledger before taking any action.
Never delete the migration marker. Before reopening, verify e.g.:

```sql
SELECT recovery, rate, users_count, created_at FROM balance_migrations;
SELECT count(*), sum(original_ton), sum(initial_owed) FROM balance_snapshots;
SELECT count(*), sum(balance), sum(owed_balance) FROM users;
```

No downgrade is supported after recovery. Keep the backup and reconcile any
later transactions before planning an emergency restore. The triggers prevent
ordinary edits, not changes by a privileged database administrator.

## Commission payments from owed USDT

Each purchase automatically uses outstanding USDT for the percentage service fee
before charging any remainder to the available balance. The purchase price and
network fee always require available funds. When the outstanding balance covers
the entire fee, round the deduction down to whole micro-USDT and waive any
smaller fraction. Unaffordable items do not change either balance.

The recovery overview includes fee payments in its progress. The account review
reconciles `initial_owed` against the current `owed_balance`, restoration receipts
and `transactions.commission_from_owed`. The transaction `amount` excludes this
owed portion. Fee payments do not create deposits or restoration receipts.

## Restore an account from backoffice

The existing [backoffice admin](BACKOFFICE_PLAN.md#enable-the-backoffice) can now
release spendable funds. Restrict access accordingly. The page stays inactive
until a recovery cutover; it cannot start a migration or initiate a wallet swap.

1. Verify reserves **outside the backoffice**, accounting for spendable balances,
   pending purchases, fees and other obligations. The page does not check the wallet.
2. Open **Balance recovery** at `/backoffice/recovery`. Totals always cover all
   accounts with positive opening debt; search and filters only affect the list.
   Outstanding includes partial restorations. Use **All** or **Fully restored**
   to view accounts that no longer have debt.
3. Search by Telegram ID or username. Verify the numeric ID, not only the name.
   Choose **Restore** and enter USDT with up to six decimal places, or choose
   25%, 50%, 75% or Full of the *currently outstanding* amount. Percentages round
   down to whole micro-USDT. Previewing does not move funds.
4. Review both before/after balances. **Confirm restoration** makes the amount
   immediately spendable and reduces the debt in the same transaction. There is
   no undo button. Record the receipt ID and check the account history for the
   UTC time, operator, amount, and before/after balances.
5. A preview is tied to the signed-in session and account for ten minutes. If
   either balance changes, review a fresh preview. Repeating the same confirmation
   cannot pay twice. After a timeout, check history before creating a new preview:
   a new preview is a separate payment instruction.

## Investigate a disputed opening balance

Pause bulk restorations and do not restore the disputed account. Search and
filters do not exclude an account from a batch. Preserve the original records.
Open **Balance recovery → Review** (`/backoffice/recovery/{user_id}/review`).
Compare the original GRAM snapshot and rate to trusted pre-incident data. A
small net activity difference may reflect historical float rounding or missing
records. A zero difference does not prove a credit was legitimate. Verify each
large recorded deposit by its transaction hash, amount and successful receipt at
the wallet used at that time, independently of this database. An address change
alone is not evidence of fraud. The review does not modify or freeze accounts.

## Restore a budget or percentage across users

Apply `uv run alembic upgrade head` before deploying this version. The batch
migration adds receipt storage only; it does not restore any money. Do not rerun
an existing recovery cutover. Downgrade is blocked after a confirmed batch.

1. Open **Balance recovery → Bulk restoration** (`/backoffice/recovery/bulk`).
   This covers **all** snapshot accounts still owed money, regardless of search,
   filters or pagination. The weights are current debts, not original balances.
2. Enter a fixed USDT budget or percentage (up to six decimal places). For debts
   of 500, 300 and 200 USDT, a 100 USDT budget or 10% releases 50, 30 and 20 USDT.
   A budget cannot exceed the remaining total. A percentage of 100 clears all debt.
3. **Preview distribution** does not change balances. Check the recipient count,
   total and shares. A percentage rounds the portfolio budget down to whole
   micro-USDT. Each share is rounded down, then leftover units go to the largest
   fractional remainders (lowest user ID first for ties). A zero share leaves debt
   unchanged and creates no credit. A budget below one micro-USDT is rejected.
4. [Check reserves](#reconcile-before-releasing-funds) using the **USDT total**
   shown, not the percentage. Acknowledge funding and confirm only after checking
   coverage. The checkbox does **not** query a wallet or reserve funds. The action
   makes the entire distribution immediately spendable. There is no undo.
5. Each preview is bound to the admin session for ten minutes. Confirmation locks
   outstanding accounts in ID order, rechecks available and owed balances, and
   posts the whole batch atomically. Use a quiet window or pause writers. If a
   reviewed balance changes, take a fresh preview and repeat the funding check.
6. Save the batch receipt ID. **Batch history** shows the operator, UTC time,
   amount and linked individual credits. Repeating the same confirmation cannot
   double-credit a batch. If a request times out, check history before preparing
   another preview: a new preview represents a new payment instruction.

## Internal restorations

`src.balance_recovery.service.restore_balance` accepts `user_id`, positive
`Decimal` USDT (at most six decimal places), a trusted `restored_by` identity and
a UUID `idempotency_key`. The caller owns commit/rollback. Reuse the same key
on retries. Only release funds backed by available reserves. A restoration is
an internal transfer, not a deposit, a purchase or an on-chain transfer.
The backoffice also passes `expected_balances=(available, owed)` to reject
stale confirmations under the user row lock. The dashboard and bot show outstanding amounts separately from spendable funds.

## Payment rollout gates

**Keep public traffic off until these checks pass.** Run commands from `server/`.
The migration is not an incident response or a maintenance switch. Once cutover
completes, deposits and purchases do not require additional address configuration.

1. Rebuild compromised hosts from trusted artifacts. Revoke exposed signing keys,
   sessions, API tokens and provider credentials. Use a fresh, isolated, limited
   hot wallet if the old seed could have been exposed. Both API (Fragment proof)
   and workers currently require signing material; restrict access to both and
   keep reserves outside the hot wallet. Protect the broker, Redis and database;
   don't flush wallet sequence reservations. Rotate backoffice credentials and
   restart **all** instances to invalidate sessions. Limit admin ingress.
2. Rehearse on an isolated, sanitized production copy without outbound wallets,
   webhooks or queues. Check every account, the exact approved rate, backup
   restore and totals. Apply `uv run alembic upgrade head` before deploying these
   workers. Do not mix the old quote-crediting worker with the new one.
3. Set secrets through the deployment secret manager. Verify `FRAG_TON_ADDRESS`
   matches the configured wallet and independently verify `FRAG_USDT_MASTER_ADDRESS`
   for the target network. Restart all services after changes. Set distinct high
   entropy `FRAG_BOT_WEBHOOK_SECRET_TOKEN` (required at startup) and
   `FRAG_TONAPI_WEBHOOK_SECRET_TOKEN` (Bearer token at `/v1/tonapi/webhook`).
   Update provider subscriptions to the new wallet. Verify denied/accepted
   deliveries, retries on 503, and missed events during rotation. Reconcile all
   transfers to obsolete addresses separately.
4. Fragment selects USDT purchase recipients and STON.fi selects swap routes.
   These addresses are trusted, not independently pinned. Protect provider access
   and monitor destinations, exchange rates and wallet outflows. A compromised
   provider could redirect funds even if the remaining checks pass.
   - Check purchase forward amounts and excess return addresses against
     `src/transaction/utils.py`. `FRAG_FRAGMENT_MAX_GAS_TON` defaults to 0.25 GRAM per message.
   - Check swap gas (`FRAG_STONFI_MAX_GAS_TON`, default 0.5 GRAM) and slippage.
     Validate the market price independently. A quote is not a trusted price oracle.
5. Before enabling customers, use an authorized, capped canary account to verify
   USDT notification, GRAM conversion, the actual trace and gas, receipt amounts,
   purchase fulfillment and balances. Check English/Russian clients. Verify the
   retry scheduler is running. Publish API docs against the updated OpenAPI schema.
   Halt on a mismatch. Do not use real user money for canaries.

### Reconcile before releasing funds

Pause writers and reconcile the wallet at the same cutoff. Deduct all unrelated
commitments, in-flight payments, refunds, unmatched deposits and a safety margin
from confirmed funds. Use **only** the remaining figures, not the gross balance:

```sh
uv run python -m scripts.check_reserves \
  --free-usdt "$FREE_USDT" --free-ton "$FREE_TON" --restore-usdt "$PROPOSED_USDT"
```

This runs a read-only repeatable-read snapshot. Omit `--restore-usdt` to check
current spendable balances. A nonzero exit blocks release. It checks recorded
liabilities, unresolved USDT purchase hashes, pending conversions, older GRAM
credits lacking receipts, and `FRAG_WALLET_TON_GAS_RESERVE` (default 3 GRAM).
It does **not** query the chain, prove fulfillment, lock funds, or enforce coverage
in backoffice. A chain hash alone is not proof every item in a batch succeeded.
Check pending/expired requests and legacy transactions against chain records.
Repeat after each restoration; serialize operators to avoid overcommitting reserves.

```sql
SELECT id, user_id, status, amount, credited_amount, swap_message_hash,
       swap_receipt_hash, swap_min_units, swap_fee_units, swap_received_units
FROM deposits WHERE currency = 'ton' AND
 (status = 'converting' OR (credited_amount IS NOT NULL AND swap_receipt_hash IS NULL));
```

The conversion worker saves the quoted terms and a unique signed hash **before**
broadcast. A retry of a signed conversion only looks up the original message.
Credit requires a matching non-emulated trace and one successful router USDT
transfer into our jetton wallet. Net credit is actual received micro-USDT less
the stored estimated gas charge, not the quote. Alert on stalled conversions,
unmatched transfers, webhook failures, wallet sequence stalls and reserve drift.
For missing, reverted or ambiguous sends, stop and reconcile manually against
independent wallet and provider history. **Never clear a hash, replay a signed
send, or credit a second time.** Historical completed credits without receipts
are not automatically swapped or credited again; require a separately reviewed
reconciliation before reopening. Preserve incident and reconciliation evidence.
