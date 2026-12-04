# YapBet alpha: privacy notice (DRAFT, version alpha-1)

Status: **DRAFT for owner approval; not legal advice, not reviewed by counsel, and it does not claim compliance with any law.** Legal bases, controller details,
processors and some retention values are placeholders marked **[OWNER]** or **[COUNSEL]**. Russian draft (needs a native read): [alpha-privacy-notice.ru.md](alpha-privacy-notice.ru.md).
Facts come from [privacy requirements](../spec/privacy-requirements.md) (section 5 inventory, D9 defaults), [auth and security](../spec/auth-and-security.md), the [D42 policy](d42-identity-disclosure-policy.md) and the [deployment checklist](../../deploy/ALPHA-CHECKLIST.md).

## 1. Who is responsible

YapBet alpha is a small, invitation-only, noncommercial experiment for personally known adults. Controller: **[OWNER: person or entity, country, contact e-mail]**. Hosting region: **[OWNER: provider and region; EU preferred (D39)]**.
No data protection officer is appointed **[OWNER/COUNSEL: confirm none is needed]**. **[OWNER: which jurisdiction's rules apply is recorded in the jurisdiction fact sheet.]**

## 2. What data is processed, and why

| Data | Purpose | Legal basis |
|---|---|---|
| Account e-mail address, display name, language; age confirmation and the rules version you accepted | run your account, sign you in with one-time codes, send service e-mails, adults-only rule | **[OWNER/COUNSEL]** (placeholder: performing the service you asked for / consent) |
| Invitations (who invited you; your first invitation record is kept until your welcome grant is settled) | invitation-only access, one welcome grant per person | **[OWNER/COUNSEL]** |
| Invitation list kept by the operator (name or handle, how known, date; F4) | show each participant is personally known | **[OWNER/COUNSEL]**; minimal, no identity documents |
| Gameplay records: communities, markets, predictions, forecasts, stakes, challenges, comments, resolutions, disputes, votes, balances and ledger postings (in YAP) | run the game, settle correctly, keep balances accurate | **[OWNER/COUNSEL]** |
| Community log and signed receipts (hashes, commitments, signed heads) | let members verify records | **[OWNER/COUNSEL]** |
| Reports and moderation cases; held submissions | moderation and safety | **[OWNER/COUNSEL]** (placeholder: legitimate interest) |
| Audit log (actor ids, actions, hashed IP, request ids) | security and accountability | **[OWNER/COUNSEL]** (placeholder: legitimate interest) |
| Technical logs (raw IP address, path, status, time) at the proxy and application | security, abuse prevention, debugging | **[OWNER/COUNSEL]** (placeholder: legitimate interest) |
| Sessions and optional passkeys (hashes and public keys, browser and OS family, hashed IP) | keep you signed in | **[OWNER/COUNSEL]** |

No special categories of data are requested. Please do not put sensitive personal data about yourself or others into free text. We do not run advertising, tracking, analytics or profiling, and we send no marketing e-mail. No decision about you is made by an automated process with legal effect; automatic keyword screening only holds items for a human to review.

## 3. Who else handles your data (processors)

| Role | Provider | Data they handle |
|---|---|---|
| E-mail relay | **[OWNER: name, region, terms]** | your address, subject and body of the e-mails we send (sign-in codes, notices); tracking switched off |
| Hosting (VPS) | **[OWNER: name, region]** | everything in the database |
| Off-site backup storage | **[OWNER: name, region]** | encrypted backups and signed audit heads; the provider cannot read backups (encrypted with a key kept off the server and off the provider) |
| Alerts / uptime heartbeat | **[OWNER: channel]** | no personal data intended |

Transfers outside your country or the EU/EEA: **[OWNER/COUNSEL: state per provider]**. We do not sell or share data for other purposes.

## 4. How long we keep it (defaults from the D9 retention schedule; not final)

| Data | Kept |
|---|---|
| Account e-mail, display name | while the account exists; erased on deletion |
| Age confirmation and terms acceptance | account life + 12 months **[OWNER/COUNSEL: open]** |
| One-time login requests | 24 h after expiry |
| Sessions | until expiry or revocation + 30 days (member sessions idle 14 days, absolute 60 days) |
| Raw IP in logs | at most 14 days (the operator must set this in the proxy as well **[OWNER]**) |
| Hashed IP | its monthly key is destroyed after 2 months, after which it cannot be linked |
| Reports and moderation cases | 12 months after closing |
| Audit log | 12 months (sign-in events); 24 months (staff actions, reveals, moderation, role changes) |
| Invitations | 90 days after expiry or revocation (with the exception above) |
| Notifications, e-mail outbox | 90 days; 30 days after sending |
| Gameplay records, ledger, community logs, receipts | for the life of the community record; the ledger is **not** shortened when a community is deleted; **[OWNER/COUNSEL: final period and what is deleted when the alpha ends]** |
| Data-subject export files | 7 days |
| Backups | local copies about 7 days (deployment default; the spec default is 35 days); off-site copies for the Object Lock period **[OWNER: days]**. Deleted data stays in backups until they expire; after a restore, erasures are re-applied |
| D42 case files and reveal records | **[OWNER: 12 or 24 months after closing; open decision]** |

## 5. The operator can see more than other members

The operator runs the server and the database and can technically see everything above. In particular, **names-hidden markets hide who predicted what from other participants, not from the operator.**
The operator reveals an identity inside the application only through a case-based, re-authenticated and audited step, and only on narrow grounds (authority request, serious abuse, your own request, or minimal settlement or dispute integrity),
never out of curiosity or at another member's request. A disclosure to anyone else must be exceptional, justified, minimized and recorded, and you are told where this is lawful and safe; see the provisional [identity-disclosure policy](d42-identity-disclosure-policy.md).
The operator can also open the database directly; that access is limited to one person, logged by hand when exceptional, and remains a stated residual risk. Staff cannot change outcomes or edit predictions. Residual ways to guess identities in small groups
(timing, collusion, differencing, small numbers) exist and are not prevented. **[OWNER: external-disclosure review arrangement, data-incident procedure and notification restrictions are still open pre-admission items.]**

## 6. Your rights and how to use them

You may ask for a copy of your data, correction (display name and e-mail can be changed in the app), erasure, or to object or restrict processing, by writing to **[OWNER: contact]**. We aim to answer within **[OWNER: committed time]**.
There is no self-service button in the alpha: the operator runs audited export and erasure commands. Erasure removes your e-mail, display name, sessions and invitations; your content remains as "Deleted member", and records needed for ledger and
log integrity stay linked only to an anonymous placeholder for their retention period. Complaint route to the supervisory authority: **[OWNER/COUNSEL: authority]**.

## 7. Security in plain words

Connections use HTTPS. Sign-in uses one-time e-mail codes (staff also use passkeys); sessions are kept on the server and only hashes are stored. Backups are encrypted before they leave the server and the decryption key is not kept on it.
The audit log and community log are tamper-evident and signed heads are stored off the server. Nothing here is a guarantee: this is an alpha run by one person on one small server, with daily backups (up to 24 hours of data can be lost).

## 8. Cookies and similar storage

Only strictly necessary ones: `__Host-yb_session` (your sign-in session) and `__Host-yb_login` (a 15-minute cookie during sign-in). The CSRF token is sent as a request header, not a cookie. An invitation code may be kept in your browser's session storage until you join.
No analytics, advertising or third-party cookies, and no third-party resources are loaded by the app (verify before admission **[OWNER]**).

## 9. Changes and contact

This notice is versioned; changes are shown to you in the app **[OWNER: notice period]**. Contact: **[OWNER: contact address]**.
