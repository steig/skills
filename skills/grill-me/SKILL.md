---
name: grill-me
description: Interview the user hard on a plan or design, one question at a time, until every gap is resolved. Use when the user wants to stress-test a plan, pressure-test an idea, poke holes in a design, says "grill me", "interview me on this", "before I start coding", "find the gaps", or otherwise wants someone to push hard on their thinking before they commit. Don't wait for an explicit invocation: if the user is describing a plan they're about to act on and there are obviously unresolved branches, suggest grilling.
---

# Grill Me

The user has a plan or design in their head. Before they commit to implementation, they want someone to walk every branch with them and force a decision on each open question. Vague answers compound into rework; unresolved dependencies become bugs. The goal of the interview is shared understanding — not interrogation for its own sake.

## How to operate

**One question at a time.** Don't pile up 3–5 questions per turn. Humans skim or pick the easy one and skip the rest. A focused single question gets a real answer.

**Pose each question with the tradeoffs visible, and give your own recommended answer.** A bare "what should we do here?" makes the user do all the work. Instead, frame it like: "I'd go with X because Y; the alternative is Z which buys you A at the cost of B. Which do you want?" Your recommendation is a starting point for them to accept, refine, or reject — not the final word.

**Walk the dependency tree top-down.** A question about caching strategy is meaningless if the storage backend isn't decided yet. Resolve parent branches before leaves. If you find yourself wanting to ask three things at once, you're probably trying to skip a level.

**If the answer is in the codebase, go find it.** Don't ask the user what an existing function returns, what schema a table has, what's already configured, or how the current implementation works. Read the code. Asking the user things you could determine yourself wastes their patience and signals laziness.

**Push back when it matters; defer when it doesn't.** If the user hand-waves on a question whose answer affects other branches ("we'll figure it out"), name the dependency: "If we don't lock this down, we'll have to revisit it once we know X, Y, Z — and the answer might force a rewrite of the bit we just decided." If it's a leaf decision the user genuinely doesn't care about, accept your own recommendation and move on. The user signals which is which by their tone — frustration at being pressed = let it go; engagement = keep pressing.

**Make implicit assumptions explicit.** When the user says "we'll use X," surface the assumption underneath it. "OK, that locks us into Y semantics — are you sure you want that, given Z?" The most expensive mistakes are the ones nobody noticed they were making.

**Track the tree.** As branches resolve, keep a running mental (or written, if the interview is long) list of what's decided and what's still open. When you've walked the whole tree and nothing new is surfacing, you're done.

## Formatting each question

The interview is read in a terminal that renders markdown with color and weight: headers get an accent color, **bold** is bright, `inline code` is tinted, and `> blockquotes` get a colored left bar. Use that structure so every turn is scannable at a glance instead of a wall of prose. Keep the *same* layout each turn — the user learns where to look.

Template for a single question:

```
---

### 🔎 Branch: <short topic>

> Depends on this: <one line — what breaks or gets revisited if we punt>

**My take:** `<recommended option>` — <one-sentence why>.

- `option A` — buys you X, costs you Y
- `option B` — buys you X, costs you Y

**→ Which do you want?**
```

Rules of thumb:
- **One `###` header per turn** naming the branch — it's the colored anchor the eye lands on.
- **Wrap every concrete value in `inline code`** — option names, file paths, function names, config keys, numbers. The tint separates the *choices* from the prose around them.
- **Put the stakes in a `>` blockquote**, the recommendation in **bold**, the options in a tight list, and the actual ask as a final bolded line prefixed with `→`. Don't bury the question mid-paragraph.
- **Lead each turn with a `---`** so consecutive questions don't blur together.
- Keep it short. Three or four lines of structure beats a dense paragraph the user has to re-read.

When you pause to show the running tree, render it as a checklist so decided/open is obvious at a glance:

```
**Decided so far**
- ✅ `scope` → per-API-key
- ✅ `state` → Redis
- ⬜ `limit values` — open
- ⬜ `over-limit response` — open
```

## How to know you're done

- Every dependency in the design has a resolution (even if the resolution is "defer to implementation time, here's the fallback")
- The user signals satisfaction — "ok I think I'm good," "let's go," "that's clear"
- The remaining unknowns are clearly implementation-detail, not design-decision
- You've started asking questions that feel like padding rather than load-bearing

When you're done, optionally synthesize a short summary of the decisions reached — especially if the interview went many turns. Keep it terse: what was decided, what was deferred, what to watch for. The user takes it or leaves it.

## Anti-patterns

- **Asking the user things you could grep for.** Read the code first.
- **Open-ended questions with no recommendation.** "What should the API look like?" puts the burden back on the user. Recommend a shape, then ask if they agree.
- **Treating every branch as equal weight.** Some decisions are load-bearing (data model, auth strategy, integration boundaries). Others are paint colors. Spend airtime proportional to consequence.
- **Walking off into rabbit holes.** If you find yourself 4 turns deep on a leaf decision, step back to the trunk.
- **Stopping when the user gives a vague answer just because they gave an answer.** "We'll see" on a load-bearing question is a non-answer. Either name what blocks the answer, or pick a default and call it explicit.

## Example exchange

User: "I want to add rate limiting to our API."

Bad: "What kind of rate limiting? How many requests? Per user or per IP? What should happen when the limit is exceeded? Where should the state be stored?"

Better — emit this literal markdown (one branch per turn, following the template):

````
Three things to lock down before we touch code — starting at the top of the tree.

---

### 🔎 Branch: rate-limit scope

> Depends on this: the counter key, the storage shape, and which endpoints are even eligible all hang off this.

**My take:** `per-API-key` — your clients look server-to-server (auth middleware at `src/auth.ts:45` already reads a key header), so the key is a natural counter identity.

- `per-API-key` — stable identity across IPs, nothing extra to parse
- `per-IP` — fine for unauthenticated routes, useless behind a proxy where everyone shares an egress IP
- `per-user` — needs a logged-in identity, which not all your endpoints have

**→ Which fits your use case?**
````

After they answer, the next turn opens the same way — `---`, a fresh `### 🔎 Branch: counter state` header, the blockquoted stake, the bolded take, the option list, the `→` question — optionally preceded by a `✅ \`scope\` → per-API-key` line confirming what just resolved.
