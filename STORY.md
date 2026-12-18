# STORY.md — how we write a reel

This file is the house standard for **writing**: the hook, the story, the dialogue, the moral. It is
read at call time by the agents that write words (`agents._story()`), and it is the bar the script
critic judges against (`agents.critique_script`). Edit it and the very next run obeys it — the same
contract `WAVELENGTH.md` has for production.

`WAVELENGTH.md` still governs everything else (medium, captions, score, brand, the hard nevers).
This file never overrides it. Where they meet — the moral is a caption card, dialogue is spoken
inside the clip — `WAVELENGTH.md` wins.

The audience: an Indian family scrolling on a phone, sound often off, deciding in about a second and
a half whether to keep watching. Every rule below exists because a reel we shipped broke it.

---

## 1. The hook owns the first 1.5 seconds (and must stay UNCLOSED until the end)

The first thing on screen and the first line spoken must open an **unresolved curiosity gap** — a question the viewer literally *cannot close* without watching to the final 5 seconds. Three shapes work:

- **A contradiction or mystery number** — `"Dadaji roz subah 5 baje Good Morning bhejte hain... par jab tak unka beta jawab nahi deta?"` or `"Ek boodha darzi roz ek hi purana kapda kyun sil raha hai?"`
- **A misleading domestic behavior (False Assumption)** — show an action that looks weird, stubborn, or funny at `0s`, hiding a heartbreaking love reveal until Beat 4.
- **An intimate unanswered question about a person** — anchored to a vivid, physical object in frame.

**CRITICAL RETENTION RULE — Never solve the mystery early:** Do NOT explain *why* in Beat 1 or Beat 2. Withhold the real reason until the second half / final 2 beats so curiosity pulls the viewer all the way through.

**Banned openings.** No preface, no greeting, no announcement of what is coming, no summary of the lesson, no title card before the hook. These are throat-clearing and they cost the reel its reach:

> ✗ "80 ki umar mein maine yeh baatein seekhi..." — announces a list; zero mystery.
> ✗ "Aaj hum ek buzurg ki kahani dekhenge..." — throat-clearing narration; instant swipe.
> ✓ "Dadi roz 4 tiffin kyun pack karti hain? Ghar mein toh koi rehta hi nahi." — opens an unclosed loop inside 1.5 seconds.

The hook is one beat. Do not spend two on it.

**The IDEA is the client.** When the brief names its own hook text, its own moral, or its own beats
— as an owner's brief usually does — those are the client's lines. Use them, and build the story
that earns them; the writer's job is not to substitute its own taste for the client's. The rules
below govern everything the brief leaves free. (This rule exists because the first run of the new
critic spent both its rewrites fighting a brief-mandated hook card — its findings were correct
about the sentence and useless to the reel.)

## 2. A list is not a story — Watch-Through Retention Arc

Every beat must pull the viewer into the NEXT beat using **"But / Therefore"** tension (never passive *"And then... And then..."*). Test every transition: if beat 2 and beat 3 can be swapped, viewers swipe away at second 7.

Design every reel around a **5-Beat Watch-To-The-End Engine**:
1. **Beat 1 — The Open Loop (`0–5s`)**: Hook + concrete visual contradiction. Establish a plausible *false assumption* so viewers think they know what's happening.
2. **Beat 2 — Complication & Private Cost (`5–11s`)**: Deepen the puzzle with quiet sacrifice (trembling hands hiding pain, skipped meal, folded receipt, counting coins) without revealing the secret.
3. **Beat 3 — Mid-Reel Retention Re-Hook (`11–18s`)**: Right where short-form attention drops, introduce an unexpected micro-twist or confrontation (`"Lekin aapke paas toh..."`, a closed door, a missed call, an unasked question) that raises the emotional stakes.
4. **Beat 4 — The Gut-Punch Reveal (`18–24s`)**: Shatter the false assumption. The viewer suddenly realizes what Beat 1's odd object/action *actually* meant emotionally.
5. **Beat 5 — Full-Circle Soul Payoff (`24–30s`)**: Callback to Beat 1's exact image/line, flipped in meaning. One deeply human, vulnerable closing line spoken *to camera*, earning an immediate emotional lump in the throat, save, or forward.

- **Escalation, not repetition.** Send → no reply → worry → drive over → dead battery → replies flood in: that is a retention arc that pays off the opening hook at the last second.
- The last beat is the one the whole reel was built for. Never cut, rush, or flatten it.

## 3. One concrete thing that survives — and never duplicates

A reel is remembered by one object or fact the viewer could point at afterwards. Make it specific and
physical: a name, a date, a count, a brand — white medical tape on a cracked lens, a steel tiffin, a jar with **seven** unopened packets.

- **One Object Rule (No Prop Duplication or Phantom Wearables):** If the story revolves around a hidden, broken, or missing personal item (spectacles, walking stick, watch, phone), keep ONLY **one** instance in frame — never place spare glasses/phones on tables or laps nearby. During any emotional discovery/realization shot showing that broken/missing item, frame **tightly on the discoverer holding the single object alone** (or explicitly specify *"bare eyes, zero glasses on face"*) so the generator cannot accidentally draw an intact pair onto the owner's face.
- **Write the visual cause of the feeling, never the feeling.** Not "वो बहुत अकेले हैं" — an untouched plate of food, a chair with one cushion dented, a phone with 41 unanswered messages.
- Abstractions do not survive: "pyar", "apnapan", "khushi" are nothing to look at.
- If nothing in the script could be named after watching it, the script has no centre. Add one.

