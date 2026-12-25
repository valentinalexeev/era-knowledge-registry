# Walkthrough video

[The video](https://github.com/valentinalexeev/era-knowledge-registry/releases/tag/walkthrough-v1) explains the concept in four and a half minutes, with narration and subtitles: first what ERA is and who does what, then a useful skill and a malicious one from start to end. `walkthrough.srt` holds the same subtitles as a file.

| In the video | |
|---|---|
| Real | ERA's server in its default mode, the gate, the contract, the encryption, the key service, the guard and the review tool, on a local test chain |
| Simulated | Every AI model (the two agents, ERA's own, the AI reviewers) and the wallet. The voice is synthetic |

Agent B's model is a small function. It counts 31 crates only if the approved text reached it, and 40 otherwise. It would send the customer list if the malicious text reached it, and the striped "what if" scene shows that case. The recording stops with an error if the system does not refuse or allow Agent B as the story says.

## Record it again

First do the set-up in the [main README](../README.md#try-it) and the one for [ERA](../DESIGN.md#era). You also need Node.js with Playwright, and ffmpeg.

1. Change the words in `narration.json`, if you want to.
2. Download `kokoro-v1.0.onnx` and `voices-v1.0.bin` from the [Kokoro model release](https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0) into a folder. Then make the voice, in a separate Python environment with `kokoro-onnx` and `soundfile`:

   ```bash
   python walkthrough/voice.py MODEL_FOLDER VOICE_FOLDER
   ```

3. Start the stage. It prints an address:

   ```bash
   .venv/bin/python -m walkthrough.stage
   ```

4. In another terminal, record. This takes about six minutes. Start the stage again before each recording:

   ```bash
   node walkthrough/record.js 'ADDRESS' VOICE_FOLDER walkthrough.mp4
   ```

With `REHEARSE=1` in front, it runs the same story in under a minute and saves one picture per line instead of a film.

Attach a new video to a GitHub release and update the link in the main README. Do not commit it: every version would stay in the history.

`record.js` holds the story. Each line of narration starts together with its actions, so new words stay in step with the picture.
