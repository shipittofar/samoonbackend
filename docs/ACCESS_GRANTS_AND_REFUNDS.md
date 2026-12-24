# Giving roles, and refunds

Date: 2026-12-24. Rules: `access/services/grant_scope.py`. Money:
`orders/services/payments.py`.

## Giving roles and permissions

The question is not only what somebody has, but where it came from.

| | Before | Now |
|---|---|---|
| What a manager passes on | everything they hold, plus a list of exceptions (cashier with refunds, marketing) | only what is in the role that makes them a manager of staff, at that role's branches |
| A second role or an extra permission | could be passed on | for their own use only |
| `staff.manage` as an extra permission | made anybody a manager of staff | only when the owner or a superuser gave it |
| Somebody who manages staff, or would by this change | got more from any other manager | gets more only from someone who could have given them all they have |
| An extra permission when the person starts at another branch | came along | only if the giver could give it there |
| A refusal or suspension made by the owner | lifted by another manager, or by removing and inviting again | lifted by whoever made it, or the owner |
| Role definitions in the Django admin | anyone with the Django permission | superusers, and recorded |

A central store keeps its own extra check (`inventory/services/access.py`).

So a manager passes on a subset of one role, whatever circle they are in: no
order of steps gives any of them more than one of them could give a newcomer.
`access/tests/test_grant_chains.py` also tries every role, branch and sensitive
permission between three managers, twice around.

**What managers can no longer do:** hire marketing people (analytics, loyalty
and promotions are not theirs), or change those already there; add branches to a
manager of another branch; reactivate somebody the owner suspended, or whose
suspension is from before suspensions were recorded.

Every step is in `permission_audit`: who, in what capacity (`given_as`), and the
state before and after with branches and dates. New: joining, suspending,
reactivating, answering an invitation. Refused attempts are not recorded.

## Refunds

`payments.refund` is given to **one person at one branch** (`branch_permission`).
It has nothing to do with roles: none brings it, **admin included**, and it cannot
be put into one; owning the business does bring it. As an ordinary extra permission it is refused, and an old one does not count. An extra *refusal* still
counts, everywhere, and wins.

- **Who gives it, takes it away or refuses it:** the owner in their own business, an
  active superuser in any. Nobody else: not an admin or a manager, also not when
  they hold it themselves. Person and branch must belong to the same
  business, and the person must work at that branch now.
- **When it ends:** taken back; or the person stops working at that branch (moved,
  role ended, removed). It does not go along to another branch and does not come
  back when they return. While the role is outside its dates or the person is
  suspended it does not count.
- **Where:** console, staff member page, "Refunds"; or
  `GET/PUT /api/authorization/tenants/<t>/memberships/<m>/branch-permissions/`.
- **Trail:** `branch_permission.given` / `.ended` in `permission_audit`, with
  branch, who, in what capacity and why.

An admin who should give refunds gets it like anybody else: by name, per branch.

| Way money goes back | Needs `payments.refund` |
|---|---|
| Refund of all, dishes or an amount; wallet, cash or card | yes |
| Staff cancel a paid order (console) | yes; otherwise the order is cancelled and the money stays "to be refunded" |
| Cancel in the Django admin | yes; the same |
| The customer cancels in time | no: it is their money and their decision |
| Nobody accepted the order in time | no: the system cancels |

### Cancelled, refund pending

| `refund_state` | Meaning |
|---|---|
| `due` | cancelled or refused, paid, nothing has gone back |
| `partly_due` | part has gone back |
| `done` | all has gone back |
| empty | not cancelled, or was never paid |

Three amounts, never mixed: **revenue** has no cancelled orders; **refunded** is
only what really went back, on the day it did; **refund due** (`refundDue` in the
analytics summary, `refund_due_amount` on the order) is what still has to. Refund
due is by when the money was received, like the other money figures there; the
list below has no period.

Following up: the orders page says how many orders, how much and since when, with
a button that lists only those (`?refund_due=1`); each has a label with its
amount; whoever may refund there does it on the order page, the others are told
whom to ask. API: `GET /api/orders/console-orders/tenants/<t>/refunds-due/`, only
branches the person sees. **There is no notification**: somebody has to look.

### Asking and approving (design only, nothing of it is built)

Two permissions instead of one: `payments.refund_request` (say what should go
back, and why; no money moves) and `payments.refund_approve` (decide). A request
has the states waiting, approved, refused, withdrawn; the approver is never the
one who asked; the money moves in the same transaction as the approval, through
`payments.refund`'s present code, and the amount is checked again then.
Today's `payments.refund` would become "both, without a second person".
To decide by the owner: limits, who may approve alone, how long a request waits.

## Moving existing data

