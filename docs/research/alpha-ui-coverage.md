# Alpha UI coverage (Standalone, production web build)

Status at the final pre-publication pass (2026-12-04). "Verified" means exercised by a Playwright spec against the real
Standalone backend; the launch scenario is `web/e2e/launch.spec.ts` (`npm run e2e:launch`: empty database, real CLIs,
SMTP relay with the `smtp` sink, passkey via the Chromium virtual authenticator, no seeding, no funding helper).

| Area | Reachable in the production UI | Where | Verified by |
|---|---|---|---|
| Community creation and management | Yes: create, house rules, settings, role change, member removal, ownership transfer, closure (danger zone) | Home "New community"; `/c/:id/settings`, `/c/:id/members` | launch (create), flows/staff specs |
| Invitations and participant management | Yes: invitation link (7 days, 10 uses; the screen shows one link at a time, a new visit creates the next), join by link, members list, admin/remove | `/c/:id/settings`, `/i/:code`, `/c/:id/members` | launch (two invitations, two joins) |
| Participant exclusions | Yes: creator picks excluded members when creating a market; the excluded member sees a note, the creator sees the list | `/c/:id/new?kind=market`, market screen | standalone/create specs; backend bypass tests (`test_a_exclusion_bypass.py`) |
| Predictions and challenges | Yes: market creation, stakes with optional probability, zero-stake forecasts, resolver proposal, 1:1 challenges (propose, accept, decline, withdraw) | `/c/:id/new`, market and challenge screens | launch (market, opposing stakes, resolution), challenge spec |
| Disputes and moderation | Yes: dispute with reason, member vote, reports, staff queue (reports, held submissions, content removal, community closure) | market screen, `/staff` | flows spec (dispute and vote), staff spec |
| Operator economy and issuance | Yes: cap, issued, remaining, grant budget, freezes, last ledger check; issuance with a confirmation step and a fresh passkey step-up | `/staff` > Economy | launch (10,000 YAP cap, 1,000 YAP issued), staff spec |
| Balances and transaction history | Yes: available, in predictions, welcome amount, history (welcome amount, prediction, market payout) | `/balance` | launch (100, 90 and 110 YAP) |
| Season boards | Yes: results and forecasting boards per season | `/c/:id/board` | launch (a row after settlement) |

## Fixed in this pass (blocked normal operation)

- The staff console was unreachable when signed out (the "Staff sign-in" link on the login page bounced back); it now opens
  and points to the e-mail sign-in. Staff sign in by e-mail and confirm each action with a passkey (SEC-ST3); the former
  passkey-only button could never succeed for a staff account and was removed.

## Deferred (not needed for a closed alpha run)

- The grant policy (amount, caps, pause) has no staff screen: `yapbet-admin publish-grant-policy` is required once at start,
  otherwise welcome amounts stay paused (fail closed). It is a documented first-start step.
- Account receipts do not exist in Standalone (`account_receipts` is false by design); the history lists entries without
  receipts and shows no placeholder.
- The invitation screen shows one link at a time and has no list or revoke view.
- No staff screen for creating further staff accounts or enrolment codes (operator CLI: `create-staff`,
  `staff-passkey-enrolment`).
