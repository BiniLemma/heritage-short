# DESIGN.md — Jack in the Yard

## Audience and intent (written before generating any pictures)

**Audience:** [who, e.g. "my family, relatives and friends in Addis Ababa and abroad, ages 18–40, who know Jack or have a dog of their own"]
**Where they watch:** on their phones: WhatsApp, TikTok, Telegram. Mostly vertical, often with the sound on low.
**Intent (what they should feel at the end):** warmth, belonging and quiet joy: the feeling that however long the day was, coming home to a loyal dog makes everything feel right.
**Define:** How might we make someone who has never met Jack feel the small, everyday joy of being welcomed home by him, in under 90 seconds?

**Logline:** When his owner returns home from work in Addis Ababa, a five-year-old Swiss Shepherd mix named Jack turns an ordinary afternoon in the family yard into a joyful ritual of recognition and loyalty.

## Ideas considered
1. [e.g. Jack's whole day, morning to night: too many scenes and locations for 90 s and 9 shots]
2. [e.g. told from Jack's point of view: hard to narrate naturally in Amharic]
3. **Chosen:** one moment, the evening homecoming, told by me in the first person. One place, one main character, a clear beginning (waiting), middle (the gate opens) and end (the reunion, Dad watching).

## Why each shot exists
The reason for every shot is stored in `storyboard.json` (`reason` field), so it stays next to the prompt it explains.

## Test 1: radio cut (narration over placeholder music, black screen), 26 Nov, ~12:00

**Who:** [3+ people from the audience: initials and relation, e.g. "S.M. (cousin)"]
**How:** sent `outputs/radio_cut.mp4` on [WhatsApp / Slack] with 4 questions: what is it about, what did you feel at the end, what was slow or confusing, did any word sound wrong.

**What they said:**
- [person 1]: …
- [person 2]: …
- [person 3]: …
- All testers heard a disturbing glitch sound between every line.

**What changed because of it:**
- The glitch was traced to metadata at the end of each TTS file being played as noise (FAILURES.md #13 / F4). Fixed in the pipeline, with an automatic check.
- [a story change, e.g. "shortened s02 because two people said the list of objects felt slow", "reworded s06 because a word was unclear"]

## Test 2: near-final cut, 26 Nov, [time]

**Who:** [3+ people; mark who was also in test 1]
**What they said:**
- [person 1]: …
- [person 2]: …
- [person 3]: …

**What changed because of it:** [one concrete change, with the shot id]
**Compared with test 1:** [e.g. "nobody mentioned the glitch"]