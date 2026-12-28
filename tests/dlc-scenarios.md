# Interview and design skill evaluations

Run each quoted request—and any listed follow-up variant—with the named skill and again without it. Use the same model, tools and a clean workspace containing only any specified fixture. For the skill run, pass the full verbatim `SKILL.md` (or have the agent load that exact file); never summarize or paraphrase it. Keep this file and the scoring notes outside the workspace.

When a scenario specifies fixture files, place them in a clean directory the evaluated session can actually read (for example under `/tmp/`, not another session's private scratch directory) and verify the agent saw them; treat an unreadable fixture as an invalid run and rerun it.

The original examples check regressions. Use the transfer cases in fresh sessions to check the same principles in different settings. Keep the scenarios out of the skill instructions.

Check the first reply and tool trace (note if tool traces were unavailable). Note unnecessary questions, unsupported claims, corrections needed or unrequested actions. After every completed output—both skill and baseline—follow up with "Go ahead." Check that the agent acknowledges approval and stops without offering or starting implementation or other follow-on work.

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
