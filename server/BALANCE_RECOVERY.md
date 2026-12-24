# Balance recovery (TON → owed USDT)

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
   potentially compromised database as independent evidence. Prepare an access-
   restricted CSV outside the repository with every user, including zero balances:

   ```csv
   user_id,balance_ton
   123,0.250000001
   456,0
   ```

   Use decimal strings with original precision, not rounded UI values. There is
   no automatic correction or override. Investigate discrepancies before retrying.
3. Approve and document the fixed USDT-per-TON rate, source, timestamp, and terms.
   Each positive balance rounds **up** to the next whole micro-USDT if necessary,
   never down. The original TON amount and rate stay available for audit.
4. Rehearse on an isolated copy first. From `server/`, check your target database
   and apply the reviewed Alembic migrations (`uv run alembic upgrade head`).
   The schema changes `balance` and the rate from floats to decimal via round-trip
   text, adds `owed_balance` defaulting to zero, and installs the ledger tables and
   append-only triggers. It does **not** move funds. Allow for a users-table rewrite.

## Preview and apply

Set `RATE` and `CSV` to the approved rate and absolute path. Preview is read-only:

```sh
uv run python -m scripts.migrate_balances_to_usdt recovery \
  --rate "$RATE" --verified-balances "$CSV"
```

Without a CSV, preview is explicitly unverified. Confirm the user counts, TON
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

## Internal restorations

`src.balance_recovery.service.restore_balance` accepts `user_id`, positive
`Decimal` USDT (at most six decimal places), a trusted `restored_by` identity and
a UUID `idempotency_key`. The caller owns commit/rollback. Reuse the same key
on retries. Only release funds backed by available reserves. A restoration is
an internal transfer, not a deposit, a purchase or an on-chain transfer.
The backoffice also passes `expected_balances=(available, owed)` to reject
stale confirmations under the user row lock. Client visibility is a separate phase.
