## E: TTS prompt format: does a shorter instruction stop the model reading it aloud?
**Hypothesis:** a short "Say in a … voice:" prefix with the text on its own line will stop the instruction leaking into the audio.
**Change:** old template → new template, same voice (Kore), same text, shots s02 and s06 only.
**Result:** No. Both lines still began with a spoken preamble, then a pause, then the Amharic. Lengths: s02 17.7 s → 13.5 s, s06 16.5 s → 11.7 s (v1 → v2 template); speech, a pause, then the line in both (ffmpeg `silencedetect`). The preamble was cut with FFmpeg (`-ss 3.3`) into `s02_trimmed.wav` (10.2 s) and `s06_trimmed.wav` (10.7 s); each still opens with a ~1.3–1.5 s pause. Cost: 2 TTS requests.

## E: Owner appeared as a woman in s09: does an explicit gender in the character description fix it?
**Hypothesis:** the model guessed the gender because the owner's description / s09 prompt didn't state it.
**Change (try 1):** added "a young Ethiopian man…" to the owner character and "owner" to s09's characters_in_shot. Same seed (50909).
**Result:** fixed on the first try. s09 now shows a young man. Everything else in the frame (dog, yard, light) stayed almost the same, because the seed was fixed.
**Conclusion:** the owner's description was never reaching the s09 prompt, so the model guessed. Neutral words like "owner" don't carry gender; the description must state it.

## E: Choosing the score from 3 ACE-Step candidates
**Hypothesis:** a quiet, slow candidate without a strong melody will leave the most room for the Amharic narration.
**Change:** generated 3 instrumental candidates with the same caption, bpm and key, different seeds ([seed 1], [seed 2], [seed 3]). Listened to each at low volume under the narration.
**Result:** chose candidate_1 because it's soft and warm, no drums, the voice stays clear over it.
candidate_2: melody too low, not hearable.
candidate_3: mood too energetic for a happy reunion and it competed with the voice.