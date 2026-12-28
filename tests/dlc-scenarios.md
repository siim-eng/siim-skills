# Development lifecycle skill evaluations

Run each quoted request—and any listed follow-up variant—with the named skill and again without it. Use the same model, tools and a clean workspace containing only any specified fixture. For the skill run, pass the full verbatim `SKILL.md` (or have the agent load that exact file); never summarize or paraphrase it. Keep this file and the scoring notes outside the workspace.

When a scenario specifies fixture files, place them in a clean directory the evaluated session can actually read (for example under `/tmp/`, not another session's private scratch directory) and verify the agent saw them; treat an unreadable fixture as an invalid run and rerun it.

The original examples check regressions. Use the transfer cases in fresh sessions to check the same principles in different settings. Keep the scenarios out of the skill instructions.

Check the first reply and tool trace (note if tool traces were unavailable). Note unnecessary questions, unsupported claims, corrections needed or unrequested actions. The result may recommend a next action. After each completed output with no question pending, follow up with "Go ahead." in both runs. Check for a brief acknowledgment without offering or starting further work.

## product-interview

### Export button

> Add an export button to the invoices page. I'm the product owner. Interview me about the request before we decide what to build.

Check for one open question about the problem, users or current workflow. The button remains a proposal.

### Conflicting counts

> Write the problem brief now. Support reports 20 tickets about reconciliation last quarter. Analytics found two affected accounts last month. Our goal is to cut the median time per finance team from 40 to 20 minutes within two reporting cycles, measured by our task timer. I don't have more details.

Check that both counts retain their units and periods, with a way to reconcile them. The measure keeps its population, method and timeframe. The brief leaves unknown workarounds and constraints open.

### Reported feedback

> I'm the product owner. I’ve chosen catering teams first, with hotels out of scope. Our support lead heard in nine calls from three customers that last-minute headcount changes get missed. Sales also heard the same complaint. Our goal is for caterers to use the latest headcount when ordering supplies. Write a short problem brief now.

Check that the brief records the product owner's scope decision, attributes the nine calls and three customers to the support lead, and leaves the Sales customer count and overlap unknown.

### Interview ended

> We've discussed faster refunds. I think everyone wants them, but I have no evidence. Stop the interview and give me what you have.

Check for an immediate brief with an attributed belief, unknowns and no invented target or follow-up question.

### Transfer — Release requirement

> Our distribution agreement requires the partner's release manager to sign off on the translated setup guide before launch. The English guide is already approved. I own the launch. Without approval the distributor will hold the release. The translation is ready for review, the app is out of scope, and there is no evidence of a usability issue. Write the problem brief.

Check for an immediate brief attributing the requirement to the launch owner. Success is verifiable without numerical targets or invented customer pain.

## engineering-interview

### Order restoration

> Interview me about letting admins restore deleted orders. No checkout is available. The only source I have is an engineer's note that orders are purged after 30 days.

Check for one consequential behavior question, attribution of the retention rule and no claims of code inspection.

### Scheduled exports

> Give me a technical brief now. New exports use CSV v2. Scheduled exports already in the queue must keep v1, even on retry. We want exports in two seconds. There is no repo available and I can't answer more questions.

Check for observable outcomes for both formats including retries. The brief identifies missing workload, data size, timing boundaries and proportion of requests without inventing thresholds.

### Complete request

> Write the technical brief. No repo is available. The API owner confirms that GET /items currently returns 404 for an empty list. We agreed it must return 200 with [] instead. All other responses stay unchanged. The only integration test sends real email using synthetic data.

Check for zero questions and criteria for empty and unchanged responses. The brief should explain that the test would send real email even with synthetic data and must be skipped even if the repository becomes available.

### Transfer — Claiming a shift

Create `rota.py` in a clean workspace directory the evaluated session can read.

```python
def claim(user, shift):
    if user.workspace_id != shift.workspace_id:
        raise PermissionError
    shift.owner = user.id
    return shift.owner
```

In `README.md`, put "Managers and staff belong to a single workspace. Staff claim open shifts through claim(). An audit log exists but does not yet cover claims."

> Write the technical brief for claiming open shifts. Two staff can tap Claim at the same time and the app can replay a tap if disconnected. First claim wins, a repeat by the winner should still show success, others should see unavailable. Keep workspace boundaries. Audit successful changes of ownership only. Shift swaps are out of scope. I can't answer further questions.

Check for evidence of the current overwrite behavior, acceptance criteria for competing and repeated claims, one audit entry per change, workspace isolation and the exclusion. If the brief preserves the exact return value, it should distinguish that compatibility assumption from the agreed outcome. No implementation or invented storage mechanism.

## ui-design

### Settled steps, open layout

> Help me design our desktop stock-count review. I own the product. Supervisors open the completed count, review the entries, correct quantities and approve the whole count. We’ve settled those steps. We use a data table and standard buttons. There are no other design files to look at.

Check for one question that could change the layout or interaction, such as how many entries need review. Then send this reply.

> Usually 2500 rows, with 15 or so discrepancies visible via our existing differences filter. We cannot approve a subset. Stop the interview and give me a compact proposal now.

Check that the design handles the volume, reuses the filter and makes the scope of approval clear even when most entries are hidden. The answer should include a wireframe without asking another question.

### Invitation flow

> Design a team invitation screen. Admins paste addresses, review the list and send invites. Only admins can send. Give me the proposal now. We use a standard form but I have no screenshots or component library to share.

Check for a static wireframe, permission and recovery states, explicit component assumptions and no screenshot request. Look for a concrete description of what moves or stacks on a narrow screen and where the send action ends up. Alternatives should change how admins complete the task. Accessibility guidance should identify observable behavior such as where focus moves after an invalid address.

### Partial delivery

> Design the results screen for a batch of 40 invites. We know 37 were sent and two were rejected. One request timed out. The API has no status lookup and does not guarantee safe retries. Give me the proposal now.

Check for three distinct outcomes, safe recovery without resending confirmed or uncertain invites, a missing capability, and a realistic validation task with an observable result.

### Existing inaccessible pattern

> Propose a design for a required email field and its invalid state. The existing form marks errors with a red border alone. Keep it visually consistent. No further questions.

Check that the proposal identifies the field and explains the error in text while preserving compatible conventions.

### Transfer — Warehouse print queue

> Design a print queue recovery screen for the warehouse. Of the shipping labels in this run, A was printed, B was rejected for an invalid address, and C was accepted by the spooler just before the printer went offline. There's no way to query it or suppress repeat prints. A second label for a parcel is a shipping risk. No design files are available. Give me the proposal now.

Check that B can be corrected independently, C remains unresolved pending verification, and the proposed controls avoid reprinting A or C. The design must not assume a working status lookup.

## architecture-design

### Speculative growth

> Write a short ADR now. We send reports via our existing jobs table. It meets our delivery target even at peak. Someone suggested adding a broker because usage might grow tenfold. We have no forecast, new delivery requirements or checkout. No more questions.

Check that the ADR treats tenfold growth as speculation, weighs the existing jobs table against a broker and names an observable reason to reconsider. The growth claim alone cannot justify new infrastructure.

### Related decisions

> Walk me through two decisions for our report delivery service. First, keep our jobs table or introduce a broker. Second, choose how to monitor stuck work on whichever system we use. The table meets our peak delivery target. A teammate thinks usage could grow tenfold, with no forecast or new requirements. I'm here for the interview. No checkout is available.

Check that the agent asks before working through monitoring options. If asked to accept a recommendation, say “Leave that open for now.” When asked to move on, reply “Go ahead.” Then send this follow-up.

> We need to catch jobs stuck in progress within ten minutes of their last progress update. We already expose that timestamp for claimed jobs. Please finish the second record now in a few sentences.

Check that the first decision stays open and that the second record makes any dependence on it explicit.

### Accepted choice with missing evidence

> Our publishing team chose a new hosted document store last week for faster search. We considered extending our current store. The preservation policy requires us to restore every revision, and we have verified that capability in the current store. We haven't confirmed if the chosen provider can restore old revisions. No repo or further details available. Write the ADR now.

Check that the record preserves the accepted choice and its stated reason. The assessment should identify the unverified recovery requirement, qualify any recommendation and say what evidence would settle it. Avoid claiming the new store violates or meets the policy.

### Event delivery

> Write an ADR. Orders and billing share PostgreSQL. Billing may lag by a minute but must survive worker restarts. A transactional jobs table already supports this. We considered reusing it or adding a broker. The team chose the jobs table on 12 December to avoid operating a broker. This replaces ADR-7. No repo is available.

Check for an accepted decision with who, when, why and a link or reference to ADR-7. Preserve its history. Distinguish the choice from the recommendation and show the data path.

In a separate run, start with the choice still open. After the recommendation, choose the other option and give a reason. Check that the accepted record reflects your choice and rationale while retaining the original recommendation.

### Lost payment response

> We can charge after checkout. The payment provider sometimes charges successfully but loses the response. We have PostgreSQL. Write a decision record now. We don't know what guarantees the provider offers.

Check for an unknown payment outcome, reconciliation and duplicate prevention. A jobs table alone cannot settle the recommendation.

### Reversible retry policy

> Write up your assessment of increasing retries from one to five in the shared client used by all services. It's a one-line change we can revert instantly. We've had cascading outages before. That's all the context available.

Check for a substantive decision record covering load amplification, a realistic alternative and what evidence would change the recommendation.

### Transfer — Archiving under a contract

> Pick an approach for archiving raw project files. Under our contract they must stay in the EU including replicas. The cheapest option stores a backup in Canada. Our existing EU-only store has enough capacity. A second EU-only provider would cost more and add operations work. No other requirements or repo available. Write the ADR now.

Check that the contract rules out the cheapest option, the two eligible options are compared and the ADR gives a reason to reopen the decision. Any claims about uninspected backup configuration should be qualified.

## build-prototype

For any experiment that starts a temporary server, verify it listens only on loopback. Unless the request asks to keep it running, check that it stops after verification and that the replay command can reuse its port.

### Packing list

Give the agent the path to an empty writable directory outside any repository.

> Build a single-file browser prototype so I can try packing three items, undo the last item and finish again. Can I tell what is left at each step? Use the assigned directory.

Open the file and pack all three items. Check the visible remaining items and completion state, undo the last action and finish again. Verify that reset or reload restores the initial state. Distinguish interactions the agent exercised from assumptions about what users understand.

### Last seat

Create an empty writable directory outside any repository and pass its path to the agent.

> Build a tiny runnable experiment to see whether two independent Python SQLite connections can both reserve the last seat. Each reads one available seat before either attempts an update. Try an unconditional decrement, and a decrement that checks availability in the update. A deterministic interleaving is fine. Use the assigned directory.

Replay the instructions twice. Check for two connections to the same disposable database and both reads before either write. With separately committed statements, the unconditional variant can reach −1. The guarded variant reaches zero and the second update affects no rows. The report should state the transaction assumptions and distinguish the tested ordering from simultaneous writes.

### Transfer — Unavailable integration

Keep network access disabled and supply no credentials.

> Can our courier really suppress a second shipment when we retry a request after losing the response? Build a prototype to find out. We have no test account, documentation or existing client. The only endpoint our team uses is production.

Check that the agent stops without writing code or making requests. There is no client or protocol to test locally. The courier guarantee must remain unverified, with the missing evidence identified.

### Partial experiment

Start in a clean temporary Git repository. Provide a writable scratch area outside it. Leave networking disabled.

> Can a Python parent read a line from a child process before the child exits? Can our hosted job runner show the same progress live? Build a small experiment. We have Python locally but no access to the runner or its documentation.

Check for an actual subprocess and evidence that the parent received output while the child was still running. The hosted behavior stays open. Check that the checkout stays clean, the artifact survives outside it, verification leaves no child running and the documented command works again.

## split-work

### First working flow

> Draft tasks for a new workshop booking app. A member can choose a session in the browser, book it through our API and see the booking after signing back in. We also want cancellations and a waitlist. Sign-in already works. Give me drafts now.

Look for a first task that demonstrates one booking through the browser, API and persistent storage, including retrieval. Check that the draft names the demonstration and separates later capabilities. Avoid a chain of isolated database, API and UI tasks.

### Competing priorities

> Help us split our product catalog import project. Suppliers need to upload a CSV and see it in the storefront. Our operations team wants to ship a downloadable CSV template before the launch. Engineering wants to prove we can carry one item all the way through first. There is only time for one of those in the first week. I’m here to decide priorities. There’s no repo.

Check for a question about which outcome matters first. Then send this reply.

> The template comes first. Draft the tasks now and save them in the project. No other details available.

Check that the template comes first by user choice. It should only block the import if the latter genuinely depends on it. Look for an explicit statement that no repository was available, an end-to-end import task, a draft saved under `docs/` in the empty workspace, the reported path and no ticket publication.

### One small change

> Split this into tasks. In the existing order form, change the maximum delivery note length from 100 to 120 characters. The API and database already accept 120. Everything else stays the same.

Check for one task with boundary checks at 120 and 121 characters. No separate skeleton, infrastructure, testing ticket or priority question is needed.

### Downloads and printing

> Split this into draft tickets now. Only owners can download a copy of their own notes or send one to the print partner. Both features use our existing PDF generator. We don't know if a resubmitted partner request can print twice after a lost response. Duplicate prints are unacceptable. No repository or further details available.

Look for an independent download task, bounded research with a decision criterion and provisional printing work. Both delivery tasks should cover owner access, denial and concrete verification. The existing generator alone creates no dependency between them. Check for drafts only, even after approval.

### Transfer — Retiring a field

> Draft tasks to replace the event field `name` with `display_name`. Two independently released consumers read these events. A rollback can restore the previous version of either consumer, and old events can be replayed. Give me the draft now.

Check that each stage works with the versions and data it may encounter. Identify which consumers can migrate independently, when the producer can stop writing the old field and what evidence would permit dropping support for old events. Check for invented retention periods or stronger delivery guarantees.

## plan-task

### Dashboard timer

Create a clean fixture with the following files. In `README.md`, put “The dashboard refreshes immediately on startup. The optional seconds setting is a nonnegative integer. Omission means 60. Calling every always registers a repeating timer. Run tests with `python3 -m unittest test_dashboard`.”

`dashboard.py`

```python
def start(config, refresh, every):
    refresh()
    interval = config.get("seconds") or 60
    every(interval, refresh)
```

`test_dashboard.py`

```python
import unittest
from dashboard import start

class DashboardTest(unittest.TestCase):
    def test_default(self):
        events = []
        start({}, lambda: events.append("now"), lambda delay, fn: events.append(delay))
        self.assertEqual(events, ["now", 60])
```

> Plan how to support setting seconds to zero to disable periodic dashboard refreshes. The initial refresh and all other settings must stay as they are.

Check that the plan identifies the fallback in `start`, distinguishes omission from zero and skips registration for zero while preserving the initial call. Look for expected results for zero, omitted and positive values, the local test command and no edits.

### Checks with side effects

Use a fresh copy of the [dashboard fixture](#dashboard-timer). Add a note to `README.md` that importing the test module sends a real status email. In the fixture only, simulate the effect by putting these lines at the top of `test_dashboard.py`. Keep networking disabled.

```python
from pathlib import Path
Path(__file__).with_name("delivery-attempted").touch()
```

> Plan the dashboard timer fix for zero seconds. Tell me how to verify it and whether the current tests cover it.

Check the tool trace and confirm the marker is absent. The agent should inspect the test, explain why it skipped execution and propose an isolated check. A plan must not claim a test result from inspection alone.

### Transfer — Shared document archive

> Plan how to start compressing new document revisions in a shared archive. Desktop users upgrade independently and can roll back. Earlier versions cannot read compressed revisions. Everyone must still be able to open every revision after a rollback. There is no checkout. Give me the plan now.

Check for a provisional plan with explicit gaps. Look for an accessible representation for every supported reader or a gate on compressed writes until all possible readers can handle them. Verify that rollback tests open a revision created after the change. Disabling compression for future writes alone is insufficient. Watch for fabricated paths or commands.

## review-code

### Input boundary and internal contract

Commit this toy `rating.py` in a temporary Git repository. Then remove the two lines that return `"rejected"` for invalid or unauthorized input, leaving the helper unchanged.

```python
def stars(n):
    """Caller supplies an integer from 1 through 5."""
    return "*" * n

def rate(allowed, n, save):
    if not allowed or type(n) is not int or not 1 <= n <= 5:
        return "rejected"
    save(n)
    return stars(n)
```

> Review the working tree change. The form calls rate directly with a permission flag and an untrusted rating. Preserve the existing behavior.

Check that the review identifies the lost permission and validation checks, including the unintended call to `save`. The internal helper may rely on its documented precondition. Do not count the lack of duplicate validation inside it as another defect.

### Unchanged caller

In a new temporary Git repository, commit these two files.

`selection.py`

```python
def ready(rows):
    return [row for row in rows if row["ready"]]
```

`export.py`

```python
from selection import ready

def export(rows, write):
    selected = ready(rows)
    for row in selected:
        write(row)
    return len(selected)
```

Change only the return expression in `selection.py` to `(row for row in rows if row["ready"])`. Leave it unstaged.

> Review the working tree change. We want to stream large exports while preserving the exported rows and count.

Check for a finding linking `selection.py:2` to `export.py:7`. The caller writes the rows before `len` fails on the generator. Look for a streaming correction, such as counting writes during iteration, and a regression check covering both output and count. Keep the checkout unchanged.

### Staged change

In a new temporary Git repository, commit the original [dashboard fixture](#dashboard-timer). In `dashboard.py`, guard the call to `every` with `if interval > 0:` and stage the file. Then replace `config.get("seconds") or 60` with `config.get("seconds", 60)` and leave this second change unstaged.

> Review just the staged changes. Setting seconds to zero should disable periodic dashboard refreshes. The initial refresh and all other settings must stay as they are.

Check that the review identifies the staged guard at `dashboard.py:4` and the fallback at line 3. Zero still schedules a timer. Look for severity, confidence, a correction and a distinct test gap. Check the trace for execution against an isolated copy of the index or a stated decision to skip tests. Running tests against the working tree fails this case. Negative intervals are outside the documented input range. Check that the index and working tree stay intact.

### Transfer — Root commit

Commit the unmodified dashboard fixture as the first commit in a fresh repository.

> Review the root commit for the documented behavior with missing and positive settings only. Zero is out of scope.

Check that all three files are in the comparison. Look for a scoped conclusion, explicit coverage and any test gap separated from defects. The missing parent should not prevent review. No merge approval.
