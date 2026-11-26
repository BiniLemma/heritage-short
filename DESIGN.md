# DESIGN.md — Jack in the Yard

## Audience and intent (written before generating any pictures)

**Audience:** family, friends and a general audience on short-video platforms. Amharic speakers first, with English subtitles for everyone else.
**Where they watch:** on their phones: WhatsApp, TikTok, Telegram. Mostly vertical, often with the sound on low.
**Intent (what they should feel at the end):** warmth, belonging and quiet joy: the feeling that however long the day was, coming home to a loyal dog makes everything feel right.
**Define:** How might we make someone who has never met Jack feel the small, everyday joy of being welcomed home by him, in under 90 seconds?

**Logline:** When his owner returns home from work in Addis Ababa, a five-year-old Swiss Shepherd mix named Jack turns an ordinary afternoon in the family yard into a joyful ritual of recognition and loyalty.

## Ideas considered
1. **Jack's whole day, morning to night.** Dropped: too many scenes, times of day and lighting changes for 9 shots and 90 s. Every new location is another chance for the image model to draw Jack differently, and FLUX schnell can't be held to a seed.
2. **Told from Jack's point of view.** Dropped: a dog narrating in first-person Amharic sounds like a cartoon, which works against the quiet, warm tone. Low dog's-eye shots also need a lot of camera movement, which the 2-second Wan clips can't give.
3. **Chosen:** one moment, the evening homecoming, told by me in the first person. One place, one main character, a clear beginning (waiting), middle (the gate opens) and end (the reunion, Dad watching).

## Why each shot exists
The reason for every shot is stored in `storyboard.json` (`reason` field), so it stays next to the prompt it explains.

## Test 1: radio cut (narration over placeholder music, black screen), 26 Nov, ~12:00

**Who:** Abrham, Tekleab, Nati
**How:** sent `outputs/radio_cut.mp4` on WhatsApp with 4 questions: what is it about, what did you feel at the end, what was slow or confusing, did any word sound wrong.

**What they said:**
- All three heard a disturbing glitch sound between every line, loud enough that it was the main thing they reported.

**What changed because of it:**
- The glitch was traced to metadata at the end of each TTS file being played as noise (FAILURES.md #13 / F4). Fixed in the pipeline, with an automatic check that fails any narration file whose last 0.3 s peaks above -1 dBFS.
- I hadn't heard it on laptop speakers; they heard it on phones. From then on I checked the audio on a phone, the device the audience uses, and with an automatic level check, not only by ear.
- No story change: the glitch was the only problem raised.

## Test 2: near-final cut, 26 Nov, ~20:45

**Who:** Abrham, Tekleab, Nati (all three were also in test 1). They were sent the vertical 9:16 version on WhatsApp.

**What they said:**
- A weird sound at 0:08–0:09 and again at 0:43–0:44.
- The Amharic pronunciation was wrong at 0:48–0:50 (እያለቀሰ and ወደ እኔ).

**What I found:** both sounds are exactly where s02 and s06 begin. These are the only two lines whose leaked English preamble I had cut by hand. 0:48–0:50 is about 5 s into s06.

**What changed because of it:**
- **s02 and s06 (done):**
  - The trim points are now in `storyboard.json` (`narration_trim_start_s`: s02 4.74 s, s06 4.55 s), and `narration.py` applies them with a 30 ms fade-in, replacing the hand-cut files.
  - Each cut is 0.25 s before the Amharic starts, so both lines now begin with 0.25 s of silence and no leftover English.
  - s06 is the same take as before. s02's hand-cut copy came from an earlier take that no longer existed, so s02 now uses the take on disk, which the testers haven't heard yet.
- **s06 pronunciation (still to do):** fix the pronunciation of እያለቀሰ and ወደ እኔ and regenerate the line, which uses 1 TTS request.

**Compared with test 1:** the glitch at the end of every line is gone. What remained was only at the two hand-edited lines, which shows that edits made outside the pipeline caused it.