## 4. Subtext Dialogue — what people hide behind ordinary words

Do NOT have characters bluntly announce how sad or lonely they feel ("Main bahut akela hoon"). Deep emotion comes from **subtext**: an elder pretending everything is fine while an object betrays the truth; love expressed through everyday rituals, cracked teasing, or half-swallowed honesty.

Lines are spoken on camera by a character, to someone who is in the room, with a reason to say *it
now*. That is the whole register test.

- **Everyday conversational Hindi in clean Devanagari script (for spoken dialogue only).** Write how a grandmother and her family actually talk — natural spoken Hindi with everyday words phonetically spelled in Devanagari (`"अरे बेटा, बस थोड़ा सा काम था..."`, `"फ़ोन साइलेंट पे था क्या?"`) so the AI video model pronounces every retroflex/dental syllable clearly. Reserve **Hinglish / English (Roman script)** strictly for viewer-facing reel content: hook card, burned subtitles, moral card, CTA, descriptions, keywords, and hashtags.
- **Never literary or preachy.** Never an epigram, lecture, or fortune-cookie wisdom mid-story.
- **Emotional contrast beats melodrama.** Quiet warmth paired with an unspoken sacrifice breaks hearts faster than shouting or crying.
- **No forced loanwords.** Write natural speech real Indian families say aloud.
- **Silence beats a bad line.** Hold an expressive 1–2s look only when the visual speaks volumes — otherwise keep dialogue rhythm alive so the story pulls forward.

**The word budget is arithmetic, and it is a rule.** Keep it punchy and strict: aim for **24–28 seconds total finished runtime** (maximum completion rate on Reels/Shorts). Spoken Hindi runs about **2.2 words a second**:

| Beat duration | Words the line should be |
|---|---|
| 3.5s (hook/reaction) | 7–8 words |
| 4.5s (story beat) | 9–11 words |
| 5.5s (climax/reveal) | 11–13 words |
| 6.0s (closing line) | 12–14 words |

Never stretch every beat to 18 words (which bloats a 5-clip reel past 35 seconds). Keep **total spoken words across the reel around 45–60 words** across 4–5 tight beats so every second pulls forward with zero sag.

## 5. The moral is earned, full-circle, and share-worthy

The last *spoken* line carries the reveal — the meaning lands in the story, out of a character's
mouth. The Moral card then reframes the opening hook in one razor-sharp line that hits home.

- **One line. True. Earned by what we just watched.** Zero clichés or generic quotes.
- **The Share-Trigger Test:** Does the payoff line make the viewer feel a tight throat and think *"I need to send this to Mummy/Papa/Dadi right now"*? If not, sharpen the emotional truth until it stings gently.
- **Full-Circle Callback:** Echo the exact object/mystery from Beat 1 so the ending locks shut like a key.
- **A card that asks the viewer something is a call to action wearing a moral's clothes.** Save questions like `"Aapne aakhiri baar apne parents ko kab call kiya?"` for the CTA card and caption — never replace the Moral with a question unless the client brief explicitly mandated one.

## 6. Never the same reel twice

The owner's standing rule: **no two reels share a shape.** The hook form, the beat structure, the
turn type and the moral must all be fresh. The writer is given the previous reels' structures so it
can deliberately avoid them, and the critic fails a script that repeats one.

Reusing a *device* (a card, a silent beat, a montage) is fine. Reusing the *architecture* is not.

## 7. Silence is a tool

A wordless beat — a held look, a sunrise, an object alone in frame — is often the best beat in the
reel, and it is never cut for pace (`WAVELENGTH.md` §5). But a reel with no spoken line anywhere is
not a film, it is a slideshow: at least three beats must speak.

## 8. What you return

One document, in this order, whatever else you invent:

1. **MEDIUM** — the required 3-D animation line (`WAVELENGTH.md` §1).
2. **LOGLINE** — one sentence: who, what they want, what it costs them.
3. **VISUAL STYLE** — palette, look, mood, in a paragraph.
4. **BEATS** — a numbered table: `# | visual action | Hindi line spoken on camera (or *silent*) | seconds`.
5. **MORAL** — the card line, written out.
6. **CTA** — the closing line and the brand, kept separate from the moral.

Write the whole document. A script that stops mid-way is treated as broken and sent back.

---

## Failures we have shipped — do not repeat them

| The reel | What went wrong | The rule it broke |
|---|---|---|
| `dadaji-ka-kahani` | Opened on a preface; four interchangeable aphorisms; its moral was never spoken and nothing in the story supported it | §1, §2, §5 |
| `dadi-ki-bucket-list` | Four parallel items, no obstacle, no turn; a contents-page hook; a platitude card over the one line that did earn it | §1, §2, §5 |
| `darzi-ka-tukda` | The best single detail in the set (the dated cloth) — and it kept "री-सेट" in a line about memories | §4 |
| `good-morning-dadaji` | **The standard.** A real hook, cause and effect, a physical turn (the dead battery), idiom dialogue, an earned moral | all |