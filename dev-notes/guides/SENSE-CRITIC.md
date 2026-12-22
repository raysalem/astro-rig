# Sense critic (gate 4)

Part of [GUI-PATH.md](GUI-PATH.md). Runs after the GUI tester (gate 3) passes. Two prompts, two separate calls: (a) defect critic, (b) design + flow critic. Use a vision model from a different family than the builder. The critic never sees the code or the diff; use a stronger model only for a big redesign.

## Inputs
- The gui-tester screenshot set (numbered; desktop, phone, dark).
- The UI brief for the feature ([templates/UI-BRIEF.md](../templates/UI-BRIEF.md)); none for a bug fix.
- [UI-STANDARD.md](UI-STANDARD.md).
- Output: `sense-review.md` in the run folder.

## Prompt (a): defect critic

> You are a first-time user and a strict UI reviewer. You have never seen this app's code. Read the UI standard at {standard} and the brief at {brief}. Then look at every screenshot in {shots}, in order.
>
> For each screenshot answer, in at most 4 lines:
> 1. What is this screen for, and what would I do first? (If you cannot tell in 5 seconds, that is a finding.)
> 2. Clutter, wasted space, awkward wraps, clipped or overlapping text, unreadable dark-mode elements.
> 3. Can I tell what is loaded, what a click will do, and whether it worked?
> 4. Do the words match the brief's wording list? Any internal term leaking?
>
> Then list findings, most severe first. Each finding: screenshot file, what is wrong, and either the UI-STANDARD rule number it breaks or the word **taste**. No praise, no generic advice. If a screen is fine, say "ok". One finding per issue, listing every screenshot it appears on.

## Prompt (b): design + flow critic

Extra inputs: the storyboard frames as explicit file paths in brief order (at most about 8), the app's golden screen ([GOLDEN-SCREENS.md](GOLDEN-SCREENS.md); skip if none yet), the brief's storyboard table, and UI-STANDARD sections C and D. Output: `design-flow-review.md`.

> You are a first-time user and a design reviewer for a commercial app. You have never seen the code. Read the UI standard sections C and D at {standard}, the golden screen at {golden}, and the brief's storyboard at {brief}. Open the frames in exactly this order: {frame paths} (file reads only, no shell).
>
> Step 1, blind: for each frame, before reading the brief's "next action" column, write the one next action you would take, in at most 10 words.
> Step 2, for each consecutive pair (frame N to N+1), in at most 3 lines: What changed? Did my eye know where to go (what drew it)? What do I do next? If your next action differs from the brief's for that frame, report **F2 fails** on that frame.
> Step 3, compare the frames with the golden screen: same density, hierarchy, restraint? Cite D rule numbers for each break; **taste** only when no rule fits. Check F3 (dead ends), F4 (anything jumped or vanished between frames), F7 (result visible without scrolling).
> Step 4: list the **top 2 cues that make this look like a dev tool instead of a commercial app**.
> End with one line: **The one thing to remove:** the single element, label or control whose removal helps most.
>
> One finding per issue, listing every frame it appears on. No praise.

## Run notes
- Name the image files explicitly in the prompt; do not rely on a folder listing.
- A read-only model run may not be able to write files: the calling agent saves the answer.
- Spot-check every critic claim against the screenshot before acting; critics do invent findings, and a test that left a fold open produces a false one. Frames must show the shipped default state.
- Neither critic sees races or wrong queries. Those come only from the dirty-profile race steps (I15-I18) and from code review, so keep both.
- No amounts, account data or personal photos in frames sent to an outside model: mask them or use the seeded test library.

## Triage
- A finding with a rule number (U, I, D or F) goes back to the builder (at most 2 rounds), not to the owner.
- "F2 fails" and "the one thing to remove" go to the builder first; if the builder disagrees, it becomes a card for the owner.
- A **taste** finding is a candidate for the owner's three cards, with a screenshot and a recommended answer.
- When the owner later corrects something both gates missed: a new numbered rule in UI-STANDARD (through a proposal) and a test.