Two migrations. `0023_branch_permission` only adds a table. `0024_refund_by_name`
takes `payments.refund` out of every role, admin included ("owner" is not given to
anybody; it stands for owning the business). **0024 refuses to
run, changing nothing, while anyone can refund through a role or an old extra
permission without a decision by name**: neither keeping nor removing is assumed.

1. Backup.
2. `python manage.py migrate access 0023`, and nothing further. The next step reads
   its table and fails without it. It brings what it depends on: `access 0022`,
   `tenants 0037` to `0039`. Refund and cancel rights stay as they are; 0022 adds
   the stock permissions to the roles, which the old version does not use.
   `tenants 0039` has to be in the list (`--plan` shows it): without it the old
   version cannot add a branch, because 0037 made `branch.address_lines` required
   and only the new code knew what to put there. Now the database fills in `{}`,
   "not looked up yet": viewers see the owner's own words.
3. `python manage.py refund_access` (reads only): one line per person and branch:
   whether they can refund and cancel orders, business, person, branch, source
   (owner, superuser, role, by name, refused, cancel only), role and its status,
   status of the membership, who gave it and when, when it ends, reason, notes.
   `INDIRECT`: not given by the owner or a superuser, or unknown. `UNDECIDED`: waits
   for a decision. `cancel_only`: may cancel orders, has no refunds; the version
   before this one gives wallet money back with every cancellation, so these
   people can do that today and will not after 0024. Nothing waits for them: tell
   the owner, who gives refunds by name where they are wanted.
4. Decide: `--allow MEMBER/BRANCH ...`, `--refuse MEMBER[/BRANCH] ...`,
   `--rest refuse`, always with `--by` the owner or superuser who decided. All
   branches of a person are decided together. "Allow all" does not exist.
5. Show the list again to the owner. **Only after their approval:** `migrate`, which
   runs 0024 and everything else that waits.

Steps 2 to 4 are done with the new image while the old version serves.
`deploy/backend-rollout.sh` runs a plain `migrate`, so it belongs to step 5: with
nobody undecided it goes straight through 0024, without asking. Run too early it
stops at 0024 with 0023 in place and the old version running; go on with step 3.

## Going back

| | What happens |
|---|---|
| 0024 back | nobody gets anything back; it says so (`WARNING`). The database guard stays |
| 0023 back | refused once a permission was given per branch, or its history exists |
| Old code on the new database, refund | does not know the table, so **people given refunds by name cannot refund** until the new code is back; the owner can |
| Old code, staff cancel a paid wallet order | it wants to return the money without asking. The database lets it only for the owner, a superuser and those given refunds at that branch; for others the whole cancellation fails (error 500), nothing changes |
| Old code, cancelled in the Django admin | the same, for everybody: that version does not say who did it |
| Old code, customer cancels or nobody accepts | works, money goes back |
| Old code, or anything else, putting it into another role or giving it as an extra permission | refused by the database (trigger `refund_by_name`) |

Adding and changing branches works in the old version as long as `tenants 0039` is
in place; undoing 0039 breaks adding one again. When the old version changes an
address, a line looked up earlier no longer fits and is not shown.

So to return to the previous version, leave the database as it is. Lifting the
guard takes a new migration: a decision that can be read in the history.

Tried with two older versions on a new database: the commit before this one, and
`3919de0`, which the server runs. The guard on money (`order_refund` and
`wallet_ledgertransaction`) is a last line, not a copy of the rule: it does not
look at the dates of a role. Between `migrate` and the new code starting, the old
version runs with it: for those minutes staff without the permission get an error
when they cancel a wallet order that was paid.

**Not covered:** somebody who writes to the database directly.

## End dates of roles (looked at, not changed)

**Today** a role outside its dates still gives its ordinary permissions: the
check (`filter_assignments_for_authorization`) looks at the status only, and
nothing sets the status when a date passes. Refunds by name, giving roles, and
the inventory module look at the dates already.

**Tried in a separate copy:** dates added to that filter and its helper. No
migration needed. The access, accounts, inventory and orders tests then gave two
differences, both in tests that describe today's behaviour.

**Why it is not switched on:** the console has let people set an end date that did
nothing, so some may be working today on a role that ended months ago. They would
lose access the moment it goes live, in the middle of a shift, without anyone
having decided it. Nothing on the screens says a role is about to end or has ended.
Also to do: the role list in `/me`, and answers cached for up to five minutes.

**Proposed, as a step of its own:** (1) a list, reading only, of roles that ended
but still count; (2) the owner extends or ends each; (3) the console shows "ends
in ..." and "ended"; (4) then switch it on, refusing to start while (2) is open,
as 0024 does.
